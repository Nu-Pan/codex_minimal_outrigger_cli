"""案件の publication、手動 close、確定点前後の recovery を検証する。"""

import json
from types import SimpleNamespace

import pytest
from _cli_support import detail_path, runner, seed_config, terminal_primary_report
from _git_support import (
    RUN_BRANCH,
    SESSION_BRANCH,
    SESSION_ID,
    current_branch,
    run_git,
)
from _report_support import (
    assert_report_layout,
    original_report_input,
    report_metadata,
    report_section,
)
from test_feedback import (
    _context,
    _install_codex_outputs,
    _payload,
    _remediation_output,
    _store_agent_issue,
)

import commons.runtime_cli as runtime_cli
import commons.runtime_feedback_close_state as close_state
import commons.runtime_feedback_state as feedback_state
import commons.runtime_primary_report_review as review_module
import sub_commands.feedback.close as close_module
import sub_commands.feedback.decision as decision
import sub_commands.feedback.remediation as remediation_module
import sub_commands.feedback.report as report_module
from commons.runtime_errors import CmocError
from commons.runtime_feedback_history import history_artifact, state_summary
from commons.runtime_feedback_intake import (
    capture_high_watermark,
    forget_observation_receipts,
)
from commons.runtime_feedback_store import (
    canonical_json_bytes,
    feedback_completion_counts,
    observation_publication_lock,
    read_json_object,
    rfc3339_now,
    sha256_bytes,
    store_agent_observation,
    store_machine_observation,
    write_immutable_bytes,
)
from commons.runtime_ids import is_common_id
from commons.runtime_logging import SubcommandLogger
from commons.runtime_state import (
    RunPart,
    SessionPart,
    SessionState,
    state_path,
    write_state,
)
from main import app

# exec の永続採番は test_runtime_ids.py、logger との結合は test_runtime_cli.py に残す。
# close の実行別 log・report と state 保存を検査し、採番 DB の同期書き込みだけ省く。
# 案件・generation・observation の実採番は reported_case、recovery の ID 引継ぎは各検査に残す。
pytestmark = pytest.mark.usefixtures(
    "feedback_without_transport", "nonpersistent_execution_ids"
)


@pytest.fixture
def reported_case(ready_content_session, monkeypatch):
    # session fork の結合は test_feedback.py の後続 wave test に残し、
    # ここでは report から close の publication・cleanup を通す。
    root, _, _ = ready_content_session
    session_id = SESSION_ID
    observation_id, raw, identity = _store_agent_issue(root, session_id)
    _install_codex_outputs(monkeypatch, _remediation_output(identity, "inconclusive"))
    result = runner.invoke(app, ["feedback", "report"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    state = feedback_state.validate_feedback_state(root)
    assert state.current["result"] == "incomplete"
    issue = state.issues[identity]
    assert is_common_id(issue["case_id"], "fbc")
    assert not raw.exists()
    assert feedback_completion_counts(root)[0] == 0
    assert state.history[-1]["observations"][0]["observation_id"] == observation_id
    text = detail_path(terminal_primary_report(result)).read_text()
    assert_report_layout(text)
    overview = text.split("## 元の指示", 1)[0]
    assert "完了" in overview
    assert "inconclusive" in overview and "incomplete" in overview
    assert "cleanup: completed" in overview
    assert issue["case_id"] in text
    assert "published_generation:" in text
    assert "正常 publication ではありません" not in text
    assert "保存時点では publication・cleanup・終了処理は未完了" not in text
    monkeypatch.setattr(
        report_module,
        "run_codex_exec",
        lambda *_a, **_k: pytest.fail("close must not call an agent"),
    )
    return root, session_id, issue


@pytest.fixture
def close_repository(committed_repository, nonpersistent_feedback_ids, monkeypatch):
    # close 固有の検査には session を作らず、report を実行するケースだけで準備する。
    # report から close への結合と入力消費は reported_case の検査に残す。
    # doctor 内部の修復は専用 test と reported_case で検証する。
    # close が前処理の失敗を越えて更新しないことは、この file の失敗 test に残す。
    monkeypatch.setattr(close_module, "run_doctor_preprocess", lambda _root: None)
    # 同期の順序・失敗・再保存は test_feedback_store.py、close と実同期の結合は
    # reported_case に残す。保存・recovery の検査で同じディスク同期待ちを重ねない。
    # write・rename・hash 検査と、確定点前後の障害注入・cleanup は実処理を通す。
    monkeypatch.setattr("os.fsync", lambda _fd: None)
    # 保存済み案件には実 HEAD と README の根拠だけを用意し、追跡 file の準備を省く。
    # 追跡済み差分・doctor との結合は reported_case に残す。
    root = committed_repository
    (root / "README.md").write_text("# repo\n")
    monkeypatch.chdir(root)
    seed_config(root)
    monkeypatch.setattr(
        report_module,
        "run_codex_exec",
        lambda *_a, **_k: pytest.fail("close must not call an agent"),
    )
    return root


@pytest.fixture
def case_report_session(feedback_publication_session, monkeypatch):
    """案件の再確認・再発では、session 作成と doctor 修復を重ねない。"""
    # report→close と doctor の結合は reported_case、前処理失敗時の停止は
    # test_close_doctor_failure_preserves_state_and_saves_invocation_report に残す。
    monkeypatch.setattr(close_module, "run_doctor_preprocess", lambda _root: None)
    return feedback_publication_session


def _publish_prepared_cases(root, statuses):
    # close が保持する record を直接準備する。report→close の結合、
    # normalization・threshold・入力消費は reported_case と test_feedback.py に残す。
    watermark, inputs = capture_high_watermark(root, 0)
    observed_at = rfc3339_now()
    cut_id = feedback_state.new_report_cut_id()
    generation_id = feedback_state.new_generation_id(root)
    execution_id = "exec_zzzzzz_2026-10-08_00-00"
    source = {"kind": "report", "id": cut_id, "execution_id": execution_id}
    raw_observations = {
        entry["observation_id"]: read_json_object(root / entry["path"])
        for entry in inputs
    }
    candidates, machine_aggregates = report_module._build_candidates(
        root,
        root,
        {"cut_at": observed_at, "inputs": {"references": []}},
        raw_observations,
        feedback_state.load_active_state(root),
    )
    assert set(candidates) == set(statuses)
    issues, events, observations = {}, [], []
    for identity, candidate in candidates.items():
        verdict = _remediation_output(identity, statuses[identity])["result"]
        # 保存済みの過去判定には固定の入力を使い、close の準備で Git 列挙を重ねない。
        # 実入力の収集・判定との結合は reported_case と decision/report の test に残す。
        verdict["decision_basis"] = decision.compact_basis(
            decision.decision_basis(
                decision.decision_state({}, candidate), verdict, None
            )
        )
        issue = report_module._active_issue_record(
            {
                "report_cut_id": cut_id,
                "run": {
                    "targets": {
                        "case_ids": {
                            identity: f"fbc_{len(issues):06d}_2026-10-08_00-00"
                        }
                    }
                },
            },
            candidate,
            verdict,
            observed_at,
        )
        issues[identity] = issue
        events.append(
            {
                "kind": "created",
                "case_id": issue["case_id"],
                "issue_id": identity,
                "before": None,
                "after": issue,
                "agent_result": verdict,
                "human_reason": None,
            }
        )
    issue_by_observation = {
        observation_id: identity
        for identity, candidate in candidates.items()
        for observation_id in candidate["source_observation_ids"]
    }
    for entry in inputs:
        identity = issue_by_observation.get(entry["observation_id"])
        if identity is not None:
            observations.append(
                {**entry, "issue_ids": [identity], "aggregate_keys": []}
            )
        else:
            observation = raw_observations[entry["observation_id"]]
            key = feedback_state.machine_canonical_key(observation)
            assert key in machine_aggregates
            observations.append({**entry, "issue_ids": [], "aggregate_keys": [key]})
    report = root / f".cmoc/gu/report/feedback/incomplete/{execution_id}.md"
    history_path, history_bytes, history_reference = history_artifact(
        root,
        {
            "schema_version": 1,
            "generation_id": generation_id,
            "source": source,
            "created_at": observed_at,
            "report": report.relative_to(root).as_posix(),
            "log": f".cmoc/gu/log/sub_command/{execution_id}.jsonl",
            "events": events,
            "observations": observations,
        },
    )
    generation, artifacts, reference = feedback_state.generation_artifacts(
        root,
        generation_id=generation_id,
        report_cut_id=cut_id,
        created_at=observed_at,
        session_commit=run_git(root, "rev-parse", "HEAD").stdout.strip(),
        issues=issues,
        machine_aggregates=machine_aggregates,
        source=source,
        base_current=None,
        input_boundary=watermark,
        history=[history_reference],
    )
    write_immutable_bytes(history_path, history_bytes)
    feedback_state.publish_generation_artifacts(root, generation, artifacts)
    write_immutable_bytes(report, b"# Prepared feedback cases\n")
    # 完了済み state を配置し、staging 用の report cut は作らない。
    write_immutable_bytes(
        feedback_state.current_pointer_path(root),
        canonical_json_bytes(
            {
                "schema_version": 1,
                "generation_id": generation_id,
                "generation_manifest_path": reference["path"],
                "generation_manifest_sha256": reference["sha256"],
                "report_cut_id": cut_id,
                "report_cut_manifest_sha256": sha256_bytes(b"completed report cut"),
                "report_path": report.relative_to(root).as_posix(),
                "report_sha256": sha256_bytes(report.read_bytes()),
                "published_at": observed_at,
                "result": state_summary(issues),
            }
        ),
    )
    with observation_publication_lock(root):
        for entry in inputs:
            (root / entry["path"]).unlink()
        forget_observation_receipts(
            root, [{key: entry[key] for key in ("path", "sha256")} for entry in inputs]
        )
    state = feedback_state.validate_feedback_state(root)
    assert state.issues == issues
    assert state.machine_aggregates == machine_aggregates
    assert feedback_completion_counts(root)[0] == 0
    return issues


@pytest.fixture
def open_case(close_repository):
    root = close_repository
    _, _, identity = _store_agent_issue(root, None)
    issues = _publish_prepared_cases(root, {identity: "inconclusive"})
    return root, issues[identity]


def _close(case, reason="外部で解決を確認した"):
    return runner.invoke(
        app,
        ["feedback", "close", case["case_id"], "--reason", reason],
        catch_exceptions=False,
    )


def test_close_publishes_immediately_keeps_pending_and_replay_reason(
    reported_case, monkeypatch
):
    root, session_id, issue = reported_case
    _, late = store_agent_observation(
        root,
        _context(root, session_id=session_id),
        _payload(text="close 前の未処理入力"),
    )
    previous = feedback_state.load_active_state(root)
    # Close は active session と clean worktree を要求しない。
    run_git(root, "checkout", "-b", "outside-session")
    (root / "README.md").write_text("external fix, still dirty\n")
    state_before = list((root / ".cmoc/gu/session").glob("*.json"))
    reason = (
        "外部で修正を確認した\n# 理由中の見出し\n空行を挿入しない\n```text\n原文\n```"
    )
    result = _close(issue, reason)
    assert result.exit_code == 0, result.output
    assert "closed" in result.output
    assert "latest_state_summary: `ok`" in result.output
    assert "remaining_cases: `0`" in result.output
    state = feedback_state.validate_feedback_state(root)
    assert state.current["result"] == "ok"
    assert state.issues == {}
    assert (
        state.generation_manifest["input_boundary"]
        == previous.generation_manifest["input_boundary"]
    )
    assert state.history[-1]["observations"] == []
    event = state.history[-1]["events"][0]
    assert event["kind"] == "manual_close"
    assert event["agent_result"] is None
    assert event["before"] == issue
    assert late.exists()
    assert feedback_completion_counts(root)[0] == 1
    primary = terminal_primary_report(result)
    assert primary.parent == root / ".cmoc/gu/report/feedback/invocation"
    assert (
        "今回終了" in primary.read_text() and "残件はありません" in primary.read_text()
    )
    assert original_report_input(detail_path(primary).read_text()) == reason
    report = root / state.current["report_path"]
    assert "重要事項確認の実行記録" not in report.read_text()
    report_bytes = report.read_bytes()
    text = report_bytes.decode()
    assert_report_layout(text)
    assert original_report_input(text) == reason
    assert "他の案件の再確認" in report_section(text, "検証範囲")
    assert "未完了" in text.split("## 元の指示", 1)[0]
    assert report_metadata(text)["history_path"]
    pointer = canonical_json_bytes(state.current)
    history = list(state.history)
    repeated = _close(issue, "別の理由")
    assert repeated.exit_code == 0, repeated.output
    assert "already_closed" in repeated.output
    assert "latest_state_summary: `ok`" in repeated.output
    assert "remaining_cases: `0`" in repeated.output
    after = feedback_state.validate_feedback_state(root)
    assert canonical_json_bytes(after.current) == pointer
    assert after.history == history
    assert report.read_bytes() == report_bytes
    assert terminal_primary_report(repeated) != report
    assert list(report.parent.glob("*.md")) == [report]
    replay = detail_path(terminal_primary_report(repeated)).read_text()
    assert_report_layout(replay)
    assert original_report_input(replay) == "別の理由"
    assert report_metadata(replay)["original_human_reason"] == reason
    assert report_metadata(replay)["result"] == "already_closed"
    assert "手動 close 履歴" in report_section(replay, "検証範囲")
    assert state_before == list((root / ".cmoc/gu/session").glob("*.json"))


@pytest.mark.parametrize("outcome", ["cancel", "failure", "incomplete"])
def test_close_review_incomplete_preserves_close_result_and_publication(
    open_case, monkeypatch, outcome
):
    root, issue = open_case
    previous = feedback_state.load_active_state(root)
    reviewed = []

    def review(*args, **kwargs):
        # 確認は publication と cleanup の確定後に行う。
        assert feedback_state.load_active_state(root).current != previous.current
        frozen = (
            root
            / ".cmoc/gu/report/detail"
            / (kwargs["subcommand_logger"].execution_id + ".md")
        )
        source = frozen.read_text()
        assert report_metadata(source)["cleanup"] == "completed"
        assert "## 実行情報" in source and "## 実行記録" in source
        reviewed.append(source)
        if outcome == "cancel":
            raise KeyboardInterrupt
        if outcome == "failure":
            raise CmocError("review failed", [], "cannot resume")
        return SimpleNamespace(
            output_json={
                "result": {
                    "status": "incomplete",
                    "reason": "全文確認不能",
                    "reviewed_scope": "冒頭のみ確認",
                    "verification": [],
                    "outcomes": [],
                    "findings": [],
                }
            }
        )

    monkeypatch.setattr(review_module, "run_codex_exec", review)
    result = _close(issue)
    assert result.exit_code == 0, result.output
    assert "closed" in result.output and len(reviewed) == 1
    state = feedback_state.validate_feedback_state(root)
    assert issue["issue_id"] not in state.issues
    report = terminal_primary_report(result)
    assert "エージェントによる重要事項の確認は完了していません。" in report.read_text()
    assert state.current["report_sha256"] == sha256_bytes(
        (root / state.current["report_path"]).read_bytes()
    )
    assert close_state.load_close_work(root) is None


def test_cancelled_close_review_runs_once_per_invocation_including_recovery(
    open_case, monkeypatch
):
    root, issue = open_case
    calls = []

    def cancel(*args, **kwargs):
        calls.append(args[0])
        raise KeyboardInterrupt

    monkeypatch.setattr(review_module, "run_codex_exec", cancel)
    unlink = close_state._unlink_artifact_reference

    def fail_cleanup(*_args, **_kwargs):
        raise OSError("cleanup failed")

    monkeypatch.setattr(
        close_state,
        "_unlink_artifact_reference",
        fail_cleanup,
    )
    failed = _close(issue)
    assert failed.exit_code == 1 and len(calls) == 1
    invocation = terminal_primary_report(failed).read_text()
    assert "取り消されました" in invocation
    fixed = close_state.load_close_work(root)
    target = root / fixed["report"]["path"]
    saved = target.read_bytes()
    state = feedback_state.validate_feedback_state(root)
    assert state.current["report_sha256"] == sha256_bytes(saved)
    monkeypatch.setattr(close_state, "_unlink_artifact_reference", unlink)
    resumed = _close(issue, "再開した実行の理由")
    assert resumed.exit_code == 0 and len(calls) == 2
    assert terminal_primary_report(resumed) != target
    resumed_detail = detail_path(terminal_primary_report(resumed))
    assert resumed_detail != detail_path(terminal_primary_report(failed))
    assert (
        report_metadata(resumed_detail.read_text())["publication_execution_id"]
        == target.stem
    )
    assert target.read_bytes() == saved


@pytest.mark.parametrize(
    "fault",
    [
        "history",
        "report",
        "pointer_before",
        "pointer_after",
        "cleanup",
        "partial_cleanup",
    ],
)
def test_close_failure_recovers_fixed_targets_and_preserves_confirmed_state(
    open_case, monkeypatch, fault
):
    root, issue = open_case
    old = feedback_state.load_active_state(root)
    # close/report の競合拒否は current 切替前後で確認し、障害箇所ごとに重ねない。
    # 全障害で固定入力・artifact の検証と同じ target への recovery は通す。
    checks_pending_conflicts = fault in {"pointer_before", "partial_cleanup"}
    session_id = None
    if checks_pending_conflicts:
        # 拒否の前提だけを保存する。session fork・doctor 修復との結合は
        # test_feedback.py の後続 wave test と reported_case に残す。
        session_id = SESSION_ID
        session = SessionState(
            session=SessionPart(
                session_home_branch=current_branch(root),
                session_fork_commit=old.generation_manifest["session_commit"],
            )
        )
        run_git(root, "switch", "-c", SESSION_BRANCH)
        write_state(state_path(root, session_id), session)
        monkeypatch.setattr(
            remediation_module, "doctor_preprocess_for_join", lambda **_kwargs: None
        )
    _, late = store_agent_observation(
        root,
        _context(root, session_id=session_id),
        _payload(text="recovery の対象外の新規入力"),
    )
    published = fault in {"pointer_after", "cleanup", "partial_cleanup"}
    if fault in {"history", "report"}:
        name = "write_immutable_bytes"
        original = getattr(close_state, name)

        def broken(path, content):
            if (fault == "history" and path.parent.name == "history") or (
                fault == "report"
                and path.parent.name == "close"
                and path.suffix == ".md"
            ):
                raise OSError("injected save failure")
            return original(path, content)
    elif fault in {"pointer_before", "pointer_after"}:
        name = "publish_current_pointer"
        original = getattr(close_state, name)

        def broken(*args, **kwargs):
            if fault == "pointer_after":
                original(*args, **kwargs)
            raise OSError("injected pointer failure")
    else:
        name = "_unlink_artifact_reference"
        original = getattr(close_state, name)

        def broken(*args, **kwargs):
            if fault == "partial_cleanup":
                original(*args, **kwargs)
            raise OSError("injected cleanup failure")

    # ヘッダー名に続く説明も人間の理由の一部であり、異なる説明では再開できない。
    reason = "Authorization: ヘッダーの欠落を修正して確認した"
    monkeypatch.setattr(close_state, name, broken)
    failed = _close(issue, reason)
    assert failed.exit_code == 1, failed.output
    failed_primary = terminal_primary_report(failed)
    assert "feedback/invocation" in str(failed_primary)
    # 失敗の前後で案件の公開状態が変わる。候補を残件数に使わない。
    assert "result: `error`" in failed.stderr
    if published:
        assert "publication_status: `completed`" in failed.stderr
        assert "latest_state_summary: `ok`" in failed.stderr
        assert "remaining_cases: `0`" in failed.stderr
    else:
        assert "publication_status: `not_completed`" in failed.stderr
        assert "latest_state_summary: `incomplete`" in failed.stderr
        assert "remaining_cases: `1`" in failed.stderr
    retry = f"cmoc feedback close {issue['case_id']} --reason"
    assert retry in failed.stderr
    assert reason not in failed.stderr
    primary = failed_primary.read_text()
    assert retry in report_section(primary, "次の操作")
    checks = report_section(primary, "検証範囲")
    assert "手動 close の条件: 完了" in checks
    # 原文を使う記録と、診断用の引数を区別する。
    failed_detail = detail_path(failed_primary).read_text()
    assert original_report_input(failed_detail) == reason
    log = root / report_metadata(failed_detail)["subcommand_log_path"]
    events = [json.loads(line) for line in log.read_text().splitlines()]
    invoked = next(event for event in events if event["event"] == "command_invoked")
    assert invoked["argv"][-1] == "[REDACTED:authorization]"
    assert events[-1]["terminal_result"]["result"] == "error"
    state = feedback_state.validate_feedback_state(root)
    assert (issue["issue_id"] not in state.issues) == published
    if not published:
        assert state.current == old.current
    fixed = close_state.load_close_work(root)
    assert fixed is not None
    target = root / fixed["report"]["path"]
    saved = target.read_bytes() if target.exists() else None
    assert late.exists()
    assert feedback_completion_counts(root)[0] == 1
    if checks_pending_conflicts:
        conflict = _close({"case_id": "fbc_zzzzzz_2026-10-08_00-00"})
        assert conflict.exit_code == 1, conflict.output
        assert "対象または理由が異なります" in conflict.output
        if not published:
            conflict = _close(issue, "Authorization: ヘッダーの重複を修正して確認した")
            assert conflict.exit_code == 1, conflict.output
            assert "対象または理由が異なります" in conflict.output
        blocked_report = runner.invoke(
            app, ["feedback", "report"], catch_exceptions=False
        )
        assert blocked_report.exit_code == 1, blocked_report.output
        assert "未完了の feedback close" in blocked_report.output
    assert close_state.load_close_work(root) == fixed
    monkeypatch.setattr(close_state, name, original)
    if published:
        (root / "README.md").write_text("state changed after publication\n")
    assert fixed["reason"] == reason
    resumed_reason = "再開した実行の別の理由" if published else reason
    resumed = _close(issue, resumed_reason)
    assert resumed.exit_code == 0, resumed.output
    assert "latest_state_summary: `ok`" in resumed.output
    assert "remaining_cases: `0`" in resumed.output
    assert terminal_primary_report(resumed) != target
    resumed_detail = detail_path(terminal_primary_report(resumed))
    assert resumed_detail != detail_path(failed_primary)
    assert (
        report_metadata(resumed_detail.read_text())["publication_execution_id"]
        == target.stem
    )
    if saved is not None:
        assert target.read_bytes() == saved
    assert original_report_input(target.read_text()) == fixed["reason"]
    assert "report 保存時点の記録" in target.read_text().split("## 元の指示", 1)[0]
    assert close_state.load_close_work(root) is None
    final = feedback_state.validate_feedback_state(root)
    assert len(final.history) == len(old.history) + 1
    assert final.history[-1]["events"][0]["human_reason"] == reason
    assert issue["issue_id"] not in final.issues
    assert late.exists()


@pytest.mark.parametrize("fault", ["missing_cleanup", "duplicate_cleanup", "closed_at"])
def test_close_recovery_rejects_inconsistent_work_before_publication(
    open_case, monkeypatch, fault
):
    # 作業記録だけを保存して止め、再開前に他の記録との対応を崩す。
    root, issue = open_case
    before = feedback_state.load_active_state(root)

    def stop_before_publication(*_args):
        # 本番と同じ close の固定入力を残す。
        raise OSError("injected stop after saving close work")

    with monkeypatch.context() as patch:
        patch.setattr(close_module, "complete_close", stop_before_publication)
        assert _close(issue).exit_code == 1
    path = close_state.close_work_path(root)
    work = close_state.load_close_work(root)
    if fault == "missing_cleanup":
        work["old_generation"].pop()
    elif fault == "duplicate_cleanup":
        work["old_generation"][0] = work["old_generation"][-1]
    else:
        work["closed_at"] = "2000-01-01T00:00:00Z"
    damaged = canonical_json_bytes(work)
    path.write_bytes(damaged)

    # 誤った対象を公開・削除せず、調査に必要な記録もすべて保持する。
    result = _close(issue)
    assert result.exit_code == 1, result.output
    assert "feedback state を人間が確認" in result.stderr
    with pytest.raises(CmocError) as error:
        close_state.require_no_pending_close(root)
    assert not any(
        "cmoc feedback close" in action for action in error.value.next_actions
    )
    assert path.read_bytes() == damaged
    assert feedback_state.load_active_state(root) == before
    assert not (root / work["report"]["path"]).exists()
    assert not (root / work["history"]["path"]).exists()
    assert all(not (root / item["path"]).exists() for item in work["artifacts"])


def test_close_does_not_publish_work_changed_during_report_save(open_case, monkeypatch):
    # 一覧保存中に置き換わった作業記録の hash を、新しい pointer に採用しない。
    root, issue = open_case
    before = feedback_state.load_active_state(root)
    path = close_state.close_work_path(root)
    write = close_state.write_immutable_bytes

    def change_after_save(target, content):
        # 対象ごとの path と hash はどちらも正しい状態で一覧を欠落させる。
        digest = write(target, content)
        if target.suffix == ".md":
            work = read_json_object(path)
            work["old_generation"].pop()
            path.write_bytes(canonical_json_bytes(work))
        return digest

    monkeypatch.setattr(close_state, "write_immutable_bytes", change_after_save)
    result = _close(issue)
    assert result.exit_code == 1, result.output
    assert "固定記録が変化" in result.stderr
    assert "publication_status: `not_completed`" in result.stderr
    assert feedback_state.load_active_state(root) == before
    assert path.exists()


def test_close_does_not_report_stale_cases_when_pointer_recheck_fails(
    open_case, monkeypatch
):
    # 切替後に障害が続いて current を確認できなければ、切替前の残件も断定しない。
    root, issue = open_case
    publish = close_state.publish_current_pointer

    def fail_after_publication(*args, **kwargs):
        # 実際には公開が成立した後で中断する。
        publish(*args, **kwargs)
        raise OSError("injected pointer failure")

    def unreadable(_repo):
        # 失敗後の再読だけを失敗させる。
        raise OSError("injected read failure")

    monkeypatch.setattr(close_state, "publish_current_pointer", fail_after_publication)
    monkeypatch.setattr(close_module, "load_active_state", unreadable)
    result = _close(issue)
    assert result.exit_code == 1, result.output
    assert "injected pointer failure" in result.stderr
    assert "publication_status: `unknown`" in result.stderr
    assert "remaining_cases: `未確認`" in result.stderr
    primary = terminal_primary_report(result).read_text()
    assert "残件は未確認" in primary
    assert "cmoc feedback close" not in report_section(primary, "次の操作")
    assert feedback_state.validate_feedback_state(root).issues == {}
    assert close_state.load_close_work(root) is not None


def test_close_input_failures_save_invocation_reports(open_case, monkeypatch):
    # 入力は有効でも案件が見つからない場合を、入力自体の拒否と区別する。
    unknown_case = ["fbc_zzzzzz_2026-10-08_00-00", "--reason", "external fix"]
    rejected = [unknown_case[0], "extra", "--reason", "password=dummy-test-value"]
    root, _ = open_case
    # CLI 解析エラーは共通 wrapper の doctor を通る。修復の
    # 検査は reported_case と test_doctor_cli.py に残す。
    monkeypatch.setattr(runtime_cli, "run_doctor_preprocess", lambda _root: None)
    before = feedback_state.load_active_state(root)
    # 各拒否後に次の入力の前提を確認する。
    for arguments in [
        [],
        ["not-a-case"],
        ["fbc_zzzzzz_2026-10-08_00-00"],
        ["fbc_zzzzzz_2026-10-08_00-00", "--reason", ""],
        ["fbc_zzzzzz_2026-10-08_00-00", "--reason", "  "],
        unknown_case,
        ["fbc_zzzzzz_2026-10-08_00-00", "--reason"],
        ["fbc_zzzzzz_2026-10-08_00-00", "--report", "output.md"],
        rejected,
    ]:
        result = runner.invoke(
            app, ["feedback", "close", *arguments], catch_exceptions=False
        )
        assert result.exit_code == 1, (arguments, result.output)
        report = terminal_primary_report(result)
        assert "feedback/invocation" in str(report), arguments
        if arguments == rejected:
            detail = detail_path(report).read_text()
            log = root / report_metadata(detail)["subcommand_log_path"]
            assert "dummy-test-value" not in result.output + detail + log.read_text()
        checks = report_section(report.read_text(), "検証範囲")
        if arguments == unknown_case:
            assert "feedback close の入力検査: 完了" in checks
            assert "手動 close の条件: 成立を確認できません" in checks
        else:
            assert "feedback close の入力検査: 失敗" in checks
            assert "手動 close の条件" not in checks
        assert feedback_state.load_active_state(root) == before, arguments
        assert close_state.load_close_work(root) is None, arguments
        assert feedback_state.load_report_cut(root) is None, arguments


def test_close_doctor_failure_preserves_state_and_saves_invocation_report(
    open_case, monkeypatch
):
    root, issue = open_case
    before = feedback_state.load_active_state(root)

    def failed_preprocess(worktree):
        assert worktree == root
        raise CmocError(
            "injected doctor failure",
            ["cmoc doctor を再実行してください。"],
            str(worktree),
        )

    monkeypatch.setattr(close_module, "run_doctor_preprocess", failed_preprocess)
    result = _close(issue)
    assert result.exit_code == 1, result.output
    assert "injected doctor failure" in result.output
    assert "feedback/invocation" in str(terminal_primary_report(result))
    assert feedback_state.load_active_state(root) == before
    assert close_state.load_close_work(root) is None


def test_close_preserves_other_cases_and_subthreshold_aggregates(
    close_repository,
):
    root = close_repository
    _, issue_raw, identity = _store_agent_issue(root, None)
    payload = _payload(kind="other", path=None, text="独立した構成の問題")
    payload["category"] = "configuration"
    payload["summary"] = "人間による設定確認が必要"
    accepted, other_raw = store_agent_observation(root, _context(root), payload)
    other_id = feedback_state.issue_id(f"agent\0{accepted['observation_id']}")
    log = root / ".cmoc/gu/log/sub_command/exec_000000_2026-10-08_00-00.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("{}\n")
    context = _context(root)
    _, raw = store_machine_observation(
        root,
        context,
        rule_id="feedback.reporter_unavailable.v1",
        category="tooling",
        subject_type="reporter_component",
        normalized_subject_id="reporter:missing",
        summary="初回の reporter 失敗",
        impact="観測が欠落する",
        human_action="reporter を確認する",
        event={
            "event_schema_version": 1,
            "event_id": "evt_subthreshold",
            "event_type": "feedback.reporter_unavailable",
            "occurred_at": rfc3339_now(),
            "subcommand_invocation_id": context["subcommand_invocation_id"],
            "component": "reporter",
            "failure_code": "missing",
        },
        log_path=log,
    )

    observation = read_json_object(raw)
    key = feedback_state.machine_canonical_key(observation)
    _publish_prepared_cases(
        root,
        {identity: "inconclusive", other_id: "human_required"},
    )
    before = feedback_state.validate_feedback_state(root)
    assert set(before.issues) == {identity, other_id}
    assert before.current["result"] == "incomplete"
    issue = before.issues[identity]
    assert issue["verification"]["status"] == "inconclusive"
    assert len(before.machine_aggregates) == 1
    assert not report_module._machine_threshold_met(before.machine_aggregates[key])
    assert not issue_raw.exists()
    assert not other_raw.exists()
    assert not raw.exists()
    result = _close(issue)
    assert result.exit_code == 0, result.output
    assert "latest_state_summary: `attention`" in result.output
    assert "remaining_cases: `1`" in result.output
    after = feedback_state.validate_feedback_state(root)
    assert after.current["result"] == "attention"
    assert after.issues == {other_id: before.issues[other_id]}
    assert after.machine_aggregates == before.machine_aggregates
    text = terminal_primary_report(result).read_text()
    assert before.issues[other_id]["case_id"] in text
    assert "人間の対応待ち" in text and "human_required" in text
    assert (
        'latest_state_summary: "attention"'
        in detail_path(terminal_primary_report(result)).read_text()
    )


def test_close_rejects_writer_lock_and_pending_feedback_run(open_case):
    """writer 排他と各未終了 run state を、session 作成や report 実行なしで検査する。"""
    root, issue = open_case
    before = feedback_state.load_active_state(root)
    with feedback_state.feedback_writer_lock(root):
        result = _close(issue)
    assert result.exit_code == 1, result.output
    assert "feedback writer" in result.stderr
    assert "更新中の処理が終了してから再実行" in result.stderr
    assert "result: `error`" in result.stderr
    assert "latest_state_summary: `未確認`" in result.stderr
    assert "remaining_cases: `未確認`" in result.stderr
    assert close_state.load_close_work(root) is None
    assert feedback_state.load_active_state(root) == before

    # close が読む保存済み state だけを用意する。実 report cut による拒否は
    # test_feedback.py の report cut 保存直後の中断 test と一緒に検査する。
    path = state_path(root, SESSION_ID)
    commit = before.generation_manifest["session_commit"]
    state = SessionState(
        session=SessionPart(
            session_home_branch=current_branch(root), session_fork_commit=commit
        ),
        run=RunPart(
            state="running",
            kind="feedback_report",
            branch=RUN_BRANCH,
            fork_commit=commit,
        ),
    )
    for run_state in ("running", "joinable", "error"):
        state.run.state = run_state
        write_state(path, state)
        saved = path.read_bytes()

        result = _close(issue)

        assert result.exit_code == 1, (run_state, result.output)
        assert "未終了の feedback run" in result.stderr, run_state
        assert "feedback/invocation" in str(terminal_primary_report(result)), run_state
        assert close_state.load_close_work(root) is None, run_state
        assert feedback_state.load_active_state(root) == before, run_state
        assert feedback_state.load_report_cut(root) is None, run_state
        assert path.read_bytes() == saved, run_state


def test_close_completion_log_failure_reports_published_state(open_case, monkeypatch):
    root, issue = open_case
    original = SubcommandLogger.event

    def fail_completion(self, event, **fields):
        if event == "feedback_close_completed":
            raise OSError("injected completion log failure")
        return original(self, event, **fields)

    monkeypatch.setattr(SubcommandLogger, "event", fail_completion)
    result = _close(issue)
    assert result.exit_code == 1, result.output
    state = feedback_state.validate_feedback_state(root)
    assert state.issues == {}
    assert close_state.load_close_work(root) is None
    text = detail_path(terminal_primary_report(result)).read_text()
    assert 'publication_status: "completed"' in text
    assert 'cleanup: "completed"' in text
    assert "current_pointer_update_status" not in text
    assert state.current["generation_id"] in text
    monkeypatch.setattr(SubcommandLogger, "event", original)
    repeated = _close(issue)
    assert repeated.exit_code == 0, repeated.output
    assert "already_closed" in repeated.output


def test_incomplete_is_reconfirmed_from_active_without_raw_and_keeps_case(
    case_report_session, monkeypatch
):
    root = case_report_session
    _, _, identity = _store_agent_issue(root, None)
    issue = _publish_prepared_cases(root, {identity: "inconclusive"})[identity]
    _install_codex_outputs(
        monkeypatch, _remediation_output(issue["issue_id"], "human_required")
    )
    result = runner.invoke(app, ["feedback", "report"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    state = feedback_state.validate_feedback_state(root)
    assert state.current["result"] == "attention"
    assert state.issues[issue["issue_id"]]["case_id"] == issue["case_id"]
    assert state.history[-1]["events"][0]["before"] == issue
    # 終了後の close 拒否は、両終了判定を publication する
    # test_agent_issues_are_compacted_then_removed_for_terminal_verdicts に集約する。
    rejected = _close(issue)
    assert rejected.exit_code == 1, rejected.output
    assert "human_required の案件は手動 close の対象外" in rejected.output
    assert feedback_state.load_active_state(root) == state


def test_machine_recurrence_gets_new_case_and_old_close_cannot_target_it(
    case_report_session, monkeypatch
):
    root = case_report_session
    log = root / ".cmoc/gu/log/sub_command/exec_000000_2026-10-08_00-00.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("{}\n")

    def observe(start):
        canonical = None
        for index in range(start, start + 2):
            context = _context(root, session_id=f"sess_{index:06d}_2026-10-08_00-00")
            event = {
                "event_schema_version": 1,
                "event_id": f"evt_{index}",
                "event_type": "feedback.reporter_unavailable",
                "occurred_at": rfc3339_now(),
                "subcommand_invocation_id": context["subcommand_invocation_id"],
                "component": "reporter",
                "failure_code": "missing",
            }
            _, raw = store_machine_observation(
                root,
                context,
                rule_id="feedback.reporter_unavailable.v1",
                category="tooling",
                subject_type="reporter_component",
                normalized_subject_id="reporter:missing",
                summary="反復する失敗",
                impact="観測が欠落する",
                human_action="reporter を確認する",
                event=event,
                log_path=log,
            )
            canonical = feedback_state.machine_canonical_key(read_json_object(raw))
        return feedback_state.issue_id(canonical)

    identity = observe(0)
    # 初回の閾値到達・案件化は test_feedback.py の machine lifecycle test に残す。
    # ここでは保存済み案件を close し、再発後だけ実 report の新規採番・入力消費を通す。
    first = _publish_prepared_cases(root, {identity: "inconclusive"})[identity]
    assert first["occurrence_count"] == 2
    assert _close(first).exit_code == 0
    assert observe(2) == identity
    _install_codex_outputs(monkeypatch, _remediation_output(identity, "inconclusive"))
    result = runner.invoke(app, ["feedback", "report"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    second = feedback_state.load_active_state(root).issues[identity]
    assert second["case_id"] != first["case_id"]
    assert second["occurrence_count"] == 2
    repeated = _close(first, "新しい理由")
    assert repeated.exit_code == 0, repeated.output
    assert "already_closed" in repeated.output
    assert "latest_state_summary: `incomplete`" in repeated.output
    assert "remaining_cases: `1`" in repeated.output
    assert feedback_state.load_active_state(root).issues[identity] == second


def test_confirmed_history_corruption_blocks_close(open_case):
    root, issue = open_case
    state = feedback_state.load_active_state(root)
    path = root / state.generation_manifest["history"][0]["path"]
    history = json.loads(path.read_text())
    history["events"][0]["case_id"] = "fbc_zzzzzz_2026-10-08_00-00"
    path.write_bytes(canonical_json_bytes(history))
    result = _close(issue)
    assert result.exit_code == 1
    assert close_state.load_close_work(root) is None


def test_close_saved_artifact_validates_fixed_and_existing_bytes(tmp_path):
    # 未保存の許容によって、固定 byte 列や現存 artifact の破損を見逃さない。
    directory = tmp_path / "artifacts"
    directory.mkdir()
    target = directory / "report.md"
    content = "saved close report\n"
    artifact = {
        "path": "artifacts/report.md",
        "sha256": sha256_bytes(content.encode()),
        "content": content,
    }
    reference = {key: artifact[key] for key in ("path", "sha256")}

    def validate(value):
        return close_state._validate_saved_bytes(
            tmp_path, value, directory, tmp_path / "operation.json"
        )

    assert validate(artifact) == reference
    target.write_text(content)
    assert validate(artifact) == reference
    with pytest.raises(CmocError, match="bytes/hash"):
        validate({**artifact, "content": "changed fixed input\n"})
    target.write_text("changed artifact\n")
    with pytest.raises(CmocError, match="SHA256"):
        validate(artifact)
