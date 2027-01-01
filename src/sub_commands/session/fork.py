"""現在の local branch から session branch と state を作成する。"""

# {{work-root}}/spec/app_spec/sub_command/session_fork.md
from pathlib import Path

from cmoc_runtime import (
    CmocError,
    SessionState,
    TerminalResult,
    active_session_for_home,
    branch_exists,
    current_branch,
    delete_branch,
    ensure_cmoc_ignored_in_exclude,
    head_commit,
    is_managed_branch,
    repo_root,
    require_clean_worktree,
    run_cli_subcommand,
    run_git,
    session_fork_lock,
    start_subcommand_step,
    state_path,
    work_root,
    write_state,
)
from commons.runtime_ids import new_id
from commons.runtime_paths import reuse_root_queries
from commons.runtime_primary_report import update_primary_report_fields


def cmoc_session_fork_impl() -> None:
    """CLI runtime を通して session fork を実行する。"""
    run_cli_subcommand(
        _cmoc_session_fork_body,
        command_name="session fork",
        command_argv=["cmoc", "session", "fork"],
        total_steps=7,
    )


def _cmoc_session_fork_body() -> TerminalResult:
    """現在の local branch から cmoc session branch を作成する。"""
    # 同じ起点の両 root の探索だけを共有し、lock 待ち前に再利用の区間を閉じる。
    with reuse_root_queries():
        root = repo_root()
        work = work_root()
    with session_fork_lock(root):
        from commons.runtime_session_join import require_no_pending_session_join

        update_primary_report_fields(session_fork_preconditions="not_confirmed")
        require_no_pending_session_join(root, work)
        start_subcommand_step(2, "現在の local branch を取得", "get current branch")
        branch = current_branch(work)
        update_primary_report_fields(
            home_branch=branch,
            session_state_before=None,
            session_state_after=None,
        )
        if is_managed_branch(branch):
            raise CmocError(
                "cmoc managed branch 上では session fork できません。",
                ["通常の local branch に checkout してから再実行してください。"],
                f"current branch: {branch}",
            )
        # lock 待ち中に index・ignore source が変わり得るため、clean 検査の直前で保証する。
        ensure_cmoc_ignored_in_exclude(work)
        require_clean_worktree(work)
        # {{work-root}}/spec/app_spec/sub_command/session_fork.md
        # active session と session-id を lock 内で再確認し、同じ home branch に
        # 複数の session branch/state が公開される競合を防ぐ。
        existing = active_session_for_home(root, branch)
        if existing:
            raise CmocError(
                "active session が既に存在します。",
                ["既存 session を join または abandon してから再実行してください。"],
                str(existing),
            )
        start_subcommand_step(3, "現在の HEAD commit を取得", "get HEAD commit")
        start_commit = head_commit(work)
        update_primary_report_fields(
            session_fork_commit=start_commit, session_fork_preconditions="completed"
        )
        start_subcommand_step(4, "session-id を生成", "generate session id")
        session_id = _new_session_id(root)
        session_branch = f"cmoc/session/{session_id}"
        update_primary_report_fields(
            session_id=session_id,
            session_branch=session_branch,
        )
        path = state_path(root, session_id)
        state = SessionState()
        state.session.session_home_branch = branch
        state.session.session_fork_commit = start_commit
        start_subcommand_step(
            5, "session branch を作成して checkout", "create session branch"
        )
        branch_created = False
        state_file_created = False
        state_written = False
        try:
            # {{work-root}}/spec/app_spec/sub_command/session_fork.md
            # HEAD 取得後に home branch が進んでも、state に記録した fork commit
            # と実際の session branch の分岐元を一致させる。
            run_git(["switch", "-c", session_branch, start_commit], work)
            branch_created = True
            start_subcommand_step(6, "session state を保存", "write session state")
            # {{work-root}}/spec/app_spec/sub_command/session_fork.md
            # session-id の再確認後に別 process が state file を作った場合も、既存
            # state を上書き・rollback 削除しないよう、先に排他的に path を確保する。
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(exist_ok=False)
            state_file_created = True
            write_state(path, state)
            state_written = True
            update_primary_report_fields(
                session_state_after="active", current_branch=session_branch
            )
        except BaseException as error:
            rollback_errors: list[str] = []
            # {{work-root}}/spec/app_spec/sub_command/session_fork.md
            # branch_exists は switch -c の前から存在する衝突 branch も返すため、
            # この invocation で作成できた branch だけを削除する。
            if branch_created:
                try:
                    # {{work-root}}/spec/branch_model.md
                    # home branch は local branch なので、元の ref が競合中に消えても
                    # 同名 remote-tracking branch を rollback 先として推測しない。
                    run_git(["switch", "--no-guess", branch], work)
                except BaseException as rollback_error:
                    rollback_errors.append(
                        f"home branch rollback failed: {rollback_error!r}"
                    )
                try:
                    delete_result = delete_branch(root, session_branch, force=True)
                    if delete_result.returncode != 0:
                        rollback_errors.append(
                            f"session branch deletion failed: {delete_result.stderr.strip()}"
                        )
                except BaseException as rollback_error:
                    rollback_errors.append(
                        f"session branch deletion failed: {rollback_error!r}"
                    )
            if state_file_created:
                try:
                    path.unlink(missing_ok=True)
                except BaseException as rollback_error:
                    rollback_errors.append(
                        f"session state cleanup failed: {rollback_error!r}"
                    )
            update_primary_report_fields(
                # 既存 state file の残存は今回の state 保存成功を意味しない。
                # state path の競合時に既存 state を active と誤記しない。
                session_state_after=(
                    "active"
                    if state_written and path.is_file() and not path.is_symlink()
                    else None
                ),
                current_branch=current_branch(work),
                session_branch_exists=branch_exists(root, session_branch),
                state_file_exists=path.exists(),
                rollback_status="failed" if rollback_errors else "completed",
            )
            details = [
                f"original error: {error!r}",
                "rollback errors:",
                *(rollback_errors or ["none"]),
                f"current_branch: {current_branch(work)}",
                f"session_branch: {session_branch}",
                f"session_branch_exists: {branch_exists(root, session_branch)}",
                f"session_state_file: {path}",
                f"session_state_file_exists: {path.exists()}",
            ]
            guidance = (
                [
                    "残存した branch と state file を手動で確認・復旧してから再実行してください。"
                ]
                if rollback_errors
                else [
                    "作成前の状態を確認してから `cmoc session fork` を再実行してください。"
                ]
            )
            raise CmocError(
                "session fork の作成に失敗しました。", guidance, "\n".join(details)
            ) from error
        start_subcommand_step(7, "terminal result を確定", "finalize terminal result")
        return TerminalResult(
            details=(
                ("session_branch", session_branch),
                ("session_home_branch", branch),
            )
        )


def _new_session_id(root: Path) -> str:
    """session ID を発行し、保存先の既存資源を保護する。"""
    # 共通採番で一意性を確定する。発行した ID の保存先が占有されていれば停止する。
    session_id = new_id(root, "sess")
    path = state_path(root, session_id)
    if branch_exists(root, f"cmoc/session/{session_id}") or path.exists():
        raise CmocError(
            "発行した session ID の保存先が既に存在します。",
            ["session branch と state file の対応を確認してください。"],
            f"session_id: {session_id}\nstate_path: {path}",
        )
    return session_id
