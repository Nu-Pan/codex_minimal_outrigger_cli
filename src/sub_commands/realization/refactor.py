"""停止要求まで巡回し、検証済みの refactor 成果を確定する workload。"""

import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NoReturn, TypedDict, cast

from acp.builder.realization.refactor.fork.file_review_and_fix import (
    build_refactor_request,
)
from cmoc_runtime import (
    CmocError,
    TerminalResult,
    console_timestamp,
    current_subcommand_logger,
    load_config,
    mark_current_subcommand_interrupted,
    refactor_state_path,
    run_cli_subcommand,
    run_codex_exec,
    run_doctor_preprocess,
    run_git,
    start_subcommand_step,
    work_root,
)
from commons.runtime_codex_recovery import (
    check_recovery_interruption,
    defer_recovery_interruption,
    install_recovery_interruption,
)
from commons.runtime_errors import error_detail
from commons.runtime_primary_report import (
    current_primary_report_fields,
    save_prepared_detail,
    update_primary_report_fields,
)
from commons.runtime_primary_report_specs import TerminalClassification
from commons.runtime_refactor import (
    RefactorState,
    load_refactor_state,
    refactor_cycle_targets,
    sync_refactor_state,
)
from commons.runtime_report_markdown import ReportSummary, fenced_text, terminal_outcome
from commons.runtime_results import StructuredOutputValidationIssue
from commons.runtime_run import (
    read_run_process_id,
    run_process_tracking,
    stop_tracked_codex_children,
)
from commons.runtime_run_join import join_editing_run, join_recovery_actions
from commons.runtime_run_lifecycle import (
    EditingRunContext,
    commit_work_unit,
    flattened_change_paths,
    recover_started_run,
    rollback_work_unit,
    session_run_was_ready,
    set_run_state,
    start_editing_run,
    tree_changes,
    unexpected_agent_paths,
    worktree_change_paths,
)
from commons.runtime_run_report import _render_changed_path, write_workload_report


class _FileReviewOutput(TypedDict):
    status: str
    changed_paths: list[str]
    report: str


@dataclass(frozen=True)
class _ConfirmedUnit:
    cycle: int
    target: str
    output: _FileReviewOutput
    actual_paths: tuple[str, ...]
    commit: str
    call_log: Path

    @property
    def unresolved(self) -> bool:
        return self.output["status"] == "completed_with_unresolved"


@dataclass
class _RefactorProgress:
    cycle: int = 0
    completed_cycles: int = 0
    phase: str = "doctor preprocess"
    targets: set[str] = field(default_factory=set)
    processed: dict[str, _ConfirmedUnit] = field(default_factory=dict)
    units: list[_ConfirmedUnit] = field(default_factory=list)
    latest_change: str = "none"
    incomplete: _FileReviewOutput | None = None
    baseline: str | None = None
    confirmed_head: str | None = None
    agent_head: str | None = None
    termination_phase: str | None = None

    @property
    def changed_unit_count(self) -> int:
        return sum(bool(unit.actual_paths) for unit in self.processed.values())

    @property
    def unresolved_target_count(self) -> int:
        return sum(unit.unresolved for unit in self.processed.values())


def cmoc_refactor_impl() -> None:
    """CLI runtime を通して refactor を実行する。"""
    # 巡回中の停止要求は workload が確定処理と合わせて扱う。
    run_cli_subcommand(
        _cmoc_refactor_body,
        command_name="refactor",
        command_argv=["cmoc", "refactor"],
        # {{work-root}}/spec/app_spec/subcommand_interruption.md
        interruptible=True,
        doctor_preprocess=False,
        total_steps=6,
    )


def _cmoc_refactor_body() -> TerminalResult:
    """四区分のファイルを順に調査し、確定済み成果を中断後に自動 join する。"""
    context: EditingRunContext | None = None
    cleanup_warnings: list[str] = []
    start_attempted = False
    start_was_ready = False
    progress = _RefactorProgress()
    try:
        # 前処理も fork の停止・rollback 契約に含め、未完了を成功にしない。
        start_subcommand_step(1, "doctor preprocess", "doctor preprocess")
        run_doctor_preprocess(work_root(), rollback_on_interruption=True)
        check_recovery_interruption()
        progress.phase = "create run"
        start_subcommand_step(2, "refactor run を作成", "create run")
        start_was_ready = session_run_was_ready()
        start_attempted = True
        context = start_editing_run("realization_refactor")
        progress.baseline = context.run_fork_commit
        update_primary_report_fields(
            run_kind=context.kind,
            session_branch=context.session_branch,
            session_fork_commit=context.session_fork_commit,
            run_branch=context.run_branch,
            run_fork_commit=context.run_fork_commit,
            run_worktree=context.run_worktree,
            state_before=context.state_before,
            state_after="running",
            refactor_state_path=refactor_state_path(context.run_worktree),
        )
        # {{work-root}}/spec/app_spec/sub_command/editing_run.md
        # fork 内の Codex call を同じ process tracking scope に置き、
        # interrupt/abandon から停止可能にする。
        with run_process_tracking(context.repo, context.session_id):
            while True:
                check_recovery_interruption()
                progress.phase = "initialize cycle"
                pending = _initialize_cycle(context, progress=progress)
                _emit_refactor_progress(progress)
                start_subcommand_step(
                    4, "file 単位の調査と修正を実行", "run refactor loop"
                )
                for target in pending:
                    check_recovery_interruption()
                    state = load_refactor_state(context.run_worktree)
                    progress.targets.intersection_update(
                        state.keys() | progress.processed.keys()
                    )
                    if target not in progress.targets:
                        continue
                    progress.phase = f"review / edit / verify (uncommitted): {target}"
                    _emit_refactor_progress(progress)
                    _run_refactor_unit(
                        context,
                        target,
                        cleanup_warnings,
                        progress=progress,
                    )
                    _emit_refactor_progress(progress)
                progress.completed_cycles = progress.cycle
                progress.phase = "cycle completed"
                _emit_refactor_progress(progress)
                # 空対象でも停止を受け付けながら再同期する。通常の停止条件は設けない。
                if not pending:
                    time.sleep(0.1)
    except KeyboardInterrupt as interruption:
        if context is None:
            # {{work-root}}/spec/app_spec/sub_command/editing_run.md
            # fork の共通事前条件失敗では、既存の error run をこの fork の
            # 中断対象として回収してはならない。context 返却前の start failure
            # だけを、公開済み run の回収対象にする。
            if start_attempted and start_was_ready:
                context = _recover_refactor_start(interruption)
            if context is None:
                # {{work-root}}/spec/app_spec/subcommand_interruption.md
                # run 作成前の fork lifecycle であっても Ctrl+C は正常な中断として
                # 終了し、共通 runner に子 process の失敗として扱わせない。
                mark_current_subcommand_interrupted()
                logger = current_subcommand_logger()
                if logger is not None:
                    logger.event("user_interruption", result="interrupted")
                update_primary_report_fields(
                    completion_reason="user_interruption",
                    refactor_stage=progress.phase,
                    rollback_status="startup rolled back; run not established",
                )
                return TerminalResult(
                    completion_reason="user_interruption",
                    details=(("stage", progress.phase), ("run", "not established")),
                )
        # 中断後の追加 SIGINT は整合化を壊さず、停止完了を rollback の前提にする。
        with defer_recovery_interruption(check_pending=False, propagate=False):
            cleanup_errors = _stop_and_rollback(context, cleanup_warnings, progress)
        with defer_recovery_interruption(check_pending=False, propagate=False):
            if cleanup_errors:
                _raise_refactor_interruption_error(
                    context,
                    interruption,
                    [*cleanup_warnings, *cleanup_errors],
                    progress=progress,
                )
        # 本命の停止要求を join の新しい取消要求へ持ち越さない。
        report_path: Path | None = None

        def save_report(
            state_after: str, terminal: TerminalClassification, warnings: list[str]
        ) -> Path:
            nonlocal report_path
            assert context is not None
            reason = "error" if terminal == "error" else "user_interruption"
            actions = (
                join_recovery_actions(context)
                if reason == "error"
                else ("続ける場合は新しい `cmoc refactor` を開始してください。",)
            )
            if report_path is None:
                report_path = _write_refactor_report(
                    context,
                    state_after,
                    reason,
                    cleanup_errors=warnings,
                    progress=progress,
                )
            else:
                update_primary_report_fields(completion_reason=reason)
                save_prepared_detail(
                    report_path, terminal, TerminalResult(next_actions=actions)
                )
            return report_path

        restore_interruption = install_recovery_interruption()
        try:
            joined = join_editing_run(
                context,
                automatic=True,
                warnings=cleanup_warnings,
                save_report=save_report,
                classification="user_interruption",
            )
        finally:
            restore_interruption()
        mark_current_subcommand_interrupted()
        assert joined.primary_report is not None
        return replace(
            _completion_result(
                "user_interruption",
                joined.primary_report,
                cleanup_warnings,
            ),
            details=joined.details,
            next_actions=("続ける場合は新しい `cmoc refactor` を開始してください。",),
        )
    except BaseException as exc:
        if context is None:
            # {{work-root}}/spec/app_spec/sub_command/editing_run.md
            # 事前条件が ready でなかった場合は既存 run を回収しない。ready を
            # 確認後に別 invocation が先に run を公開しただけの CmocError には
            # 公開済み context が付かないため、その run を回収対象として扱わない。
            if start_attempted and start_was_ready:
                context = _recover_refactor_start(exc)
            if context is None:
                raise
        with defer_recovery_interruption(check_pending=False, propagate=False):
            error_cleanup_errors = _stop_and_rollback(
                context, cleanup_warnings, progress
            )
            _set_refactor_error_state(
                context,
                error_cleanup_errors,
            )
            _raise_refactor_error(
                context,
                exc,
                [*cleanup_warnings, *error_cleanup_errors],
                progress=progress,
            )


def _recover_refactor_start(error: BaseException) -> EditingRunContext | None:
    """この invocation が公開した run だけを開始処理の失敗から回収する。"""
    published = getattr(error, "_published_editing_run_context", None)
    if isinstance(published, EditingRunContext):
        return published
    if isinstance(error, CmocError):
        return None
    context = recover_started_run("realization_refactor")
    if context is not None and read_run_process_id(context.repo, context.session_id):
        return context
    # 未記録の並行 run を取り込まず、tracking 失敗時の自身の run は上の
    # 明示的な published context を使って停止失敗として扱う。
    return None


def _stop_and_rollback(
    context: EditingRunContext,
    warnings: list[str],
    progress: _RefactorProgress,
) -> list[str]:
    """書き込み得る子 process の停止を確認してから未確定作業を取り消す。"""
    # 停止確認に失敗した場合は tree を触らず、追跡情報と復旧用資源を保持する。
    progress.termination_phase = progress.phase
    progress.phase = "stop requested; stopping children"
    _emit_refactor_progress(progress)
    try:
        warnings.extend(
            stop_tracked_codex_children(context.repo, context.session_id) or []
        )
    except BaseException as exc:
        progress.phase = "child stop failed; rollback not attempted"
        detail = exc.detail if isinstance(exc, CmocError) else repr(exc)
        return [f"Codex child stop failed: {exc!r}; {detail}; rollback not attempted"]
    history_errors: list[str] = []
    if progress.agent_head is not None:
        try:
            _ensure_agent_did_not_commit(context.run_worktree, progress.agent_head)
        except BaseException as exc:
            try:
                head = run_git(
                    ["rev-parse", "HEAD"], context.run_worktree
                ).stdout.strip()
            except BaseException as head_error:
                return [f"agent history recovery: {exc!r}; {head_error!r}"]
            if head != progress.agent_head:
                return [f"agent history recovery: {exc!r}"]
            # 禁止された commit を除去できた場合も、残る追加 file 等を rollback する。
            history_errors.append(f"agent commit rejected; HEAD restored: {exc!r}")
    progress.phase = "rollback uncommitted work"
    _emit_refactor_progress(progress)
    try:
        rollback_work_unit(context.run_worktree)
    except BaseException as exc:
        progress.phase = "rollback failed"
        return [*history_errors, f"rollback failed: {exc!r}"]
    update_primary_report_fields(unconfirmed_work_rolled_back=True)
    progress.phase = "children stopped; uncommitted work rolled back"
    return history_errors


def _emit_refactor_progress(progress: _RefactorProgress) -> None:
    """巡の確定実績と未確定作業、利用可能な計測の状態を表示する。"""
    # 呼出しの所要時間を full test の測定に読み替えない。
    pending = len(progress.targets) - len(progress.processed)
    changed = progress.changed_unit_count
    unresolved = progress.unresolved_target_count
    print(
        f"# {console_timestamp()} refactor cycle {progress.cycle}: {progress.phase}; "
        f"targets={len(progress.targets)}, confirmed={len(progress.processed)}, "
        f"pending={pending}, "
        f"changed units={changed}, unresolved targets={unresolved}; "
        f"latest confirmed change={progress.latest_change[:160]!r}; "
        f"test timing: unavailable (no comparable completed measurement); "
        f"baseline={progress.baseline}",
        file=sys.stderr,
        flush=True,
    )
    update_primary_report_fields(
        refactor_stage=progress.phase,
        changed_unit_count=changed,
        unresolved_target_count=unresolved,
    )
    logger = current_subcommand_logger()
    if logger is not None:
        logger.event(
            "refactor_progress",
            cycle=progress.cycle,
            phase=progress.phase,
            total=len(progress.targets),
            confirmed=len(progress.processed),
            pending=pending,
            changed_unit_count=changed,
            unresolved_target_count=unresolved,
            latest_confirmed_change=progress.latest_change,
            test_timing="unavailable",
            baseline_revision=progress.baseline,
        )


def _raise_refactor_interruption_error(
    context: EditingRunContext,
    interruption: BaseException,
    cleanup_errors: list[str],
    *,
    progress: _RefactorProgress,
) -> NoReturn:
    """中断後の cleanup failure を error state/report へ変換する。"""
    _set_refactor_error_state(
        context,
        cleanup_errors,
    )
    _raise_refactor_error(
        context,
        interruption,
        cleanup_errors,
        progress=progress,
    )


def _raise_refactor_error(
    context: EditingRunContext,
    error: BaseException,
    cleanup_errors: list[str],
    *,
    progress: _RefactorProgress,
) -> NoReturn:
    """error state の refactor report と CLI error を一貫して生成する。"""
    report = _write_refactor_report(
        context,
        "error",
        "error",
        error=error,
        cleanup_errors=cleanup_errors,
        progress=progress,
    )
    terminal_result = replace(
        _completion_result("error", report, cleanup_errors),
        next_actions=_refactor_next_actions(context, cleanup_errors),
    )
    cmoc_error = CmocError(
        "refactor は error state で停止しました。",
        list(terminal_result.next_actions),
        f"report: {report}\nerror: {error_detail(error)}",
        terminal_result=terminal_result,
    )
    raise cmoc_error from error


def _set_refactor_error_state(
    context: EditingRunContext,
    cleanup_errors: list[str],
) -> None:
    """refactor の失敗を許可済み terminal 遷移として保存する。"""
    state_updated = False
    try:
        set_run_state(context, "error")
        state_updated = True
    except BaseException as state_error:
        cleanup_errors.append(f"state update failed: {state_error!r}")
    if state_updated:
        try:
            update_primary_report_fields(
                state_after="error",
                completion_reason="error",
            )
        except BaseException as report_state_error:
            cleanup_errors.append(
                f"primary report state update failed: {report_state_error!r}"
            )


def _initialize_cycle(
    context: EditingRunContext, *, progress: _RefactorProgress
) -> list[str]:
    """全対象を同期し、未調査・古い日時を優先する巡の順序を返す。"""
    # 永続日時と巡内の調査機会を分離し、同期・列挙は確定区間の外で行う。
    state = sync_refactor_state(context.run_worktree)
    pending = refactor_cycle_targets(state)
    pending_paths = worktree_change_paths(
        context.run_worktree, include_rename_sources=True
    )
    unexpected = _unexpected_refresh_paths(context, [], pending_paths)
    if unexpected:
        raise CmocError(
            "refactor cycle に想定外差分があります。",
            ["run worktree の差分を確認してください。"],
            "\n".join(unexpected),
        )
    with defer_recovery_interruption():
        # 同期後の差分が空なら git add と commit 判定も不要。
        if pending_paths:
            commit = commit_work_unit(context.run_worktree, "cmoc refactor cycle")
            if commit:
                progress.confirmed_head = commit
        progress.cycle += 1
        progress.targets = set(pending)
        progress.processed.clear()
    return pending


def _run_refactor_unit(
    context: EditingRunContext,
    target: str,
    cleanup_warnings: list[str],
    *,
    progress: _RefactorProgress,
) -> None:
    """単一 target の agent call、差分検証、state 更新、commit を実行する。"""
    target_path = context.run_worktree / target
    if not (target_path.is_file() or target_path.is_symlink()):
        sync_refactor_state(context.run_worktree)
        all_unit_paths = worktree_change_paths(
            context.run_worktree,
            include_rename_sources=True,
        )
        unexpected = _unexpected_refresh_paths(context, [], all_unit_paths)
        if unexpected:
            raise CmocError(
                "refactor 処理単位に想定外差分があります。",
                ["run worktree の差分を確認してください。"],
                "\n".join(unexpected),
            )
        with defer_recovery_interruption():
            commit = commit_work_unit(
                context.run_worktree, f"cmoc refactor sync {target}"
            )
            if commit:
                progress.confirmed_head = commit
        progress.targets.discard(target)
        return
    agent_head = run_git(["rev-parse", "HEAD"], context.run_worktree).stdout.strip()

    progress.agent_head = agent_head
    parameter = build_refactor_request(
        target_path,
        context.run_worktree,
    )
    result = run_codex_exec(
        parameter,
        root=context.repo,
        config=load_config(context.run_worktree),
        purpose=f"refactor: {target}",
        structured_output_postcondition=lambda output, changed_paths: (
            _changed_path_postcondition(context, output, changed_paths)
        ),
    )
    # HEAD の復元や差分検査より先に、書き込み得る child の停止を確認する。
    cleanup_warnings.extend(
        stop_tracked_codex_children(context.repo, context.session_id) or []
    )
    _ensure_agent_did_not_commit(context.run_worktree, agent_head)
    progress.agent_head = None
    check_recovery_interruption()
    if result.returncode != 0:
        raise CmocError(
            "refactor agent が正常終了しませんでした。",
            ["Codex call log を確認してください。"],
            f"target: {target}\nreturncode: {result.returncode}",
        )
    # file_review_and_fix.json で検証済みの値を、利用境界で一度だけ狭める。
    file_review_output = cast(_FileReviewOutput, result.output_json)
    if file_review_output["status"] == "incomplete":
        progress.incomplete = file_review_output
        update_primary_report_fields(incomplete_work=file_review_output["report"])
    actual_changed_paths = worktree_change_paths(
        context.run_worktree,
        include_rename_sources=True,
    )
    unexpected = unexpected_agent_paths(context, actual_changed_paths)
    if unexpected:
        # 巡回記録は cmoc が同期する前に、agent による変更を拒否する。
        raise CmocError(
            "refactor agent が spec・realization 以外を変更しました。",
            ["Codex call log と run worktree の差分を確認してください。"],
            "\n".join(unexpected),
        )
    # 出力の受理後に作業の成否を判定する。未完了は差分がなくても確定しない。
    if progress.incomplete is not None:
        raise CmocError(
            "refactor の調査または品質検証が完了していません。",
            ["Codex call log の作業報告を確認してください。"],
            f"target: {target}\nstatus: incomplete",
        )
    if set(actual_changed_paths) != set(file_review_output["changed_paths"]):
        raise CmocError(
            "refactor 出力受理後に変更パスが変わりました。",
            ["Codex call log と run worktree の差分を確認してください。"],
            f"target: {target}",
        )
    check_recovery_interruption()
    state = sync_refactor_state(context.run_worktree, investigated_target=target)
    all_unit_paths = worktree_change_paths(
        context.run_worktree,
        include_rename_sources=True,
    )
    unexpected = _unexpected_refresh_paths(
        context, actual_changed_paths, all_unit_paths
    )
    if unexpected:
        raise CmocError(
            "refactor 処理単位に想定外差分があります。",
            ["run worktree の差分を確認してください。"],
            "\n".join(unexpected),
        )
    _commit_refactor_unit(
        context,
        target,
        file_review_output,
        before_head=agent_head,
        state=state,
        actual_paths=tuple(actual_changed_paths),
        progress=progress,
        call_log=result.call_log_path.resolve(),
    )


def _ensure_agent_did_not_commit(worktree: Path, before_head: str) -> None:
    """agent call 中の commit を開始前の run tree へ戻して拒否する。"""
    after_head = run_git(["rev-parse", "HEAD"], worktree).stdout.strip()
    if after_head == before_head:
        return
    try:
        run_git(["reset", "--hard", before_head], worktree)
    except BaseException as reset_error:
        raise CmocError(
            "refactor agent が commit を作成し、差分を戻せませんでした。",
            ["run worktree の git history と Codex call log を確認してください。"],
            f"before HEAD: {before_head}\nafter HEAD: {after_head}\n"
            f"reset error: {reset_error!r}",
        ) from reset_error
    raise CmocError(
        "refactor agent が git commit を実行しました。",
        ["agent の commit を取り除いてから refactor を再実行してください。"],
        f"before HEAD: {before_head}\nafter HEAD: {after_head}",
    )


def _commit_refactor_unit(
    context: EditingRunContext,
    target: str,
    output: _FileReviewOutput,
    *,
    before_head: str,
    state: RefactorState,
    actual_paths: tuple[str, ...],
    progress: _RefactorProgress,
    call_log: Path,
) -> None:
    """成果物と巡回記録を確定し、停止要求を処理する前に実績へ反映する。"""
    progress.phase = f"commit artifacts / refactor state: {target}"
    _emit_refactor_progress(progress)
    with defer_recovery_interruption():
        commit = None
        try:
            commit = commit_work_unit(context.run_worktree, f"cmoc refactor {target}")
        finally:
            # commit 成功直後に中断して hash が返らなかった場合も確定分を残す。
            if commit is None:
                probe = run_git(
                    ["rev-parse", "HEAD"], context.run_worktree, check=False
                )
                if probe.returncode == 0:
                    commit = probe.stdout.strip()
            if commit and commit != before_head:
                progress.confirmed_head = commit
                unit = _ConfirmedUnit(
                    progress.cycle, target, output, actual_paths, commit, call_log
                )
                progress.units.append(unit)
                progress.processed[target] = unit
                progress.targets.intersection_update(
                    state.keys() | progress.processed.keys()
                )
                if progress.targets <= progress.processed.keys():
                    progress.completed_cycles = progress.cycle
                if actual_paths:
                    progress.latest_change = output["report"]
                progress.phase = f"confirmed: {target} ({output['status']}, {len(actual_paths)} changed paths)"


def _unexpected_refresh_paths(
    context: EditingRunContext,
    changed_agent_paths: list[str],
    pending_paths: list[str],
) -> list[str]:
    """state 同期前後で増減した cmoc 管理外の差分を返す。"""
    # agent path は子 process 停止後に分類済みで、同期が書き換えるのは state だけ。
    # 分類の Git 問い合わせを繰り返さず、申告と照合した差分の増減を検出する。
    refactor_state = refactor_state_path(context.run_worktree).relative_to(
        context.run_worktree
    )
    actual = set(pending_paths) - {refactor_state.as_posix()}
    return sorted(actual.symmetric_difference(changed_agent_paths))


def _changed_path_postcondition(
    context: EditingRunContext,
    output: object,
    artifact_changed_paths: frozenset[str],
) -> tuple[StructuredOutputValidationIssue, ...]:
    """refactor prompt が宣言する changed_paths 照合結果を返す。"""
    # {{work-root}}/reference/src/reference/request_builder/realization/refactor/file_review_and_fix.py
    assert isinstance(output, dict)
    unexpected = set(unexpected_agent_paths(context, artifact_changed_paths))
    actual = set(artifact_changed_paths) - unexpected
    declared = set(output["changed_paths"])
    if declared == actual:
        return ()
    return (
        StructuredOutputValidationIssue(
            condition="changed_paths の集合が呼び出し全体の spec と realization の変更パスの和集合と一致する",
            location="changed_paths",
            expected=repr(sorted(actual)),
            observed=repr(sorted(declared)),
        ),
    )


def _write_refactor_report(
    context: EditingRunContext,
    state_after: str,
    reason: str,
    *,
    error: BaseException | None = None,
    cleanup_errors: list[str] | None = None,
    progress: _RefactorProgress,
) -> Path:
    """今回の run の確定記録と終了時の巡の進捗を保存する。"""
    report_cleanup_errors = list(cleanup_errors or [])
    state_worktree = (
        context.session_worktree
        if current_primary_report_fields().get("merge_status") in {"merged", "no_op"}
        else context.run_worktree
    )
    try:
        uncommitted_paths = worktree_change_paths(
            context.run_worktree, include_rename_sources=True
        )
    except BaseException as inspection_error:
        uncommitted_paths = None
        report_cleanup_errors.append(
            f"uncommitted path inspection failed: {inspection_error!r}"
        )
    try:
        # 巡回記録だけの確定も含め、join で取り込んだ session 側の編集は除く。
        end = progress.confirmed_head or context.run_fork_commit
        changes = tree_changes(context.run_worktree, context.run_fork_commit, end)
    except BaseException as change_error:
        if reason not in {"error", "user_interruption"}:
            raise
        # {{work-root}}/spec/app_spec/sub_command/realization_refactor.md
        # error/interruption report は補助的な git inspection の失敗でも保存し、
        # 確認できない変更 path は未確認として warning に残す。
        report_cleanup_errors.append(f"change inspection failed: {change_error!r}")
        changes = None
    # 起点を移動・削除しても、そのパスから始めた調査結果は移し替えない。
    latest = {unit.target: unit for unit in progress.units}
    # 巡回記録の更新を除き、削除も含めて今回の成果物の差分を判定する。
    tracking = refactor_state_path(context.run_worktree).relative_to(
        context.run_worktree
    )
    net_paths = (
        sorted(
            {
                path
                for change in changes
                for path in change.paths
                if Path(path) != tracking
            }
        )
        if changes is not None
        else None
    )
    unresolved_targets = sorted(
        unit.target for unit in progress.processed.values() if unit.unresolved
    )
    uninvestigated_targets = len(progress.targets) - len(progress.processed)
    body = [
        "## Current fork",
        f"- completed cycles: {progress.completed_cycles}",
        f"- current cycle: {progress.cycle}",
        f"- stage: {progress.termination_phase or progress.phase}",
        f"- cycle targets: {len(progress.targets)}",
        f"- cycle confirmed investigations: {len(progress.processed)}",
        f"- cycle pending targets: {uninvestigated_targets}",
        f"- cycle changed units: {progress.changed_unit_count}",
        f"- cycle unresolved targets: {len(unresolved_targets)}",
        f"- processed targets: {len(latest)}",
        f"- committed processing units: {len(progress.units)}",
        f"- uninvestigated targets: {uninvestigated_targets}",
        "## Processing units",
        *_render_units(progress.units),
        "## Unresolved targets",
        f"- count: {len(unresolved_targets)}",
        "- paths:",
        *(
            [_render_changed_path(target, "  ") for target in unresolved_targets]
            or ["  - none"]
        ),
        "## Latest unresolved reports",
        *_render_unresolved_reports(latest),
        "## Change summary",
        *(
            _render_summary(progress.units, net_paths)
            if net_paths is not None
            else ["- unavailable (change inspection failed)"]
        ),
        "## Test timing",
        f"- baseline revision: {progress.baseline}",
        "- full test duration / reduction: unavailable (no comparable completed measurement)",
        "- scope / environment / command / conditions: not fixed; no timing comparison adopted",
        "- verification summaries above are agent reports; rolled-back work is not a measured committed result",
    ]
    if progress.incomplete is not None:
        body.extend(
            [
                "## Accepted incomplete report (not committed)",
                f"- changed_paths: {progress.incomplete['changed_paths']!r}",
                fenced_text(progress.incomplete["report"]),
            ]
        )
    if error is not None:
        body.extend(["## Error", fenced_text(error_detail(error))])
    body.extend(
        [
            "## Cleanup",
            f"- status: {progress.phase}",
            "- observed uncommitted paths (stop confirmation is reported separately):",
            *(
                [_render_changed_path(path, "  ") for path in uncommitted_paths]
                or ["  - none"]
                if uncommitted_paths is not None
                else ["  - unavailable"]
            ),
            "## Cleanup warnings",
            *(
                [f"- {item}" for item in report_cleanup_errors]
                if report_cleanup_errors
                else ["- none"]
            ),
            "## Next actions",
            *[
                f"- {action}"
                for action in (
                    _refactor_next_actions(context, report_cleanup_errors)
                    if reason == "error"
                    else (
                        "終了処理の完了後、続ける場合は新しい `cmoc refactor` を開始してください。",
                    )
                )
            ],
        ]
    )
    changed_paths = flattened_change_paths(changes) if changes is not None else None
    update_primary_report_fields(
        state_after=state_after,
        completion_reason=reason,
        changed_paths=changed_paths,
        net_paths=net_paths,
        confirmed_unit_calls=[str(unit.call_log) for unit in progress.units],
        remaining_unresolved=sum(unit.unresolved for unit in latest.values()),
        uninvestigated_targets=uninvestigated_targets,
        refactor_state_path=refactor_state_path(state_worktree).resolve(),
        changed_unit_count=progress.changed_unit_count,
        unresolved_target_count=len(unresolved_targets),
    )
    # 複数巡の確定分と、取り消した作業での未完了申告を混ぜない。
    changed_units = sum(bool(unit.actual_paths) for unit in progress.units)
    verification = [
        f"調査を確定した起点は {len(latest)} 件です。変更を残した作業単位の検証完了報告は {changed_units} 件です。",
        "未確定の作業は含みません。各単位の確認内容と結果は詳細結果を参照してください。",
    ]
    if progress.incomplete is not None:
        verification.append(
            "最後の作業は未完了の申告があり、必要な検証の完了を確認できません。"
        )
    return write_workload_report(
        context,
        summary=ReportSummary(
            terminal_outcome("error" if reason == "error" else "user_interruption"),
            (
                f"完了した巡: {progress.completed_cycles} / 終了時の巡: {progress.cycle}",
                f"終了段階: {progress.termination_phase or progress.phase}",
                f"確定した作業単位: {len(progress.units)} 件",
                f"終了時の巡で変更を残した作業単位: {progress.changed_unit_count} 件",
            ),
            (
                *([repr(error)] if error is not None else []),
                *report_cleanup_errors,
                f"終了時の巡で未解決事項が残った起点: {len(unresolved_targets)} 件 / 未処理対象: {uninvestigated_targets} 件",
                f"今回の run で未解決事項が残った起点: {sum(unit.unresolved for unit in latest.values())} 件",
                "テスト時間・短縮率は、比較可能な完了済み計測がありません。",
            ),
            (
                _refactor_next_actions(context, report_cleanup_errors)
                if reason == "error"
                else (
                    "終了処理の完了後、続ける場合は新しい `cmoc refactor` を開始してください。",
                )
            ),
            verification=tuple(verification),
        ),
        state_after=state_after,
        completion_reason=reason,
        changed_paths=changed_paths,
        extra_fields={
            "refactor_state_path": refactor_state_path(state_worktree).resolve()
        },
        body_lines=body,
    )


def _render_units(units: list[_ConfirmedUnit]) -> list[str]:
    """作業報告の原文と、対応する確定差分・commit を時系列で示す。"""
    lines = []
    for unit in units:
        lines.extend(
            [
                f"{_render_changed_path(unit.target)}: {unit.output['status']}",
                f"  - cycle: {unit.cycle}, commit: `{unit.commit}`",
                f"  - changed_paths: {unit.output['changed_paths']!r}",
                f"  - actual paths: {list(unit.actual_paths)!r}",
                _render_changed_path(str(unit.call_log), "  ", "Codex call log: "),
                fenced_text(unit.output["report"]),
            ]
        )
    return lines or ["- none"]


def _render_summary(
    units: list[_ConfirmedUnit],
    changed_paths: list[str],
) -> list[str]:
    """確定済みの差分に残るパスと、その変更に対応する作業報告を示す。"""
    net_paths = set(changed_paths)
    lines = []
    for unit in units:
        paths = net_paths.intersection(unit.actual_paths)
        if not paths:
            continue
        lines.append(f"- confirmed: `{unit.commit}`")
        lines.extend(_render_changed_path(path, "  ") for path in sorted(paths))
        lines.append(fenced_text(unit.output["report"]))
    return lines or ["- none"]


def _render_unresolved_reports(latest: dict[str, _ConfirmedUnit]) -> list[str]:
    """再調査の取消や巡の切り替えを挟んでも、起点ごとの最後の確定結果を使う。"""
    lines = []
    for target, unit in sorted(latest.items()):
        if unit.unresolved:
            lines.extend(
                [
                    _render_changed_path(target),
                    _render_changed_path(str(unit.call_log), "  ", "Codex call log: "),
                    fenced_text(unit.output["report"]),
                ]
            )
    return lines or ["- none"]


def _completion_result(
    reason: str,
    report: Path,
    warnings: list[str],
) -> TerminalResult:
    """fork 固有の完了理由、report、次の lifecycle 操作を返す。"""
    return TerminalResult(
        primary_report=report,
        primary_report_role="refactor report",
        completion_reason=reason,
        warnings=tuple(warnings),
    )


def _refactor_next_actions(
    context: EditingRunContext, warnings: list[str]
) -> tuple[str, ...]:
    """停止・rollback を確認できなければ、先に必要な対処を示す。"""
    # 不明な状態で join の再実行や破棄を勧めない。
    if any(
        "failed" in warning or "history recovery" in warning for warning in warnings
    ):
        return (
            "残存 process の停止と未確定差分の解消を確認してから、取り込みの可否を判断してください。",
        )
    return join_recovery_actions(context)
