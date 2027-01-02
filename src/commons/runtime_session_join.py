"""session join の identity、復旧記録、および未完了操作の境界。"""

from dataclasses import dataclass
from pathlib import Path

from .runtime_errors import CmocError
from .runtime_git import current_branch
from .runtime_join import (
    MANUAL_RECOVERY,
    MergeContext,
    MergeRecord,
    confirm_import,
    import_report_fields,
    read_merge_record,
    report_join_stop,
    require_preparation_ownership,
    require_regular_record_path,
    save_merge_record,
    validate_merge_record,
)
from .runtime_paths import repo_root, sessions_dir, work_root
from .runtime_primary_report import update_primary_report_fields
from .runtime_run_lifecycle import worktree_change_paths
from .runtime_state import load_state_for_branch, state_path


@dataclass
class SessionJoinRecord(MergeRecord):
    """session 資源の削除後も home への取り込みと後処理を追跡する。"""

    context: MergeContext

    @property
    def endpoints(self) -> MergeContext:
        """session → home の対応を返す。"""
        return self.context

    def save(self) -> None:
        """session branch に依存しない管理領域へ復旧記録を保存する。"""
        save_merge_record(
            _record_path(self.context.repo, self.context.session_id), self
        )

    def report_fields(self) -> dict[str, object]:
        """rollback 後も、その試行の call と機械検査の結果・基準を報告する。"""
        # 解消記録の Git 相対パスを保ち、表示用の両一覧は同じ作業先のフルパスにする。
        attempt = (
            self.attempts[-1] if self.target_head is None and self.attempts else {}
        )
        resolution = self.resolution or attempt.get("resolution", {})
        return {
            "session_branch": self.context.source_branch,
            "home_branch": self.context.target_branch,
            "session_branch_head_before_merge": self.original_source_head,
            "home_branch_head_before_merge": self.target_head
            or attempt.get("target_head"),
            "prepared_session_head": self.prepared_head or attempt.get("prepared_head"),
            **import_report_fields(
                merge_status="completed" if self.imported else "not_completed",
                merge_commit=self.join_commit,
                imported_home_commit=self.target_commit,
                imported_home_tree=self.target_tree,
                join_recovery="post_join" if self.imported else "preparation",
            ),
            "conflict_resolution": resolution,
            "conflict_paths": [
                str(self.context.source_worktree / path)
                for path in resolution.get("initial_conflicts", [])
            ],
            "conflict_resolution_status": resolution.get("agent_status"),
            "conflict_resolution_result": (
                "confirmed" if resolution.get("verified_commit") else "not_confirmed"
            )
            if resolution.get("initial_conflicts") or resolution.get("calls")
            else None,
            "conflict_agent_report": resolution.get("agent_report"),
            "conflict_incidental_paths": [
                str(self.context.source_worktree / path)
                for path in resolution.get("incidental_paths", [])
            ],
            "conflict_call_log": resolution.get("call_log"),
            "session_preparation": "rolled_back"
            if attempt
            else "completed"
            if self.prepared_head
            else "not_completed",
        }


def _record_path(repo: Path, session_id: str) -> Path:
    # state_path は session ID を検証する。保存先は branch を削除しても残る。
    state_path(repo, session_id)
    return sessions_dir(repo) / "session_join" / f"{session_id}.json"


def load_session_join_record(repo: Path, session_id: str) -> SessionJoinRecord | None:
    """保存した identity と repository・worktree・session state の対応を検証する。"""
    path = _record_path(repo, session_id)
    require_regular_record_path(path)
    if not path.exists():
        return None
    try:
        data = read_merge_record(path)
        if set(data) != set(SessionJoinRecord.__dataclass_fields__):
            raise ValueError("unexpected fields")
        context = data.pop("context")
        for key in ("repo", "source_worktree", "target_worktree"):
            context[key] = Path(context[key])
        record = SessionJoinRecord(context=MergeContext(**context), **data)
        validate_merge_record(record)
        identity = record.context
        if (
            identity.repo != repo
            or identity.session_id != session_id
            or identity.source_branch != f"cmoc/session/{session_id}"
            or identity.source_worktree != identity.target_worktree
            or not identity.source_worktree.is_absolute()
            or identity.source_worktree.resolve() != identity.source_worktree
            or (
                not record.finished
                and (
                    repo_root(identity.source_worktree) != repo
                    or work_root(identity.source_worktree) != identity.source_worktree
                )
            )
        ):
            raise ValueError("identity differs")
        _, _, state = load_state_for_branch(repo, identity.source_branch)
        if state.session.session_home_branch != identity.target_branch:
            raise ValueError("home branch differs")
        return record
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise CmocError(
            "session join 復旧記録を検証できません。", [MANUAL_RECOVERY], str(path)
        ) from exc


def pending_session_join(repo: Path, worktree: Path) -> SessionJoinRecord | None:
    """home へ切替済み・session 削除済みの場合も未完了の取り込みを特定する。"""
    directory = sessions_dir(repo) / "session_join"
    if directory.is_symlink():
        raise CmocError(
            "session join 復旧記録の directory が不正です。", [], str(directory)
        )
    pending: list[SessionJoinRecord] = []
    for path in directory.glob("*.json"):
        record = load_session_join_record(repo, path.stem)
        if (
            record is not None
            and not record.finished
            and record.context.source_worktree == worktree
        ):
            pending.append(record)
    if len(pending) > 1:
        raise CmocError(
            "未完了の session join を一意に特定できません。",
            [MANUAL_RECOVERY],
            str(directory),
        )
    return pending[0] if pending else None


def require_no_pending_session_join(repo: Path, worktree: Path) -> None:
    """未完了の取り込みを通常の編集や session 終了で上書きしない。"""
    record = pending_session_join(repo, worktree)
    if record is not None:
        actions = session_recovery_actions(record)
        update_primary_report_fields(**record.report_fields())
        raise CmocError(
            "session join の復旧を先に実行してください。",
            actions,
            record.context.source_branch,
        )


def session_recovery_actions(record: SessionJoinRecord) -> list[str]:
    """同じ作業先で照合できた進行段階に応じて、先に必要な対処を返す。"""
    # 他のコマンドが検出した場合にも、成立や帰属が不明なまま再実行を促さない。
    work = record.context.source_worktree
    try:
        imported = confirm_import(record)
        if current_branch(work) not in {
            record.context.source_branch,
            record.context.target_branch,
        }:
            return [MANUAL_RECOVERY]
        if not imported and record.preparation_started:
            if (
                record.resolution.get("process_stop_error")
                or record.resolution.get("ownership_error")
                or record.resolution.get("proposal_status") in {"pending", "failed"}
            ):
                report_join_stop(
                    CmocError(
                        "停止・変更の帰属または差分案の保存が未確認です。",
                        [],
                        record.context.source_branch,
                    ),
                    work,
                )
                return [MANUAL_RECOVERY]
            require_preparation_ownership(record)
        elif changes := worktree_change_paths(work, include_rename_sources=True):
            # 準備変更が残っていないなら、通常の未確定差分は人間が先に整理できる。
            update_primary_report_fields(remaining_changes={str(work): changes})
            return [
                "先に作業ツリーと index の未確定差分を commit または退避してください。"
            ]
    except Exception as exc:
        report_join_stop(exc, work)
        return [MANUAL_RECOVERY]
    if imported:
        return [
            "同じ worktree で `cmoc session join` を実行し、未完了の後処理を再開してください。"
        ]
    if record.attempts:
        resolution = record.attempts[-1]["resolution"]
        if resolution.get("resolution_status") == "unresolved" or resolution.get(
            "stop_reason"
        ):
            return ["報告の未解消箇所と判断事項を確認し、先に原因を解消してください。"]
    return ["同じ worktree で `cmoc session join` を実行してください。"]
