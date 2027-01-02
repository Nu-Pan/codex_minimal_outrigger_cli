"""実行報告・詳細記録と公開用一覧の Markdown 表示を共有する。"""

import json
import re
from dataclasses import dataclass

from .runtime_errors import safe_text
from .runtime_primary_report_specs import TerminalClassification

# 実行情報の各値で同じ設定を使い、encoder の再生成を省く。
_METADATA_JSON_ENCODER = json.JSONEncoder(ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True)
class ReportSummary:
    """掲載時点で分かっている結果、確認範囲、注意事項、次操作。"""

    outcome: str
    scope: tuple[str, ...] = ()
    attention: tuple[str, ...] = ()
    next_actions: tuple[str, ...] = ()
    verification: tuple[str, ...] = ()


_PURPOSES = {
    "doctor": "実行環境・設定・管理領域を検査・修復する",
    "session fork": "作業用 session branch と session state を作成する",
    "session join": "session の変更を home branch へ取り込む",
    "session abandon": "session を終了し、対象 branch を破棄する",
    "decision apply": "決定の変更を spec に同期し、realization に反映する",
    "refactor": "ファイルを巡回し、要求に照らして仕様・実装・テストを改善する",
    "run join": "確定済みの run 成果を session へ取り込む",
    "run abandon": "run の process を停止し、worktree と branch を破棄する",
    "feedback report": "feedback を再確認・修正し、判定と根拠を generation にまとめる",
    "feedback close": "人間が外部解決を確認した案件を理由とともに終了する",
}


def report_purpose(command: str) -> str:
    """コマンドの実行目的を両方の記録で共有する。"""
    # 未登録のコマンドでは目的を推測しない。
    return _PURPOSES.get(command, "確定した操作を実行する")


def terminal_outcome(classification: TerminalClassification) -> str:
    """確定した invocation の終端分類を人間向けに表示する。"""
    # 問題の有無とは分け、実行自体の成否だけを示す。
    return {
        "natural_completion": "完了。この invocation は自然完了しました。",
        "user_interruption": "中断完了。この invocation はユーザー中断要求により完了しました。",
        "error": "失敗。この invocation はエラー終了しました。",
    }[classification]


def render_report_document(
    title: str,
    fields: dict[str, object],
    summary: ReportSummary,
    details: str,
    *,
    original_input: str | None = None,
    execution_record: str = "",
) -> str:
    """原文を変えず、要約・入力・詳細・末尾の実行情報を順に配置する。"""
    # command の argv に長い理由が含まれても、冒頭ではコマンド名だけを示す。
    invocation = str(fields.get("command", ""))
    command = next(
        (
            name
            for name in _PURPOSES
            if invocation == f"cmoc {name}" or invocation.startswith(f"cmoc {name} ")
        ),
        invocation.removeprefix("cmoc "),
    )
    purpose = report_purpose(command)
    target = report_target(command, fields)
    accepts_input = command == "feedback close"
    identity = [
        f"# {title}",
        f"- コマンド: `cmoc {command}`",
        f"- 実行目的: {purpose}",
        f"- 対象: {_brief(target)}",
    ]
    if accepts_input:
        identity.append(
            "- 入力の抜粋: "
            + (
                _brief(original_input, 160)
                if original_input is not None
                else "入力未確定"
            )
        )
    # 途中保存でも最終版でも、描画時点の検証記録を参照する。
    stages, checks = apply_progress(fields.get("apply_stages"))
    verification = [*summary.verification, *checks, *recorded_checks(fields)]
    intro = markdown_sections(
        [
            *identity,
            "## 実行結果",
            summary.outcome,
            *(f"- {_brief(item)}" for item in (*summary.scope, *stages)),
            "## 検証範囲",
            *(
                [f"- {_brief(item)}" for item in verification]
                or ["- 掲載時点の記録から検証範囲を特定できません。"]
            ),
            "## 要注意事項",
            *(f"- {_brief(item)}" for item in summary.attention),
            *(
                []
                if summary.attention
                else [
                    "- この実行で報告された warning・エラーはありません。未実行の検査は確認範囲に含みません。"
                ]
            ),
            "## 次の操作",
            *(
                [f"- {_brief(item)}" for item in summary.next_actions]
                or ["- 必要な追加操作はありません。"]
            ),
        ]
    )
    if accepts_input:
        instruction = (
            fenced_text(original_input)
            if original_input is not None
            else "入力未確定。確定済みの指示本文はありません。"
        )
    else:
        instruction = fenced_text(f"操作目的: {purpose}\n対象: {target}")
    metadata = "\n".join(
        f"{key}: {yaml_scalar(value)}" for key, value in fields.items()
    )
    return (
        "\n\n".join(
            [
                intro.rstrip("\n"),
                "## 元の指示",
                instruction,
                "## 詳細結果",
                details.rstrip("\n"),
                *([execution_record.rstrip("\n")] if execution_record else []),
                "## 実行情報",
                fenced_text(metadata, "yaml"),
            ]
        )
        + "\n"
    )


def apply_progress(stages: object) -> tuple[list[str], list[str]]:
    """各段階の確定範囲と検証を分けて示す。"""
    # 形式検証は保存内容との照合、同期と追従は受理済みの申告が根拠となる。
    execution: list[str] = []
    verification: list[str] = []
    if not isinstance(stages, dict):
        return execution, verification
    for role, label in (
        ("decision", "decision 形式検証・修正"),
        ("spec", "spec 同期"),
        ("realization", "realization 追従"),
    ):
        stage = stages.get(role)
        if not isinstance(stage, dict):
            execution.append(f"{label}: 未確認")
            verification.append(f"{label}: 検証範囲を特定できません")
            continue
        status = stage.get("status")
        if role == "decision":
            target = "保存済みの decision 全体の形式検証（検証 MCP）"
            verified = "合格"
        else:
            target = f"{label}に必要な確認・検証"
            verified = "完了（エージェントの報告）"

        # 検証後の commit や join の失敗と、検証自体の結果を分ける。
        if status == "completed":
            outcome = "確定済み" if stage.get("confirmed") else "未確定"
            check = verified
        elif status == "not_started":
            outcome = check = "未実行"
        elif status == "incomplete":
            outcome = "未完了"
            check = "未完了の申告があり、検証の完了は未確認です。実施範囲と理由は詳細結果を参照"
        else:
            outcome = "未完了"
            check = "検証の完了を確認できません"
        execution.append(f"{label}: {outcome}")
        verification.append(f"{target}: {check}")
    return execution, verification


def recorded_checks(fields: dict[str, object]) -> list[str]:
    """機械的に確認した検査結果を列挙する。"""
    # 終了コードや自由記述から検証の成否を推測しない。
    checks = []
    for name, label in (
        ("common_environment", "共通実行環境"),
        ("config_validation", "設定"),
        ("management_validation", "管理領域"),
    ):
        if fields.get(name) is not None:
            checks.append(f"{label}: {fields[name]}")
    lines = ["doctor の検査　" + " / ".join(checks)] if checks else []
    count = fields.get("remediation_checkpoint_count")
    if isinstance(count, int):
        lines.append(f"feedback の案件判定の確定記録: {count} 件")
    if fields.get("result") == "already_closed":
        lines.append("手動 close 履歴を確認しました。案件の再検証は行っていません。")
    if fields.get("result") == "recheck_pending":
        lines.append(
            "取り込み後に判定入力の変化を検出しました。新しい入力での再確認は未実施です。"
        )

    # 復旧で以前の検査を使った場合は、今回の検査と区別する。
    for name, label in (
        ("session_fork_preconditions", "session の開始条件"),
        ("session_abandon_preconditions", "session の破棄条件"),
        ("session_join_preconditions", "session の取り込み条件"),
        ("session_recovery_preconditions", "session の後処理の再開条件"),
        ("feedback_preconditions", "feedback report の session・排他条件"),
        ("close_input_validation", "feedback close の入力検査"),
        ("close_preconditions", "手動 close の条件"),
        ("run_start_preconditions", "編集 run の開始条件"),
        ("abandon_preconditions", "停止処理前後の run の同一性と破棄条件の検査"),
        ("join_preconditions", "取り込みの事前条件"),
        ("join_diff_validation", "取り込み対象の差分検査"),
    ):
        if fields.get(name) is not None:
            result = {
                "completed": "完了",
                "failed": "失敗",
                "incomplete": "未完了",
                "not_confirmed": "成立を確認できません",
                "not_run": "未実行",
                "preliminary": "封印前の検査のみ完了",
                "reused": "以前の検査結果を使用",
                "previously_completed": "以前の実行で完了",
            }.get(str(fields[name]), "未確認")
            lines.append(f"{label}: {result}")
    # 取り込み済みの復旧では、差分を再検査せず Git と成立記録を照合する。
    merge = fields.get("merge_status")
    if merge in ("completed", "merged", "no_op"):
        lines.append("取り込み先と準備済みの成果の一致を確認しました。")
    elif merge == "not_confirmed":
        lines.append("取り込みの成立を確認できませんでした。")
    resolution = fields.get("conflict_resolution")
    if isinstance(resolution, dict):
        attempts = resolution.get("checks")
        if isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict):
            passed = attempts[-1].get("passed")
            if isinstance(passed, bool):
                lines.append(
                    "統合結果の直近の検査記録: " + ("合格" if passed else "不合格")
                )
    return lines


def markdown_sections(lines: list[str]) -> str:
    """生成した見出しを空行で区切り、引用のコードブロックには触れない。"""
    # 原文を含む複数行の要素は分割・整形しない。
    rendered: list[str] = []
    fence: str | None = None
    for line in lines:
        if (
            fence is None
            and line.startswith("#")
            and re.fullmatch(r"#{1,6} [^\r\n]+", line)
        ):
            if rendered and rendered[-1] != "":
                rendered.append("")
            rendered.extend([line, ""])
        else:
            rendered.append(line)
        # 通常の本文・箇条書きは fence にならず、正規表現で検査しない。
        if fence is not None:
            if line == fence:
                fence = None
        elif line.startswith(("```", "~~~")):
            match = re.fullmatch(r"(`{3,}|~{3,})[\w-]*", line)
            if match:
                fence = match[1]
    return "\n".join(rendered).strip("\n") + "\n"


def fenced_text(value: str, language: str = "text") -> str:
    """本文の backtick より長い区切りで原文をそのまま掲載する。"""
    # 区切りの改行を report 側へ加え、value の改行や見出しは変更しない。
    fence = "`" * max(
        3, 1 + max((len(run) for run in re.findall(r"`+", value)), default=0)
    )
    return f"{fence}{language}\n{value}\n{fence}"


def inline_code(value: str) -> str:
    """一行の文字列を、本文の記号を変えずに code span として示す。"""
    # 本文中の backtick と衝突しない区切りを使い、境界の空白も保持する。
    if not value:
        return ""
    delimiter = "`" * max(
        1, 1 + max((len(run) for run in re.findall(r"`+", value)), default=0)
    )
    padding = (
        " "
        if value.startswith("`")
        or value.endswith("`")
        or (value.startswith(" ") and value.endswith(" ") and value.strip(" "))
        else ""
    )
    return f"{delimiter}{padding}{value}{padding}{delimiter}"


def inline_path(path: str) -> str:
    """パスの記号を保ち、改行を含む場合も一行のコードスパンに収める。"""
    # 改行を含むパスだけ JSON 文字列にし、区切りの長さは表示する値から決める。
    if "\r" in path or "\n" in path:
        path = json.dumps(path, ensure_ascii=False)
    return inline_code(path)


def yaml_scalar(value: object) -> str:
    """report の実行情報を YAML の値として安全に表示する。"""
    # JSON の表記を使い、改行を含む値も metadata の構造から分離する。
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, dict)):
        return _METADATA_JSON_ENCODER.encode(_safe_json_value(value))
    return _METADATA_JSON_ENCODER.encode(safe_text(value))


def report_target(command: str, fields: dict[str, object]) -> str:
    """実際の作業対象と比較範囲を報告用に示す。"""

    # 未取得の値を既定値で埋めず、操作ごとに確定した対象を示す。
    def value(key: str) -> str:
        item = fields.get(key)
        return str(item) if item is not None else "未確定"

    if command == "doctor":
        return f"work-root: {value('work_root')}"
    if command == "decision apply":
        # run の分岐点は次回の基点であり、今回の各段階の比較終点とは異なる。
        stages = fields.get("apply_stages")
        targets = [
            f"比較始点: {value('diff_base_commit')}",
            f"run 分岐点: {value('run_fork_commit')}",
        ]
        for role in ("spec", "realization"):
            stage = stages.get(role) if isinstance(stages, dict) else None
            end = stage.get("diff_end_commit") if isinstance(stage, dict) else None
            targets.append(f"{role} 終点: {end or '未確定'}")
        return " / ".join(targets)
    if command == "feedback close":
        return f"案件 ID: {value('case_id')}"
    if command == "feedback report":
        return f"report cut: {value('report_cut_id')} / 入力境界: {value('final_high_watermark')}"
    if command.startswith("session "):
        return f"session branch: {value('session_branch')} / home branch: {value('home_branch')}"
    return f"run branch: {value('run_branch')} / worktree: {value('run_worktree')}"


def _brief(value: str, limit: int = 240) -> str:
    # 抜粋だけを一行に整え、長い入力でも結果要約を押し下げない。
    text = " ".join(safe_text(value).split())
    if len(text) > limit:
        text = text[:limit] + "…（全文は後続の詳細を参照）"
    return inline_code(text)


def _safe_json_value(value: object) -> object:
    # UTF-8 として保存できない surrogate は metadata 上の可視表現にする。
    if isinstance(value, str):
        return safe_text(value)
    if isinstance(value, list):
        return [_safe_json_value(item) for item in value]
    if isinstance(value, dict):
        return {safe_text(key): _safe_json_value(item) for key, item in value.items()}
    return value
