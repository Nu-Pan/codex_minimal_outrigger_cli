"""editing run の開始、成果確定、差分分類を共有する。

共通処理の canonical な配置は {{work-root}}/spec/dev_rule/design_rule.md
に従っている。

この file は 16,000 文字を超えるが、run の開始・state 遷移・commit、差分分類、
cleanup 判定は同じ EditingRunContext と lifecycle lock を共有する一つの
責務である。分割すると、run branch の不変条件と差分許可範囲を複数 file で追う必要が
生じるため、現状は editing run lifecycle として一箇所に保つ。

根拠: {{work-root}}/spec/app_spec/file_roles.md の
「realization file を扱う判断基準」
"""

import os
from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import Path

from .runtime_codex_profile import process_start_time
from .runtime_errors import CmocError
from .runtime_git import (
    FileRole,
    branch_exists,
    classified_file_paths,
    create_run_worktree,
    current_branch,
    delete_branch,
    head_commit,
    remove_worktree,
    require_clean_worktree,
    require_cmoc_ignored,
    reuse_git_path_queries,
    run_git,
    status_path_statuses,
)
from .runtime_ids import new_id
from .runtime_paths import (
    ensure_work_directories,
    refactor_state_path,
    repo_root,
    work_root,
)
from .runtime_primary_report import update_primary_report_fields
from .runtime_run import (
    delete_run_process_id,
    expected_run_worktree,
    read_run_process_id,
    run_lifecycle_lock,
    run_process_id_path,
    worktrees_for_branches,
    write_run_process_id,
)
from .runtime_state import (
    RunPart,
    SessionState,
    load_state_for_branch,
    run_branch_session_id,
    write_state,
)


@dataclass(frozen=True)
class EditingRunContext:
    """workload が共有する active editing run の確定情報。"""

    repo: Path
    session_worktree: Path
    session_id: str
    state_path: Path
    session_branch: str
    session_fork_commit: str
    kind: str
    run_branch: str
    run_fork_commit: str
    run_worktree: Path
    state_before: str = "ready"

    @property
    def command_name(self) -> str:
        """保存済みの run 種別に対応する公開コマンド名を返す。"""
        # refactor は改名前の run と同じ保存値を使う。
        return (
            "refactor"
            if self.kind == "realization_refactor"
            else self.kind.replace("_", " ")
        )


@dataclass(frozen=True)
class GitChange:
    """rename/copy の両端を失わない Git tree change。"""

    status: str
    paths: tuple[str, ...]


@reuse_git_path_queries()
def require_ready_session() -> tuple[Path, Path, str, Path, SessionState, str]:
    """fork の共通事前条件を検査し、session 情報を返す。"""
    # 同じ起点の両 root を共有し、branch・state・未確定差分は呼び出すたび検査する。
    repository = repo_root()
    session_worktree = work_root()
    from .runtime_session_join import require_no_pending_session_join

    require_no_pending_session_join(repository, session_worktree)
    branch = current_branch(session_worktree)
    if not branch.startswith("cmoc/session/"):
        raise CmocError(
            "editing run は session branch 上で開始してください。",
            ["active な cmoc session branch へ checkout して再実行してください。"],
            f"current branch: {branch}",
        )
    from .runtime_run_join_state import restore_pending_join

    restore_pending_join(repository, branch)
    session_id, path, state = load_state_for_branch(repository, branch)
    if state.session.state != "active" or state.run.state != "ready":
        from .runtime_run_join import pending_run_actions

        raise CmocError(
            "editing run を開始できる session state ではありません。",
            pending_run_actions(repository, branch),
            f"session.state: {state.session.state}\nrun.state: {state.run.state}",
        )
    require_clean_worktree(session_worktree)
    session_fork_commit = state.session.session_fork_commit
    if session_fork_commit is None:
        raise CmocError(
            "session fork commit を特定できません。",
            ["session state file を確認してください。"],
            str(path),
        )
    return (
        repository,
        session_worktree,
        session_id,
        path,
        state,
        session_fork_commit,
    )


def session_run_was_ready() -> bool:
    """新しい editing run を開始できる状態だったかを確認する。"""
    # {{work-root}}/spec/dev_rule/design_rule.md
    try:
        require_ready_session()
    except CmocError:
        return False
    return True


def start_editing_run(kind: str) -> EditingRunContext:
    """session HEAD から isolated run branch/worktree を作り state を公開する。"""
    # lock 内の再検査までを、run 作成の成否とは別に記録する。
    update_primary_report_fields(run_start_preconditions="not_confirmed")
    (
        repository,
        session_worktree,
        session_id,
        path,
        _state,
        session_fork_commit,
    ) = require_ready_session()
    session_branch = f"cmoc/session/{session_id}"
    # lock 取得後だけ配置照会を共有し、待機前の情報や次回の開始へ持ち越さない。
    with run_lifecycle_lock(repository, session_id), reuse_git_path_queries():
        # {{work-root}}/spec/app_spec/sub_command/editing_run.md
        # editor 入力中や並行 process の間に状態が変わり得るため lock 内で再検査する。
        locked_branch = current_branch(session_worktree)
        if locked_branch != session_branch:
            # {{work-root}}/spec/app_spec/sub_command/editing_run.md
            # lock 外で確認した session branch と fork 対象が変わった場合、別
            # branch の HEAD から run を作成して元の state を更新しない。
            raise CmocError(
                "editing run の current branch が lock 内で変更されました。",
                ["対象の session branch を確認してから再実行してください。"],
                f"expected: {session_branch}\ncurrent: {locked_branch}",
            )
        _, _, state = load_state_for_branch(repository, session_branch)
        if state.session.state != "active" or state.run.state != "ready":
            raise CmocError(
                "別の editing run が先に開始されました。",
                ["session state を確認し、active run を先に終了してください。"],
                f"session.state: {state.session.state}\nrun.state: {state.run.state}",
            )
        require_clean_worktree(session_worktree)
        fork_commit = head_commit(session_worktree)
        update_primary_report_fields(run_start_preconditions="completed")
        run_branch, run_worktree = new_run_target(repository, session_id)
        published_context = EditingRunContext(
            repo=repository,
            session_worktree=session_worktree,
            session_id=session_id,
            state_path=path,
            session_branch=session_branch,
            session_fork_commit=session_fork_commit,
            kind=kind,
            run_branch=run_branch,
            run_fork_commit=fork_commit,
            run_worktree=run_worktree,
        )
        created = False
        published = False
        try:
            create_run_worktree(
                repository,
                run_branch,
                run_worktree,
                start_point=fork_commit,
            )
            created = True
            ensure_work_directories(run_worktree)
            require_cmoc_ignored(run_worktree)
            state.run = RunPart(
                state="running",
                kind=kind,
                branch=run_branch,
                fork_commit=fork_commit,
            )
            write_state(path, state)
            published = True
            write_run_process_id(repository, session_id, os.getpid())
        except BaseException as exc:
            if published:
                # {{work-root}}/spec/app_spec/sub_command/editing_run.md
                # state を公開した後の CmocError も workload 側がこの run を
                # report できるよう、競合時の CmocError と区別できる context を
                # 例外へ付加する。
                setattr(exc, "_published_editing_run_context", published_context)
                if not isinstance(exc, KeyboardInterrupt):
                    state.run.state = "error"
                    write_state(path, state)
            else:
                # {{work-root}}/spec/app_spec/subcommand_interruption.md
                # create_run_worktree または state 公開の途中で中断しても、未公開の
                # branch/worktree と running state を残さない。run target は lock 下で
                # 新規確保済みなので、ここで扱う state/resource はこの invocation の
                # 部分作成物である。
                if state.run.state == "running" and state.run.branch == run_branch:
                    state.run = RunPart()
                    write_state(path, state)
                worktree_created = (
                    created or run_worktree.exists() or run_worktree.is_symlink()
                )
                if worktree_created:
                    remove_worktree(repository, run_worktree)
                if branch_exists(repository, run_branch):
                    delete_branch(repository, run_branch, force=True)
            raise
    return published_context


@reuse_git_path_queries()
def resolve_active_run(
    allowed_states: set[str],
    *,
    allow_missing_run_worktree: bool = False,
) -> tuple[EditingRunContext, SessionState]:
    """現在の branch と state から active run および session worktree を解決する。"""
    # 配置照会だけを同じ解決内で共有し、lock 前後の state・branch・worktree は再検査する。
    repository = repo_root()
    current_worktree = work_root()
    branch = current_branch(current_worktree)
    from .runtime_run_join_state import restore_pending_join

    restore_pending_join(repository, branch)
    return active_run_for_branch(
        repository,
        branch,
        allowed_states,
        allow_missing_run_worktree=allow_missing_run_worktree,
    )


def active_run_for_branch(
    repository: Path,
    branch: str,
    allowed_states: set[str],
    *,
    allow_missing_run_worktree: bool,
) -> tuple[EditingRunContext, SessionState]:
    """指定した session から、状態を変更せずに復旧対象と資源を照合する。"""
    # 別の session からの案内にも同じ管理 path と identity の条件を使う。
    session_id, path, state = load_state_for_branch(repository, branch)
    if state.session.state != "active" or state.run.state not in allowed_states:
        raise CmocError(
            "active editing run の lifecycle 事前条件を満たしていません。",
            ["session state の session.state と run.state を確認してください。"],
            f"session.state: {state.session.state}\nrun.state: {state.run.state}",
        )
    kind = state.run.kind
    run_branch = state.run.branch
    fork_commit = state.run.fork_commit
    session_fork_commit = state.session.session_fork_commit
    if None in {kind, run_branch, fork_commit, session_fork_commit}:
        raise CmocError(
            "active editing run の情報を特定できません。",
            ["session state file を確認してください。"],
            str(path),
        )
    assert kind is not None
    assert run_branch is not None
    assert fork_commit is not None
    assert session_fork_commit is not None
    if run_branch_session_id(run_branch) != session_id:
        raise CmocError(
            "active editing run の branch が session state と一致しません。",
            ["session state file と run branch の対応を確認してください。"],
            f"session_id: {session_id}\nrun_branch: {run_branch}",
        )
    session_branch = f"cmoc/session/{session_id}"
    if branch not in {session_branch, run_branch}:
        raise CmocError(
            "現在の branch は active run の lifecycle 対象ではありません。",
            ["session branch または active run branch から再実行してください。"],
            f"current: {branch}\nsession: {session_branch}\nrun: {run_branch}",
        )
    # 同じ解決内では一つの Git 一覧から両 branch を検査する。
    worktrees = worktrees_for_branches(repository, (session_branch, run_branch))
    session_worktree = worktrees.get(session_branch)
    if session_worktree is None:
        raise CmocError(
            "branch の worktree を特定できません。",
            ["git worktree list と session state file を確認してください。"],
            f"branch: {session_branch}",
        )
    expected = expected_run_worktree(repository, run_branch)
    run_worktree = worktrees.get(run_branch)
    if (
        run_worktree is None
        and allow_missing_run_worktree
        and not (expected.exists() or expected.is_symlink())
    ):
        run_worktree = expected
    if run_worktree is None or run_worktree.resolve() != expected.resolve():
        raise CmocError(
            "active run worktree が管理 path と一致しません。",
            ["git worktree list と session state file を確認してください。"],
            f"actual: {run_worktree}\nexpected: {expected}",
        )
    return (
        EditingRunContext(
            repo=repository,
            session_worktree=session_worktree,
            session_id=session_id,
            state_path=path,
            session_branch=session_branch,
            session_fork_commit=session_fork_commit,
            kind=kind,
            run_branch=run_branch,
            run_fork_commit=fork_commit,
            run_worktree=run_worktree,
            state_before=state.run.state,
        ),
        state,
    )


def recover_started_run(kind: str) -> EditingRunContext | None:
    """context 公開前に作成された指定 kind の run を回収対象として解決する。"""
    try:
        context, _state = resolve_active_run({"running", "error"})
    except CmocError:
        return None
    if context.kind != kind:
        return None
    tracked = read_run_process_id(context.repo, context.session_id)
    tracking_path = run_process_id_path(context.repo, context.session_id)
    if tracked is None and (tracking_path.exists() or tracking_path.is_symlink()):
        # {{work-root}}/spec/app_spec/sub_command/editing_run.md
        # 壊れた tracking を「未作成」と区別できないまま recovery すると、別
        # process の active run をこの invocation が回収し得るため fail closed にする。
        return None
    if tracked is not None and (
        tracked.process_id != os.getpid()
        or tracked.start_time is None
        or process_start_time(os.getpid()) != tracked.start_time
    ):
        # {{work-root}}/spec/app_spec/sub_command/editing_run.md
        # ready 確認後に別 process が run を公開しても、その run を recovery しない。
        return None
    return replace(context, state_before="ready")


def set_run_state(context: EditingRunContext, run_state: str) -> SessionState:
    """同じ active run であることを確認して joinable/error を保存する。"""
    if run_state not in {"joinable", "error"}:
        raise ValueError(f"unsupported terminal run state: {run_state}")
    with run_lifecycle_lock(context.repo, context.session_id):
        _, _, state = load_state_for_branch(context.repo, context.session_branch)
        if (
            state.session.state != "active"
            or state.run.kind != context.kind
            or state.run.branch != context.run_branch
            or state.run.fork_commit != context.run_fork_commit
            or state.run.state not in {"running", run_state}
        ):
            # {{work-root}}/spec/app_spec/sub_command/editing_run.md
            # terminal state の公開後に遅延した cleanup が別の terminal state を
            # 上書きしないよう、running からの一方向遷移として検査する。同じ
            # state の再適用だけは、state write 直後の中断からの recovery に許可
            # する。join とその後処理の失敗は、共通 join 側が保存した identity
            # と最新の session 項目を使って回収する。
            raise CmocError(
                "editing run の state が実行中に変更されました。",
                ["session state と run branch を確認してください。"],
                str(context.state_path),
            )
        state.run.state = run_state
        write_state(context.state_path, state)
        delete_run_process_id(context.repo, context.session_id)
        return state


def rollback_work_unit(worktree: Path) -> None:
    """未確定の workload 差分を直近 commit へ戻す。"""
    run_git(["reset", "--hard", "HEAD"], worktree)
    run_git(["clean", "-fd"], worktree)


def commit_work_unit(worktree: Path, message: str) -> str | None:
    """worktree の全差分を一つの整合した commit として確定する。"""
    run_git(["add", "-A"], worktree)
    diff = run_git(["diff", "--cached", "--quiet"], worktree, check=False)
    if diff.returncode == 0:
        return None
    if diff.returncode != 1:
        raise CmocError(
            "commit 対象差分を確認できません。",
            ["run worktree の git index を確認してください。"],
            diff.stderr,
        )
    run_git(["commit", "-m", message], worktree)
    return head_commit(worktree)


def worktree_change_paths(
    worktree: Path,
    *,
    include_rename_sources: bool = False,
) -> list[str]:
    """未 commit 差分の変更対象を repository 相対 path で返す。"""
    # {{work-root}}/spec/branch_model.md の
    # 「`{{cmoc-managed-branch}}` 上で～」の定義
    # report 用の既定値は rename 後の path だけを返し、差分の有無を判定する
    # 呼び出し側だけが rename 元も明示的に含める。
    paths = status_path_statuses(
        worktree,
        untracked_all=True,
        include_rename_sources=include_rename_sources,
    )
    return sorted(
        {
            path.absolute().relative_to(worktree.absolute()).as_posix()
            for _, path in paths
        }
    )


def unexpected_agent_paths(
    context: EditingRunContext,
    changed_paths: Collection[str],
    *,
    apply_role: FileRole | None = None,
) -> list[str]:
    """agent call が担当区分以外へ生じさせた差分を返す。

    根拠: {{work-root}}/spec/app_spec/sub_command/decision_apply.md
    {{work-root}}/spec/app_spec/sub_command/realization_refactor.md
    """
    # 同じ検査の候補を一括判定し、child 停止後の再検査へ判定結果を持ち越さない。
    roles: set[FileRole]
    match context.kind:
        case "decision_apply" if apply_role in {"decision", "spec", "realization"}:
            roles = {apply_role}
        case "realization_refactor" | "feedback_report":
            roles = {"spec", "realization"}
        case _:
            return sorted(set(changed_paths))
    root = context.run_worktree
    expected = classified_file_paths(
        root,
        [root / path for path in changed_paths],
        roles,
        branch=context.run_branch,
        fallback_branch=context.run_fork_commit,
    )
    return sorted(
        {path for path in changed_paths if (root / path).absolute() not in expected}
    )


def tree_changes(worktree: Path, base: str, end: str = "HEAD") -> list[GitChange]:
    """2 tree 間の変更を NUL framing で安全に列挙する。"""
    fields = run_git(
        ["diff", "--name-status", "-z", "--find-renames", base, end],
        worktree,
    ).stdout.split("\0")
    changes: list[GitChange] = []
    index = 0
    while index < len(fields):
        status = fields[index]
        index += 1
        if not status:
            continue
        path_count = 2 if status[0] in {"R", "C"} else 1
        paths = tuple(fields[index : index + path_count])
        if len(paths) != path_count or any(not path for path in paths):
            raise CmocError(
                "git diff の path 一覧を解釈できません。",
                ["run branch の git tree を確認してください。"],
                repr(fields),
            )
        changes.append(GitChange(status, paths))
        index += path_count
    return changes


def flattened_change_paths(changes: list[GitChange]) -> list[str]:
    """managed branch の変更 file path を重複なしで返す。"""
    # {{work-root}}/spec/branch_model.md の
    # 「`{{cmoc-managed-branch}}` 上で～」の定義
    # 削除 path と rename 元 path は変更対象の集合に含めず、rename 後だけを残す。
    paths: set[str] = set()
    for change in changes:
        if not change.paths or change.status.startswith("D"):
            continue
        paths.add(
            change.paths[-1]
            if change.status.startswith(("R", "C"))
            else change.paths[0]
        )
    return sorted(paths)


def unexpected_run_paths(
    context: EditingRunContext,
    changes: list[GitChange],
    *,
    ignored_paths: Collection[str] = (),
) -> list[str]:
    """run branch の workload 想定外 path を返す。"""
    # agent 差分との違いは管理 state と明示された対象外 path だけに保つ。
    paths = {path for change in changes for path in change.paths} - set(ignored_paths)
    if context.kind in {"realization_refactor", "feedback_report"}:
        paths = {
            path
            for path in paths
            if not _is_refactor_state_path(context.run_worktree, path)
        }
    if context.kind == "decision_apply":
        # join では三つの処理単位で確定した成果の和集合を検査する。
        root = context.run_worktree
        expected = classified_file_paths(
            root,
            [root / path for path in paths],
            {"decision", "spec", "realization"},
            branch=context.run_branch,
            fallback_branch=context.run_fork_commit,
        )
        return sorted(
            path for path in paths if (root / path).absolute() not in expected
        )
    return unexpected_agent_paths(context, paths)


def new_run_target(repository: Path, session_id: str) -> tuple[str, Path]:
    """run ID を発行し、branch と管理 worktree の保存先を確認する。"""
    # 共通採番で一意性を確定し、保存先の既存資源を上書きしない。
    run_id = new_id(repository, "run")
    branch = f"cmoc/run/{session_id}/{run_id}"
    worktree = expected_run_worktree(repository, branch)
    # {{work-root}}/spec/branch_model.md
    # dangling symlink も占有済みの保存先として扱う。
    if branch_exists(repository, branch) or worktree.exists() or worktree.is_symlink():
        raise CmocError(
            "発行した run ID の保存先が既に存在します。",
            ["run branch と worktree の対応を確認してください。"],
            f"run_branch: {branch}\nrun_worktree: {worktree}",
        )
    return branch, worktree


def _is_refactor_state_path(root: Path, path: str) -> bool:
    """repository 相対 path が refactor state file か判定する。"""
    return Path(path) == refactor_state_path(root).relative_to(root)
