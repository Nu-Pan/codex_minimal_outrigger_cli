"""Feedback issue の逐次修復から自動 join、publication までを制御する。

根拠: {{work-root}}/spec/app_spec/sub_command/feedback_report.md。
観測の集約と表示は report、永続 artifact の検査は runtime_feedback_run_state に委譲する。
判定根拠の比較は decision に分離し、commit・rollback・finalization の例外境界は
同じ run の状態遷移としてここで一続きに確認できるようにする。
"""

import json
import signal
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, NoReturn

from reference.request_builder.feedback.report.remediate_issue import (
    build_feedback_issue_remediation_request,
)

from cmoc_runtime import (
    CmocError,
    TerminalResult,
    current_branch,
    head_commit,
    load_state_for_branch,
    repo_root,
    require_clean_worktree,
    run_git,
    work_root,
    write_state,
)
from commons.runtime_codex_recovery import (
    check_recovery_interruption,
    install_recovery_interruption,
)
from commons.runtime_feedback_intake import capture_high_watermark
from commons.runtime_feedback_run_state import (
    new_run_identity,
    new_run_record,
    read_run_artifact,
    save_run_artifact,
    selected_remediation_checkpoints,
    validate_remediation_checkpoint,
)
from commons.runtime_feedback_state import (
    ActiveState,
    artifact_reference,
    feedback_writer_lock,
    load_report_cut,
    new_generation_id,
    new_report_cut_id,
    recover_report_cut_checkpoint_references,
    remediation_checkpoint_path,
    validate_feedback_state,
    write_immutable_artifact,
    write_report_cut_manifest,
)
from commons.runtime_feedback_store import (
    canonical_json_bytes,
    rfc3339_now,
    sha256_bytes,
)
from commons.runtime_ids import new_id
from commons.runtime_join import (
    JoinRecoveryError,
    confirm_import,
    report_join_stop,
    rollback_join_preparation,
)
from commons.runtime_logging import current_execution_id, current_subcommand_logger
from commons.runtime_paths import refactor_state_path, reuse_root_queries
from commons.runtime_primary_report import (
    current_primary_report_fields,
    primary_report_finalization_lock,
    update_primary_report_fields,
)
from commons.runtime_primary_report_render import execution_record_markdown
from commons.runtime_refactor import load_refactor_state, sync_refactor_state
from commons.runtime_run import (
    delete_run_process_id,
    run_lifecycle_lock,
    run_process_tracking,
    stop_tracked_codex_children,
)
from commons.runtime_run_join import (
    doctor_preprocess_for_join,
    join_editing_run,
    join_recovery_actions,
    merge_run,
    pending_run_actions,
    validate_run_join,
)
from commons.runtime_run_join_state import (
    join_record,
    load_join_record,
    matches_run,
)
from commons.runtime_run_lifecycle import (
    EditingRunContext,
    GitChange,
    commit_work_unit,
    recover_started_run,
    resolve_active_run,
    rollback_work_unit,
    set_run_state,
    start_editing_run,
    unexpected_agent_paths,
    unexpected_run_paths,
    worktree_change_paths,
)

from . import decision, report
from .submission import Inspection, RemediationCall


def run_feedback_report() -> TerminalResult:
    """事前条件を検査し、同一 run の join 後 recovery または新規修復を行う。"""
    from .recovery import finish_feedback_run, recover_finalization

    # 開始時の両 root だけを共有し、doctor や recovery へ探索結果を持ち越さない。
    with reuse_root_queries():
        repository, session_worktree = repo_root(), work_root()
    context: EditingRunContext | None = None
    manifest: dict[str, Any] | None = None
    manifest_path: Path | None = None
    finalizing = False
    starting = False
    try:
        # doctor の修復を完了してから clean を判定する。
        update_primary_report_fields(feedback_stage="doctor preprocess")
        doctor_preprocess_for_join(rollback_on_interruption=True)
        update_primary_report_fields(feedback_preconditions="not_confirmed")
        branch = current_branch(session_worktree)
        update_primary_report_fields(session_branch=branch)
        if not branch.startswith("cmoc/session/"):
            raise _failure(
                "feedback report は active session branch 上で実行してください。"
            )
        _, _, session = load_state_for_branch(repository, branch)
        if session.session.state != "active":
            raise _failure("feedback report の session は active ではありません。")
        with feedback_writer_lock(repository):
            from commons.runtime_feedback_close_state import require_no_pending_close

            require_no_pending_close(repository)
            update_primary_report_fields(feedback_preconditions="completed")
            recovered = recover_finalization(repository, branch)
            if recovered is not None:
                return recovered
            state = validate_feedback_state(repository)
            existing = load_report_cut(repository)
            if existing is not None:
                manifest, manifest_path = existing
                logger = current_subcommand_logger()
                if logger is not None:
                    targets = manifest["run"]["targets"]
                    logger.event(
                        "feedback_recovery_started",
                        feedback_run_id=manifest["run"]["feedback_run_id"],
                        report_cut_id=manifest["report_cut_id"],
                        report_execution_id=(
                            targets["execution_id"] if targets is not None else None
                        ),
                        report_path=(
                            str(repository / targets["report"])
                            if targets is not None
                            else None
                        ),
                        incomplete_report_path=(
                            str(repository / targets["incomplete_report"])
                            if targets is not None
                            else None
                        ),
                        publication_status=manifest["processing"]["status"],
                    )
                candidate_context, _ = resolve_active_run(
                    {"error", "joinable"}, allow_missing_run_worktree=True
                )
                _validate_context(candidate_context, manifest)
                if manifest["run"]["join_intent"] is None:
                    raise _failure(
                        "未 join の feedback run が残っています。",
                        join_recovery_actions(candidate_context),
                    )
                # 同じ run の wave loop は再開しない。join 成功を証明できる場合だけ再開する。
                context = candidate_context
                finalizing = True
                with (
                    primary_report_finalization_lock(repository, context.session_id),
                    _indivisible_finalization(),
                ):
                    if (
                        state.current is None
                        or state.current["report_cut_id"] != manifest["report_cut_id"]
                    ):
                        require_clean_worktree(session_worktree)
                        _recover_join(context, manifest)
                    result = _publish(context, manifest, manifest_path, state)
                    return finish_feedback_run(context, manifest, result)
            update_primary_report_fields(run_start_preconditions="not_confirmed")
            require_clean_worktree(session_worktree)
            if session.run.state != "ready":
                raise _failure(
                    "active editing run があるため feedback run を開始できません。",
                    pending_run_actions(repository, branch),
                )
            starting = True
            context = start_editing_run("feedback_report")
            _update_context_progress(context, "running")
            manifest = _new_manifest(context, state)
            manifest_path, _ = write_report_cut_manifest(repository, manifest)
            _update_progress(context, manifest, "running")
            with run_process_tracking(repository, context.session_id):
                update_primary_report_fields(feedback_stage="intake wave loop")
                candidates, aggregates = _wave_loop(context, manifest, state)
                stop_tracked_codex_children(repository, context.session_id)
            # 自動 join に必要な doctor の機械更新を seal 前に確定する。
            warnings: list[str] = []
            validate_run_join(context)
            # 封印後の再検査まで終えた場合だけ、取り込み対象の検査を完了とする。
            update_primary_report_fields(join_diff_validation="preliminary")
            check_recovery_interruption()
            with (
                primary_report_finalization_lock(repository, context.session_id),
                _indivisible_finalization(),
            ):
                finalizing = True
                update_primary_report_fields(
                    feedback_stage="seal report cut", join_status="not_run"
                )
                _seal(context, manifest, candidates, aggregates)
                set_run_state(context, "joinable")
                _update_progress(context, manifest, "joinable")
                record = join_record(context)
                # merge 時点にも doctor を実行し、開始時の成功で代用しない。
                update_primary_report_fields(join_preconditions="incomplete")
                doctor_preprocess_for_join()
                update_primary_report_fields(
                    feedback_stage="join preconditions", join_status="started"
                )
                before = head_commit(context.session_worktree)
                save_run_artifact(
                    repository,
                    manifest,
                    "join_intent",
                    {
                        "report_cut_id": manifest["report_cut_id"],
                        "sealed": manifest["run"]["sealed"],
                        "session_head_before": before,
                        "run_head": head_commit(context.run_worktree),
                    },
                )
                with run_lifecycle_lock(repository, context.session_id):
                    _, _, current = load_state_for_branch(
                        repository, context.session_branch
                    )
                    validate_run_join(
                        context, original_run_head=record.original_source_head
                    )
                    update_primary_report_fields(
                        join_preconditions="completed",
                        join_diff_validation="completed",
                        feedback_stage="merge and post-join",
                    )

                    def merged(
                        commit: str | None, resolution: dict[str, object]
                    ) -> None:
                        """post-join より先に merge 成功を durable に確定する。"""
                        assert context is not None
                        assert manifest is not None
                        _record_merge(context, manifest, commit, resolution)

                    merge_run(
                        context,
                        current,
                        warnings,
                        before,
                        on_merged=merged,
                    )
                    update_primary_report_fields(feedback_stage="join verification")
                    _complete_join(context, manifest)
                update_primary_report_fields(feedback_stage="publication")
                result = _publish(context, manifest, manifest_path, state)
                return finish_feedback_run(context, manifest, result)
    except KeyboardInterrupt as interruption:
        if context is None and starting:
            context = recover_started_run("feedback_report")
        if context is not None and (manifest is None or manifest_path is None):
            manifest, manifest_path = _recover_manifest(context)
        if finalizing:
            if context is not None:
                _raise_feedback_error(
                    context,
                    manifest,
                    "feedback の自動 join または publication が中断されました。",
                    [interruption],
                    update_processing=False,
                )
            raise _failure(
                "feedback の自動 join または publication が中断されました。"
            ) from None
        if context is None:
            return report._record_feedback_interruption(manifest, manifest_path)
        return _complete_feedback_interruption(context, manifest, manifest_path)
    except BaseException as exc:
        if context is None and starting:
            context = recover_started_run("feedback_report")
        if context is not None and (manifest is None or manifest_path is None):
            manifest, manifest_path = _recover_manifest(context)
        if context is not None:
            _record_feedback_error(context, manifest, exc)
        logger = current_subcommand_logger()
        if logger is not None:
            logger.event(
                "feedback_remediation_failed", error=repr(exc), finalizing=finalizing
            )
        raise


def _new_manifest(context: EditingRunContext, state: ActiveState) -> dict[str, Any]:
    """可変な run 進行記録を作り、report cut は wave 終了後まで作らない。"""
    return {
        "schema_version": 1,
        "report_cut_id": new_report_cut_id(),
        "cut_at": rfc3339_now(),
        "inputs": {
            "observations": [],
            "current": report._active_state_input(context.repo, state),
            "references": [],
            "versions": report._processing_versions(),
        },
        "processing": {
            "status": "ready",
            "normalization_checkpoints": [],
            "remediation_checkpoints": [],
            "failure": None,
        },
        "publication": None,
        "run": new_run_record(context),
    }


def _wave_loop(
    context: EditingRunContext, manifest: dict[str, Any], state: ActiveState
) -> tuple[dict[str, Any], dict[str, Any]]:
    """新規 issue と根拠が変化した全分類の結果を、最終状態に収束するまで処理する。"""
    candidates: dict[str, Any] | None = None
    aggregates: dict[str, Any] | None = None
    prepared = False
    while True:
        after = manifest["run"]["high_watermark"]
        # 未定義 artifact と invalid input を publication 前に拒否する。
        report._pending_observations(context.repo)
        watermark, entries = capture_high_watermark(context.repo, after)
        inputs = manifest["inputs"]
        delta = {**manifest, "inputs": {**inputs, "observations": entries}}
        observations = report._read_cut_observations(context.repo, delta)
        captured_at = rfc3339_now()
        references = report._capture_report_cut_references(
            context.repo,
            observations,
            state.issues if candidates is None else {},
        )
        intake_number = len(manifest["run"]["waves"]) + 1
        for reference in references:
            reference["reference_id"] += f":intake{intake_number}"
        # Persist the captured inputs before any normalization checkpoint can be
        # written, but keep the durable boundary at the previous value until
        # the corresponding immutable wave has been published below.  A stop
        # between these two writes must be replayable from the same receipt
        # range rather than looking consumed merely because the manifest was
        # updated first.
        observation_by_key = {
            (
                str(item["observation_id"]),
                str(item["path"]),
                str(item["sha256"]),
            ): item
            for item in inputs["observations"]
            if isinstance(item, dict)
        }
        observation_by_key.update(
            {
                (
                    str(item["observation_id"]),
                    str(item["path"]),
                    str(item["sha256"]),
                ): item
                for item in entries
            }
        )
        inputs["observations"] = sorted(
            observation_by_key.values(),
            key=lambda item: (item["observation_id"], item["path"]),
        )
        references_by_id = {
            str(item["reference_id"]): item
            for item in inputs["references"]
            if isinstance(item, dict)
        }
        references_by_id.update(
            {str(item["reference_id"]): item for item in references}
        )
        inputs["references"] = sorted(
            references_by_id.values(), key=lambda item: item["reference_id"]
        )
        write_report_cut_manifest(context.repo, manifest)
        candidates, aggregates = report._build_candidates(
            context.repo,
            context.run_worktree,
            manifest,
            observations,
            state,
            previous_candidates=candidates,
            previous_aggregates=aggregates,
            observed_at=captured_at,
        )
        # 候補がない反復では照合する判定根拠がない。次の intake では改めて判断する。
        files = decision.worktree_inputs(context.run_worktree) if candidates else {}
        pending = {}
        for identity, candidate in sorted(candidates.items()):
            history = decision.issue_history(
                context.repo, manifest, identity, latest_only=True
            )
            current = decision.decision_state(files, candidate)
            if history and decision.basis_is_valid(
                history[-1][1]["audit"]["decision_basis"], current
            ):
                continue
            # 有効性の照合には最新だけで足りる。再確認の循環検出には全履歴を渡す。
            if history:
                history = decision.issue_history(context.repo, manifest, identity)
            pending[identity] = {
                **candidate,
                "decision_state_sha256": decision.state_hash(current),
                "reconfirmation": decision.reconfirmation(history, current),
            }
        if manifest["run"]["waves"] and not pending:
            if not prepared:
                doctor_preprocess_for_join(rollback_on_interruption=True)
                validate_run_join(context)
                prepared = True
                # 機械更新と、その間の intake を最終境界の検査へ含める。
                continue
            return candidates, aggregates
        prepared = False
        sequence = len(manifest["run"]["waves"]) + 1
        wave = {
            "sequence": sequence,
            "after": after,
            "high_watermark": watermark,
            "inputs": {
                "observations": entries,
                "current": inputs["current"] if sequence == 1 else None,
                "versions": inputs["versions"],
                "captured_at": captured_at,
                "reporter_compatibility": "v1-raw-to-v2-view",
                "decision_files": files,
            },
            "candidates": pending,
        }
        wave_path = (
            context.repo
            / ".cmoc/gu/feedback/work"
            / manifest["report_cut_id"]
            / "wave"
            / str(sequence)
            / "input.json"
        )
        wave_reference = write_immutable_artifact(context.repo, wave_path, wave)
        manifest["run"]["waves"].append(wave_reference)
        # The wave file is durable before its high-watermark is published in
        # the manifest.  Recovery can therefore never observe a consumed
        # receipt range without the immutable input that owns it.
        manifest["run"]["high_watermark"] = watermark
        write_report_cut_manifest(context.repo, manifest)
        for identity, candidate in pending.items():
            _remediate_issue(context, manifest, wave_reference, candidate, observations)
        # run_codex_exec は各 call の reporter を close/drain してから戻る。
        # 次の capture は、全 call の終了後に collector と同じ lock を取得する。
        _update_progress(context, manifest, "running")


def _inspect_issue(
    context: EditingRunContext,
    before: str,
    candidate: dict[str, Any],
    synchronized: bool,
) -> Inspection:
    """照会から確定まで、開始 HEAD と同じ基準で全差分を分類する。"""
    # HEAD や index の差し替えを、差分がなくなったものとして扱わない。
    root = context.run_worktree
    if head_commit(root) != before or current_branch(root) != context.run_branch:
        raise _failure("feedback issue の HEAD または branch に想定外差分があります。")
    staged = run_git(["diff", "--cached", "--quiet"], root, check=False)
    if staged.returncode not in (0, 1):
        raise _failure(
            "feedback issue の index を確認できません。", detail=staged.stderr
        )
    paths = worktree_change_paths(root, include_rename_sources=True)
    unit = replace(context, run_fork_commit=before)
    if synchronized:
        unexpected = unexpected_run_paths(
            unit, [GitChange("M", (name,)) for name in paths]
        )
        managed = refactor_state_path(root).relative_to(root).as_posix()
        paths = [name for name in paths if name != managed]
    else:
        unexpected = unexpected_agent_paths(unit, paths)
    changed = sorted(set(paths) - set(unexpected))
    if staged.returncode:
        unexpected.append("Git index")

    # 禁止対象の本文を読まず、変更元と変更先をそれぞれ検査する。
    if unexpected:
        return Inspection(changed, unexpected, {}, {})
    state = decision.decision_state(decision.worktree_inputs(root), candidate)
    modes = {
        name: (root / name).lstat().st_mode
        for name in changed
        if name in state["files"]
    }
    return Inspection(changed, [], state, modes)


def _remediate_issue(
    context: EditingRunContext,
    manifest: dict[str, Any],
    wave: dict[str, Any],
    candidate: dict[str, Any],
    observations: dict[str, dict[str, Any]],
) -> None:
    """issue 1 件を commit と正式 checkpoint まで確定し、未確定単位を rollback する。"""
    # 同じ wave の先行修正を含む開始状態を、全試行の差分の起点にする。
    identity = candidate["candidate_id"]
    before = head_commit(context.run_worktree)
    require_clean_worktree(context.run_worktree)
    history = decision.issue_history(context.repo, manifest, identity)
    current = decision.decision_state(
        decision.worktree_inputs(context.run_worktree), candidate
    )
    if history and decision.basis_is_valid(
        history[-1][1]["audit"]["decision_basis"], current
    ):
        return
    recheck = decision.reconfirmation(history, current)
    payload = report._remediation_candidate_payload(candidate)
    payload["issue_id"] = payload.pop("candidate_id")
    payload["decision_state_sha256"] = decision.state_hash(current)
    payload["reconfirmation"] = recheck
    previous_evidence = (
        set(history[-1][1]["input"]["issue"]["decision_evidence"]) if history else set()
    )
    additional_sources = {
        observation_id
        for digest, observation_id in candidate.get(
            "decision_evidence_sources", {}
        ).items()
        if digest not in previous_evidence
    }
    # 表示枠を超えた追加根拠も、agent が raw の保存先を読まずに確認できるようにする。
    payload["evidence_observations"] = [
        {**reference, **report.remediation_evidence(observation)}
        for reference in manifest["inputs"]["observations"]
        if reference["observation_id"] in additional_sources
        and (observation := observations.get(reference["observation_id"])) is not None
    ]
    call = RemediationCall(
        context.run_worktree,
        payload,
        lambda synchronized: _inspect_issue(context, before, candidate, synchronized),
    )
    checkpoint_saved = False
    stage = "call"
    logger = current_subcommand_logger()
    try:
        # 最終回答は実行記録にだけ残す。判定の正本は受付終了後の提出である。
        parameter = build_feedback_issue_remediation_request(context.run_worktree)
        result = report.run_codex_exec(
            parameter,
            root=context.repo,
            purpose=f"feedback issue remediation ({identity})",
            remediation=call,
        )
        stop_tracked_codex_children(context.repo, context.session_id)
        call_log = result.call_log_path
        record = json.loads(call_log.read_bytes())
        if result.returncode != 0 or record.get("outcome") != "succeeded":
            raise _failure("feedback remediation call の成功を確認できません。")
        stage = "submission"
        accepted = call.accepted
        if accepted is None:
            reason = (
                "検査のみで未提出です。"
                if call.has_validated_proposal
                else "未提出です。"
            )
            raise _failure(f"feedback 修正用 MCP で{reason}")
        value = accepted.value
        if accepted.kind == "failure":
            stage = "reported_failure"
            raise _failure(
                "feedback issue の作業を完了できませんでした。",
                detail=json.dumps(value["result"], ensure_ascii=False),
            )
        # 受付後の変更を検出してから、機械更新を別に同期する。
        stage = "verification"
        call.check(value, accepted.inspection_hash)
        actual = sorted(value["result"]["changed_paths"])
        if actual:
            managed = sync_refactor_state(context.run_worktree)
            stop_tracked_codex_children(context.repo, context.session_id)
            if load_refactor_state(context.run_worktree) != managed:
                raise _failure("同期後の refactor state が一致しません。")
        stage = "confirmation"
        basis, confirmed_hash = call.check(
            value, accepted.inspection_hash, synchronized=bool(actual)
        )
        stage = "commit"
        commit = (
            commit_work_unit(
                context.run_worktree, f"cmoc feedback remediation {identity}"
            )
            if actual
            else None
        )
        after = commit or before
        require_clean_worktree(context.run_worktree)
        if actual and (
            not commit
            or decision.worktree_inputs(context.run_worktree) != basis["state"]["files"]
        ):
            raise _failure("確定した差分が検査した内容と一致しません。")
        stage = "checkpoint"
        input_value = {
            "issue": payload,
            "case_id": candidate.get("case_id"),
            "wave": wave,
            "before_commit": before,
            "decision_state": current,
        }
        checkpoint = {
            "schema_version": 1,
            "kind": "remediation",
            "report_cut_id": manifest["report_cut_id"],
            "candidate_id": identity,
            "input": input_value,
            "input_sha256": sha256_bytes(canonical_json_bytes(input_value)),
            "builder_sha256": manifest["inputs"]["versions"]["remediation_builder"],
            "schema_sha256": manifest["inputs"]["versions"]["remediation_schema"],
            "proposal": value,
            "output_sha256": sha256_bytes(canonical_json_bytes(value)),
            "audit": {
                "agent_call_id": record["agent_call_id"],
                "submission": accepted.receipt(),
                "inspection_hashes": {
                    "validation": accepted.inspection_hash,
                    "submission": call.submitted_hash,
                    "confirmation": confirmed_hash,
                },
                "decision_basis": basis,
                "wave": wave,
                "before_commit": before,
                "after_commit": after,
                "commit": commit,
                "changed_paths": actual,
                "diff_sha256": _diff_hash(context.run_worktree, before, after),
                "call_log": artifact_reference(context.repo, call_log),
                "mechanical_checks": {
                    "changed_paths": True,
                    "allowed_paths": True,
                    "verification": True,
                },
            },
        }
        path = remediation_checkpoint_path(
            context.repo,
            manifest["report_cut_id"],
            f"{identity}.{int(Path(wave['path']).parent.name):08d}",
        )
        validate_remediation_checkpoint(checkpoint, path)
        reference = write_immutable_artifact(context.repo, path, checkpoint)
        checkpoint_saved = True
        logger = current_subcommand_logger()
        if logger is not None:
            logger.event(
                "feedback_issue_committed",
                issue_id=identity,
                result=value["result"],
                audit=checkpoint["audit"],
            )
        report._record_checkpoint(
            context.repo,
            manifest,
            "remediation_checkpoints",
            "candidate_id",
            identity,
            reference,
        )
    except BaseException as exc:
        cleanup_errors: list[str] = []
        if not checkpoint_saved:
            rollback_succeeded = False
            try:
                stop_tracked_codex_children(context.repo, context.session_id)
            except BaseException as cleanup_error:
                cleanup_errors.append(f"Codex child stop failed: {cleanup_error!r}")
            try:
                if (
                    cleanup_errors
                    or current_branch(context.run_worktree) != context.run_branch
                ):
                    raise _failure(
                        "書き込み元の停止と run branch の帰属を確認できません。"
                    )
                # checkpoint が durable になる前の commit は未確定なので、
                # 処理単位の開始 HEAD まで戻す。
                run_git(["reset", "--hard", before], context.run_worktree)
                run_git(["clean", "-fd"], context.run_worktree)
                require_clean_worktree(context.run_worktree)
                rollback_succeeded = True
            except BaseException as cleanup_error:
                cleanup_errors.append(f"rollback failed: {cleanup_error!r}")
            if rollback_succeeded:
                try:
                    update_primary_report_fields(
                        rollback={"issue_id": identity, "commit": before}
                    )
                except BaseException as report_error:
                    cleanup_errors.append(
                        f"rollback report update failed: {report_error!r}"
                    )
        # 作業失敗の提出後に CLI も失敗した場合は、両方の診断を残す。
        failure = call.accepted is not None and call.accepted.kind == "failure"
        if logger is not None:
            if failure and call.accepted is not None:
                logger.event(
                    "feedback_issue_failed", result=call.accepted.value["result"]
                )
            if stage != "reported_failure" and not isinstance(exc, KeyboardInterrupt):
                logger.event(
                    "feedback_issue_processing_failed",
                    issue_id=identity,
                    stage=stage,
                    error=str(exc),
                )
        if cleanup_errors:
            raise _failure(
                "feedback issue 処理単位の cleanup に失敗しました。",
                ["run state と Codex child process を確認してください。"],
                "\n".join(cleanup_errors),
            )
        if isinstance(exc, KeyboardInterrupt) and failure:
            raise _failure("feedback issue の作業失敗が報告されました。") from exc
        if isinstance(exc, ValueError):
            raise _failure(
                f"feedback issue の{stage}で照合に失敗しました。{exc}"
            ) from exc
        raise
    finally:
        if logger is not None:
            logger.event(
                "feedback_issue_submission",
                issue_id=identity,
                recheck=bool(recheck or payload.get("previous_verification")),
                submission=call.accepted.receipt() if call.accepted else None,
                submitted_result=call.accepted.value["result"]
                if call.accepted
                and not checkpoint_saved
                and call.accepted.kind != "failure"
                else None,
                confirmed=checkpoint_saved,
            )


def _diff_hash(worktree: Path, before: str, after: str) -> str:
    """commit 間の binary を含む net 差分を監査用 hash にする。"""
    # commit なしの checkpoint は同じ tree 同士なので Git の起動を要しない。
    if before == after:
        return sha256_bytes(b"")
    return sha256_bytes(
        run_git(
            ["diff", "--binary", "--no-ext-diff", before, after], worktree
        ).stdout.encode("utf-8")
    )


def _seal(
    context: EditingRunContext,
    manifest: dict[str, Any],
    candidates: dict[str, Any],
    aggregates: dict[str, Any],
) -> None:
    """wave loop の自然完了後に publication 入力と merge 対象を一度だけ封印する。"""
    selected = selected_remediation_checkpoints(manifest)
    files = decision.worktree_inputs(context.run_worktree)
    checkpoints = _validate_selected_basis(context, selected, candidates, files)
    statuses = {
        checkpoint["candidate_id"]: checkpoint["proposal"]["result"]["status"]
        for checkpoint in checkpoints.values()
    }
    owner_execution_id = current_execution_id(context.repo)
    case_ids = {
        identity: candidate.get("case_id")
        or (
            new_id(context.repo, "fbc")
            if statuses[identity] in {"human_required", "inconclusive"}
            else None
        )
        for identity, candidate in sorted(candidates.items())
    }
    manifest["run"]["targets"] = {
        "generated_at": rfc3339_now(),
        "generation_id": new_generation_id(context.repo),
        "case_ids": case_ids,
        "execution_id": owner_execution_id,
        "report": report._new_report_path(context.repo, execution_id=owner_execution_id)
        .relative_to(context.repo)
        .as_posix(),
        "incomplete_report": report._new_report_path(
            context.repo, execution_id=owner_execution_id, incomplete=True
        )
        .relative_to(context.repo)
        .as_posix(),
    }
    save_run_artifact(
        context.repo,
        manifest,
        "sealed",
        {
            "report_cut_id": manifest["report_cut_id"],
            "inputs": manifest["inputs"],
            "waves": manifest["run"]["waves"],
            "high_watermark": manifest["run"]["high_watermark"],
            "targets": manifest["run"]["targets"],
            "checkpoints": manifest["processing"]["remediation_checkpoints"],
            "selected_checkpoints": selected,
            "decision_inputs_sha256": decision.state_hash(files),
            "candidates": candidates,
            "machine_aggregates": aggregates,
            "run_head": head_commit(context.run_worktree),
            "session_head_before": head_commit(context.session_worktree),
        },
    )


def _record_merge(
    context: EditingRunContext,
    manifest: dict[str, Any],
    commit: str | None,
    resolution: dict[str, object] | None = None,
) -> None:
    """merge/no-op 成功を seal と結び付け、publication failure で巻き戻さない。"""
    record = join_record(context)
    recorded_resolution = dict(
        resolution or {"agent_status": "not_needed", "initial_conflicts": []}
    )
    call_log = recorded_resolution.get("call_log")
    if isinstance(call_log, str):
        recorded_resolution["call_log"] = artifact_reference(
            context.repo, Path(call_log)
        )
    save_run_artifact(
        context.repo,
        manifest,
        "merged",
        {
            "report_cut_id": manifest["report_cut_id"],
            "sealed": manifest["run"]["sealed"],
            "run_join_commit": commit,
            "session_commit": record.target_commit,
            "session_tree": record.target_tree,
            "prepared_run_head": record.prepared_head,
            "baseline_session_head": record.target_head,
            "resolution": recorded_resolution,
        },
    )


def _complete_join(context: EditingRunContext, manifest: dict[str, Any]) -> None:
    """最終 session tree に対する commit 到達可能性と path/hash を確認する。"""
    seal = read_run_artifact(context.repo, manifest["run"]["sealed"])
    record = load_join_record(context.repo, context.session_id)
    if (
        record is None
        or not matches_run(record, context)
        or not confirm_import(record)
        or record.prepared_head is None
    ):
        raise _failure("feedback run の準備・取り込み記録を確認できません。")
    if record.original_source_head != seal["run_head"]:
        raise _failure("封印時の成果と join の元の成果が一致しません。")
    # 共通の取り込み確認で準備済み run と session commit の tree 全体を照合済み。
    # 同じ immutable commit の tree ID・path 差分をここで再照会しない。
    if context.run_worktree.exists():
        require_clean_worktree(context.run_worktree)
        if head_commit(context.run_worktree) != record.prepared_head:
            raise _failure("feedback run の準備完了成果が変更されています。")
    require_clean_worktree(context.session_worktree)
    if not _is_ancestor(context, record.prepared_head):
        raise _failure("feedback run HEAD が join 後 session tree から到達できません。")
    # 到達可能性はこの join 検証内で commit ごとに共有し、再実行時は取り直す。
    reachable_commits = {record.prepared_head}
    if seal["run_head"] not in reachable_commits:
        if not _is_ancestor(context, seal["run_head"]):
            raise _failure("封印時 run HEAD が session から到達できません。")
        reachable_commits.add(seal["run_head"])
    merged_reference = manifest["run"]["merged"]
    merged = (
        read_run_artifact(context.repo, merged_reference)
        if merged_reference is not None
        else {"resolution": {"agent_status": "not_needed"}}
    )
    paths: set[str] = set()
    for reference in manifest["processing"]["remediation_checkpoints"]:
        # 過去の結果と commit の整合性を検査し、現在の判定有効性は公開時に照合する。
        checkpoint = read_run_artifact(
            context.repo, {key: reference[key] for key in ("path", "sha256")}
        )
        validate_remediation_checkpoint(checkpoint, context.repo / reference["path"])
        audit = checkpoint["audit"]
        if audit["wave"] not in manifest["run"]["waves"]:
            raise _failure("feedback issue checkpoint の wave が一致しません。")
        call_log = audit["call_log"]
        if not isinstance(call_log, dict) or not isinstance(call_log.get("path"), str):
            raise _failure("feedback issue の call log reference が不正です。")
        call_path = context.repo / call_log["path"]
        if (
            not call_path.resolve().is_relative_to(context.repo / ".cmoc/gu/log")
            or artifact_reference(context.repo, call_path) != call_log
        ):
            raise _failure("feedback issue の call log hash が一致しません。")
        call_record = json.loads(call_path.read_bytes())
        if (
            call_record.get("agent_call_id") != audit["agent_call_id"]
            or call_record.get("outcome") != "succeeded"
        ):
            raise _failure("feedback issue の成功試行が一致しません。")
        reachable = audit["after_commit"] in reachable_commits or _is_ancestor(
            context, audit["after_commit"]
        )
        if (
            not reachable
            or _diff_hash(
                context.session_worktree, audit["before_commit"], audit["after_commit"]
            )
            != audit["diff_sha256"]
        ):
            raise _failure(
                "feedback issue commit または net 差分 hash を確認できません。"
            )
        reachable_commits.add(audit["after_commit"])
        paths.update(audit["changed_paths"])
    if merged_reference is None:
        raise _failure("feedback run の自動 join を確認できません。")
    completion = {
        "report_cut_id": manifest["report_cut_id"],
        "sealed": manifest["run"]["sealed"],
        "session_commit": record.target_commit,
        "session_tree": record.target_tree,
        "run_head": record.prepared_head,
        "sealed_run_head": seal["run_head"],
        "baseline_session_head": record.target_head,
        "decision_inputs_sha256": seal["decision_inputs_sha256"],
        "checked_paths": sorted(paths),
        "merged": manifest["run"]["merged"],
        "merge_adjustment": merged["resolution"],
        "checks": {
            "reachability": True,
            "paths": True,
            "clean": True,
        },
    }
    if manifest["run"]["completion"] is None:
        save_run_artifact(context.repo, manifest, "completion", completion)
    elif read_run_artifact(context.repo, manifest["run"]["completion"]) != completion:
        raise _failure("feedback join の確定済み検査結果と現在 tree が一致しません。")
    if manifest["run"]["execution_record"] is None:
        logger = current_subcommand_logger()
        original_log = context.repo / manifest["run"]["invocation_log"]
        inherited = logger is None or original_log != logger.path
        saved_events = (
            tuple(json.loads(line) for line in original_log.read_text().splitlines())
            if inherited
            else ()
        )
        manifest["run"]["execution_record"] = execution_record_markdown(
            None if inherited else logger,
            saved_events=saved_events,
            execution_id=manifest["run"]["targets"]["execution_id"],
            subcommand_log_path=original_log,
        )
        write_report_cut_manifest(context.repo, manifest)


def _is_ancestor(context: EditingRunContext, commit: str) -> bool:
    """commit の session branch からの到達可能性を Git で検査する。"""
    return (
        run_git(
            ["merge-base", "--is-ancestor", commit, context.session_branch],
            context.repo,
            check=False,
        ).returncode
        == 0
    )


def _validate_selected_basis(
    context: EditingRunContext,
    references: list[dict[str, Any]],
    candidates: dict[str, Any],
    files: dict[str, str],
) -> dict[tuple[str, str], dict[str, Any]]:
    """採用結果の根拠を照合し、path・hash ごとに検証済み checkpoint を返す。"""
    if {item["candidate_id"] for item in references} != set(candidates):
        raise _failure("feedback report cut に未処理の issue があります。")
    checkpoints = {}
    for reference in references:
        checkpoint = read_run_artifact(
            context.repo, {key: reference[key] for key in ("path", "sha256")}
        )
        validate_remediation_checkpoint(checkpoint, context.repo / reference["path"])
        current = decision.decision_state(files, candidates[reference["candidate_id"]])
        if not decision.basis_is_valid(checkpoint["audit"]["decision_basis"], current):
            raise _failure(
                "feedback の採用結果の判定根拠が現在状態に対して有効ではありません。",
                detail=reference["candidate_id"],
            )
        checkpoints[reference["path"], reference["sha256"]] = checkpoint
    return checkpoints


def _recover_join(context: EditingRunContext, manifest: dict[str, Any]) -> None:
    """取り込み済み記録を照合し、同期・merge・call を繰り返さず検証する。"""
    record = load_join_record(context.repo, context.session_id)
    if (
        record is None
        or not matches_run(record, context)
        or record.context.state_before != "ready"
        or not confirm_import(record)
    ):
        raise _failure(
            "feedback run の自動 join 成功を一意に確認できません。",
            join_recovery_actions(context),
        )
    update_primary_report_fields(**record.report_fields(), join_recovery="post_join")
    if manifest["run"]["merged"] is None:
        _record_merge(context, manifest, record.join_commit, record.resolution)
    _complete_join(context, manifest)


def _publish(
    context: EditingRunContext,
    manifest: dict[str, Any],
    manifest_path: Path,
    state: ActiveState,
) -> TerminalResult:
    """現在入力に有効な結果だけを公開し、変化した cut は次回の再確認へ回す。"""
    # publication 成立後の recovery は過去の判定を覆さず、確定済み公開を扱う。
    if (
        state.current is not None
        and state.current["report_cut_id"] == manifest["report_cut_id"]
    ):
        return report._resume_publication(context.repo, manifest, manifest_path)
    seal = read_run_artifact(context.repo, manifest["run"]["sealed"])
    if manifest["processing"]["status"] == "recheck_pending":
        return report._recheck_pending_result(sorted(seal["candidates"]))
    files = decision.worktree_inputs(context.session_worktree)
    verdicts = {}
    recheck_pending = False
    for reference in seal["selected_checkpoints"]:
        checkpoint = read_run_artifact(
            context.repo, {key: reference[key] for key in ("path", "sha256")}
        )
        current = decision.decision_state(
            files, seal["candidates"][reference["candidate_id"]]
        )
        if not decision.basis_is_valid(checkpoint["audit"]["decision_basis"], current):
            recheck_pending = True
        verdicts[reference["candidate_id"]] = {
            **checkpoint["proposal"]["result"],
            "decision_basis": decision.compact_basis(
                checkpoint["audit"]["decision_basis"]
            ),
        }
    if set(verdicts) != set(seal["candidates"]):
        raise _failure("feedback report cut に未処理の issue があります。")
    if recheck_pending:
        # 公開は cut 単位。入力を消費せず全候補を再確認し、選択した保留は再開時も維持する。
        report._set_processing_state(context.repo, manifest, "recheck_pending", None)
        return report._recheck_pending_result(sorted(verdicts))
    if manifest["processing"]["status"] == "publication_ready":
        return report._resume_publication(context.repo, manifest, manifest_path)
    return report._publish_report(
        context.repo,
        context.session_worktree,
        manifest,
        manifest_path,
        seal["candidates"],
        seal["machine_aggregates"],
        verdicts,
        state,
    )


def _validate_context(context: EditingRunContext, manifest: dict[str, Any]) -> None:
    """別 run の成果物を recovery へ流用しない。"""
    identity = manifest["run"]["identity"]
    expected = new_run_identity(context)
    if any(
        identity[key] != value
        for key, value in expected.items()
        if key != "state_before"
    ):
        raise _failure("feedback manifest と active run identity が一致しません。")


def _update_context_progress(context: EditingRunContext, state: str) -> None:
    """manifest 作成前でも invocation report の run identity を確定する。"""
    update_primary_report_fields(
        session_branch=context.session_branch,
        run_kind=context.kind,
        run_branch=context.run_branch,
        run_fork_commit=context.run_fork_commit,
        run_worktree=context.run_worktree,
        state_before=context.state_before,
        state_after=state,
    )


def _recover_manifest(
    context: EditingRunContext,
) -> tuple[dict[str, Any] | None, Path | None]:
    """atomic write 後に context へ返らなかった manifest を同じ run から回収する。"""
    try:
        existing = load_report_cut(context.repo)
    except BaseException:
        return None, None
    if existing is None:
        return None, None
    manifest, manifest_path = existing
    try:
        _validate_context(context, manifest)
    except BaseException:
        return None, None
    return manifest, manifest_path


def _complete_feedback_interruption(
    context: EditingRunContext,
    manifest: dict[str, Any] | None,
    manifest_path: Path | None,
) -> TerminalResult:
    """中断された run を rollback、joinable、invocation report の順に確定する。"""
    cleanup_errors: list[str] = []
    try:
        stop_tracked_codex_children(context.repo, context.session_id)
    except BaseException as cleanup_error:
        cleanup_errors.append(f"Codex child stop failed: {cleanup_error!r}")
    if not cleanup_errors:
        try:
            # issue commit は HEAD に残し、未確定の working tree だけを戻す。
            rollback_work_unit(context.run_worktree)
            require_clean_worktree(context.run_worktree)
        except BaseException as cleanup_error:
            cleanup_errors.append(f"rollback failed: {cleanup_error!r}")
    if cleanup_errors:
        _raise_feedback_error(
            context,
            manifest,
            "feedback の中断処理に失敗しました。",
            cleanup_errors,
        )

    if manifest is not None and manifest_path is not None:
        try:
            # checkpoint file の write と manifest reference の write の間で止まっても、
            # durable な正式結果を report から取り落とさない。
            recover_report_cut_checkpoint_references(
                context.repo, manifest, manifest_path
            )
            report._set_processing_state(context.repo, manifest, "interrupted", None)
        except BaseException as manifest_error:
            _raise_feedback_error(
                context,
                manifest,
                "feedback の中断処理に失敗しました。",
                [f"interruption manifest update failed: {manifest_error!r}"],
            )
        try:
            _update_progress(context, manifest, "running")
        except BaseException as progress_error:
            _raise_feedback_error(
                context,
                manifest,
                "feedback の中断処理に失敗しました。",
                [f"interruption report state failed: {progress_error!r}"],
            )
    else:
        try:
            _update_context_progress(context, "running")
        except BaseException as progress_error:
            _raise_feedback_error(
                context,
                manifest,
                "feedback の中断処理に失敗しました。",
                [f"interruption report state failed: {progress_error!r}"],
            )

    # 本命処理への停止要求とは別に、join の finalization を開始する。
    def save_report(
        state_after: str, terminal: report.TerminalClassification, warnings: list[str]
    ) -> Path:
        update_primary_report_fields(
            state_after=state_after, publication_established=False
        )
        return report.save_feedback_invocation_report(
            context.repo, terminal, TerminalResult(warnings=tuple(warnings))
        )

    restore_interruption = install_recovery_interruption()
    try:
        with _indivisible_finalization():
            joined = join_editing_run(
                context,
                automatic=True,
                save_report=save_report,
                classification="user_interruption",
            )
    finally:
        restore_interruption()
    report._record_feedback_interruption(manifest, manifest_path)
    return replace(
        joined,
        primary_report_role="feedback invocation report",
        completion_reason="user_interruption",
        next_actions=(
            "保持した観測と active record は、次の新しい `cmoc feedback report` で再確認してください。",
        ),
    )


def _record_feedback_error(
    context: EditingRunContext,
    manifest: dict[str, Any] | None,
    error: BaseException,
) -> None:
    """通常の failure でも run error と invocation report の進捗を保持する。"""
    # 復旧の失敗でも error 遷移と外側の report 保存を続ける。
    if isinstance(error, JoinRecoveryError):
        report_join_stop(error, context.run_worktree, context.session_worktree)
    try:
        record = load_join_record(context.repo, context.session_id)
        if record is not None and matches_run(record, context):
            if not isinstance(error, JoinRecoveryError):
                rollback_join_preparation(record)
            update_primary_report_fields(**record.report_fields())
    except Exception as exc:
        report_join_stop(exc, context.run_worktree, context.session_worktree)
    _set_feedback_error_state(context, manifest, error, update_processing=True)


def _raise_feedback_error(
    context: EditingRunContext,
    manifest: dict[str, Any] | None,
    summary: str,
    errors: Sequence[BaseException | str],
    *,
    update_processing: bool = True,
) -> NoReturn:
    """中断後の cleanup failure を正常な user interruption へ変換しない。"""
    _set_feedback_error_state(
        context,
        manifest,
        errors[-1] if errors and isinstance(errors[-1], BaseException) else None,
        update_processing=update_processing,
    )
    logger = current_subcommand_logger()
    detail_values = [
        value if isinstance(value, str) else repr(value) for value in errors
    ]
    if logger is not None:
        try:
            logger.event(
                "feedback_remediation_failed",
                error=summary,
                cleanup_errors=detail_values,
            )
        except BaseException:
            pass
    cause = next(
        (value for value in reversed(errors) if isinstance(value, BaseException)),
        None,
    )
    failure = _failure(
        summary,
        ["invocation report と run state を確認してください。"],
        "\n".join(detail_values),
    )
    if cause is None:
        raise failure from None
    raise failure from cause


def _set_feedback_error_state(
    context: EditingRunContext,
    manifest: dict[str, Any] | None,
    error: BaseException | None,
    *,
    update_processing: bool,
) -> None:
    """error state/report を best effort で確定し、元の failure を隠さない。"""
    failures: list[str] = []
    try:
        _set_error(context)
    except BaseException as state_error:
        failures.append(f"error state update failed: {state_error!r}")
    if (
        manifest is not None
        and update_processing
        and manifest.get("publication") is None
        and manifest["processing"]["status"] != "recheck_pending"
    ):
        try:
            report._set_processing_state(
                context.repo,
                manifest,
                "failed",
                (
                    repr(error)
                    if error is not None
                    else "feedback interruption cleanup failed"
                ),
            )
        except BaseException as manifest_error:
            failures.append(f"error manifest update failed: {manifest_error!r}")
    try:
        _update_context_progress(context, "error")
        if manifest is not None:
            _update_progress(context, manifest, "error")
        current = validate_feedback_state(context.repo)
        established = (
            manifest is not None
            and current.current is not None
            and current.current["report_cut_id"] == manifest["report_cut_id"]
        )
        update_primary_report_fields(
            last_confirmed_generation=current.current,
            current_cases=current.issues if established else None,
            publication_report=str(context.repo / current.current["report_path"])
            if established and current.current
            else None,
            publication_established=established,
            failure_stage=current_primary_report_fields().get("feedback_stage"),
        )
        update_primary_report_fields(
            recovery_next_actions=join_recovery_actions(context)
        )
        logger = current_subcommand_logger()
        if logger is not None:
            logger.event(
                "feedback_state_retained",
                current=current.current,
                publication_established=established,
                result=current.current["result"] if current.current else None,
            )
    except BaseException as progress_error:
        failures.append(f"error report progress failed: {progress_error!r}")
    if failures:
        logger = current_subcommand_logger()
        if logger is not None:
            try:
                logger.event("feedback_error_cleanup_failed", errors=failures)
            except BaseException:
                pass


def _set_error(context: EditingRunContext) -> None:
    """同一 active run だけを error にし、確定済み merge と資源を保持する。"""
    with run_lifecycle_lock(context.repo, context.session_id):
        _, _, state = load_state_for_branch(context.repo, context.session_branch)
        if state.run.branch == context.run_branch:
            state.run.state = "error"
            write_state(context.state_path, state)
            if not current_primary_report_fields().get("recovery_error"):
                delete_run_process_id(context.repo, context.session_id)


def _update_progress(
    context: EditingRunContext, manifest: dict[str, Any], state: str
) -> None:
    """中断・エラー時に必要な確定情報を invocation report に残す。"""
    report._update_feedback_progress_fields(manifest)
    update_primary_report_fields(
        report_cut_id=manifest["report_cut_id"],
        report_cut_at=manifest["cut_at"],
        run_kind=context.kind,
        run_branch=context.run_branch,
        run_fork_commit=context.run_fork_commit,
        run_worktree=context.run_worktree,
        state_before=context.state_before,
        state_after=state,
        confirmed_issue_commits=_confirmed_issue_commits(context, manifest),
        wave_count=len(manifest["run"]["waves"]),
        final_high_watermark=manifest["run"]["high_watermark"],
        processed_issues=[
            item["candidate_id"]
            for item in manifest["processing"]["remediation_checkpoints"]
        ],
    )


def _confirmed_issue_commits(
    context: EditingRunContext, manifest: dict[str, Any]
) -> list[dict[str, Any]]:
    """durable checkpoint と現 invocation log から確定済み commit を復元する。"""
    committed: list[dict[str, Any]] = []
    processing = manifest.get("processing")
    references = (
        processing.get("remediation_checkpoints")
        if isinstance(processing, dict)
        else None
    )
    for reference in references if isinstance(references, list) else ():
        if not isinstance(reference, dict):
            continue
        try:
            checkpoint = read_run_artifact(
                context.repo,
                {key: reference[key] for key in ("path", "sha256")},
            )
            issue_id = checkpoint["candidate_id"]
            commit = checkpoint["audit"]["commit"]
        except CmocError, KeyError, OSError, TypeError, ValueError:
            # report progress must not hide the original interruption/error.
            continue
        if isinstance(issue_id, str) and (commit is None or isinstance(commit, str)):
            committed.append({"issue_id": issue_id, "commit": commit})

    logger = current_subcommand_logger()
    logged: list[dict[str, Any]] = []
    for event in logger.event_records() if logger else ():
        if event.get("event") != "feedback_issue_committed":
            continue
        try:
            issue_id = event["issue_id"]
            commit = event["audit"]["commit"]
        except KeyError, TypeError:
            continue
        if isinstance(issue_id, str) and (commit is None or isinstance(commit, str)):
            logged.append({"issue_id": issue_id, "commit": commit})

    remaining = Counter((item["issue_id"], item["commit"]) for item in committed)
    for item in logged:
        key = (item["issue_id"], item["commit"])
        if remaining[key]:
            remaining[key] -= 1
        else:
            committed.append(item)
    return committed


@contextmanager
def _indivisible_finalization() -> Iterator[None]:
    """SIGINT を finalization 中だけ保留し、merge と publication を整合した境界まで進める。"""
    # 子 process にも mask を引き継ぎ、途中の commit を SIGINT で分断しない。
    check_recovery_interruption()
    previous = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, lambda _signum, _frame: None)
    previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
        signal.signal(signal.SIGINT, previous)


def _failure(
    summary: str, next_actions: list[str] | tuple[str, ...] = (), detail: str = ""
) -> CmocError:
    """feedback failure の共通回復案と具体情報を既存エラー型に載せる。"""
    return CmocError(
        summary,
        list(next_actions) or ["invocation report と run state を確認してください。"],
        detail,
    )
