"""editing run の join と cleanup で共有する runtime 処理。"""

import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from .runtime_cli import start_subcommand_step
from .runtime_doctor import run_doctor_preprocess
from .runtime_errors import CmocError, error_detail
from .runtime_git import (
    WorktreeRemovalDeferred,
    branch_exists,
    current_branch,
    delete_branch,
    file_role,
    head_commit,
    remove_worktree,
    require_clean_worktree,
    run_git,
)
from .runtime_join import (
    MANUAL_RECOVERY,
    JoinRecoveryError,
    confirm_import,
    prepare_and_import,
    report_join_stop,
    require_preparation_ownership,
    rollback_join_preparation,
)
from .runtime_paths import repo_root, reuse_root_queries, work_root
from .runtime_primary_report import (
    current_primary_report_fields,
    primary_report_finalization_lock,
    set_primary_report_completion_handler,
    set_primary_report_save_failure_handler,
    update_primary_report_fields,
)
from .runtime_primary_report_specs import TerminalClassification
from .runtime_results import TerminalResult
from .runtime_run import (
    delete_run_process_id,
    read_run_process_id,
    run_lifecycle_lock,
    run_process_id_path,
    stop_error_run_process,
    stop_tracked_codex_children,
)
from .runtime_run_join_state import (
    JoinRecord,
    join_record,
    load_join_record,
    matches_run,
)
from .runtime_run_lifecycle import (
    EditingRunContext,
    active_run_for_branch,
    resolve_active_run,
    tree_changes,
    unexpected_run_paths,
    worktree_change_paths,
)
from .runtime_run_report import write_lifecycle_report
from .runtime_state import RunPart, SessionState, load_state_for_branch, write_state


def doctor_preprocess_for_join(*, rollback_on_interruption: bool = False) -> None:
    """join と feedback 開始前の doctor を、復旧と同期の境界に従って実行する。"""
    # 元の成果の検査範囲は journal が固定し、doctor の path 除外は不要。
    # 両 root の探索だけを共有し、復旧・修復処理へ metadata を持ち越さない。
    with reuse_root_queries():
        root = work_root()
        main_root = repo_root(root)
    _run_join_doctor(root, main_root, rollback_on_interruption=rollback_on_interruption)


def _run_join_doctor(
    root: Path, main_root: Path, *, rollback_on_interruption: bool = False
) -> None:
    """全 workload の join 同期を run 側へ遅延し、取り込み後は再実行しない。"""
    # 新規 workload の通常 doctor は維持し、join 記録を先に照合する。
    sync_refactor_entries = True
    record: JoinRecord | None = None
    try:
        branch = current_branch(root)
        session_id, _, state = load_state_for_branch(main_root, branch)
    except CmocError:
        # active run の詳細な事前条件は doctor 後の resolve_active_run で報告する。
        pass
    else:
        record = load_join_record(main_root, session_id)
        if record is not None and not record.finished:
            if confirm_import(record):
                update_primary_report_fields(
                    **record.report_fields(), join_recovery="post_join"
                )
                return
            if rollback_on_interruption:
                # 新しい feedback report の前処理で停止中の run の準備を開始しない。
                raise CmocError(
                    "未取り込みの run が残っています。",
                    list(join_recovery_actions(record.context)),
                    record.context.run_branch,
                )
            rollback_join_preparation(record)
            record.preparation_started = True
            record.pending_action = "doctor"
            record.save()
        sync_refactor_entries = state.run.state == "ready"
    if rollback_on_interruption:
        run_doctor_preprocess(
            root,
            sync_refactor_entries=sync_refactor_entries,
            rollback_on_interruption=True,
        )
    else:
        run_doctor_preprocess(
            root, sync_refactor_entries=sync_refactor_entries, run_join_preparation=True
        )
    if record is not None and not record.finished:
        record.owned_source_head = require_preparation_ownership(record)
        record.pending_action = None
        record.save()


def validate_run_join(
    context: EditingRunContext,
    *,
    original_run_head: str | None = None,
) -> None:
    """自動・明示 join とも準備前の確定済み成果を検査し、違反を変更せずに報告する。"""
    # doctor の準備変更や session の変更を検査範囲に含めない。
    require_clean_worktree(context.session_worktree)
    require_clean_worktree(context.run_worktree)
    end = original_run_head or head_commit(context.run_worktree)
    changes = tree_changes(context.run_worktree, context.run_fork_commit, end)
    paths = unexpected_run_paths(context, changes)
    if not paths:
        return

    # rename では違反した側と移動の両端が分かるようにする。
    operations = {
        "A": "追加",
        "M": "変更",
        "D": "削除",
        "R": "移動",
        "C": "コピー",
        "T": "種別変更",
    }
    reasons = {
        path: f"{operations.get(change.status[0], change.status)} {' → '.join(change.paths)} "
        f"（{file_role(context.run_worktree, context.run_worktree / path) or '分類対象外'}）は "
        f"{context.kind} の編集範囲と管理更新の対象外です。"
        for change in changes
        for path in change.paths
        if path in paths
    }
    update_primary_report_fields(
        join_status="error",
        join_diff_validation="failed",
        join_diff_base={"same_as": "run_fork_commit"},
        join_diff_end={"same_as": "original_run_head"},
        original_run_head=end,
        unexpected_paths=paths,
        unexpected_reasons=reasons,
        merge_status="not_run",
        run_join_commit=None,
        post_join_hook="not_run",
        cleanup="not_run",
    )
    raise CmocError(
        "run branch に想定外差分があります。",
        [],
        "\n".join(f"{path}: {reason}" for path, reason in reasons.items()),
    )


def merge_run(
    context: EditingRunContext,
    state: SessionState,
    warnings: list[str],
    session_head_before_join: str,
    *,
    on_merged: Callable[[str | None, dict[str, object]], None] | None = None,
) -> tuple[str | None, str, str | None, str | None, dict[str, object]]:
    """run 側で準備を確定してから同じ tree を取り込み、後処理を行う。"""
    # branch の統合と復旧は session join と同じ engine に委ねる。
    from reference.request_builder.run.join.conflict_resolution import (
        build_run_join_conflict_resolution_request,
    )

    record = join_record(context)
    if not confirm_import(record):
        # 未取り込みの再試行だけ今回の開始状態を記録する。後処理再開時は上書きしない。
        record.context = context
        # 検査中の session 更新を同じ試行で取り込まない。
        record.target_head = record.target_head or session_head_before_join
    prepare_and_import(
        record,
        build_run_join_conflict_resolution_request,
        warnings=warnings,
    )
    update_primary_report_fields(**record.report_fields())
    if on_merged is not None:
        on_merged(record.join_commit, record.resolution)
    # apply の資格は今回の開始時 state だけから判断する。
    update_primary_report_fields(join_phase="post-join hook")
    last_apply = state.session.last_joined_apply_fork_commit
    if record.hook is None:
        record.hook = "none"
        if context.kind == "decision_apply":
            record.hook = "session.last_joined_apply_fork_commit preserved"
            if record.context.state_before == "joinable":
                last_apply = context.run_fork_commit
                record.hook = "session.last_joined_apply_fork_commit updated"
                write_state(
                    context.state_path,
                    replace(
                        state,
                        session=replace(
                            state.session, last_joined_apply_fork_commit=last_apply
                        ),
                    ),
                )
        record.save()
    update_primary_report_fields(post_join_hook=record.hook)
    return (
        record.join_commit,
        record.hook,
        record.sync_commit,
        last_apply,
        record.resolution,
    )


def cleanup_joined_run(
    context: EditingRunContext,
    warnings: list[str],
    report_path: Path | None = None,
) -> str:
    """merge 済み run の worktree と branch を安全条件付きで削除する。"""
    # state、到達可能性、保存済み report の全条件を確認してから削除する。
    record = load_join_record(context.repo, context.session_id)
    if record is None or not matches_run(record, context) or not confirm_import(record):
        warnings.append("run cleanup stopped: join recovery record was not confirmed")
        raise JoinRecoveryError(
            "cleanup 前に取り込みを確認できません。",
            [MANUAL_RECOVERY],
            context.run_branch,
        )
    try:
        if not record.workload_post_join:
            warnings.append("run cleanup deferred: post-join incomplete")
            return "deferred"
        _, _, state = load_state_for_branch(context.repo, context.session_branch)
        saved = (
            report_path is not None
            and report_path.is_file()
            and report_path.stat().st_size > 0
        )
        if state.run.state != "ready" or not saved:
            warnings.append(
                "run cleanup deferred: ready state or saved report was not confirmed"
            )
            return "deferred"
    except Exception:
        warnings.append("run cleanup deferred: state/report check failed")
        return "deferred"
    try:
        reachable = (
            run_git(
                [
                    "merge-base",
                    "--is-ancestor",
                    record.prepared_head or "",
                    context.session_branch,
                ],
                context.session_worktree,
                check=False,
            ).returncode
            == 0
        )
    except Exception:
        warnings.append("run branch reachability check failed")
        return "deferred"
    if not reachable:
        warnings.append("run branch is not reachable from session branch")
        return "deferred"
    if not _cleanup_run_matches_prepared(context, record):
        warnings.append("run cleanup deferred: run resources changed")
        return "deferred"
    # 削除対象 worktree が cwd の場合は、session worktree へ退避する。
    if Path.cwd().resolve() == context.run_worktree.resolve():
        try:
            os.chdir(context.session_worktree)
        except Exception:
            warnings.append("run worktree cleanup failed")
            return "preserved"
    try:
        warnings.extend(
            stop_tracked_codex_children(context.repo, context.session_id) or []
        )
    except Exception:
        warnings.append("run child process cleanup failed")
        return "preserved"
    if context.run_worktree.exists() or context.run_worktree.is_symlink():
        try:
            removal = remove_worktree(context.repo, context.run_worktree)
        except WorktreeRemovalDeferred as exc:
            warnings.append(exc.warning())
            return "deferred"
        except Exception:
            warnings.append("run worktree cleanup failed")
            return "preserved"
        if (
            removal.returncode != 0
            or context.run_worktree.exists()
            or context.run_worktree.is_symlink()
        ):
            warnings.append("run worktree cleanup failed")
            return "preserved"
    # worktree の削除成功後だけ branch を削除する。
    try:
        branch_present = branch_exists(context.repo, context.run_branch)
    except Exception:
        warnings.append("run branch cleanup failed")
        return "branch_preserved"
    if branch_present:
        try:
            deletion = delete_branch(context.repo, context.run_branch)
            branch_present = deletion.returncode != 0 or branch_exists(
                context.repo, context.run_branch
            )
        except Exception:
            warnings.append("run branch cleanup failed")
            return "branch_preserved"
        if branch_present:
            warnings.append("run branch cleanup failed")
            return "branch_preserved"
    return "completed"


def _cleanup_run_matches_prepared(
    context: EditingRunContext, record: JoinRecord
) -> bool:
    # 削除前に branch と残存 worktree の両方を準備完了成果へ照合する。
    try:
        # 存在確認と HEAD 取得を一度に行い、不在 (1) と照会失敗を区別する。
        branch = run_git(
            ["rev-parse", "--verify", "--quiet", f"refs/heads/{context.run_branch}"],
            context.repo,
            check=False,
        )
        if branch.returncode not in {0, 1} or (
            branch.returncode == 0 and branch.stdout.strip() != record.prepared_head
        ):
            return False
        if context.run_worktree.exists():
            require_clean_worktree(context.run_worktree)
            return head_commit(context.run_worktree) == record.prepared_head
        return True
    except Exception:
        return False


def join_editing_run(
    context: EditingRunContext | None = None,
    *,
    automatic: bool = False,
    warnings: list[str] | None = None,
    save_report: Callable[[str, TerminalClassification, list[str]], Path] | None = None,
    classification: TerminalClassification = "natural_completion",
) -> TerminalResult:
    """自動・明示 join の検査、取り込み、結果保存、state と資源回収を行う。"""
    # 本命作業の成功と join の成功を分け、同じ run の失敗だけを回収する。
    update_primary_report_fields(join_preconditions="not_confirmed")
    original = (
        context
        or resolve_active_run({"joinable", "error"}, allow_missing_run_worktree=True)[0]
    )
    report_role = (
        "run join report"
        if save_report is None
        else (
            "feedback invocation report"
            if original.kind == "feedback_report"
            else f"{original.kind.replace('_', ' ')} report"
        )
    )
    warnings = warnings if warnings is not None else []
    report: Path | None = None
    details: dict[str, object] = {
        "join_status": "started",
        "join_preconditions": "incomplete",
        "join_diff_validation": "not_run",
        "merge_status": "not_run",
        "run_join_commit": None,
        "post_join_hook": "not_run",
        "refactor_state_sync_status": "not_run",
        "refactor_state_sync_commit": None,
        "workload_post_join": "not_run",
        "state_reset": "not_run",
        "cleanup": "not_run",
        "failure_stage": None,
        "conflict_resolution": {"agent_status": "not_needed", "initial_conflicts": []},
    }

    def persist(state_after: str, terminal: TerminalClassification) -> Path:
        # 個別 workload は本命作業の詳細を保ち、内部 join 用 report を追加しない。
        nonlocal report
        update_primary_report_fields(**details, state_after=state_after)
        if save_report is not None:
            report = save_report(state_after, terminal, warnings)
        else:
            report = write_lifecycle_report(
                original,
                "join",
                state_after=state_after,
                warnings=warnings,
                details=details,
                terminal_classification=terminal,
                exit_code=1 if terminal == "error" else 0,
                report_path=report,
            )
        return report

    with primary_report_finalization_lock(original.repo, original.session_id):
        confirmed = False
        phase = "join preconditions"
        try:
            allowed = {"running"} if automatic else {"joinable", "error"}
            active, state = resolve_active_run(allowed, allow_missing_run_worktree=True)
            if (active.kind, active.run_branch, active.run_fork_commit) != (
                original.kind,
                original.run_branch,
                original.run_fork_commit,
            ):
                raise CmocError(
                    "join 対象の run が変更されています。", [], str(original.state_path)
                )
            confirmed = True
            if automatic:
                state.run.state = "joinable"
                write_state(active.state_path, state)
                active = replace(active, state_before="joinable")
            update_primary_report_fields(
                run_kind=active.kind,
                session_branch=active.session_branch,
                session_fork_commit=active.session_fork_commit,
                run_branch=active.run_branch,
                run_fork_commit=active.run_fork_commit,
                run_worktree=active.run_worktree,
                state_before=original.state_before,
                state_after=state.run.state,
            )
            set_primary_report_save_failure_handler(lambda: restore_run_error(original))
            from sub_commands.feedback.recovery import require_manual_feedback_run

            phase = "feedback recovery boundary"
            require_manual_feedback_run(active)
            phase = "join preconditions"
            existing = load_join_record(active.repo, active.session_id)
            recovered_import = (
                existing is not None
                and matches_run(existing, active)
                and confirm_import(existing)
            )
            if not recovered_import and (
                not active.run_worktree.is_dir()
                or not branch_exists(active.repo, active.run_branch)
            ):
                raise CmocError(
                    "join に必要な run 資源がありません。",
                    list(join_recovery_actions(active)),
                    str(active.run_worktree),
                )
            # doctor による run の管理更新より先に元の成果を固定する。
            if not recovered_import:
                phase = "process stop"
                if active.state_before == "error":
                    _tracked, warning = stop_error_run_process(
                        active.repo, active.session_id
                    )
                    if warning:
                        warnings.append(warning)
                warnings.extend(
                    stop_tracked_codex_children(active.repo, active.session_id) or []
                )
                update_primary_report_fields(process_stop="confirmed")
            phase = "join preconditions"
            # 停止後の確定済み成果を固定し、doctor の管理更新より先に保存する。
            record = join_record(active)
            recovered_import = confirm_import(record)
            if not recovered_import:
                rollback_join_preparation(record)
                if head_commit(active.run_worktree) != record.original_source_head:
                    raise JoinRecoveryError(
                        "保存した統合前 run HEAD と一致しません。",
                        [MANUAL_RECOVERY],
                        active.run_branch,
                    )
                for worktree in (active.session_worktree, active.run_worktree):
                    # 未 ignore の管理領域は doctor が修復する。既存の作業差分は保持する。
                    status = run_git(
                        [
                            "status",
                            "--porcelain",
                            "--untracked-files=all",
                            "--",
                            ".",
                            ":(exclude).cmoc/gu",
                        ],
                        worktree,
                    ).stdout
                    require_clean_worktree(worktree, status=status)
            details.update(
                record.report_fields(),
                join_recovery="post_join" if recovered_import else "initial",
            )
            # 取り込み後の復旧では削除済み run を要求しない。
            phase = "join doctor preprocess"
            start_subcommand_step(
                1, "join: doctor preprocess", "join doctor preprocess"
            )
            if not recovered_import:
                doctor_preprocess_for_join()
                record = join_record(active)
            phase = "join preconditions"
            if not recovered_import:
                require_clean_worktree(active.session_worktree)
                require_clean_worktree(active.run_worktree)
            # 後処理だけの復旧では、削除済みの run に取り込み前の条件を課さない。
            details["join_preconditions"] = (
                "previously_completed" if recovered_import else "completed"
            )
            phase = "join diff validation"
            if not recovered_import:
                record.target_head = head_commit(active.session_worktree)
                record.preparation_started = True
                record.save()
                validate_run_join(
                    active,
                    original_run_head=record.original_source_head,
                )
            details["join_diff_validation"] = (
                "reused" if recovered_import else "completed"
            )
            phase = "merge and post-join"
            before = head_commit(active.session_worktree)
            (
                commit,
                hook,
                sync_commit,
                last_apply_commit,
                resolution,
            ) = merge_run(active, state, warnings, before)
            record = join_record(active)
            details.update(
                merge_status="merged" if commit else "no_op",
                run_join_commit=commit,
                post_join_hook=hook,
                refactor_state_sync_status="completed",
                refactor_state_sync_commit=sync_commit,
                conflict_resolution=resolution,
                **{
                    key: value
                    for key, value in record.report_fields().items()
                    if key
                    not in {
                        "merge_status",
                        "run_join_commit",
                        "refactor_state_sync_status",
                        "refactor_state_sync_commit",
                        "conflict_resolution",
                    }
                },
            )
            phase = "workload post-join"
            if active.kind == "feedback_report" and not record.workload_post_join:
                from sub_commands.feedback.recovery import finish_manual_feedback_run

                finish_manual_feedback_run(active, "joined")
            record.workload_post_join = True
            record.save()
            details["workload_post_join"] = "completed"
            # report が保存できるまでは active run を初期化しない。
            phase = "join result save"
            details["join_status"] = "merged"
            details["cleanup"] = "pending"
            persist(state.run.state, classification)
            phase = "state reset"
            ready_state = replace(
                state,
                session=replace(
                    state.session, last_joined_apply_fork_commit=last_apply_commit
                ),
                run=RunPart(),
            )
            write_state(active.state_path, ready_state)
            details["state_reset"] = "completed"
            phase = "cleanup"
            assert report is not None
            details["cleanup"] = cleanup_joined_run(active, warnings, report)
            if details["cleanup"] not in {"completed", "deferred"}:
                raise CmocError(
                    "run の隔離資源 cleanup に失敗しました。", [], "\n".join(warnings)
                )
            delete_run_process_id(active.repo, active.session_id)
            details.update(
                join_status="completed",
                remaining_resources=remaining_run_resources(active),
            )
            phase = "final join result save"
            persist("ready", classification)

            def finish_join() -> None:
                # 最外側の保存まで停止復旧の根拠を残す。
                record.finished = True
                record.save()

            if not set_primary_report_completion_handler(finish_join):
                finish_join()
        except BaseException as exc:
            # 照合できなかった記録や停止に失敗した process を残したまま取り消さない。
            if phase == "process stop":
                update_primary_report_fields(process_stop="unconfirmed")
            if phase == "process stop" or isinstance(exc, JoinRecoveryError):
                report_join_stop(exc, original.run_worktree, original.session_worktree)
            try:
                failed_record = load_join_record(original.repo, original.session_id)
                if failed_record is not None and matches_run(failed_record, original):
                    if (
                        confirmed
                        and phase
                        not in {
                            "process stop",
                            "join preconditions",
                            "feedback recovery boundary",
                        }
                        and not isinstance(exc, JoinRecoveryError)
                    ):
                        rollback_join_preparation(failed_record)
                    details.update(failed_record.report_fields())
            except BaseException as rollback_error:
                report_join_stop(
                    rollback_error, original.run_worktree, original.session_worktree
                )
            if phase == "merge and post-join":
                phase = str(current_primary_report_fields().get("join_phase", phase))
            details.update(
                join_status="error",
                failure_stage=phase,
                error=error_detail(exc),
                remaining_resources=remaining_run_resources(original),
            )
            if phase == "join preconditions":
                details["join_preconditions"] = "failed"
            elif phase == "join diff validation":
                details["join_diff_validation"] = "failed"
            # merge_run が保存した確定情報を、後段の失敗でも失わない。
            details.update(
                {
                    name: value
                    for name, value in current_primary_report_fields().items()
                    if name
                    in {
                        "unexpected_paths",
                        "unexpected_reasons",
                        "process_stop",
                        "merge_rollback",
                        "rollback_error",
                        "remaining_changes",
                        "recovery_error",
                        "merge_status",
                        "run_join_commit",
                        "post_join_hook",
                        "refactor_state_sync_status",
                        "refactor_state_sync_commit",
                        "conflict_resolution",
                    }
                }
            )
            if confirmed:
                try:
                    restore_run_error(original)
                except BaseException as state_error:
                    warnings.append(f"error state save failed: {state_error!r}")
            try:
                _, _, saved = load_state_for_branch(
                    original.repo, original.session_branch
                )
                state_after = saved.run.state
            except BaseException:
                state_after = "unconfirmed"
            actions = join_recovery_actions(original)
            if (
                phase == "join doctor preprocess"
                and not current_primary_report_fields().get("recovery_error")
            ):
                actions = (
                    tuple(exc.next_actions)
                    if isinstance(exc, CmocError) and exc.next_actions
                    else ("先に doctor の失敗原因を確認し、解消してください。",)
                )
            update_primary_report_fields(recovery_next_actions=actions)
            try:
                persist(state_after, "error")
            except BaseException as report_error:
                warnings.append(f"join report save failed: {report_error!r}")
            raise CmocError(
                "run join または必要な後処理に失敗しました。",
                list(actions),
                error_detail(exc),
                terminal_result=TerminalResult(
                    primary_report=(
                        report
                        if report is not None
                        and report.is_file()
                        and report.stat().st_size
                        else None
                    ),
                    primary_report_role=(
                        report_role
                        if report is not None
                        and report.is_file()
                        and report.stat().st_size
                        else None
                    ),
                    completion_reason="error",
                    details=tuple(details.items()),
                    next_actions=actions,
                    warnings=tuple(warnings),
                ),
            ) from exc
    return TerminalResult(
        primary_report=report,
        primary_report_role=report_role,
        details=tuple(details.items()),
        warnings=tuple(warnings),
    )


def remaining_run_resources(context: EditingRunContext) -> dict[str, object]:
    """部分 cleanup 後も、実在する branch と worktree を区別して返す。"""
    # 診断自体の失敗を、資源が存在しないという結果へ変換しない。
    try:
        branch: object = branch_exists(context.repo, context.run_branch)
    except Exception:
        branch = "unconfirmed"
    try:
        worktree: object = (
            context.run_worktree.exists() or context.run_worktree.is_symlink()
        )
    except Exception:
        worktree = "unconfirmed"
    return {
        "branch": branch,
        "worktree": worktree,
    }


def pending_run_actions(repo: Path, branch: str) -> list[str]:
    """他の操作が検出した active run にも、同じ復旧条件を適用する。"""
    # 検査先の session と呼び出し元の branch は異なり得る。
    try:
        context, _ = active_run_for_branch(
            repo,
            branch,
            {"running", "joinable", "error"},
            allow_missing_run_worktree=True,
        )
    except Exception as exc:
        report_join_stop(exc)
        return [MANUAL_RECOVERY]
    return list(join_recovery_actions(context))


def join_recovery_actions(context: EditingRunContext) -> tuple[str, ...]:
    """取り込み成立・変更の帰属・残存差分に合わせ、選べる操作だけを案内する。"""
    # 記録や Git の照合自体が失敗した場合も、元の失敗を隠さない。
    fields = current_primary_report_fields()
    if fields.get("recovery_error"):
        return (MANUAL_RECOVERY,)
    if fields.get("process_stop") == "unconfirmed":
        return ("書き込み得る process の停止を先に確認してください。", MANUAL_RECOVERY)
    try:
        return _run_actions(context)
    except Exception as exc:
        report_join_stop(exc, context.run_worktree, context.session_worktree)
        return (MANUAL_RECOVERY,)


def _run_actions(context: EditingRunContext) -> tuple[str, ...]:
    # 過去の run の記録から今回の成立や後処理を推測しない。
    repo, session_id = context.repo, context.session_id
    _, _, state = load_state_for_branch(repo, context.session_branch)
    if (
        state.run.branch != context.run_branch
        or state.run.kind != context.kind
        or state.run.fork_commit != context.run_fork_commit
    ):
        return (MANUAL_RECOVERY,)
    record = load_join_record(repo, session_id)
    if record is not None and not matches_run(record, context):
        if not record.finished or record.context.run_branch == context.run_branch:
            return (MANUAL_RECOVERY,)
        record = None
    imported = record is not None and confirm_import(record)
    if context.kind == "feedback_report":
        from sub_commands.feedback.recovery import feedback_publication_pending

        if feedback_publication_pending(context):
            if not imported:
                return (MANUAL_RECOVERY,)
            return (
                "`cmoc feedback report` で未完了の公開または後処理を再開してください。",
            )
    if imported:
        return ("`cmoc run join` で未完了の後処理を再開してください。",)
    if record is not None and record.preparation_started:
        # 前回の取り消しが未完了の間は、破棄を復旧に使わない。
        return (MANUAL_RECOVERY,)

    # session の未確定変更は取り込みと破棄の両方を妨げる。
    session_changes = worktree_change_paths(
        context.session_worktree, include_rename_sources=True
    )
    if session_changes:
        update_primary_report_fields(remaining_changes={"session": session_changes})
        return ("先に session の未確定差分を commit または退避してください。",)
    tracking = run_process_id_path(repo, session_id)
    if (
        state.run.state == "running" or tracking.exists() or tracking.is_symlink()
    ) and read_run_process_id(repo, session_id) is None:
        return ("process の停止と追跡記録を確認してください。", MANUAL_RECOVERY)
    abandon = "run 全体を破棄する場合に限り、先に `cmoc run abandon` で停止を確認して破棄してください。"
    if state.run.state == "running":
        return ("実行中の run の終了を待ってください。", abandon)
    if not context.run_worktree.is_dir() or not branch_exists(repo, context.run_branch):
        return ("取り込みに必要な run 資源がありません。", MANUAL_RECOVERY, abandon)

    # この invocation 以外で止まった run も準備前の同じ範囲で判断する。
    head = head_commit(context.run_worktree)
    if record is not None and head != record.original_source_head:
        return (MANUAL_RECOVERY,)
    changes = tree_changes(context.run_worktree, context.run_fork_commit, head)
    if unexpected_run_paths(context, changes):
        return (
            "想定外差分を含む run から成果を取り出す場合は、" + MANUAL_RECOVERY,
            abandon,
        )
    pending = worktree_change_paths(context.run_worktree, include_rename_sources=True)
    if pending:
        update_primary_report_fields(remaining_changes={"run": pending})
        return ("先に process の停止と未確定差分の解消を確認してください。", abandon)
    if (
        record is not None
        and record.attempts
        and record.attempts[-1]["target_head"] == head_commit(context.session_worktree)
    ):
        resolution = record.attempts[-1]["resolution"]
        if resolution.get("resolution_status") == "unresolved" or resolution.get(
            "stop_reason"
        ):
            return (
                "報告の未解消箇所と判断事項を確認し、先に原因を解消してください。",
                abandon,
            )
    return ("`cmoc run join` で確定済みの成果を取り込めます。", abandon)


def restore_run_error(context: EditingRunContext) -> None:
    """最新の session 項目を保ち、同じ run の復旧情報を error として保存する。"""
    # hook が更新した比較始点を、join 開始時の古い state で上書きしない。
    with run_lifecycle_lock(context.repo, context.session_id):
        _, _, state = load_state_for_branch(context.repo, context.session_branch)
        if state.run.state != "ready" and state.run.branch != context.run_branch:
            raise CmocError(
                "復旧対象とは異なる active run があります。",
                [],
                str(context.state_path),
            )
        record = load_join_record(context.repo, context.session_id)
        if record is not None and matches_run(record, context):
            record.finished = False
            record.save()
        state.run = RunPart(
            "error", context.kind, context.run_branch, context.run_fork_commit
        )
        write_state(context.state_path, state)
        if not current_primary_report_fields().get("recovery_error"):
            delete_run_process_id(context.repo, context.session_id)
        update_primary_report_fields(
            state_after="error",
            remaining_resources=remaining_run_resources(context),
            recovery_next_actions=join_recovery_actions(context),
        )
