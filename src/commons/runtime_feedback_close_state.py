"""手動 close の固定入力と publication 後の cleanup を検証する。"""

import json
from pathlib import Path
from typing import Any

from .runtime_errors import CmocError
from .runtime_feedback_history import validate_history_record
from .runtime_feedback_state import (
    ActiveState,
    _corruption,
    _durable_unlink,
    _has_symlink_component,
    _prune_empty_directories,
    _read_canonical_object,
    _require_exact_fields,
    _require_only_expected_files,
    _require_timestamp,
    _unlink_artifact_reference,
    _validate_active_issue,
    _validate_artifact_reference,
    artifact_reference,
    current_generation_artifacts,
    generation_directory,
    generation_root,
    load_active_state,
    publish_current_pointer,
    publish_generation_artifacts,
)
from .runtime_feedback_store import (
    canonical_json_bytes,
    feedback_root,
    is_uuid7_prefixed,
    sha256_bytes,
    write_immutable_bytes,
)
from .runtime_ids import is_common_id


def close_work_path(repo: Path) -> Path:
    """Repository 内で単一の未完了 close を保持する場所を返す。"""
    # Writer lock を解放した後も、この記録を越えて新規処理を始めない。
    return feedback_root(repo) / "work" / "close" / "operation.json"


def load_close_work(repo: Path) -> dict[str, Any] | None:
    """固定入力と byte 列の対応を検証し、未完了 close を読む。"""
    # 対象と理由は初回保存後に変えず、再開の成否は pointer から判定する。
    path = close_work_path(repo)
    if _has_symlink_component(path.parent) or (
        path.parent.exists() and not path.parent.is_dir()
    ):
        raise _corruption("feedback close work root が不正です。", path.parent)
    if not path.exists() and not path.is_symlink():
        if path.parent.exists():
            _require_only_expected_files(path.parent, set(), "feedback close work")
        return None
    _require_only_expected_files(path.parent, {path.resolve()}, "feedback close work")
    record = _read_canonical_object(path, "feedback close work")
    _require_exact_fields(
        record,
        {
            "schema_version",
            "operation_id",
            "execution_id",
            "case_id",
            "reason",
            "closed_at",
            "base_current",
            "before",
            "before_sha256",
            "generation",
            "artifacts",
            "history",
            "report",
            "old_generation",
        },
        path,
        "feedback close work",
    )
    if (
        type(record["schema_version"]) is not int
        or record["schema_version"] != 1
        or not is_uuid7_prefixed(record["operation_id"], "fbc_")
        or not is_common_id(record["execution_id"], "exec")
        or not is_common_id(record["case_id"], "fbc")
        or not isinstance(record["reason"], str)
        or not record["reason"].strip()
        or not isinstance(record["base_current"], dict)
        or not is_common_id(record["base_current"].get("generation_id"), "fbg")
    ):
        raise _corruption("feedback close 固定入力が不正です。", path)
    _require_timestamp(record["closed_at"], path, "close closed_at")
    before = record["before"]
    if (
        not isinstance(before, dict)
        or before.get("case_id") != record["case_id"]
        or sha256_bytes(canonical_json_bytes(before)) != record["before_sha256"]
    ):
        raise _corruption("feedback close 対象 record/hash が不正です。", path)
    _validate_active_issue(
        before, path.parent / "issue" / f"{before.get('issue_id')}.json"
    )
    if before["verification"]["status"] != "inconclusive":
        raise _corruption(
            "feedback close 対象の判定が inconclusive ではありません。", path
        )
    generation = record["generation"]
    if (
        not isinstance(generation, dict)
        or not is_common_id(generation.get("generation_id"), "fbg")
        or generation["generation_id"] == record["base_current"]["generation_id"]
        or generation.get("created_at") != record["closed_at"]
        or generation.get("report_cut_id") != record["operation_id"]
        or generation.get("base_current") != record["base_current"]
        or generation.get("source")
        != {
            "kind": "close",
            "id": record["operation_id"],
            "execution_id": record["execution_id"],
        }
    ):
        raise _corruption("feedback close generation 対応が不正です。", path)
    artifacts = record["artifacts"]
    if not isinstance(artifacts, list) or not artifacts:
        raise _corruption("feedback close artifacts が不正です。", path)
    directory = generation_directory(repo, generation["generation_id"])
    references = []
    for artifact in artifacts:
        references.append(_validate_saved_bytes(repo, artifact, directory, path))
        target = repo / artifact["path"]
        if target.name != "manifest.json":
            value = json.loads(artifact["content"])
            if target.parent == directory / "issue":
                _validate_active_issue(value, target)
                if value["case_id"] == record["case_id"]:
                    raise _corruption(
                        "close 対象が次の generation に残っています。", target
                    )
    expected = [
        {key: entry[key] for key in ("path", "sha256")}
        for name in ("issues", "machine_aggregates")
        for entry in generation.get(name, [])
    ]
    content = canonical_json_bytes(generation)
    expected.append(
        {
            "path": (directory / "manifest.json").relative_to(repo).as_posix(),
            "sha256": sha256_bytes(content),
        }
    )
    if references != expected or artifacts[-1]["content"].encode() != content:
        raise _corruption("feedback close generation artifacts が一致しません。", path)
    history = record["history"]
    history_reference = _validate_saved_bytes(
        repo, history, feedback_root(repo) / "history", path
    )
    history_record = json.loads(history["content"])
    validate_history_record(history_record, repo / history["path"])
    if (
        history_record["generation_id"] != generation["generation_id"]
        or history_record["source"] != generation["source"]
        or history_record["created_at"] != record["closed_at"]
        or not isinstance(generation.get("history"), list)
        or not generation["history"]
        or generation["history"][-1] != history_reference
        or history_record["events"][0]["before"] != before
        or history_record["events"][0]["human_reason"] != record["reason"]
    ):
        raise _corruption("feedback close history 対応が不正です。", path)
    report_root = repo / ".cmoc/gu/report/feedback/close"
    report_reference = _validate_saved_bytes(repo, record["report"], report_root, path)
    if (
        report_reference["path"]
        != f".cmoc/gu/report/feedback/close/{record['execution_id']}.md"
        or history_record["report"] != report_reference["path"]
    ):
        raise _corruption("feedback close report target が不正です。", path)
    if not isinstance(record["old_generation"], list):
        raise _corruption("feedback close cleanup references が不正です。", path)
    for reference in record["old_generation"]:
        target = _validate_artifact_reference(
            repo,
            reference,
            expected_root=generation_root(repo),
            description="close old generation",
            allow_missing=True,
        )
        if not target.is_relative_to(
            generation_directory(repo, record["base_current"]["generation_id"])
        ):
            raise _corruption(
                "feedback close cleanup が base generation 外です。", target
            )
    return record


def _validate_saved_bytes(
    repo: Path, value: object, root: Path, path: Path
) -> dict[str, Any]:
    # 未保存・cleanup 済みでも参照を検証し、現存する file は hash を照合する。
    artifact = _require_exact_fields(
        value, {"path", "sha256", "content"}, path, "close fixed artifact"
    )
    if (
        not isinstance(artifact["content"], str)
        or sha256_bytes(artifact["content"].encode()) != artifact["sha256"]
    ):
        raise _corruption("feedback close artifact bytes/hash が不正です。", path)
    reference = {key: artifact[key] for key in ("path", "sha256")}
    _validate_artifact_reference(
        repo,
        reference,
        expected_root=root,
        description="close fixed artifact",
        allow_missing=True,
    )
    return reference


def close_recovery_action(case_id: str) -> str:
    """理由の原文は端末に転記せず、固定済みの案件での再開方法を示す。"""
    # 公開後の再開でも固定済みの理由をそのまま指定できる。
    return f'固定済みの理由で `cmoc feedback close {case_id} --reason "<固定済み理由>"` を再実行してください。'


def require_no_pending_close(repo: Path) -> None:
    """別の writer に未完了 close の再実行を案内する。"""
    # Report は close の固定入力を書き換えて復旧しない。
    record = load_close_work(repo)
    if record is not None:
        # 固定入力が不整合なら、同じ close の再実行では復旧できない。
        close_is_published(repo, record, load_active_state(repo))
        raise CmocError(
            "未完了の feedback close があります。",
            [close_recovery_action(record["case_id"])],
            str(close_work_path(repo)),
        )


def close_is_published(repo: Path, record: dict[str, Any], state: ActiveState) -> bool:
    """固定入力を公開前の base または公開済みの pointer と照合する。"""
    # 公開前には旧世代が揃っている。個々の参照の検証だけでは欠落を検出できない。
    path = close_work_path(repo)
    current = state.current
    if current == record["base_current"]:
        if (
            state.generation_manifest is None
            or state.issues.get(record["before"]["issue_id"]) != record["before"]
            or state.generation_manifest["session_commit"]
            != record["generation"].get("session_commit")
            or current_generation_artifacts(repo, state) != record["old_generation"]
        ):
            raise _corruption("feedback close の対象・旧世代が一致しません。", path)
        return False

    # 公開後は旧世代の一部が削除済みでも、公開時に固定した作業記録で照合できる。
    if (
        current is None
        or state.generation_manifest != record["generation"]
        or current["published_at"] != record["closed_at"]
        or current["report_cut_manifest_sha256"]
        != sha256_bytes(canonical_json_bytes(record))
        or current["report_path"] != record["report"]["path"]
        or current["report_sha256"] != record["report"]["sha256"]
    ):
        raise _corruption("feedback close publication point を確認できません。", path)
    return True


def complete_close(
    repo: Path, record: dict[str, Any], state: ActiveState
) -> tuple[Path, ActiveState]:
    """writer 排他内の検証済み state から close を完了し、更新後の状態を返す。"""
    # Publication point を通過していたら終了操作を再適用しない。
    path = close_work_path(repo)
    if load_close_work(repo) != record:
        raise _corruption("feedback close の固定記録が変化しています。", path)
    # 同じ排他内で検証した state を引き継ぐ。publication 直前の base 照合は
    # publish_current_pointer が行い、切替後に再読・検証した state を返す。
    generation = record["generation"]
    if not close_is_published(repo, record, state):
        write_immutable_bytes(
            repo / record["history"]["path"], record["history"]["content"].encode()
        )
        publish_generation_artifacts(
            repo,
            generation,
            tuple(
                (repo / item["path"], item["content"].encode())
                for item in record["artifacts"]
            ),
        )
        write_immutable_bytes(
            repo / record["report"]["path"], record["report"]["content"].encode()
        )
        from .runtime_feedback_history import state_summary

        # 検証済み base から対象だけを除き、publication 側で保存済み generation と照合する。
        next_issues = dict(state.issues)
        del next_issues[record["before"]["issue_id"]]
        work_hash = sha256_bytes(canonical_json_bytes(record))
        if artifact_reference(repo, path)["sha256"] != work_hash:
            raise _corruption("feedback close の固定記録が変化しています。", path)
        state = publish_current_pointer(
            repo,
            generation_id=generation["generation_id"],
            generation_manifest={
                key: record["artifacts"][-1][key] for key in ("path", "sha256")
            },
            report_cut_id=record["operation_id"],
            report_cut_manifest_sha256=work_hash,
            report={key: record["report"][key] for key in ("path", "sha256")},
            published_at=record["closed_at"],
            result=state_summary(next_issues),
        )
        if not close_is_published(repo, record, state):
            raise _corruption("feedback close が未公開です。", path)
    if (
        state.current is None
        or artifact_reference(repo, path)["sha256"]
        != state.current["report_cut_manifest_sha256"]
    ):
        raise _corruption("feedback close の固定記録が変化しています。", path)
    # 対象を広げず、途中で削除済みの artifact も正常として扱う。
    for reference in record["old_generation"]:
        _unlink_artifact_reference(
            repo,
            reference,
            expected_root=generation_root(repo),
            description="close old generation",
        )
    _prune_empty_directories(generation_root(repo), generation_root(repo))
    report_path = repo / str(record["report"]["path"])
    if artifact_reference(repo, report_path) != {
        key: record["report"][key] for key in ("path", "sha256")
    }:
        raise _corruption("feedback close report hash が不正です。", report_path)
    _durable_unlink(path)
    _prune_empty_directories(path.parent, path.parent)
    return report_path, state
