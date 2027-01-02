"""`cmoc decision apply` の差分追従 workload。"""

from dataclasses import replace
from pathlib import Path

from reference.request_builder.decision.apply.build_request import (
    build_decision_apply_realization_request,
    build_decision_apply_spec_request,
)
from reference.request_builder.decision.format import build_decision_format_request

from cmoc_runtime import (
    CmocError,
    TerminalResult,
    head_commit,
    load_config,
    load_state_for_branch,
    run_cli_subcommand,
    run_codex_exec,
    run_git,
    start_subcommand_step,
)
from commons.runtime_decision_validation import require_decision_validation
from commons.runtime_errors import error_detail
from commons.runtime_feedback import accepted_feedback_observations
from commons.runtime_git import FileRole, current_branch, require_clean_worktree
from commons.runtime_primary_report import update_primary_report_fields
from commons.runtime_primary_report_specs import TerminalClassification
from commons.runtime_report_markdown import ReportSummary, fenced_text, terminal_outcome
from commons.runtime_run import run_process_tracking, stop_tracked_codex_children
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
from commons.runtime_run_report import write_workload_report

_STAGES: dict[FileRole, str] = {
    "decision": "decision の形式検証・修正",
    "spec": "spec 同期",
    "realization": "realization 追従",
}


def cmoc_decision_apply_impl() -> None:
    """CLI runtime を通して decision apply を実行する。"""
    # 準備と始点の確定後に三つの処理単位を実行する。
    run_cli_subcommand(
        _cmoc_decision_apply_body,
        command_name="decision apply",
        command_argv=["cmoc", "decision", "apply"],
        total_steps=6,
    )


def _cmoc_decision_apply_body() -> TerminalResult:
    """decision apply agent を実行し、差分を joinable run として公開する。"""
    # 部分確定と未実行を区別し、途中停止した場合にも段階別に報告する。
    context: EditingRunContext | None = None
    codex_returncode: int | None = None
    diff_base_commit: str | None = None
    agent_head: str | None = None
    stages: dict[FileRole, dict[str, object]] = {
        role: {
            "status": "not_started",
            "confirmed": False,
            "commit": None,
            "changed_paths": None,
            "returncode": None,
            "diff_end_commit": None,
            "call_log": None,
        }
        for role in _STAGES
    }
    stage: dict[str, object] | None = None
    update_primary_report_fields(apply_stages=stages)
    reports: list[str] = []
    cleanup_warnings: list[str] = []
    start_attempted = False
    start_was_ready = False
    try:
        start_subcommand_step(2, "decision apply run を作成", "create editing run")
        start_was_ready = session_run_was_ready()
        start_attempted = True
        context = start_editing_run("decision_apply")
        update_primary_report_fields(
            run_kind=context.kind,
            session_branch=context.session_branch,
            session_fork_commit=context.session_fork_commit,
            run_branch=context.run_branch,
            run_fork_commit=context.run_fork_commit,
            run_worktree=context.run_worktree,
            state_before=context.state_before,
            state_after="running",
        )
        _, _, state = load_state_for_branch(context.repo, context.session_branch)
        diff_base_commit = (
            state.session.last_joined_apply_fork_commit
            or state.session.session_fork_commit
        )
        if diff_base_commit is None:
            raise CmocError(
                "apply 差分の始点 commit を特定できません。",
                ["session state file を確認してください。"],
                str(context.state_path),
            )
        start_subcommand_step(
            3, "decision 差分の commit 範囲を確定", "resolve diff range"
        )
        # state の参照を commit ID に解決し、agent call 中は比較範囲を固定する。
        diff_base_commit = run_git(
            ["rev-parse", "--verify", f"{diff_base_commit}^{{commit}}"],
            context.run_worktree,
        ).stdout.strip()
        update_primary_report_fields(diff_base_commit=diff_base_commit)
        # 各段階は独立した call と commit。始点は共通で、終点だけを進める。
        worktree = context.run_worktree
        with run_process_tracking(context.repo, context.session_id):
            for number, role in enumerate(_STAGES, 4):
                start_subcommand_step(number, _STAGES[role], f"apply {role}")
                stage = stages[role]
                stage["status"] = "started"
                codex_returncode = None
                require_clean_worktree(worktree)
                agent_head = head_commit(worktree)
                if role == "decision":
                    parameter = build_decision_format_request(worktree)
                else:
                    stage["diff_end_commit"] = agent_head
                    builder = (
                        build_decision_apply_spec_request
                        if role == "spec"
                        else build_decision_apply_realization_request
                    )
                    parameter = builder(diff_base_commit, agent_head, worktree)
                result = run_codex_exec(
                    parameter,
                    root=context.repo,
                    config=load_config(worktree),
                    purpose=f"decision apply {role}",
                )
                codex_returncode = result.returncode
                stage["returncode"] = codex_returncode
                stage["call_log"] = str(result.call_log_path)
                update_primary_report_fields(codex_returncode=codex_returncode)
                if codex_returncode != 0:
                    raise CmocError(
                        "decision apply agent が正常終了しませんでした。",
                        [],
                        str(codex_returncode),
                    )

                # 停止前後で差分を照合し、遅延書き込みや agent 自身の commit を除く。
                changes_before_stop = worktree_change_paths(
                    worktree, include_rename_sources=True
                )
                cleanup_warnings.extend(
                    stop_tracked_codex_children(context.repo, context.session_id)
                )
                if current_branch(worktree) != context.run_branch:
                    raise CmocError(
                        "run branch が変更されています。", [], str(worktree)
                    )
                _ensure_agent_did_not_commit(worktree, agent_head)
                if role == "decision":
                    reports.extend(
                        ["## decision 形式検証・修正", fenced_text(result.output_text)]
                    )
                    stage["validation_record"] = str(result.validation_record_path)
                    require_decision_validation(worktree, result)
                    stage["status"] = "completed"
                else:
                    # schema で検証済みの正式な status と原文を使い、未完了は補正しない。
                    status = result.output_json["status"]
                    stage["status"] = status
                    reports.extend(
                        [
                            f"## {_STAGES[role]} ({status})",
                            fenced_text(result.output_json["report"]),
                        ]
                    )
                    if status != "completed":
                        update_primary_report_fields(
                            incomplete_work=result.output_json["report"]
                        )
                        raise CmocError(
                            f"{_STAGES[role]}が未完了です。",
                            [],
                            result.output_json["report"],
                        )

                paths = worktree_change_paths(worktree, include_rename_sources=True)
                unexpected = set(
                    unexpected_agent_paths(context, paths, apply_role=role)
                )
                unexpected.update(set(paths).symmetric_difference(changes_before_stop))
                if unexpected:
                    raise _unexpected_change_error(sorted(unexpected))
                # 空の単位では直前の HEAD が次の終点になる。
                committed = (
                    commit_work_unit(worktree, f"cmoc decision apply {role}")
                    if paths
                    else None
                )
                agent_head = None
                stage.update(commit=committed, changed_paths=paths, confirmed=True)
                stage = None
                require_clean_worktree(worktree)
        changes = tree_changes(worktree, context.run_fork_commit)
        changed_paths = flattened_change_paths(changes)
        update_primary_report_fields(
            changed_paths=changed_paths,
            net_paths=sorted({path for change in changes for path in change.paths}),
        )
    except BaseException as exc:
        if stage is not None:
            if stage["status"] == "started":
                stage["status"] = "error"
            stage["error"] = error_detail(exc)
        if context is None:
            # {{work-root}}/spec/app_spec/sub_command/editing_run.md
            # 共通事前条件の CmocError では、既存 run をこの fork の失敗として
            # 回収してはいけない。start が公開済み context を付加した例外、または
            # start 処理が context を呼び出し側へ返す前の非 CmocError だけを回収する。
            if start_attempted and start_was_ready:
                if isinstance(exc, CmocError):
                    published_context = getattr(
                        exc, "_published_editing_run_context", None
                    )
                    if isinstance(published_context, EditingRunContext):
                        context = published_context
                else:
                    context = recover_started_run("decision_apply")
            if context is None:
                raise
        # agent 終了時の HEAD 検査は tracking scope 内で済ませている。
        # error cleanup での再検査は、遅延書き込みを止めた後に行う。
        report = _record_error(
            context,
            diff_base_commit,
            codex_returncode,
            exc,
            cleanup_warnings,
            agent_head=agent_head,
            reports=reports,
        )
        error = CmocError(
            "decision apply は error state で停止しました。",
            list(join_recovery_actions(context)),
            f"report: {report}\nerror: {error_detail(exc)}",
            terminal_result=TerminalResult(
                primary_report=report,
                primary_report_role="decision apply report",
                details=(("run_state", "error"),),
                warnings=tuple(cleanup_warnings),
            ),
        )
        raise error from exc
    # 本命処理の失敗経路を抜けてから、自動 join の独立した失敗境界へ進む。
    report_path: Path | None = None

    def save_report(
        state_after: str, classification: TerminalClassification, warnings: list[str]
    ) -> Path:
        # 自動 join の後処理で書き直すときも同じ実行 ID と報告を保つ。
        nonlocal report_path
        reason = "error" if classification == "error" else "completed"
        actions = join_recovery_actions(context) if reason == "error" else ()
        report_path = write_workload_report(
            context,
            summary=ReportSummary(
                terminal_outcome(classification),
                (
                    f"run state: {state_after}",
                    f"Codex 終了コード: {codex_returncode}",
                    f"確定済みの変更 path: {len(changed_paths)} 件",
                ),
                tuple(warnings),
                actions,
            ),
            state_after=state_after,
            completion_reason=reason,
            changed_paths=changed_paths,
            codex_returncode=codex_returncode,
            extra_fields=_apply_report_fields(diff_base_commit),
            body_lines=[*reports, *_cleanup_warning_lines(warnings)],
            report_path=report_path,
        )
        return report_path

    joined = join_editing_run(
        context, automatic=True, warnings=cleanup_warnings, save_report=save_report
    )
    return replace(joined, primary_report_role="decision apply report")


def _unexpected_change_error(paths: list[str]) -> CmocError:
    """想定外の apply 差分を共通の利用者向け例外へ変換する。"""
    # 想定外差分は本命処理の失敗として扱い、自動 join しない。
    return CmocError(
        "decision apply run に想定外差分があります。",
        ["run report と差分を確認してください。"],
        "\n".join(paths),
    )


def _ensure_agent_did_not_commit(worktree: Path, before_head: str) -> None:
    """本命 apply agent の commit を検出し、処理単位へ混入させない。"""
    # 本来の commit は差分の検査と確定を終えてから cmoc が行う。
    after_head = head_commit(worktree)
    if after_head == before_head:
        return
    try:
        # {{work-root}}/spec/app_spec/sub_command/decision_apply.md
        # agent の変更は cmoc が差分検査後に処理単位として commit するため、agent
        # が先に履歴を進めた場合は本命 call 前の run tree へ戻して error cleanup へ渡す。
        run_git(["reset", "--hard", before_head], worktree)
    except BaseException as reset_error:
        raise CmocError(
            "decision apply agent が commit を作成し、差分を戻せませんでした。",
            ["run worktree の git history と Codex call log を確認してください。"],
            f"before HEAD: {before_head}\nafter HEAD: {after_head}\n"
            f"reset error: {reset_error!r}",
        ) from reset_error
    raise CmocError(
        "decision apply agent が git commit を実行しました。",
        ["agent の commit を取り除いてから decision apply を再実行してください。"],
        f"before HEAD: {before_head}\nafter HEAD: {after_head}",
    )


def _record_error(
    context: EditingRunContext,
    diff_base_commit: str | None,
    codex_returncode: int | None,
    exc: BaseException,
    cleanup_warnings: list[str] | None = None,
    *,
    agent_head: str | None = None,
    reports: list[str] | None = None,
) -> Path:
    """apply run の差分を戻し、error state と fork report を保存する。"""
    # 停止を確認できなければ、run を検査できる状態で残す。
    cleanup_errors = list(cleanup_warnings or [])
    try:
        cleanup_errors.extend(
            stop_tracked_codex_children(context.repo, context.session_id)
        )
    except BaseException as cleanup_error:
        update_primary_report_fields(process_stop="unconfirmed")
        cleanup_errors.append(f"Codex child stop failed: {cleanup_error!r}")
    else:
        # 停止と帰属を確認できた単位に限り、確定済みの直前の HEAD を保って戻す。
        if agent_head is not None:
            try:
                if current_branch(context.run_worktree) != context.run_branch:
                    raise CmocError(
                        "run branch が変更されています。", [], str(context.run_worktree)
                    )
                try:
                    _ensure_agent_did_not_commit(context.run_worktree, agent_head)
                except CmocError as agent_commit_error:
                    cleanup_errors.append(
                        f"agent commit cleanup failed: {agent_commit_error!r}"
                    )
                if head_commit(context.run_worktree) == agent_head:
                    rollback_work_unit(context.run_worktree)
                    update_primary_report_fields(unconfirmed_work_rolled_back=True)
            except BaseException as cleanup_error:
                cleanup_errors.append(f"rollback failed: {cleanup_error!r}")
    state_updated = False
    try:
        set_run_state(context, "error")
        state_updated = True
    except BaseException as state_error:
        cleanup_errors.append(f"state update failed: {state_error!r}")
    if state_updated:
        try:
            update_primary_report_fields(state_after="error")
        except BaseException as report_state_error:
            cleanup_errors.append(
                f"primary report state update failed: {report_state_error!r}"
            )
    # 最終 git inspection が失敗しても error report を保存できるようにする。
    # 根拠: {{work-root}}/spec/app_spec/sub_command/decision_apply.md。
    try:
        changes = tree_changes(context.run_worktree, context.run_fork_commit)
        changed_paths: list[str] | None = flattened_change_paths(changes)
        if agent_head is None or head_commit(context.run_worktree) == agent_head:
            update_primary_report_fields(
                net_paths=sorted({path for change in changes for path in change.paths})
            )
    except BaseException as change_error:
        cleanup_errors.append(f"change inspection failed: {change_error!r}")
        # 検査失敗は空差分ではなく、report に未確定として記録する。
        changed_paths = None
    update_primary_report_fields(
        changed_paths=changed_paths,
        codex_returncode=codex_returncode,
        error=error_detail(exc),
    )
    return write_workload_report(
        context,
        summary=ReportSummary(
            terminal_outcome("error"),
            (
                f"Codex 終了結果: {codex_returncode if codex_returncode is not None else '未確定'}",
                f"確定済みの変更 path: {len(changed_paths) if changed_paths is not None else '未確認'}",
            ),
            (repr(exc), *cleanup_errors),
            join_recovery_actions(context),
        ),
        state_after="error",
        completion_reason="error",
        changed_paths=changed_paths,
        codex_returncode=codex_returncode,
        extra_fields=_apply_report_fields(diff_base_commit),
        body_lines=[
            *(reports or []),
            "## Error",
            fenced_text(error_detail(exc)),
            *_cleanup_warning_lines(cleanup_errors),
        ],
    )


def _cleanup_warning_lines(warnings: list[str]) -> list[str]:
    """fork report 用の cleanup warning section を組み立てる。

    根拠: {{work-root}}/spec/app_spec/sub_command/editing_run.md
    """
    # 警告がないときも明示する。
    return [
        "## Cleanup warnings",
        *([f"- {warning}" for warning in warnings] or ["- none"]),
    ]


def _apply_report_fields(diff_base_commit: str | None) -> dict[str, object]:
    """apply 固有の diff 始点と accepted feedback 参照を返す。"""
    # この invocation の各段階で受理したものを含める。
    observations = accepted_feedback_observations()
    # {{work-root}}/spec/app_spec/sub_command/decision_apply.md
    # 通常 report の保存失敗後に共通 fallback が再試行しても、同じ invocation
    # で受理した observation を失わないよう先に report context へ反映する。
    update_primary_report_fields(
        feedback_observation_count=len(observations),
        feedback_observations=observations,
    )
    return {
        "diff_base_commit": diff_base_commit,
        "feedback_observation_count": len(observations),
        "feedback_observations": observations,
    }
