"""一件の feedback 修正で固定した資料、検査済みの案と単一の受付を管理する。"""

import secrets
from collections import Counter
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError
from reference.mcp.feedback.remediation import RemediationTool, build_remediation_tools

from commons.runtime_errors import CmocError

from . import decision


@dataclass(frozen=True)
class Inspection:
    """agent 差分と、その時点の差分外の依存条件も含む判定入力。"""

    changed_paths: list[str]
    unexpected_paths: list[str]
    state: dict[str, Any]
    modes: dict[str, int]


@dataclass(frozen=True)
class Proposal:
    """申告の全文を検査時の根拠と対応付け、提出で本文を受け直さない。"""

    validation_id: str
    kind: str
    value: dict[str, Any]
    inspection_hash: str | None

    def receipt(self) -> dict[str, str]:
        """同じ提出の再送と状況照会へ、同じ識別情報を返す。"""
        # 内部の記録への参照は渡さない。
        return {"kind": self.kind, "validation_id": self.validation_id}


def _reject(path: str, reason: str) -> dict[str, str]:
    # 形式違反と実差分の不適合を同じ形で返す。
    return {"status": "rejected", "path": path, "reason": reason}


def _proposal_errors(
    errors: list[ValidationError], result: dict[str, object]
) -> list[ValidationError]:
    # anyOf の枝番号で、もう一方の報告形式を要求する枝を除く。
    missing = "status" if "error" in result else "error"
    required = [e for e in errors if not e.relative_path and e.validator == "required"]
    other_kind = {
        e.relative_schema_path[0]
        for e in required
        if isinstance(e.validator_value, list) and missing in e.validator_value
    }
    errors = [e for e in errors if e.relative_schema_path[0] not in other_kind]

    # 判定の分類、同じ分類なら部分修正の有無に合う枝を優先する。
    # 一つに絞れたらその枝の全違反を、絞れなければ判別に必要な欄の違反を返す。
    for field in ("status", "changed_paths"):
        if len({e.relative_schema_path[0] for e in errors}) == 1:
            return errors
        if field not in result:
            return [e for e in errors if e in required]
        violations = [e for e in errors if tuple(e.relative_path) == (field,)]
        if not violations:
            continue
        excluded = {e.relative_schema_path[0] for e in violations}
        errors = [e for e in errors if e.relative_schema_path[0] not in excluded]
        if not errors:
            return violations
    return errors


def _schema_error(error: ValidationError) -> dict[str, str]:
    # 合否は公開 schema 全体で検査済み。result の anyOf だけ該当する診断を選ぶ。
    if error.validator != "anyOf" or error.json_path != "$.result":
        return _reject(error.json_path, error.message)
    errors = error.context
    result = error.instance
    if isinstance(result, dict):
        if ("status" in result) == ("error" in result):
            return _reject(
                error.json_path,
                "判定案の status と作業失敗の error はどちらか一方を指定してください。",
            )
        errors = _proposal_errors(errors, result)

    # 一箇所ならその欄を直接指し、複数箇所なら各理由にパスを添える。
    if len({e.json_path for e in errors}) == 1:
        return _reject(
            errors[0].json_path, "\n".join(dict.fromkeys(e.message for e in errors))
        )
    details = dict.fromkeys(f"{e.json_path} {e.message}" for e in errors)
    return _reject(error.json_path, "\n".join(details) or error.message)


class _ProposalMismatch(ValueError):
    def __init__(self, path: str, reason: str) -> None:
        # 確定時の診断にも、MCP 応答と同じ申告箇所を残す。
        super().__init__(f"{path} {reason}")
        self.path = path
        self.reason = reason


class RemediationCall:
    """同じ論理 call の各試行で使う。接続側が一件ずつ直列に操作する。"""

    def __init__(
        self,
        worktree: Path,
        issue: dict[str, Any],
        inspect: Callable[[bool], Inspection],
    ) -> None:
        # 他の wave の取り込みや後続の修正で変わらない資料を保持する。
        self.worktree = worktree
        self._issue = deepcopy(issue)
        self._inspect = inspect
        self.tools = build_remediation_tools()
        self._validators = {}
        for tool in self.tools:
            schema, name = tool["inputSchema"], tool["name"]
            if not isinstance(schema, dict) or not isinstance(name, str):
                raise ValueError("Invalid remediation tool definition")
            self._validators[name] = Draft202012Validator(schema)
        self._proposals: dict[str, Proposal | None] = {}
        self.accepted: Proposal | None = None
        self.submitted_hash: str | None = None

    @property
    def has_validated_proposal(self) -> bool:
        """検査だけで終了した呼び出しを未検査と区別する。"""
        # 検査済みの案は判定の代用にしない。
        return bool(self._proposals)

    def call(self, name: str, arguments: object) -> dict[str, Any]:
        """公開 schema で全操作を検査し、今回の担当だけを扱う。"""
        # 余分な担当指定や作業先を許さない。
        if name not in self._validators:
            return _reject("name", "Unknown tool")
        error = next(self._validators[name].iter_errors(arguments), None)
        if error is not None:
            return _schema_error(error)
        assert isinstance(arguments, dict)
        try:
            return deepcopy(self._dispatch(RemediationTool(name), arguments))
        except _ProposalMismatch as exc:
            return _reject(exc.path, f"{exc.reason} 再検査してください。")
        except (CmocError, OSError, ValueError) as exc:
            # 差分が取得できなければ、検査済み・受付済みとして扱わない。
            return _reject("worktree", f"照合できません。再検査してください。{exc}")

    def _dispatch(
        self, tool: RemediationTool, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        # 以前の案件の判定も、今回の run 内の再確認と区別して参照できる。
        issue = self._issue
        recheck = issue.get("reconfirmation")
        previous = issue.get("previous_verification")
        if recheck is None and previous:
            # 前の run で未終了だった案件は、raw の消費後も前回の根拠を照合できる。
            basis = previous["decision_basis"]
            recheck = {
                "previous_result": previous,
                "previous_basis": basis,
                "changes": {
                    "state_changed": basis["state_sha256"]
                    != issue["decision_state_sha256"]
                },
                "history": [previous["report_cut_id"]],
                "cycle_states": basis["cycle_states"],
            }
        if tool == RemediationTool.GET_ISSUE:
            return {
                **{
                    key: issue[key]
                    for key in ("issue_id", "summary", "impact", "origin", "category")
                },
                "is_recheck": recheck is not None,
                "submission": self.accepted.receipt() if self.accepted else None,
            }
        if tool == RemediationTool.GET_EVIDENCE:
            observation = {
                key: value
                for key, value in issue.items()
                if key not in {"reconfirmation", "previous_verification"}
            }
            sections = {"observation": observation, "recheck": recheck}
            section = arguments.get("section")
            return sections if section is None else {section: sections[section]}
        if tool == RemediationTool.INSPECT_CHANGES:
            inspection = self._inspect(False)
            return {
                "changed_paths": inspection.changed_paths,
                "unexpected_paths": inspection.unexpected_paths,
            }
        if tool == RemediationTool.VALIDATE_RESULT:
            return self._validate(arguments)
        return self._submit(tool, arguments["validation_id"])

    def _validate(self, value: dict[str, Any]) -> dict[str, Any]:
        # 作業失敗には変更パスを要求せず、差分を確定するための検査も行わない。
        result = value["result"]
        if result["issue_id"] != self._issue["issue_id"]:
            return _reject("$.result.issue_id", "担当の issue ID と一致しません。")
        kind = "failure" if "error" in result else "result"
        digest = None
        if kind == "result":
            _, digest = self.check(value)
        validation_id = secrets.token_hex(16)
        self._proposals[validation_id] = Proposal(
            validation_id, kind, deepcopy(value), digest
        )
        return {"status": "valid", "validation_id": validation_id}

    def _submit(self, tool: RemediationTool, validation_id: str) -> dict[str, Any]:
        # 受付済みの同一要求は、後続の差分変化にかかわらず同じ応答を返す。
        proposal = self._proposals.get(validation_id)
        if proposal is None:
            return _reject(
                "validation_id", "この呼び出しの検査済みの案ではありません。"
            )
        kind = "result" if tool == RemediationTool.SUBMIT_RESULT else "failure"
        if proposal.kind != kind:
            return _reject("validation_id", "提出する案の種別が違います。")
        if self.accepted is not None and self.accepted is not proposal:
            return _reject("validation_id", "別の案を受付済みです。")
        if self.accepted is None:
            if kind == "result":
                # 照合不能・不一致なら、状態を元に戻しても改めて検査を求める。
                self._proposals[validation_id] = None
                _, self.submitted_hash = self.check(
                    proposal.value, proposal.inspection_hash
                )
                self._proposals[validation_id] = proposal
            self.accepted = proposal
        return {"status": "accepted", **proposal.receipt()}

    def check(
        self,
        value: dict[str, Any],
        expected: str | None = None,
        *,
        synchronized: bool = False,
    ) -> tuple[dict[str, Any], str]:
        """検査・新規提出・確定で同じ差分と判定根拠を照合する。"""
        # 検証記録の必須項目・件数・成功条件は公開 schema の分類に従う。
        result = value["result"]
        inspection = self._inspect(synchronized)
        if inspection.unexpected_paths:
            raise ValueError(f"想定外差分があります。{inspection.unexpected_paths}")
        paths = result["changed_paths"]
        if sorted(paths) != inspection.changed_paths:
            # 正しい申告まで列挙せず、照会時点の実差分との違いを示す。
            counts = Counter(paths)
            actual = set(inspection.changed_paths)
            problems = {
                "重複": [p for p, count in counts.items() if count > 1],
                "不足": sorted(actual - counts.keys()),
                "過剰": sorted(counts.keys() - actual),
            }
            raise _ProposalMismatch(
                "$.result.changed_paths",
                " ".join(f"{key} {items}" for key, items in problems.items() if items),
            )
        recheck = self._issue.get("reconfirmation")
        if (
            paths
            and recheck
            and decision.state_hash(inspection.state) in recheck["cycle_states"]
        ):
            raise _ProposalMismatch(
                "$.result.status", "修正が過去の循環状態に戻っています。"
            )

        # 開始時のファイルと現在の内容・種別・mode、差分外の依存条件と案を固定する。
        basis = decision.decision_basis(inspection.state, result, recheck)
        digest = decision.state_hash(
            {
                "issue": self._issue,
                "proposal": value,
                "basis": basis,
                "modes": inspection.modes,
            }
        )
        if expected is not None and digest != expected:
            raise ValueError("検査後に差分の内容または判定の前提が変化しました。")
        return basis, digest
