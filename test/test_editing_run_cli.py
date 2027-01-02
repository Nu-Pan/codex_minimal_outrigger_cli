"""workload fork と共通 run join/abandon の統合 realization test。

この file は 16,000 文字を超えるが、editing run の session state、run worktree、
fork report、および join/abandon は同じ lifecycle fixture を共有する。分割すると、
同じ branch・state 遷移の準備と検証を複数 file で重複させるため、一続きに保つ。

通知根拠: {{work-root}}/spec/app_spec/windows_toast_notification.md
"""

import fcntl
import json
import os
import signal
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn
from unittest.mock import Mock
from unittest.mock import call as mock_call

import pytest
from _cli_support import detail_path, runner, terminal_primary_report
from _codex_support import (
    assert_no_permission_overrides,
    call_decision_validation,
    codex_arg_value,
    script_codex_calls,
    setup_codex_home,
)
from _git_support import (
    RUN_BRANCH,
    RUN_ID,
    SESSION_BRANCH,
    SESSION_ID,
    current_branch,
    run_git,
)
from _report_support import (
    assert_report_layout,
    report_metadata,
    report_section,
    report_text,
)
from _request_builder_support import (
    assert_join_call,
    assert_output_schema,
    assert_prompt_roots,
    configure_join,
)
from reference.request_builder.common.primary_report_review import (
    build_primary_report_review_request,
)
from reference.request_builder.common.quota_probe import PROBE_RESPONSE
from reference.request_builder.decision.assist.build_request import (
    build_decision_assist_request,
)
from reference.request_builder.tui.build_request import build_tui_request

import commons.runtime_cli as runtime_cli
import commons.runtime_git as git_module
import commons.runtime_join as merge_module
import commons.runtime_logging as logging_module
import commons.runtime_merge_conflict as merge_conflict_module
import commons.runtime_primary_report as primary_report_module
import commons.runtime_primary_report_review as review_module
import commons.runtime_run as runtime_run_module
import commons.runtime_run_join as run_join_module
import commons.runtime_run_join_state as join_state_module
import commons.runtime_run_lifecycle as lifecycle_module
import commons.runtime_run_report as run_report_module
import commons.runtime_state as runtime_state_module
import sub_commands.decision.apply as apply_module
import sub_commands.realization.refactor as refactor_module
import sub_commands.run.abandon as run_abandon_module
from basic.acp import AgentCallParameter, FileAccessMode
from commons.runtime_codex_exec import run_codex_exec
from commons.runtime_codex_recovery import check_recovery_interruption
from commons.runtime_config import load_config
from commons.runtime_decision_validation import validate_decisions
from commons.runtime_errors import CmocError
from commons.runtime_ids import is_common_id
from commons.runtime_logging import SubcommandLogger
from commons.runtime_paths import timestamp
from commons.runtime_primary_report import (
    ensure_primary_report,
    reset_primary_report_context,
    start_primary_report_context,
)
from commons.runtime_refactor import load_refactor_state, write_refactor_state
from commons.runtime_report_markdown import ReportSummary, inline_code
from commons.runtime_results import TerminalResult
from commons.runtime_run import run_process_id_path
from commons.runtime_run_lifecycle import (
    EditingRunContext,
    GitChange,
    commit_work_unit,
    flattened_change_paths,
    set_run_state,
    start_editing_run,
    worktree_change_paths,
)
from commons.runtime_session_join import SessionJoinRecord, pending_session_join
from commons.runtime_state import (
    RunPart,
    SessionPart,
    SessionState,
    load_state_for_branch,
    state_path,
    write_state,
)
from main import app

# agent 応答は差し替え、観測を送信しないため、collector の起動・probe を準備しない。
# TCP/stdio の受理・拒否・drain と CLI との結合は test_feedback.py に残す。
# 実行 ID の永続採番は test_runtime_ids.py、実採番と logger の結合は
# test_runtime_cli.py に残す。run ID と実ログ・report の対応は実検査する。
pytestmark = pytest.mark.usefixtures(
    "feedback_without_transport", "nonpersistent_execution_ids"
)

_WORK_DIRECTORIES = ("decision", "reference", "spec")


@pytest.mark.parametrize(
    ("fixture_name", "with_content", "with_managed_files"),
    [
        ("ready_run_session", False, False),
        ("ready_content_session", True, False),
        ("ready_join_session", True, True),
    ],
)
def test_ready_session_is_independent_of_seed(
    request, tmp_path, fixture_name, with_content, with_managed_files
):
    """複製後も初期状態を保ち、file・Git metadata の変更を共有元へ漏らさない。"""
    root, branch, path = request.getfixturevalue(fixture_name)
    seed = request.getfixturevalue(f"_{fixture_name}_seed")
    relative_paths = [
        ".cmoc/gt/config.json",
        path.relative_to(root).as_posix(),
        ".git/HEAD",
        ".git/index",
        ".git/config",
        f".git/refs/heads/{branch}",
    ]
    assert (root / "README.md").exists() is with_content
    assert (root / "reference/spec.md").exists() is with_content
    assert (root / ".agents/.gitkeep").exists() is with_managed_files
    assert (root / ".cmoc/gt/realization/refactor/state.json").exists() is (
        with_managed_files
    )
    if with_content:
        relative_paths += ["README.md", "reference/spec.md"]
    if with_managed_files:
        relative_paths += [
            ".agents/.gitkeep",
            ".cmoc/gt/realization/refactor/state.json",
        ]
    originals = {
        relative: (seed / relative).read_bytes() for relative in relative_paths
    }
    assert all(
        (root / relative).read_bytes() == content
        for relative, content in originals.items()
    )
    assert root == tmp_path / "repo" == Path.cwd()
    assert run_git(root, "rev-parse", "--show-toplevel").stdout.strip() == str(root)
    assert run_git(
        root, "rev-parse", "--path-format=absolute", "--git-common-dir"
    ).stdout.strip() == str(root / ".git")
    assert current_branch(root) == branch == SESSION_BRANCH
    assert run_git(root, "status", "--porcelain").stdout == ""
    assert all((root / relative).is_dir() for relative in _WORK_DIRECTORIES)
    state = load_state_for_branch(root, branch)[2]
    assert (
        state.session.session_fork_commit
        == run_git(root, "rev-parse", "HEAD").stdout.strip()
    )
    assert state.run == RunPart()

    # hardlink・symlink・共有 common-dir の導入で、他の test の前提を変えない。
    for relative, original in originals.items():
        (root / relative).write_bytes(b"changed only in this test\n")
        assert (seed / relative).read_bytes() == original


@pytest.fixture
def nonpersistent_run_ids(nonpersistent_execution_ids, monkeypatch):
    """開始順序・失敗・終了・復旧の検査では、run ID の保存と同期待ちを省く。"""
    # 採番の順序・永続性は test_runtime_ids.py と test_codex_runtime_paths.py、
    # run との実結合は test_decision_apply_automatically_joins_changes_and_noop と
    # test_refactor_fork_commits_mixed_results_until_user_interruption に残す。
    # branch・worktree・state の作成と、発行した ID の引継ぎは実処理を通す。
    monkeypatch.setattr(lifecycle_module, "new_id", logging_module.new_id)


@pytest.fixture
def automatic_join_after_preprocess(monkeypatch):
    """制御 test の自動 join では、開始時と同じ doctor の準備を重ねない。"""
    # doctor の修復・失敗は test_doctor_cli.py、自動 join との結合は
    # test_decision_apply_automatically_joins_changes_and_noop と
    # test_refactor_fork_commits_mixed_results_until_user_interruption に残す。
    # join 時の再検査・復旧判定、merge 前の state 同期と保存は実処理を通す。
    preprocess = Mock()
    monkeypatch.setattr(run_join_module, "run_doctor_preprocess", preprocess)
    yield
    if preprocess.called:
        preprocess.assert_called_once_with(
            Path.cwd().resolve(), sync_refactor_entries=False, run_join_preparation=True
        )


def _apply_output(parameter):
    """各段階の正式な返却値を用意し、形式修正時は保存内容を検査する。"""
    root = parameter.agent_call_cwd
    record = root / ".cmoc/gu/validation.json"
    if getattr(parameter, "enable_decision_validation_mcp", False):
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps(validate_decisions(root)))
    return SimpleNamespace(
        returncode=0,
        output_json={"status": "completed", "report": "完了"},
        output_text="形式修正完了",
        call_log_path=root / "call.json",
        validation_record_path=record,
    )


@pytest.fixture
def apply_after_preprocess(
    nonpersistent_run_ids, automatic_join_after_preprocess, monkeypatch
):
    """apply の終了・復旧検査では、doctor と prompt の準備を繰り返さない。"""
    # 必要な設定・配置先は ready_*_session が用意する。
    # doctor の修復・失敗は test_doctor_cli.py、apply との実結合は
    # test_decision_apply_automatically_joins_changes_and_noop に残す。
    preprocess = Mock()
    monkeypatch.setattr(runtime_cli, "run_doctor_preprocess", preprocess)
    # fake agent が読む cwd だけを渡し、Git root 探索と完全 prompt 構築を省く。
    # builder の選択値・文面は test_request_builder_editing_run_parameters.py、
    # 実 builder との結合は上記の fork→join test に残す。
    monkeypatch.setattr(
        apply_module,
        "build_decision_apply_realization_request",
        lambda _base, _fork, run_worktree: SimpleNamespace(agent_call_cwd=run_worktree),
    )
    yield
    # CLI が対象 root の前処理を省略する回帰も検出する。
    preprocess.assert_called_with(Path.cwd().resolve())


@pytest.fixture
def join_after_preprocess(ready_join_session, monkeypatch):
    """差分検査と復旧の検査は、修復済み session から join 本処理を実行する。"""
    # doctor の修復は test_doctor_cli.py、join との結合は
    # test_decision_apply_fork_and_run_join_use_common_state と
    # test_run_join_from_run_worktree_* に残す。merge 後の state 同期は実行する。
    preprocess = Mock(return_value={})
    monkeypatch.setattr(run_join_module, "doctor_preprocess_for_join", preprocess)
    yield ready_join_session
    # CLI が join 前の doctor 呼び出しを省略する回帰も検出する。
    preprocess.assert_called_with()


@pytest.fixture
def refactor_after_preprocess(
    ready_join_session,
    nonpersistent_run_ids,
    automatic_join_after_preprocess,
    monkeypatch,
):
    """開始・調査結果の確定・終了・復旧は、修復・同期済みの session から検査する。"""
    # doctor の修復・中断は test_doctor_cli.py、fork との結合は
    # test_refactor_fork_commits_mixed_results_until_user_interruption に残す。
    # 管理 file は ready_join_session の初期 commit に揃え、前処理を重ねない。
    preprocess = Mock()
    monkeypatch.setattr(refactor_module, "run_doctor_preprocess", preprocess)
    yield ready_join_session
    # 前処理の省略や、中断時 rollback の指定漏れも検出する。
    preprocess.assert_called_once_with(
        ready_join_session[0], rollback_on_interruption=True
    )


@pytest.fixture(autouse=True)
def real_refactor_builder(monkeypatch):
    """制御 test の prompt 準備を省き、結合 test 用に実 builder を返す。"""
    # fake agent が読む cwd だけを渡し、Git root 探索と完全 prompt 構築を繰り返さない。
    # builder の選択値・文面は test_request_builder_editing_run_parameters.py、
    # 実 worktree と call の結合は mixed_results_until_user_interruption に残す。
    builder = refactor_module.build_refactor_request
    monkeypatch.setattr(
        refactor_module,
        "build_refactor_request",
        lambda _target_path, run_worktree: SimpleNamespace(agent_call_cwd=run_worktree),
    )
    return builder


def _prepare_run(
    session: tuple[Path, str, Path],
    *,
    kind: str = "decision_apply",
    run_state: str = "joinable",
) -> EditingRunContext:
    """状態・復旧の検査用に実 Git の資源と保存済み active run state を用意する。"""
    # fork と state 遷移は専用 test に任せ、lifecycle が読む前提だけ直接構築する。
    root, session_branch, path = session
    state = SessionState.from_dict(_state(path))
    fork_commit = run_git(root, "rev-parse", "HEAD").stdout.strip()
    # ready_*_session は main repository のコピーなので、既知の配置を再探索しない。
    # 実 Git の main/linked 境界は test_basic_runtime.py と test_git_query_reuse.py に残す。
    run_worktree = root / ".cmoc/gu/worktree" / SESSION_ID / RUN_ID
    run_git(root, "worktree", "add", "-b", RUN_BRANCH, str(run_worktree), fork_commit)
    state.run = RunPart(
        state=run_state,
        kind=kind,
        branch=RUN_BRANCH,
        fork_commit=fork_commit,
    )
    write_state(path, state)
    return EditingRunContext(
        repo=root,
        session_worktree=root,
        session_id=SESSION_ID,
        state_path=path,
        session_branch=session_branch,
        session_fork_commit=state.session.session_fork_commit,
        kind=kind,
        run_branch=RUN_BRANCH,
        run_fork_commit=fork_commit,
        run_worktree=run_worktree,
        state_before=run_state,
    )


@pytest.fixture
def ready_abandon_run(
    ready_run_session: tuple[Path, str, Path],
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[EditingRunContext]:
    """停止・cleanup の検査には、前処理後の active run を用意する。"""
    # doctor の修復は test_doctor_cli.py、abandon との実結合は
    # test_run_join_preserves_active_state_when_cleanup_fails に残す。
    # Git の資源解決・削除、state・tracking・report は製品の処理を通す。
    context = _prepare_run(
        ready_run_session, run_state=getattr(request, "param", "joinable")
    )
    preprocess = Mock()
    monkeypatch.setattr(run_abandon_module, "run_doctor_preprocess", preprocess)
    yield context
    # 前処理の省略や、別 worktree を対象にする回帰も検出する。
    preprocess.assert_called_with(context.session_worktree)


@pytest.fixture
def stored_running_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> EditingRunContext:
    """所有権と状態遷移の検査には保存済み state と通常 directory だけ用意する。"""
    # 実 Git の配置解決は test_resolve_active_run_reuses_placement_queries_...、
    # 共通 directory の解決は test_git_query_reuse.py、実 flock は
    # test_runtime_state.py に残す。ここでも state・tracking の I/O と lock は実行する。
    kind = getattr(request, "param", "realization_refactor")
    path = state_path(tmp_path, SESSION_ID)
    write_state(
        path,
        SessionState(
            session=SessionPart(
                session_home_branch="main", session_fork_commit="session-fork"
            ),
            run=RunPart("running", kind, RUN_BRANCH, "run-fork"),
        ),
    )
    run_worktree = tmp_path / ".cmoc/gu/worktree" / SESSION_ID / RUN_ID
    run_worktree.mkdir(parents=True)
    context = EditingRunContext(
        repo=tmp_path,
        session_worktree=tmp_path,
        session_id=SESSION_ID,
        state_path=path,
        session_branch=SESSION_BRANCH,
        session_fork_commit="session-fork",
        kind=kind,
        run_branch=RUN_BRANCH,
        run_fork_commit="run-fork",
        run_worktree=run_worktree,
        state_before="running",
    )

    def resolved_run(allowed_states):
        _session_id, _path, state = load_state_for_branch(tmp_path, SESSION_BRANCH)
        assert state.run.state in allowed_states
        return context, state

    monkeypatch.setattr(lifecycle_module, "resolve_active_run", resolved_run)
    monkeypatch.setattr(
        runtime_state_module, "git_common_dir", lambda _root: tmp_path / "common"
    )
    return context


def _state(path: Path) -> dict:
    """session state JSON をテスト用 dict として読み込む。"""
    return json.loads(path.read_text())


def _mark_refactor_target_investigated(root: Path, target: str) -> None:
    """選択順序のために既存 target の最終調査日時を確定する。"""
    path = root / ".cmoc" / "gt" / "realization" / "refactor" / "state.json"
    state = json.loads(path.read_text())
    state[target] = {
        "last_investigated_at": timestamp(),
    }
    path.write_text(json.dumps(state, indent=2) + "\n")
    run_git(root, "add", str(path.relative_to(root)))
    run_git(root, "commit", "-m", "record refactor investigation")


def _stop_after_cycles(monkeypatch: pytest.MonkeyPatch, cycles: int = 1) -> None:
    """指定巡数の次の開始要求でユーザー中断を発生させる。"""
    initialize = refactor_module._initialize_cycle
    started = 0

    def initialize_or_interrupt(context, **kwargs):
        nonlocal started
        if started == cycles:
            raise KeyboardInterrupt
        started += 1
        return initialize(context, **kwargs)

    monkeypatch.setattr(refactor_module, "_initialize_cycle", initialize_or_interrupt)


@pytest.fixture
def refactor_unit_diff_queries(monkeypatch):
    """終了 report とは別の、処理単位ごとの rename 照会を観測する。"""
    queries = []
    inspect = refactor_module.tree_changes
    run_unit = refactor_module._run_refactor_unit

    def record_diff(worktree, base, end="HEAD"):
        queries.append((base, end))
        return inspect(worktree, base, end)

    def observe_unit(*args, **kwargs):
        # 報告時も commit を指定するので、引数の形ではなく照会した段階で区別する。
        with monkeypatch.context() as probe:
            probe.setattr(refactor_module, "tree_changes", record_diff)
            return run_unit(*args, **kwargs)

    monkeypatch.setattr(refactor_module, "_run_refactor_unit", observe_unit)
    return queries


def test_fork_report_change_paths_exclude_deletions_and_rename_sources() -> None:
    """fork reportの変更pathは削除とrename元を含めない。"""
    assert flattened_change_paths(
        [
            GitChange("D", ("deleted.md",)),
            GitChange("R100", ("old.md", "new.md")),
            GitChange("M", ("modified.md",)),
        ]
    ) == ["modified.md", "new.md"]


def test_run_reports_keep_execution_ids_generated_time_and_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一生成時刻でも別実行 ID で保存し、変更 path を安全に掲載する。"""
    context = EditingRunContext(
        repo=tmp_path,
        session_worktree=tmp_path,
        session_id=SESSION_ID,
        state_path=tmp_path / "state.json",
        session_branch=SESSION_BRANCH,
        session_fork_commit="session-fork",
        kind="decision_apply",
        run_branch=RUN_BRANCH,
        run_fork_commit="run-fork",
        run_worktree=tmp_path,
    )
    generated_at = "2026-06-27_10-00-00_000"
    monkeypatch.setattr(run_report_module, "timestamp", lambda: generated_at)

    fork_paths = [
        run_report_module.write_workload_report(
            context,
            summary=ReportSummary("完了"),
            state_after="joinable",
            completion_reason="completed",
            changed_paths=changed_paths,
        )
        for changed_paths in ([], ["plain.md", "line\nbreak`|<&.md"])
    ]
    lifecycle_paths = [
        run_report_module.write_lifecycle_report(
            context,
            "join",
            state_after="ready",
            warnings=[],
            details={},
        )
        for _ in range(2)
    ]

    contents = {path: path.read_text() for path in [*fork_paths, *lifecycle_paths]}
    assert all(is_common_id(path.stem, "exec") for path in contents)
    assert len({path.stem for path in contents}) == 4
    assert all(
        f'generated_at: "{generated_at}"' in content for content in contents.values()
    )

    # 既に保存する fork report で空・通常・特殊文字の path を検証する。
    assert "## Changed paths\n\n- none\n" in contents[fork_paths[0]]
    assert "- `plain.md`" in contents[fork_paths[1]]
    changed = report_section(contents[fork_paths[1]], "Changed paths")
    assert '"line\\nbreak`|<&.md"' in changed
    assert report_text(changed) == 'plain.md\n"line\\nbreak`|<&.md"'


@pytest.mark.parametrize("occupied", ["branch", "worktree", "dangling_symlink"])
def test_new_run_target_preserves_occupied_target(
    cli_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    occupied: str,
) -> None:
    """発行 ID の保存先が占有されていたら既存資源を保って停止する。"""
    root = cli_repository
    session_id = "sess_000000_2026-06-27_10-00"
    run_id = "run_000000_2026-06-27_10-00"
    branch = f"cmoc/run/{session_id}/{run_id}"
    collision = root / ".cmoc" / "gu" / "worktree" / session_id / run_id
    if occupied == "branch":
        # branch の作成だけに commit が必要で、worktree path の衝突には不要。
        run_git(root, "commit", "--allow-empty", "-m", "branch seed")
        run_git(root, "branch", branch)
        protected_commit = run_git(root, "rev-parse", "HEAD").stdout.strip()
    else:
        collision.parent.mkdir(parents=True)
        if occupied == "worktree":
            collision.mkdir()
            (collision / "keep.txt").write_text("protected")
        else:
            collision.symlink_to(
                tmp_path / "missing-run-worktree", target_is_directory=True
            )
    monkeypatch.setattr(lifecycle_module, "new_id", lambda _root, _prefix: run_id)

    with pytest.raises(CmocError, match="発行した run ID の保存先が既に存在します。"):
        lifecycle_module.new_run_target(root, session_id)

    if occupied == "branch":
        assert run_git(root, "rev-parse", branch).stdout.strip() == protected_commit
    elif occupied == "worktree":
        assert (collision / "keep.txt").read_text() == "protected"
    else:
        assert collision.is_symlink()


def test_worktree_change_paths_keep_only_rename_destination(
    ready_content_session: tuple[Path, str, Path],
) -> None:
    """未commit renameの変更pathはrename後だけを返す。"""
    # rename 判定に必要な追跡 file と HEAD は既存 seed から独立して複製する。
    root, _session_branch, _state_path = ready_content_session
    (root / "README.md").rename(root / "renamed.md")
    run_git(root, "add", "-A")

    assert worktree_change_paths(root) == ["renamed.md"]
    assert worktree_change_paths(root, include_rename_sources=True) == [
        "README.md",
        "renamed.md",
    ]


def test_worktree_change_paths_returns_normalized_relative_paths(
    cli_repository: Path,
) -> None:
    """変更 path を refactor schema と同じ slash 区切りで返す。"""
    # untracked path の列挙には履歴や追跡ファイルを必要としない。
    root = cli_repository
    nested = root / "nested" / "README.md"
    nested.parent.mkdir()
    nested.write_text("nested\n")

    assert worktree_change_paths(root) == ["nested/README.md"]


@pytest.mark.usefixtures("apply_after_preprocess")
def test_apply_rolls_back_unexpected_reference_change(
    ready_run_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """agent が追加した想定外 reference file を commit 前に rollback する。"""
    # 追加 file の除去を検査するため、内容比較用の初期 file・commit は準備しない。
    root, _session_branch, state_path = ready_run_session

    def fake_apply(
        parameter: AgentCallParameter,
        **kwargs: object,
    ) -> SimpleNamespace:
        """apply agent が reference file を変更した状態を再現する。"""
        worktree = parameter.agent_call_cwd
        assert "cwd" not in kwargs
        (worktree / "reference" / "unexpected.md").write_text("unexpected\n")
        return _apply_output(parameter)

    monkeypatch.setattr(apply_module, "run_codex_exec", fake_apply)

    result = runner.invoke(
        app,
        ["decision", "apply"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1
    state = _state(state_path)
    assert state["run"]["state"] == "error"
    parts = state["run"]["branch"].split("/")
    run_worktree = root / ".cmoc" / "gu" / "worktree" / parts[2] / parts[3]
    assert not (run_worktree / "reference" / "unexpected.md").exists()


@pytest.mark.usefixtures("apply_after_preprocess")
def test_apply_rejects_agent_commit_and_rolls_back_unit(
    ready_content_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """apply agent の commit が処理単位をすり抜けず、開始 HEAD へ戻る。"""
    root, _session_branch, state_path = ready_content_session

    def fake_apply(
        parameter: AgentCallParameter,
        **_kwargs: object,
    ) -> SimpleNamespace:
        """agent が realization file を直接 commit する状態を再現する。"""
        worktree = parameter.agent_call_cwd
        (worktree / "README.md").write_text("agent commit\n")
        run_git(worktree, "add", "README.md")
        run_git(worktree, "commit", "-m", "agent commit")
        return _apply_output(parameter)

    monkeypatch.setattr(apply_module, "run_codex_exec", fake_apply)

    result = runner.invoke(
        app,
        ["decision", "apply"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1
    assert "decision apply agent が git commit を実行しました。" in result.output
    assert _state(state_path)["run"]["state"] == "error"
    parts = _state(state_path)["run"]["branch"].split("/")
    worktree = root / ".cmoc" / "gu" / "worktree" / parts[2] / parts[3]
    assert (worktree / "README.md").read_text() == "# repo\n"
    assert (
        "agent commit"
        not in run_git(worktree, "log", "--format=%s").stdout.splitlines()
    )
    assert run_git(worktree, "status", "--porcelain").stdout == ""


@pytest.mark.parametrize(
    ("kind", "expected_sync"),
    [
        ("decision_apply", False),
        ("realization_refactor", False),
        ("feedback_report", False),
    ],
)
def test_run_join_doctor_defers_sync_for_all_run_kinds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    expected_sync: bool,
) -> None:
    """全 run kind の join 前 doctor は refactor state 同期を遅延する。"""
    # kind は実際の保存済み state から読み、履歴・checkout の準備は省く。
    # 実 Git の root 解決と doctor の結合は run worktree 起点の join test に残す。
    write_state(
        state_path(tmp_path, SESSION_ID),
        SessionState(
            session=SessionPart(
                session_home_branch="main", session_fork_commit="session-fork"
            ),
            run=RunPart(
                state="running",
                kind=kind,
                branch=RUN_BRANCH,
                fork_commit="run-fork",
            ),
        ),
    )
    monkeypatch.setattr(run_join_module, "work_root", lambda: tmp_path)
    monkeypatch.setattr(run_join_module, "repo_root", lambda _root: tmp_path)
    monkeypatch.setattr(run_join_module, "current_branch", lambda _root: SESSION_BRANCH)
    calls: list[tuple[Path, bool]] = []
    monkeypatch.setattr(
        run_join_module,
        "run_doctor_preprocess",
        lambda root, *, sync_refactor_entries, run_join_preparation: calls.append(
            (root, sync_refactor_entries)
        ),
    )

    def unused_history_query(*_args, **_kwargs):
        pytest.fail("doctor without repair-path reporting must not query history")

    monkeypatch.setattr(run_join_module, "head_commit", unused_history_query)
    monkeypatch.setattr(run_join_module, "tree_changes", unused_history_query)

    run_join_module.doctor_preprocess_for_join()

    assert calls == [(tmp_path, expected_sync)]


def _confirmed_review(target, paths):
    return refactor_module._ConfirmedUnit(
        cycle=1,
        target=target,
        output={
            "status": "completed_with_unresolved",
            "changed_paths": paths,
            "report": "file renamed\n## reason",
        },
        actual_paths=tuple(paths),
        commit="abc",
        call_log=Path("log`|<&.md"),
    )


def test_refactor_change_summary_keeps_only_actual_changed_paths():
    """変更が取り消されたパスは変更要約に含めない。"""
    units = [_confirmed_review("old.md", ["old.md", "new.md", "outside.md"])]
    assert refactor_module._render_summary(units, []) == ["- none"]
    summary = refactor_module._render_summary(units, ["new.md"])
    assert summary[:2] == ["- confirmed: `abc`", "  - `new.md`"]
    assert "file renamed" in summary[2]


@pytest.mark.parametrize(
    ("path", "display"),
    [
        ("line\nbreak`|<&.md", '"line\\nbreak`|<&.md"'),
        ("line\r\nbreak.md", '"line\\r\\nbreak.md"'),
        ("name`|<&.md", "name`|<&.md"),
        ("`edge`", "`edge`"),
        (" space ", " space "),
        ("   ", "   "),
        ("literal&#96;.md", "literal&#96;.md"),
    ],
)
def test_refactor_change_summary_preserves_special_changed_paths(path, display):
    """path の記号は文字参照にせず保持し、改行を含んでも一覧の構造を壊さない。"""
    unit = _confirmed_review(path, [path])
    summary = refactor_module._render_summary([unit], [path])
    unresolved = refactor_module._render_unresolved_reports({path: unit})
    for lines, expected in (
        (summary, f"confirmed: abc\n{display}"),
        (unresolved, f"{display}\nCodex call log: log`|<&.md"),
    ):
        rendered = "\n".join(lines)
        assert display in rendered
        assert report_text(rendered) == expected
        assert "\nfile renamed\n## reason\n" in rendered


@pytest.mark.usefixtures("without_search_runtime")
def test_decision_apply_automatically_joins_changes_and_noop(
    ready_content_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """apply は一度の call で取り込みと回収まで終え、次回の比較範囲も保つ。"""
    root, session_branch, state_path = ready_content_session
    expected_base = _state(state_path)["session"]["session_fork_commit"]
    (root / "reference/reference_only.md").write_text("reference payload\n" * 1000)
    run_git(root, "add", "reference/reference_only.md")
    run_git(root, "commit", "-m", "reference change")
    original_builder = apply_module.build_decision_apply_realization_request
    built: list[AgentCallParameter] = []
    calls: list[tuple[Path, str]] = []
    notifications = []
    monkeypatch.setattr(
        runtime_cli,
        "notify_terminal_result",
        lambda command, _repo, status: notifications.append((command, status)),
    )

    def capture_builder(base, fork, worktree):
        parameter = original_builder(base, fork, worktree)
        built.append(parameter)
        return parameter

    def fake_apply(parameter, **kwargs):
        worktree = parameter.agent_call_cwd
        if kwargs["purpose"] != "decision apply realization":
            return _apply_output(parameter)
        assert not (worktree / ".cmoc/gu/document_search").exists()
        assert parameter is built[-1]
        assert "cwd" not in kwargs
        assert all((worktree / relative).is_dir() for relative in _WORK_DIRECTORIES)
        calls.append((worktree, run_git(worktree, "rev-parse", "HEAD").stdout.strip()))
        (worktree / "README.md").write_text("# repo\n\nrealized\n")
        return _apply_output(parameter)

    monkeypatch.setattr(
        apply_module,
        "build_decision_apply_realization_request",
        capture_builder,
    )
    monkeypatch.setattr(apply_module, "run_codex_exec", fake_apply)
    for index in range(2):
        if index:
            # 共有キャッシュが残っていても run の開始・取り込み・削除に影響しない。
            cache = root / ".cmoc/gu/document_search/cache"
            cache.parent.mkdir()
            cache.write_bytes(b"legacy cache")
            (root / "reference/spec.md").write_text("pending reference change\n")
            run_git(root, "add", "reference/spec.md")
            run_git(root, "commit", "-m", "pending reference change")
        result = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
        assert result.exit_code == 0, result.output
        if index:
            assert cache.read_bytes() == b"legacy cache"
            assert list(cache.parent.iterdir()) == [cache]
        else:
            assert not (root / ".cmoc/gu/document_search").exists()
        assert (
            "検索索引" not in detail_path(terminal_primary_report(result)).read_text()
        )
        for log in (root / ".cmoc/gu/log/sub_command").glob("*.jsonl"):
            assert not any(
                json.loads(line)["event"].startswith(("document_search", "asset."))
                for line in log.read_text().splitlines()
            )
        worktree, fork_commit = calls[index]
        parameter = built[index]
        assert parameter.file_access_mode == FileAccessMode.REALIZATION_WRITE
        assert f"- 始点: `{expected_base}`" in parameter.prompt
        assert f"- 終点: `{fork_commit}`" in parameter.prompt
        assert "reference payload" not in parameter.prompt
        assert "reference_only.md" not in parameter.prompt
        state = _state(state_path)
        assert state["run"] == SessionState().to_dict()["run"]
        assert state["session"]["last_joined_apply_fork_commit"] == fork_commit
        assert (root / "README.md").read_text() == "# repo\n\nrealized\n"
        assert not worktree.exists()
        assert current_branch(root) == session_branch
        report = terminal_primary_report(result)
        metadata = report_metadata(detail_path(report).read_text())
        assert report.parent == root / ".cmoc/gu/report/decision/apply"
        assert metadata["command"] == "cmoc decision apply"
        assert metadata["state_before"] == "ready"
        assert metadata["state_after"] == "ready"
        assert metadata["cleanup"] == "completed"
        assert metadata["merge_status"] == ("merged" if index == 0 else "no_op")
        assert ("成果物の変更はありません" in report.read_text()) == (index == 1)
        assert ("実装・テストの追従 比較の結果、変更不要" in report.read_text()) == (
            index == 1
        )
        checks = report_section(detail_path(report).read_text(), "検証範囲")
        assert "編集 run の開始条件: 完了" in checks
        assert "取り込みの事前条件: 完了" in checks
        assert "取り込み対象の差分検査: 完了" in checks
        for label in ("spec 同期", "realization 追従"):
            assert f"{label}に必要な確認・検証: 完了（エージェントの報告）" in checks
        assert (metadata["run_join_commit"] is None) is bool(index)
        assert "cmoc run join" not in report_section(
            detail_path(report).read_text(), "次の操作"
        )
        assert not (root / ".cmoc/gu/report/run/join").exists()
        assert not run_git(root, "branch", "--list", metadata["run_branch"]).stdout
        assert_report_layout(detail_path(report).read_text())
        expected_base = fork_commit
    assert len(calls) == len(built) == 2
    assert notifications == [("decision apply", "completed")] * 2


@pytest.mark.parametrize("run_state", ["joinable", "error"])
@pytest.mark.parametrize("has_previous_apply", [False, True], ids=["initial", "later"])
@pytest.mark.parametrize("stored_running_run", ["decision_apply"], indirect=True)
def test_apply_join_hook_selects_diff_base(
    stored_running_run: EditingRunContext,
    monkeypatch: pytest.MonkeyPatch,
    run_state: str,
    has_previous_apply: bool,
) -> None:
    """取り込み確認後の hook は、既存値の有無によらず開始時 state で更新する。"""
    # 既存値は merge 準備に使われず、取り込み後の hook で初めて参照する。
    # 実 Git の merge/no-op と CLI の state 初期化・report・cleanup は次の test に残す。
    context = replace(stored_running_run, state_before=run_state)
    state = load_state_for_branch(context.repo, context.session_branch)[2]
    state.run.state = run_state
    previous = context.session_fork_commit if has_previous_apply else None
    state.session.last_joined_apply_fork_commit = previous
    write_state(context.state_path, state)
    record = join_state_module.JoinRecord(
        context, original_source_head="original-run-head", imported=True
    )
    monkeypatch.setattr(run_join_module, "join_record", lambda _context: record)
    # Git による取り込み成立の確認だけを境界で置換し、hook と永続化は実行する。
    confirmed_import = Mock(return_value=True)
    monkeypatch.setattr(run_join_module, "confirm_import", confirmed_import)
    monkeypatch.setattr(merge_module, "confirm_import", confirmed_import)

    _commit, hook, _sync_commit, last_apply, _resolution = run_join_module.merge_run(
        context, state, [], "session-head"
    )

    confirmed_import.assert_called_with(record)
    expected = context.run_fork_commit if run_state == "joinable" else previous
    assert last_apply == expected
    saved = _state(context.state_path)
    assert saved["session"]["last_joined_apply_fork_commit"] == expected
    assert saved["run"] == state.to_dict()["run"]
    expected_hook = f"session.last_joined_apply_fork_commit {'updated' if run_state == 'joinable' else 'preserved'}"
    assert record.hook == hook == expected_hook
    stored_record = json.loads(
        (context.state_path.parent / "join" / f"{context.session_id}.json").read_text()
    )
    assert stored_record["hook"] == hook


@pytest.mark.parametrize("run_state", ["joinable", "error"])
@pytest.mark.parametrize("has_run_change", [False, True], ids=["no-op", "merge"])
def test_apply_join_hook_runs_after_merge_or_noop(
    join_after_preprocess: tuple[Path, str, Path],
    run_state: str,
    has_run_change: bool,
) -> None:
    """明示 join は merge/no-op の両方で hook・state 初期化・report・回収を行う。"""
    root, _branch, state_path = join_after_preprocess
    state = SessionState.from_dict(_state(state_path))
    previous = state.session.session_fork_commit
    state.session.last_joined_apply_fork_commit = previous
    write_state(state_path, state)
    # 空 commit の代わりに既存 reference の変更で比較始点と fork を区別する。
    # error run の merge 後も未追従差分が残る検査を、同じ join にまとめる。
    (root / "reference/spec.md").write_text("pending reference change\n")
    run_git(root, "commit", "-am", "pending reference change")
    context = _prepare_run(join_after_preprocess, run_state=run_state)
    if has_run_change:
        (context.run_worktree / "result.txt").write_text("result\n")
        commit_work_unit(context.run_worktree, "apply result")
    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    saved = _state(state_path)
    assert saved["run"] == SessionState().to_dict()["run"]
    assert saved["session"]["last_joined_apply_fork_commit"] == (
        context.run_fork_commit if run_state == "joinable" else previous
    )
    report = detail_path(terminal_primary_report(result)).read_text()
    metadata = report_metadata(report)
    hook = "updated" if run_state == "joinable" else "preserved"
    other_hook = "preserved" if run_state == "joinable" else "updated"
    assert metadata["post_join_hook"] == f"session.last_joined_apply_fork_commit {hook}"
    for output in (result.output, report):
        assert f"session.last_joined_apply_fork_commit {hook}" in output
        assert f"session.last_joined_apply_fork_commit {other_hook}" not in output
    assert metadata["merge_status"] == ("merged" if has_run_change else "no_op")
    assert (metadata["run_join_commit"] is not None) == has_run_change
    assert (metadata["refactor_state_sync_commit"] is not None) == has_run_change
    assert not context.run_worktree.exists()
    assert (root / "result.txt").exists() is has_run_change
    if has_run_change:
        assert (root / "result.txt").read_text() == "result\n"
    # 保存された比較始点からの実 Git 差分も確認し、未追従変更の除外を検出する。
    # 次回 fork の始点選択は fork→join 統合 test に残す。
    reference_diff = run_git(
        root,
        "diff",
        saved["session"]["last_joined_apply_fork_commit"],
        "HEAD",
        "--",
        "reference",
    )
    assert ("pending reference change" in reference_diff.stdout) is (
        run_state == "error"
    )


def test_run_join_report_tracks_cleanup_and_child_stop_warnings(
    join_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cleanup 前に report を保存し、実 cleanup の停止 warning と結果で更新する。"""
    # doctor の修復は test_doctor_cli.py と run worktree 起点の join test に残す。
    # 内容の取り込みは fork→join test に任せ、実資源の cleanup と保存順序を検査する。
    context = _prepare_run(join_after_preprocess)
    events: list[str] = []
    saved_reports: list[Path] = []
    original_write_report = run_join_module.write_lifecycle_report
    original_cleanup = run_join_module.cleanup_joined_run
    original_merge = run_join_module.merge_run
    report_queries = Mock(wraps=git_module.subprocess.run)

    def merge_before_report(*args, **kwargs):
        result = original_merge(*args, **kwargs)
        # 取り込み・hook の完了後から初回 report 保存まで、変更のない配置を
        # 繰り返し照会しない。cleanup 前の再検査はこの区間に含めない。
        monkeypatch.setattr(git_module.subprocess, "run", report_queries)
        return result

    def record_report(
        report_context: EditingRunContext,
        operation: str,
        **kwargs: object,
    ) -> Path:
        """保存完了を記録し、cleanup と最終更新の順序を観測する。"""
        if kwargs.get("report_path") is None:
            assert _state(context.state_path)["run"]["state"] == "joinable"
            queries = Counter(
                (call.kwargs.get("cwd"), tuple(call.args[0]))
                for call in report_queries.call_args_list
                if call.args[0][0] == "git"
            )
            assert max(queries.values(), default=0) <= 1, queries
        report = original_write_report(report_context, operation, **kwargs)
        saved_reports.append(report)
        events.append("report")
        return report

    def cleanup_after_saved_report(
        run_context: EditingRunContext, warnings: list[str], report_path: Path
    ) -> str:
        """資源削除前の保存内容を確認して、実際の cleanup を実行する。"""
        assert len(saved_reports) == 1
        assert 'cleanup: "pending"' in saved_reports[0].read_text()
        metadata = report_metadata(saved_reports[0].read_text())
        assert metadata["terminal_classification"] is None
        assert metadata["exit_code"] is None
        assert "未完了" in report_section(saved_reports[0].read_text(), "実行結果")
        assert run_context.run_worktree.is_dir()
        events.append("cleanup")
        return original_cleanup(run_context, warnings, report_path)

    monkeypatch.setattr(run_join_module, "merge_run", merge_before_report)
    monkeypatch.setattr(run_join_module, "write_lifecycle_report", record_report)
    monkeypatch.setattr(
        run_join_module, "cleanup_joined_run", cleanup_after_saved_report
    )
    monkeypatch.setattr(
        run_join_module,
        "stop_tracked_codex_children",
        lambda *_args: ["run child process already stopped: 789"],
    )

    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    report_path = terminal_primary_report(result)
    assert events == ["report", "cleanup", "report"]
    assert saved_reports == [detail_path(report_path)] * 2
    rendered = detail_path(report_path).read_text()
    assert 'cleanup: "completed"' in rendered
    assert "run child process already stopped: 789" in rendered
    assert not context.run_worktree.exists()


@pytest.mark.parametrize("operation", ["join", "abandon"])
def test_run_cleanup_protects_legacy_index(ready_join_session, operation):
    """旧索引のある run は branch ごと残し、取り込みと破棄の結果を区別する。"""
    context = _prepare_run(ready_join_session)
    index = context.run_worktree / ".cmoc/gu/document_search/index.sqlite"
    index.parent.mkdir(parents=True)
    index.write_bytes(b"legacy index")
    result = runner.invoke(app, ["run", operation], catch_exceptions=False)
    report = detail_path(terminal_primary_report(result)).read_text()
    assert str(index.parent) in report and "cmoc doctor --help" in report
    assert index.read_bytes() == b"legacy index"
    assert git_module.branch_exists(context.repo, context.run_branch)
    run = _state(context.state_path)["run"]
    if operation == "join":
        assert result.exit_code == 0, result.output
        assert 'cleanup: "deferred"' in report
        assert run["state"] == "ready"
    else:
        assert result.exit_code != 0
        assert run["branch"] == context.run_branch
        assert run["state"] != "ready"
        index.unlink()
        retry = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)
        assert retry.exit_code == 0, retry.output
        assert not context.run_worktree.exists()
        assert not git_module.branch_exists(context.repo, context.run_branch)


def test_run_abandon_accepts_already_removed_run_worktree(
    ready_abandon_run: EditingRunContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """既に削除された run worktree を warning 扱いで cleanup できる。"""
    # {{work-root}}/spec/app_spec/sub_command/editing_run.md
    context = ready_abandon_run
    root, state_path = context.repo, context.state_path
    process_stops: list[tuple[Path, str]] = []
    monkeypatch.setattr(
        run_abandon_module,
        "stop_tracked_codex_children",
        lambda repo, session_id: process_stops.append((repo, session_id)),
    )
    run_git(root, "worktree", "remove", "--force", str(context.run_worktree))

    result = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    assert process_stops == [(root, context.session_id)]
    assert _state(state_path)["run"] == {
        "state": "ready",
        "kind": None,
        "branch": None,
        "fork_commit": None,
    }
    assert run_git(root, "branch", "--list", context.run_branch).stdout == ""
    reports = list((root / ".cmoc" / "gu" / "report" / "run" / "abandon").glob("*.md"))
    assert len(reports) == 1
    report = detail_path(reports[0]).read_text()
    assert "run worktree was already absent" in report
    assert "破棄条件の検査: 完了" in report_section(report, "検証範囲")


def test_run_abandon_prunes_missing_registered_run_worktree(
    ready_abandon_run: EditingRunContext,
    tmp_path: Path,
) -> None:
    """実体だけが欠損した run worktree の Git 登録も cleanup する。

    根拠: {{work-root}}/spec/app_spec/sub_command/editing_run.md
    """
    context = ready_abandon_run
    root, state_path = context.repo, context.state_path
    moved_worktree = tmp_path / "moved-run-worktree"
    context.run_worktree.rename(moved_worktree)

    result = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    assert moved_worktree.exists()
    assert _state(state_path)["run"] == {
        "state": "ready",
        "kind": None,
        "branch": None,
        "fork_commit": None,
    }
    assert run_git(root, "branch", "--list", context.run_branch).stdout == ""


def test_moved_run_registration_is_not_an_absent_worktree(
    ready_abandon_run: EditingRunContext, tmp_path: Path
) -> None:
    """Git に登録された移動先があるときは、旧配置の欠落を回収済みと扱わない。"""
    # ディレクトリだけが消えた場合とは異なり、Git の登録も移動する。
    context = ready_abandon_run
    moved = tmp_path / "moved"
    run_git(context.repo, "worktree", "move", str(context.run_worktree), str(moved))

    result = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    assert "cmoc 管理外の worktree" in result.output
    assert current_branch(moved) == context.run_branch
    assert _state(context.state_path)["run"]["branch"] == context.run_branch


@pytest.mark.parametrize("ready_abandon_run", ["running"], indirect=True)
def test_run_abandon_requires_process_stop_confirmation(
    ready_abandon_run: EditingRunContext,
) -> None:
    """tracking の不在・破損で停止を確認できなければ run 資源を保持する。"""
    # {{work-root}}/spec/app_spec/sub_command/editing_run.md
    context = ready_abandon_run
    root, state_path = context.repo, context.state_path

    result = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)

    assert result.exit_code != 0
    assert "process 停止を確認できません" in result.output
    checks = report_section(
        detail_path(terminal_primary_report(result)).read_text(), "検証範囲"
    )
    assert "破棄条件の検査: 未完了" in checks
    assert _state(state_path)["run"]["state"] == "running"
    assert context.run_worktree.exists()
    assert run_git(root, "branch", "--list", context.run_branch).stdout.strip()

    # 拒否後も資源が残るため、破損 tracking の各停止分岐も同じ実 worktree で検査する。
    tracking_path = run_process_id_path(root, context.session_id)
    tracking_path.parent.mkdir(parents=True, exist_ok=True)
    tracking_path.write_bytes(b"\xff")
    for run_state in ("joinable", "error"):
        state = SessionState.from_dict(_state(state_path))
        state.run.state = run_state
        write_state(state_path, state)
        run_before = _state(state_path)["run"]

        result = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)

        assert result.exit_code == 1, run_state
        assert "process tracking を検証できません" in result.output, run_state
        assert _state(state_path)["run"] == run_before, run_state
        assert context.run_worktree.exists(), run_state
        assert run_git(root, "branch", "--list", context.run_branch).stdout.strip()
        assert tracking_path.read_bytes() == b"\xff", run_state


@pytest.mark.parametrize("ready_abandon_run", ["error"], indirect=True)
def test_run_abandon_stops_tracked_process_for_error_run(
    ready_abandon_run: EditingRunContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """error run cleanup が残存 process を停止してから資源を破棄する。

    根拠: {{work-root}}/spec/app_spec/sub_command/editing_run.md
    """
    context = ready_abandon_run
    root, state_path = context.repo, context.state_path
    tracked = SimpleNamespace(process_id=123, start_time=456, child_processes=())
    events: list[str] = []

    monkeypatch.setattr(
        runtime_run_module,
        "read_run_process_id",
        lambda *_args: tracked,
    )
    monkeypatch.setattr(
        runtime_run_module,
        "stop_run_process",
        lambda *_args, **_kwargs: events.append("stop") or None,
    )

    result = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    assert events == ["stop"]
    assert _state(state_path)["run"]["state"] == "ready"
    assert not context.run_worktree.exists()
    assert run_git(root, "branch", "--list", context.run_branch).stdout == ""


def test_run_abandon_reports_stale_child_stop_warning(
    ready_abandon_run: EditingRunContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """joinable run の child 停止 warning を lifecycle report に残す。"""
    context = ready_abandon_run
    root = context.repo
    tracking_path = run_process_id_path(root, context.session_id)
    tracking_path.parent.mkdir(parents=True)
    tracking_path.write_text("123 456\nchild 789 1011 789\n")
    monkeypatch.setattr(
        runtime_run_module,
        "stop_child_process_group",
        lambda _child: "run child process already stopped: 789",
    )

    result = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    reports = list((root / ".cmoc" / "gu" / "report" / "run" / "abandon").glob("*.md"))
    assert len(reports) == 1
    report_text = detail_path(reports[0]).read_text()
    assert "run child process already stopped: 789" in report_text


def test_apply_report_fields_include_accepted_feedback_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """apply report が invocation 内で accepted になった raw 参照だけを含む。"""
    observations = [
        {
            "observation_id": "fbo_000000_2026-09-29_15-04",
            "path": "/repo/.cmoc/gu/feedback/observation/v1/2026/09/29/fbo_000000_2026-09-29_15-04.json",
        }
    ]
    monkeypatch.setattr(
        apply_module,
        "accepted_feedback_observations",
        lambda: observations,
    )

    token = start_primary_report_context("decision apply")
    try:
        fields = apply_module._apply_report_fields("base-commit")

        logger = SubcommandLogger(tmp_path, "decision apply")
        result = ensure_primary_report(
            tmp_path,
            "decision apply",
            ("cmoc", "decision", "apply"),
            "error",
            1,
            TerminalResult(),
            logger,
        )
    finally:
        reset_primary_report_context(token)

    assert fields == {
        "diff_base_commit": "base-commit",
        "feedback_observation_count": 1,
        "feedback_observations": observations,
    }
    assert result.primary_report is not None
    report = detail_path(result.primary_report).read_text(encoding="utf-8")
    assert_report_layout(report)
    metadata = report_metadata(report)
    assert metadata["feedback_observation_count"] == 1
    assert metadata["feedback_observations"] == observations
    assert "新規 feedback observation: 1 件" in report_section(report, "要注意事項")


@pytest.fixture
def abandon_cleanup_context(tmp_path: Path) -> EditingRunContext:
    """cleanup helper の検査には、解決済み context だけを用意する。"""
    return EditingRunContext(
        repo=tmp_path,
        session_worktree=tmp_path / "session",
        session_id=SESSION_ID,
        state_path=tmp_path / "state.json",
        session_branch=SESSION_BRANCH,
        session_fork_commit="session-fork",
        kind="decision_apply",
        run_branch=RUN_BRANCH,
        run_fork_commit="run-fork",
        run_worktree=tmp_path / "run",
    )


def test_run_abandon_branch_cleanup_handles_absence_and_failure(
    abandon_cleanup_context: EditingRunContext,
    committed_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """削除後の再試行を許可し、branch が残る失敗では警告を返す。"""
    context = replace(abandon_cleanup_context, repo=committed_repository)
    root = context.repo
    run_git(root, "branch", context.run_branch, "HEAD")
    warnings: list[str] = []

    assert run_abandon_module._remove_run_branch(context, warnings)
    assert warnings == []
    assert run_git(root, "branch", "--list", context.run_branch).stdout == ""

    assert run_abandon_module._remove_run_branch(context, warnings)
    assert warnings == ["run branch was already absent"]

    # checkout 中の branch は実 Git が削除を拒否する。
    run_git(root, "switch", "-c", context.run_branch)
    warnings.clear()
    assert not run_abandon_module._remove_run_branch(context, warnings)
    assert len(warnings) == 1
    assert "run branch was already absent" not in warnings
    assert current_branch(root) == context.run_branch

    # stderr が空でも削除失敗を report できる。
    monkeypatch.setattr(
        run_abandon_module,
        "delete_branch",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1, stderr=""),
    )
    warnings.clear()
    assert not run_abandon_module._remove_run_branch(context, warnings)
    assert warnings == ["run branch removal failed"]


def test_run_abandon_rejects_dangling_worktree_link_after_removal_failure(
    abandon_cleanup_context: EditingRunContext,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """削除失敗後に残った dangling symlink を cleanup 完了と扱わない。"""
    context = abandon_cleanup_context
    context.run_worktree.symlink_to(tmp_path / "missing", target_is_directory=True)
    monkeypatch.setattr(
        run_abandon_module,
        "remove_worktree",
        lambda *_args: SimpleNamespace(returncode=1, stderr="removal failed"),
    )

    warnings: list[str] = []
    assert not run_abandon_module._remove_run_worktree(context, warnings)
    assert warnings == ["removal failed"]


def test_run_abandon_preserves_resources_and_reports_stop_on_cleanup_retries(
    ready_abandon_run: EditingRunContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cleanup の失敗と例外後も、同じ run で資源保持と停止結果を検証する。"""
    context = ready_abandon_run
    root, state_path = context.repo, context.state_path
    run_before = _state(state_path)["run"]
    branch_calls: list[str] = []
    monkeypatch.setattr(
        run_abandon_module, "_stop_joinable_run", lambda *_args: "stopped"
    )
    monkeypatch.setattr(
        run_abandon_module,
        "_remove_run_branch",
        lambda _context, _warnings: branch_calls.append("deleted") or True,
    )

    def fail_worktree_cleanup(*_args: object) -> NoReturn:
        """停止後の worktree cleanup failure を再現する。"""
        raise RuntimeError("cleanup failed after process stop")

    # どちらも資源を保持する経路なので、同じ run への再試行で準備を共有する。
    # cleanup と report は公開 CLI から各失敗経路を個別に通して検査する。
    reports: set[Path] = set()
    for cleanup, error_message in (
        (lambda _context, _warnings: False, "active run の cleanup を完了できません"),
        (fail_worktree_cleanup, "cleanup failed after process stop"),
    ):
        monkeypatch.setattr(run_abandon_module, "_remove_run_worktree", cleanup)

        result = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)

        assert result.exit_code == 1, result.output
        assert error_message in result.output
        assert branch_calls == []
        assert _state(state_path)["run"] == run_before
        assert context.run_worktree.exists()
        assert run_git(root, "branch", "--list", context.run_branch).stdout.strip()
        report_path = terminal_primary_report(result)
        assert report_path not in reports
        reports.add(report_path)
        report = detail_path(report_path).read_text(encoding="utf-8")
        assert 'process_stop: "stopped"' in report
        assert "破棄条件の検査: 完了" in report_section(report, "検証範囲")


@pytest.mark.usefixtures("apply_after_preprocess")
@pytest.mark.parametrize(
    "late_path", [None, "late-realization.md", "reference/spec.md"]
)
def test_apply_fork_checks_stopped_children_before_commit(
    ready_join_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
    late_path: str | None,
) -> None:
    """停止後の差分・warning を検査し、遅延 path があれば全体を戻す。"""
    # 管理 file の初期同期・commit は停止検査に不要なので、準備済み session を使う。
    # apply と同期の実結合は automatically_joins_changes_and_noop に残す。
    root, _session_branch, state_path = ready_join_session
    child = SimpleNamespace(process_id=123, start_time=456, process_group_id=123)
    tracked = SimpleNamespace(child_processes=(child,))
    stopped: list[object] = []
    run_worktrees: list[Path] = []

    def fake_apply(parameter: AgentCallParameter, **_kwargs: object) -> SimpleNamespace:
        worktree = parameter.agent_call_cwd
        if _kwargs["purpose"] != "decision apply realization":
            return _apply_output(parameter)
        run_worktrees.append(worktree)
        (worktree / "README.md").write_text("realized\n")
        return _apply_output(parameter)

    def stop_child(process: object) -> str | None:
        stopped.append(process)
        if late_path is not None and run_worktrees:
            (run_worktrees[0] / late_path).write_text("late child edit\n")
            return None
        return "run child process already stopped: 123"

    monkeypatch.setattr(
        runtime_run_module,
        "read_run_process_id",
        lambda *_args: tracked,
    )
    monkeypatch.setattr(
        runtime_run_module,
        "stop_child_process_group",
        stop_child,
    )
    monkeypatch.setattr(apply_module, "run_codex_exec", fake_apply)

    result = runner.invoke(
        app,
        ["decision", "apply"],
        catch_exceptions=False,
    )

    assert len(run_worktrees) == 1
    worktree = run_worktrees[0]
    if late_path is None:
        assert result.exit_code == 0, result.output
        assert stopped and all(item == child for item in stopped)
        assert _state(state_path)["run"]["state"] == "ready"
        assert not worktree.exists()
        assert (root / "README.md").read_text() == "realized\n"
        # warning の保存も同じ成功 fork で検査し、run 作成を重複させない。
        reports = list(
            (root / ".cmoc" / "gu" / "report" / "decision" / "apply").glob("*.md")
        )
        assert len(reports) == 1
        assert terminal_primary_report(result) == reports[0]
        report_text = detail_path(reports[0]).read_text()
        assert "run child process already stopped: 123" in report_text
        assert "feedback_observation_count: 0" in report_text
        assert "feedback_observations: []" in report_text
    else:
        assert result.exit_code == 1, result.output
        assert stopped and all(process == child for process in stopped)
        assert _state(state_path)["run"]["state"] == "error"
        assert (worktree / "README.md").read_text() == "# repo\n"
        assert (worktree / "reference" / "spec.md").read_text() == "# spec\n"
        assert not (worktree / "late-realization.md").exists()
    assert (
        run_git(worktree if worktree.exists() else root, "status", "--porcelain").stdout
        == ""
    )


@pytest.mark.usefixtures("join_after_preprocess")
def test_refactor_fork_stops_tracked_codex_children_before_joinable(
    refactor_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """refactor は joinable 公開前に残存 Codex child を停止する。"""
    # 停止順序の検査では、修復・同期・採番を重ねず既存の準備済み fixture を使う。
    # doctor・採番との実結合は mixed_results_until_user_interruption に残す。
    # run 作成、tracking scope、rollback、自動 join、state・report 保存は実処理を通す。
    _root, _session_branch, state_path = refactor_after_preprocess
    child = SimpleNamespace(process_id=123, start_time=456, process_group_id=123)
    tracked = SimpleNamespace(child_processes=(child,))
    stopped: list[tuple[object, str]] = []
    monkeypatch.setattr(
        runtime_run_module,
        "read_run_process_id",
        lambda *_args: tracked,
    )
    monkeypatch.setattr(
        runtime_run_module,
        "stop_child_process_group",
        lambda process: stopped.append((process, _state(state_path)["run"]["state"])),
    )
    monkeypatch.setattr(
        refactor_module,
        "_initialize_cycle",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    assert stopped and all(process == child for process, _state_at_stop in stopped)
    assert stopped[0] == (child, "running")
    assert _state(state_path)["run"]["state"] == "ready"


def test_refactor_fork_keeps_original_investigation_target_after_rename(
    refactor_after_preprocess: tuple[Path, str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """移動後の巡回日時は新規とし、未解決事項は調査時の起点に記録する。"""
    root, _session_branch, state_path = refactor_after_preprocess
    # Git が移動を検出できる場合も、全書き換えや別ファイルの追加を伴う場合も扱う。
    cases = {
        "README.md": ("renamed.md", False, False),
        "rewrite.md": ("rewritten.md", True, False),
        "with-extra.md": ("renamed-extra.md", True, True),
        "previous.md": ("previous-renamed.md", True, False),
    }
    targets = [
        "README.md",
        "rewrite.md",
        "with-extra.md",
        "previous.md",
        "reference/spec.md",
    ]
    previous_call_log = (tmp_path / "unresolved_call.json").resolve()
    previous_call_log.write_text("{}\n")
    # 全件の選択・巡回は mixed_results_until_user_interruption と
    # repeats_cycles_with_oldest_timestamp_priority に残し、無関係な state-only commit を省く。
    monkeypatch.setattr(
        refactor_module, "refactor_cycle_targets", lambda _state: targets
    )
    for source in ("rewrite.md", "with-extra.md", "previous.md"):
        (root / source).write_text(f"# {source}\n")
    run_git(root, "add", "rewrite.md", "with-extra.md", "previous.md")
    run_git(root, "commit", "-m", "rename inputs")
    reviewed = []

    def fake_refactor(
        parameter: AgentCallParameter,
        **kwargs: object,
    ) -> SimpleNamespace:
        """同一単位と後続の作業単位での rename を再現する。"""
        worktree = parameter.agent_call_cwd
        target = str(kwargs["purpose"]).removeprefix("refactor: ")
        reviewed.append(target)
        source = "previous.md" if target == "reference/spec.md" else target
        changed_paths = []
        add_unrelated_file = False
        if target != "previous.md":
            destination, replace_content, add_unrelated_file = cases[source]
            (worktree / source).rename(worktree / destination)
            if replace_content:
                (worktree / destination).write_text("completely different content\n")
            changed_paths = [source, destination]
        if add_unrelated_file:
            (worktree / "extra.md").write_text("extra realization\n")
            changed_paths.append("extra.md")
        later_rename = target == "reference/spec.md"
        return SimpleNamespace(
            returncode=0,
            output_json={
                "status": "completed" if later_rename else "completed_with_unresolved",
                "changed_paths": changed_paths,
                "report": "rename completed" if later_rename else f"要確認 {source}",
            },
            call_log_path=(
                previous_call_log
                if target == "previous.md"
                else worktree / f"{target}-call.json"
            ),
        )

    monkeypatch.setattr(refactor_module, "run_codex_exec", fake_refactor)
    _stop_after_cycles(monkeypatch)

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    state = _state(state_path)
    assert state["run"]["state"] == "ready"
    worktree = root
    refactor_state = load_refactor_state(worktree)
    assert reviewed == targets
    for source, (destination, _replace_content, _add_unrelated_file) in cases.items():
        assert source not in refactor_state
        assert refactor_state[destination] == {"last_investigated_at": None}
    reports = list(
        (root / ".cmoc" / "gu" / "report" / "realization" / "refactor").glob("*.md")
    )
    assert len(reports) == 1
    report = detail_path(reports[0]).read_text()
    assert_report_layout(report)
    assert "中断完了" in report_section(report, "実行結果")
    checks = report_section(report, "検証範囲")
    assert f"調査を確定した起点は {len(targets)} 件" in checks
    assert f"検証完了報告は {len(cases)} 件" in checks
    assert "未解決事項が残った起点: 4 件" in report_section(report, "要注意事項")
    assert "## Completion\n\nuser_interruption" in report
    expected_targets = "\n".join(f"  - `{path}`" for path in sorted(cases))
    assert (
        f"## Unresolved targets\n\n- count: 4\n- paths:\n{expected_targets}" in report
    )
    unresolved = report_section(report, "Latest unresolved reports")
    for source, (destination, *_flags) in cases.items():
        assert f"- `{source}`" in unresolved and f"要確認 {source}" in unresolved
        assert f"- `{destination}`" not in unresolved
    assert 'completion_reason: "user_interruption"' in report
    assert f"Codex call log: {inline_code(str(previous_call_log))}" in unresolved


def test_refactor_state_refresh_rejects_unexpected_processing_unit_changes(
    ready_join_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """target の有無によらず、state 同期後の想定外 path を commit しない。"""
    # 共通開始処理は専用 test に残し、同期済み state と実 worktree だけ用意する。
    context = _prepare_run(
        ready_join_session, kind="realization_refactor", run_state="running"
    )
    unexpected_path = context.run_worktree / "memo" / "unexpected.md"
    late_realization = context.run_worktree / "late-realization.md"
    synchronize = refactor_module.sync_refactor_state

    def sync_with_unexpected_changes(root, **kwargs):
        state = synchronize(root, **kwargs)
        unexpected_path.parent.mkdir(exist_ok=True)
        unexpected_path.write_text("must not be committed\n")
        late_realization.write_text("not reported by the agent\n")
        return state

    monkeypatch.setattr(
        refactor_module, "sync_refactor_state", sync_with_unexpected_changes
    )
    monkeypatch.setattr(
        refactor_module,
        "run_codex_exec",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            output_json={
                "status": "completed",
                "changed_paths": [],
                "report": "no changes",
            },
        ),
    )
    before_head = run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip()

    # 同じ run を rollback して、消失時の同期と通常の調査結果保存を両方検査する。
    for target_exists in (False, True):
        if not target_exists:
            (context.run_worktree / "README.md").unlink()
        with pytest.raises(CmocError, match="想定外差分") as error:
            refactor_module._run_refactor_unit(
                context, "README.md", [], progress=refactor_module._RefactorProgress()
            )

        assert "memo/unexpected.md" in error.value.detail
        assert "late-realization.md" in error.value.detail
        assert run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip() == (
            before_head
        )
        refactor_module.rollback_work_unit(context.run_worktree)


@pytest.fixture
def refactor_cli(
    refactor_after_preprocess,
    real_refactor_builder,
    monkeypatch,
    tmp_path,
    nonpersistent_codex_ids,
):
    """実際の依頼・出力検証・巡回処理に Fake Codex CLI を接続する。"""
    setup_codex_home(tmp_path, monkeypatch)
    monkeypatch.setattr(
        refactor_module, "build_refactor_request", real_refactor_builder
    )
    return refactor_after_preprocess


def _review_reply(status, paths, report):
    stdout = (
        '{"type":"thread.started","thread_id":"019efe07-4886-7423-b252-625febbe31eb"}\n'
        '{"type":"turn.completed"}\n'
    )
    return (
        0,
        stdout,
        json.dumps({"status": status, "changed_paths": paths, "report": report}),
    )


@pytest.mark.parametrize(
    "forbidden",
    [
        ".cmoc/gt/realization/refactor/state.json",
        "decision/unexpected.md",
        "reference/spec.md",
    ],
)
def test_refactor_rejects_out_of_scope_changes_after_path_validation(
    refactor_cli, monkeypatch, forbidden
):
    """両区分の申告が一致しても、権限外の変更があれば全体を取り消す。"""
    root, _, state_path = refactor_cli

    def edit(index, call):
        if index == 1:
            worktree = call["cwd"]
            with (worktree / forbidden).open("a") as file:
                file.write("\n")
            (worktree / "README.md").write_text("changed")
            (worktree / "spec/rule.md").write_text("new")

    artifacts = ["README.md", "spec/rule.md"]
    replies = [_review_reply("completed", artifacts, "確認済み")]
    if forbidden.startswith(".cmoc/"):
        # 巡回記録を申告に加えても、成果物の一部として受理しない。
        replies.insert(
            0, _review_reply("completed", [*artifacts, forbidden], "確認済み")
        )
    calls = script_codex_calls(
        monkeypatch,
        replies,
        on_call=edit,
    )
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 1 and len(calls) == len(replies), result.output
    if len(calls) == 2:
        assert forbidden in calls[1]["prompt"]
    assert "refactor agent が spec・realization 以外を変更しました" in result.output
    assert forbidden in result.output
    assert forbidden in report_section(
        detail_path(terminal_primary_report(result)).read_text(), "Error"
    )
    assert _state(state_path)["run"]["state"] == "error"
    worktree = calls[0]["cwd"]
    if (root / forbidden).exists():
        assert (worktree / forbidden).read_bytes() == (root / forbidden).read_bytes()
    else:
        assert not (worktree / forbidden).exists()
    assert not worktree_change_paths(worktree)


def test_refactor_rejects_unreported_changed_paths(refactor_cli, monkeypatch):
    """本文中の変更説明では申告漏れを補えず、補正を使い切ると取り消す。"""
    root, _, state_path = refactor_cli

    def edit(index, call):
        if index == 1:
            (call["cwd"] / "README.md").write_text("fixed\n")
            (call["cwd"] / "unattributed.py").write_text("unexpected\n")
            (call["cwd"] / "spec/rule.md").write_text("updated\n")

    calls = script_codex_calls(
        monkeypatch,
        [
            _review_reply("completed", ["README.md", "unattributed.py"], "spec も変更"),
            _review_reply("completed", ["spec/rule.md"], "実装も変更"),
            _review_reply(
                "completed", ["spec/rule.md", "README.md"], "unattributed.py も変更"
            ),
        ],
        on_call=edit,
    )
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 1 and len(calls) == 3, result.output
    assert "spec/rule.md" in calls[1]["prompt"]
    assert all("unattributed.py" in call["prompt"] for call in calls[1:])
    assert _state(state_path)["run"]["state"] == "error"
    worktree = calls[0]["cwd"]
    assert (worktree / "README.md").read_text() == "# repo\n"
    assert not (worktree / "unattributed.py").exists()
    assert not worktree_change_paths(worktree)
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "Accepted incomplete report" not in report
    assert "- committed processing units: 0" in report


def test_refactor_changed_path_postcondition_reports_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """申告集合と初回 call の実差分が異なる場合は補正用エラーを返す。"""
    monkeypatch.setattr(
        refactor_module,
        "unexpected_agent_paths",
        lambda _context, _paths: [],
    )

    issues = refactor_module._changed_path_postcondition(
        SimpleNamespace(),
        {
            "status": "incomplete",
            "changed_paths": ["README.md"],
            "report": "検証未完了",
        },
        frozenset({"README.md", "added.py"}),
    )

    assert len(issues) == 1
    assert issues[0].location == "changed_paths"
    assert issues[0].expected == "['README.md', 'added.py']"
    assert issues[0].observed == "['README.md']"


def test_refactor_changed_path_postcondition_compares_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """changed_paths の順序や重複によらず集合として照合する。"""
    monkeypatch.setattr(
        refactor_module,
        "unexpected_agent_paths",
        lambda _context, _paths: [],
    )

    issues = refactor_module._changed_path_postcondition(
        SimpleNamespace(),
        {
            "status": "completed",
            "changed_paths": ["README.md", "added.py", "README.md"],
            "report": "確認済み",
        },
        frozenset({"README.md", "added.py"}),
    )

    assert not issues


def test_refactor_rejects_agent_commit_and_rolls_back_unit(
    refactor_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """refactor agent の commit が処理単位をすり抜けず、開始 HEAD へ戻る。

    根拠: {{work-root}}/spec/app_spec/sub_command/realization_refactor.md
    """
    root, _session_branch, state_path = refactor_after_preprocess

    def fake_refactor(
        parameter: AgentCallParameter,
        **_kwargs: object,
    ) -> SimpleNamespace:
        """agent が realization file を直接 commit する状態を再現する。"""
        worktree = parameter.agent_call_cwd
        (worktree / "README.md").write_text("agent commit\n")
        run_git(worktree, "add", "README.md")
        run_git(worktree, "commit", "-m", "agent commit")
        return SimpleNamespace(
            returncode=0,
            output_json={
                "status": "completed",
                "changed_paths": ["README.md"],
                "report": "fake full quality gate passed",
            },
        )

    monkeypatch.setattr(refactor_module, "run_codex_exec", fake_refactor)
    _stop_after_cycles(monkeypatch)

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1
    assert "refactor agent が git commit を実行しました。" in result.output
    assert _state(state_path)["run"]["state"] == "error"
    parts = _state(state_path)["run"]["branch"].split("/")
    worktree = root / ".cmoc" / "gu" / "worktree" / parts[2] / parts[3]
    assert (worktree / "README.md").read_text() == "# repo\n"
    assert (
        "agent commit"
        not in run_git(worktree, "log", "--format=%s").stdout.splitlines()
    )
    assert run_git(worktree, "status", "--porcelain").stdout == ""


@pytest.mark.usefixtures("apply_after_preprocess")
def test_apply_report_failure_after_joinable_publication_sets_error_state(
    ready_join_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功処理後の fork report failure でも run state と report を一致させる。"""
    # 同期の実結合は automatically_joins_changes_and_noop に残し、
    # ここでは管理 file の初期同期と、その差分の merge commit を重ねない。
    _root, _session_branch, state_path = ready_join_session
    monkeypatch.setattr(
        apply_module,
        "run_codex_exec",
        lambda parameter, **_kwargs: _apply_output(parameter),
    )
    original_write_report = apply_module.write_workload_report
    report_states = []

    def fail_completed_report(*args: object, **kwargs: object) -> Path:
        """最初の completed report だけを失敗させる。"""
        report_states.append(_state(state_path)["run"]["state"])
        if len(report_states) == 1:
            raise RuntimeError("completed report failed")
        return original_write_report(*args, **kwargs)

    monkeypatch.setattr(apply_module, "write_workload_report", fail_completed_report)

    result = runner.invoke(
        app,
        ["decision", "apply"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1
    assert report_states == ["joinable", "error"]
    assert _state(state_path)["run"]["state"] == "error"
    report = terminal_primary_report(result)
    assert 'state_after: "error"' in detail_path(report).read_text()


def test_refactor_report_failure_after_joinable_publication_sets_error_state(
    refactor_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """refactor の fork report failure でも run state と report を一致させる。"""
    _root, _session_branch, state_path = refactor_after_preprocess
    monkeypatch.setattr(
        refactor_module,
        "_initialize_cycle",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    original_write_report = refactor_module.write_workload_report
    report_states: list[str] = []

    def fail_first_report(*args: object, **kwargs: object) -> Path:
        """joinable 公開後の最初の report 保存だけを失敗させる。"""
        report_states.append(_state(state_path)["run"]["state"])
        if len(report_states) == 1:
            raise RuntimeError("joinable report failed")
        return original_write_report(*args, **kwargs)

    monkeypatch.setattr(refactor_module, "write_workload_report", fail_first_report)

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1
    assert report_states == ["joinable", "error"]
    assert _state(state_path)["run"]["state"] == "error"
    report = terminal_primary_report(result)
    assert 'state_after: "error"' in detail_path(report).read_text()


@pytest.mark.parametrize("stored_running_run", ["decision_apply"], indirect=True)
def test_apply_error_preserves_unreadable_process_tracking(
    stored_running_run: EditingRunContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """apply error cleanup が検証不能な process tracking を削除しない。"""
    # fork→error cleanup と実 Git の rollback は遅延 commit の CLI test に残す。
    # ここでは tracking の読取・削除、state 遷移、report 保存を実処理で検査する。
    context = replace(stored_running_run, state_before="ready")
    tracking_path = run_process_id_path(context.repo, context.session_id)
    tracking_path.parent.mkdir(parents=True)
    tracking_path.write_bytes(b"\xff")
    rolled_back = []
    monkeypatch.setattr(apply_module, "rollback_work_unit", rolled_back.append)
    monkeypatch.setattr(apply_module, "tree_changes", lambda *_args: [])

    report = apply_module._record_error(
        context,
        context.session_fork_commit,
        None,
        RuntimeError("agent failed"),
        agent_head=context.run_fork_commit,
    )

    # 停止を確認できない書き込み元がある間は作業先を保つ。
    assert rolled_back == []
    assert _state(context.state_path)["run"]["state"] == "error"
    assert tracking_path.read_bytes() == b"\xff"
    report_text = report.read_text()
    assert 'state_after: "error"' in report_text
    assert "exit_code: 1" in report_text
    assert "agent failed" in report_text
    assert "Codex child stop failed" in report_text
    assert "run process tracking を検証できません。" in report_text


@pytest.mark.parametrize("interrupted", [False, True])
def test_refactor_terminal_report_survives_change_inspection_failure(
    refactor_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
    interrupted: bool,
) -> None:
    """確認不能な差分を空として扱わず terminal report と state を保存する。"""
    root, _session_branch, state_path = refactor_after_preprocess
    # report の故障検査には巡回・agent call の準備が不要。実 CLI の終端処理は通す。
    # agent 作業の rollback は test_refactor_interrupt_rolls_back_current_unit_and_is_joinable
    # と test_refactor_rejects_unverified_changes_and_rolls_back に残す。
    cycle_failed = False

    def fail_cycle(*_args: object, **_kwargs: object) -> NoReturn:
        """巡回開始時に error または user interruption を再現する。"""
        nonlocal cycle_failed
        cycle_failed = True
        if interrupted:
            raise KeyboardInterrupt()
        raise RuntimeError("cycle failed")

    monkeypatch.setattr(
        refactor_module,
        "_initialize_cycle",
        fail_cycle,
    )
    monkeypatch.setattr(
        refactor_module,
        "tree_changes",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("git diff unavailable")
        ),
    )

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert cycle_failed
    expected_state = "ready" if interrupted else "error"
    expected_reason = "user_interruption" if interrupted else "error"
    assert result.exit_code == (0 if interrupted else 1)
    assert _state(state_path)["run"]["state"] == expected_state
    reports = list(
        (root / ".cmoc" / "gu" / "report" / "realization" / "refactor").glob("*.md")
    )
    assert len(reports) == 1
    report_text = detail_path(reports[0]).read_text()
    assert "change inspection failed" in report_text
    assert "## Changed paths\n\n- unavailable" in report_text
    assert f'completion_reason: "{expected_reason}"' in report_text


@pytest.mark.usefixtures("apply_after_preprocess")
def test_apply_error_cleanup_rejects_delayed_agent_commit_when_inspection_fails(
    ready_content_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """中断後に child を停止して遅延 commit を戻し、差分検査失敗も report する。"""
    # {{work-root}}/spec/app_spec/sub_command/decision_apply.md
    # child 停止→rollback と、その後の差分取得失敗は同じ cleanup で検証する。
    # 中断・遅延 commit 除去・report 保存に個別の session/run を準備しない。
    root, _session_branch, state_path = ready_content_session
    run_worktree: Path | None = None
    child = SimpleNamespace(process_id=123, start_time=456, process_group_id=123)
    tracked = SimpleNamespace(child_processes=(child,))
    events: list[str] = []
    original_rollback = apply_module.rollback_work_unit

    def fail_apply(
        parameter: AgentCallParameter,
        **kwargs: object,
    ) -> NoReturn:
        """本命 agent の中断後に error cleanup へ進む状態を再現する。"""
        nonlocal run_worktree
        run_worktree = parameter.agent_call_cwd
        raise KeyboardInterrupt("agent interrupted")

    def delayed_agent_commit(process: object) -> None:
        """停止処理の直前に agent child が commit した状態を再現する。"""
        assert process is child
        events.append("stop")
        assert run_worktree is not None
        (run_worktree / "README.md").write_text("delayed agent commit\n")
        run_git(run_worktree, "add", "README.md")
        run_git(run_worktree, "commit", "-m", "delayed agent commit")

    def record_rollback(worktree: Path) -> None:
        """child 停止後に本来の rollback が実行されることを確認する。"""
        events.append("rollback")
        original_rollback(worktree)

    monkeypatch.setattr(apply_module, "run_codex_exec", fail_apply)
    monkeypatch.setattr(
        runtime_run_module,
        "read_run_process_id",
        lambda *_args: tracked,
    )
    monkeypatch.setattr(
        runtime_run_module,
        "stop_child_process_group",
        delayed_agent_commit,
    )
    monkeypatch.setattr(apply_module, "rollback_work_unit", record_rollback)
    monkeypatch.setattr(
        apply_module,
        "tree_changes",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("git diff unavailable")
        ),
    )

    result = runner.invoke(
        app,
        ["decision", "apply"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1
    assert events == ["stop", "rollback"]
    assert _state(state_path)["run"]["state"] == "error"
    assert run_worktree is not None
    assert (run_worktree / "README.md").read_text() == "# repo\n"
    assert (
        "delayed agent commit"
        not in run_git(run_worktree, "log", "--format=%s").stdout.splitlines()
    )
    report_path = terminal_primary_report(result)
    reports = list(
        (root / ".cmoc" / "gu" / "report" / "decision" / "apply").glob("*.md")
    )
    assert reports == [report_path]
    report_text = detail_path(report_path).read_text()
    assert 'state_after: "error"' in report_text
    assert 'completion_reason: "error"' in report_text
    assert "exit_code: 1" in report_text
    assert "KeyboardInterrupt('agent interrupted')" in report_text
    assert "agent commit cleanup failed" in report_text
    assert "change inspection failed" in report_text
    assert "git diff unavailable" in report_text
    assert "## Changed paths\n\n- unavailable" in report_text


@pytest.mark.usefixtures("apply_after_preprocess")
@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("process tracking setup failed"),
        CmocError("process tracking setup failed", [], "tracking path"),
    ],
)
def test_apply_start_failure_after_run_publish_is_reported(
    ready_run_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
) -> None:
    """run state 公開後の初期化失敗でも apply fork report を残す。

    根拠: {{work-root}}/spec/app_spec/sub_command/decision_apply.md。
    """

    root, _session_branch, state_path = ready_run_session

    def fail_process_tracking(*_args: object, **_kwargs: object) -> None:
        """process tracking 初期化の失敗を再現する。"""
        raise failure

    monkeypatch.setattr(
        lifecycle_module,
        "write_run_process_id",
        fail_process_tracking,
    )

    result = runner.invoke(
        app,
        ["decision", "apply"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1
    assert _state(state_path)["run"]["state"] == "error"
    reports = list(
        (root / ".cmoc" / "gu" / "report" / "decision" / "apply").glob("*.md")
    )
    assert len(reports) == 1
    assert terminal_primary_report(result) == reports[0]
    assert 'state_before: "ready"' in detail_path(reports[0]).read_text()


@pytest.mark.parametrize("workload", ["apply", "refactor"])
def test_workload_start_failure_does_not_recover_existing_error_run(
    ready_run_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
    workload: str,
) -> None:
    """開始拒否時に既存 error run を回収せず、保存済み state と内容を保つ。"""
    # 開始拒否は run の Git 資源を解決する前に行うため、linked worktree は不要。
    # 実 Git を使う開始失敗は start_failure_after_run_publish_is_reported、
    # 回収時の所有権判定は recover_started_run_rejects_run_owned_by_other_process に残す。
    root, session_branch, path = ready_run_session
    state = SessionState.from_dict(_state(path))
    state.run = RunPart(
        state="error",
        kind="decision_apply" if workload == "apply" else "realization_refactor",
        branch=RUN_BRANCH,
        fork_commit=state.session.session_fork_commit,
    )
    write_state(path, state)
    state_before = path.read_bytes()
    worktree = root / ".cmoc/gu/worktree" / SESSION_ID / RUN_ID
    worktree.mkdir(parents=True)
    (worktree / "README.md").write_text("existing error run\n")

    module = apply_module if workload == "apply" else refactor_module
    preprocess = Mock()
    monkeypatch.setattr(
        runtime_cli if workload == "apply" else module,
        "run_doctor_preprocess",
        preprocess,
    )
    recover = Mock()
    monkeypatch.setattr(module, "recover_started_run", recover)

    result = runner.invoke(
        app,
        ["decision", workload] if workload == "apply" else [workload],
        catch_exceptions=False,
    )

    assert result.exit_code == 1, result.output
    assert "editing run を開始できる session state ではありません。" in result.output
    checks = report_section(
        detail_path(terminal_primary_report(result)).read_text(), "検証範囲"
    )
    assert "編集 run の開始条件: 成立を確認できません" in checks
    recover.assert_not_called()
    assert path.read_bytes() == state_before
    assert (worktree / "README.md").read_text() == "existing error run\n"
    assert current_branch(root) == session_branch
    if workload == "apply":
        preprocess.assert_called_once_with(root)
    else:
        preprocess.assert_called_once_with(root, rollback_on_interruption=True)


def test_start_run_rechecks_session_branch_under_lock(
    ready_run_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fork の事前検査後に branch が変わっても別 session の run を作成しない。"""
    root, _session_branch, state_path = ready_run_session
    state_before = state_path.read_bytes()
    original_ready = lifecycle_module.require_ready_session
    changed_branch = "cmoc/session/changed-before-fork"

    def switch_branch_after_ready_check():
        ready = original_ready()
        run_git(root, "switch", "-c", changed_branch)
        return ready

    monkeypatch.setattr(
        lifecycle_module,
        "require_ready_session",
        switch_branch_after_ready_check,
    )

    with pytest.raises(CmocError, match="current branch が lock 内で変更"):
        start_editing_run("decision_apply")

    assert state_path.read_bytes() == state_before
    assert current_branch(root) == changed_branch
    assert not list((root / ".cmoc" / "gu" / "worktree").glob("*/*"))


@pytest.mark.parametrize(
    "command",
    [["decision", "apply"], ["session", "join"], ["session", "abandon"]],
    ids=["start", "join", "abandon"],
)
def test_session_operations_recheck_run_cleanup_under_lock(
    ready_join_session, monkeypatch, command
):
    """待機中に別 run が ready 初期化直後に停止したら、後処理を優先する。"""
    root, branch, path = ready_join_session
    lock = git_module.git_common_dir(root) / "cmoc-session-fork.lock"
    flock = fcntl.flock
    record = None

    def stop_before_lock(fd, operation):
        # 事前検査の後、実際の排他取得の直前に no-op join の未完了記録を残す。
        nonlocal record
        if operation == fcntl.LOCK_EX and lock.exists() and os.path.samefile(fd, lock):
            assert record is None
            context = _prepare_run(ready_join_session, kind="realization_refactor")
            head = context.run_fork_commit
            record = join_state_module.JoinRecord(
                context,
                original_source_head=head,
                target_head=head,
                prepared_head=head,
                target_commit=head,
                target_tree=merge_module.tree_id(root, head),
                preparation_started=True,
                import_started=True,
                imported=True,
                hook="none",
                workload_post_join=True,
            )
            record.save()
            state = SessionState.from_dict(_state(path))
            state.run = RunPart()
            write_state(path, state)
        return flock(fd, operation)

    monkeypatch.setattr(fcntl, "flock", stop_before_lock)
    monkeypatch.setattr(runtime_cli, "run_doctor_preprocess", Mock())
    new_run_target = Mock(side_effect=AssertionError("new run started"))
    monkeypatch.setattr(lifecycle_module, "new_run_target", new_run_target)
    result = runner.invoke(app, command, catch_exceptions=False)

    assert result.exit_code == 1, result.output
    assert record is not None
    new_run_target.assert_not_called()
    assert current_branch(root) == branch
    state = SessionState.from_dict(_state(path))
    assert state.session.state == "active"
    assert state.run == RunPart(
        "error", "realization_refactor", RUN_BRANCH, record.context.run_fork_commit
    )
    assert record.context.run_worktree.is_dir()
    assert join_state_module.load_join_record(root, SESSION_ID) == record
    report = detail_path(terminal_primary_report(result)).read_text()
    for text in (result.output, report_section(report, "次の操作")):
        assert "cmoc run join" in text and "cmoc run abandon" not in text


def test_start_run_rechecks_pending_session_join_under_lock(
    ready_run_session, monkeypatch
):
    """session join が準備を記録して停止したら active・ready でも開始しない。"""
    root, branch, path = ready_run_session
    original_ready = lifecycle_module.require_ready_session
    before = path.read_bytes()

    def stop_after_ready_check():
        ready = original_ready()
        home = ready[4].session.session_home_branch
        record = SessionJoinRecord(
            merge_module.MergeContext(root, SESSION_ID, branch, root, home, root),
            original_source_head=git_module.head_commit(root),
            preparation_started=True,
            pending_action="doctor",
        )
        record.save()
        return ready

    monkeypatch.setattr(
        lifecycle_module, "require_ready_session", stop_after_ready_check
    )
    with pytest.raises(CmocError, match="session join の復旧") as error:
        start_editing_run("decision_apply")

    assert "cmoc session join" in " ".join(error.value.next_actions)
    assert pending_session_join(root, root) is not None
    assert path.read_bytes() == before
    assert not list((root / ".cmoc" / "gu" / "worktree").glob("*/*"))


@pytest.mark.parametrize("interrupted_before_tracking", [False, True])
def test_refactor_start_error_does_not_recover_competing_run(
    refactor_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
    interrupted_before_tracking: bool,
) -> None:
    """開始失敗や中断で別 invocation の run を回収しない。"""
    root, session_branch, state_path = refactor_after_preprocess
    original_start = refactor_module.start_editing_run

    def competing_start(kind: str) -> EditingRunContext:
        """別 invocation が lock 内で run を公開した後の競合を再現する。"""
        context = original_start(kind)
        if interrupted_before_tracking:
            run_process_id_path(context.repo, context.session_id).unlink()
            raise KeyboardInterrupt
        raise CmocError(
            "別の editing run が先に開始されました。",
            [],
            "simulated concurrent start",
        )

    monkeypatch.setattr(refactor_module, "start_editing_run", competing_start)

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == (0 if interrupted_before_tracking else 1)
    assert _state(state_path)["run"]["state"] == "running"
    assert current_branch(root) == session_branch


def test_recover_started_run_rejects_run_owned_by_other_process(
    stored_running_run: EditingRunContext,
) -> None:
    """別 process の tracking を持つ active run を recovery 対象にしない。"""
    context = stored_running_run
    # 同じ process の tracking は回収でき、PID だけ異なる場合に拒否する。
    runtime_run_module.write_run_process_id(
        context.repo, context.session_id, os.getpid()
    )
    recovered = lifecycle_module.recover_started_run(context.kind)
    assert recovered is not None
    assert recovered.run_worktree == context.run_worktree
    assert recovered.state_before == "ready"
    tracked = runtime_run_module.read_run_process_id(context.repo, context.session_id)
    assert tracked is not None and tracked.start_time is not None
    tracking_path = run_process_id_path(context.repo, context.session_id)
    tracking_path.write_text(f"{tracked.process_id + 1} {tracked.start_time}\n")
    state_before = context.state_path.read_bytes()
    tracking_before = tracking_path.read_bytes()

    assert lifecycle_module.recover_started_run(context.kind) is None
    assert context.state_path.read_bytes() == state_before
    assert tracking_path.read_bytes() == tracking_before
    assert context.run_worktree.exists()


def test_recover_started_run_rejects_unreadable_process_tracking(
    stored_running_run: EditingRunContext,
) -> None:
    """壊れた tracking を未作成として別 process の run recovery に使わない。"""
    context = stored_running_run
    tracking_path = run_process_id_path(context.repo, context.session_id)
    tracking_path.parent.mkdir(parents=True)
    tracking_path.write_text("not a process identity\n")
    state_before = context.state_path.read_bytes()

    assert lifecycle_module.recover_started_run(context.kind) is None
    assert context.state_path.read_bytes() == state_before
    assert tracking_path.read_text() == "not a process identity\n"
    assert context.run_worktree.exists()


def test_run_join_accepts_realization_changes_with_session_reference_change(
    ready_join_session: tuple[Path, str, Path],
) -> None:
    """run の変更・rename・削除を受理し、session の reference 更新も保持する。"""
    # 想定内の差分を同じ run に揃え、repository・doctor・merge の準備を共有する。
    # rename 元と削除対象は fork 前に追跡し、欠落 path の分類も実 Git で検査する。
    root, _session_branch, state_path = ready_join_session
    (root / "rename.md").write_text("rename source\n")
    (root / "delete.md").write_text("delete source\n")
    commit_work_unit(root, "seed rename and delete sources")
    _mark_refactor_target_investigated(root, "reference/spec.md")
    context = _prepare_run(ready_join_session)
    (context.run_worktree / "README.md").write_text("realized\n")
    (context.run_worktree / "rename.md").rename(context.run_worktree / "renamed.md")
    (context.run_worktree / "delete.md").unlink()
    commit_work_unit(
        context.run_worktree, "modify, rename and delete realization files"
    )
    (root / "reference" / "spec.md").write_text("session reference change\n")
    run_git(root, "add", "reference/spec.md")
    run_git(root, "commit", "-m", "session reference change")

    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    assert (root / "README.md").read_text() == "realized\n"
    assert not (root / "rename.md").exists()
    assert (root / "renamed.md").read_text() == "rename source\n"
    assert not (root / "delete.md").exists()
    assert (root / "reference" / "spec.md").read_text() == "session reference change\n"
    diff_base = _state(state_path)["session"]["last_joined_apply_fork_commit"]
    assert diff_base == context.run_fork_commit
    assert (
        "session reference change"
        in run_git(root, "diff", diff_base, "HEAD", "--", "reference/spec.md").stdout
    )


def test_run_join_from_run_worktree_allows_doctor_state_sync(
    ready_join_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run worktree からの join でも doctor state 同期を許可する。"""
    root, _session_branch, _state_path = ready_join_session
    _mark_refactor_target_investigated(root, "README.md")
    context = _prepare_run(ready_join_session)
    (context.run_worktree / "README.md").write_text("realized\n")
    commit_work_unit(context.run_worktree, "run change")
    monkeypatch.chdir(context.run_worktree)

    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert result.exit_code == 0
    assert (root / "README.md").read_text() == "realized\n"


def test_run_join_uses_post_doctor_head_only_for_integration(
    ready_join_session, tmp_path, monkeypatch, nonpersistent_codex_ids
):
    """管理 commit は workload の差分検査から除き、解消依頼の target に含める。"""
    root, _, _ = ready_join_session
    setup_codex_home(tmp_path, monkeypatch)
    context = _prepare_run(ready_join_session)
    source = context.run_worktree
    (source / "README.md").write_text("run\n")
    original = commit_work_unit(source, "run result")
    (root / "README.md").write_text("session\n")
    baseline = commit_work_unit(root, "session change")
    monkeypatch.chdir(source)
    updates = []

    def doctor(worktree, **_kwargs):
        assert worktree == source
        managed = worktree / ".agents" / "managed.md"
        managed.parent.mkdir(exist_ok=True)
        managed.write_text("doctor update\n")
        updates.append(commit_work_unit(worktree, "doctor repair"))

    def resolve(_index, call):
        assert Path(call["cwd"]) == source
        (source / "README.md").write_text("run\nsession\n")

    monkeypatch.setattr(run_join_module, "run_doctor_preprocess", doctor)
    calls = script_codex_calls(
        monkeypatch,
        [
            (
                0,
                '{"type":"turn.completed"}\n',
                json.dumps({"status": "resolved", "report": "統合済み"}),
            )
        ],
        on_call=resolve,
    )
    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    [target] = updates
    [call] = calls
    assert target and target != original
    definitions = assert_prompt_roots(call["prompt"], root, source)
    assert definitions["{{target_commit}}"] == target
    assert definitions["{{source_commit}}"] == baseline
    metadata = report_metadata(detail_path(terminal_primary_report(result)).read_text())
    assert metadata["original_run_head"] == original
    assert metadata["join_diff_end"] == {"same_as": "original_run_head"}
    assert (root / ".agents/managed.md").read_text() == "doctor update\n"


def test_run_join_from_run_worktree_tracks_main_doctor_repairs(
    ready_join_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run 起点の doctor が session 側へ行う修復も join の許可差分に含める。"""
    root, _session_branch, _state_path = ready_join_session
    gitignore = root / ".gitignore"
    gitignore.write_text(gitignore.read_text().replace("/.cmoc/gu/\n", ""))
    run_git(root, "add", ".gitignore")
    run_git(root, "commit", "-m", "create stale cmoc ignore")

    context = _prepare_run(ready_join_session)
    monkeypatch.chdir(context.run_worktree)

    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    assert "/.cmoc/gu/" in gitignore.read_text()


def test_run_join_from_run_worktree_preserves_prior_session_doctor_path_change(
    ready_join_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """doctor と同じ path の先行 session 差分も統合する。"""
    root, _session_branch, state_path = ready_join_session
    context = _prepare_run(ready_join_session)
    gitignore = root / ".gitignore"
    gitignore.write_text("user session change\n")
    run_git(root, "add", ".gitignore")
    run_git(root, "commit", "-m", "change cmoc ignore policy")
    monkeypatch.chdir(context.run_worktree)

    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    assert "user session change" in gitignore.read_text()
    assert _state(state_path)["run"]["state"] == "ready"


def test_run_join_rejects_incomplete_config_without_rewriting(
    ready_join_session: tuple[Path, str, Path],
) -> None:
    """通常起動は設定の不足を補完せず、join 前に失敗して入力を保つ。"""
    root, _session_branch, _state_path = ready_join_session
    config = root / ".cmoc" / "gt" / "config.json"
    config_data = json.loads(config.read_text())
    config_data.pop("num_parallel")
    config.write_text(json.dumps(config_data, indent=2) + "\n")
    run_git(root, "add", ".cmoc/gt/config.json")
    run_git(root, "commit", "-m", "create stale doctor config")
    context = _prepare_run(ready_join_session)

    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert result.exit_code == 1, result.output
    assert context.run_worktree.exists()
    assert run_git(root, "branch", "--list", context.run_branch).stdout.strip()
    assert config.is_file()
    assert "num_parallel" not in json.loads(config.read_text())
    checks = report_section(
        detail_path(terminal_primary_report(result)).read_text(), "検証範囲"
    )
    assert "取り込みの事前条件: 未完了" in checks
    assert "取り込み対象の差分検査: 未実行" in checks


def test_ready_session_reuses_root_queries_but_refreshes_conditions(
    ready_run_session, monkeypatch
):
    """開始条件の root 探索を共有し、次回の branch・state・差分は再検査する。"""
    root, session_branch, state_path = ready_run_session
    queries = Counter()
    original_run = git_module.subprocess.run

    def record_query(argv, *args, **kwargs):
        if argv[0] == "git":
            queries[tuple(argv[1:])] += 1
        return original_run(argv, *args, **kwargs)

    def inspect():
        queries.clear()
        with monkeypatch.context() as probe:
            probe.setattr(git_module.subprocess, "run", record_query)
            ready = lifecycle_module.require_ready_session()
        assert ready[:4] == (root, root, SESSION_ID, state_path)
        assert ready[4].run.state == "ready"
        assert queries and max(queries.values()) == 1
        assert (
            sum(count for argv, count in queries.items() if "--show-toplevel" in argv)
            == 1
        )

    inspect()
    dirty = root / "uncommitted.txt"
    dirty.write_text("uncommitted\n")
    with pytest.raises(CmocError, match="未コミット差分"):
        inspect()
    dirty.unlink()
    inspect()

    before = state_path.read_bytes()
    state = _state(state_path)
    state["session"]["state"] = "joined"
    state_path.write_text(json.dumps(state))
    with pytest.raises(CmocError, match="session state ではありません"):
        inspect()
    state_path.write_bytes(before)
    inspect()

    run_git(root, "switch", "--detach")
    with pytest.raises(CmocError, match="detached HEAD"):
        inspect()
    run_git(root, "switch", session_branch)
    inspect()


def test_resolve_active_run_reuses_placement_queries_but_refreshes_state_and_worktrees(
    ready_run_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """配置の重複照会を避け、解決ごとの state と worktree の再検査を保つ。"""
    root, _session_branch, state_path = ready_run_session
    context = _prepare_run(ready_run_session)
    queries = Counter()
    original_run = git_module.subprocess.run

    def record_query(argv, *args, **kwargs):
        if argv[0] == "git":
            queries[(kwargs.get("cwd"), tuple(argv[1:]))] += 1
        return original_run(argv, *args, **kwargs)

    def inspect(anchor, expected_state):
        queries.clear()
        with monkeypatch.context() as probe:
            probe.chdir(anchor)
            probe.setattr(git_module.subprocess, "run", record_query)
            active, state = lifecycle_module.resolve_active_run({"joinable", "error"})
        assert active.repo == active.session_worktree == root
        assert active.run_worktree == context.run_worktree
        assert active.run_branch == state.run.branch == context.run_branch
        assert active.state_before == state.run.state == expected_state
        # 時間閾値を使わず、同じ配置照会の process 起動と呼び出し間の持ち越しを検出する。
        assert queries and max(queries.values()) == 1
        assert queries[(root, ("worktree", "list", "--porcelain", "-z"))] == 1

    for anchor in (root, context.run_worktree):
        inspect(anchor, "joinable")

    state = _state(state_path)
    state["run"]["state"] = "error"
    state_path.write_text(json.dumps(state))
    inspect(root, "error")

    # 登録先の欠損・directory 置換を成功済みの解決結果で隠さず、復旧後も再検査する。
    moved = context.run_worktree.with_name(f"{context.run_worktree.name}-moved")
    context.run_worktree.rename(moved)
    with pytest.raises(CmocError, match="worktree が管理 path と一致しません"):
        inspect(root, "error")
    context.run_worktree.mkdir()
    with pytest.raises(CmocError, match="worktree が管理 path と一致しません"):
        inspect(root, "error")
    context.run_worktree.rmdir()
    moved.rename(context.run_worktree)
    inspect(root, "error")

    # 実体が残っていても、branch の checkout 登録が変われば次の解決で拒否する。
    run_git(context.run_worktree, "switch", "--detach")
    with pytest.raises(CmocError, match="worktree が管理 path と一致しません"):
        inspect(root, "error")
    run_git(context.run_worktree, "switch", context.run_branch)
    inspect(root, "error")

    # run 起点でも session branch の登録が必要で、復旧後の一覧は取り直す。
    run_git(root, "switch", "--detach")
    with pytest.raises(CmocError, match="branch の worktree を特定できません"):
        inspect(context.run_worktree, "error")
    run_git(root, "switch", context.session_branch)
    inspect(root, "error")


def test_join_record_reuses_placement_queries_but_refreshes_saved_record_and_worktree(
    ready_run_session, monkeypatch
):
    """復旧記録の取得内だけ配置を共有し、次回の保存内容と Git 登録を再検査する。"""
    context = _prepare_run(ready_run_session)
    queries = Counter()
    original_run = git_module.subprocess.run

    def record_query(argv, *args, **kwargs):
        if argv[0] == "git":
            queries[(kwargs.get("cwd"), tuple(argv[1:]))] += 1
        return original_run(argv, *args, **kwargs)

    def inspect(*, load_existing=False):
        queries.clear()
        with monkeypatch.context() as probe:
            probe.setattr(git_module.subprocess, "run", record_query)
            record = (
                join_state_module.load_join_record(context.repo, context.session_id)
                if load_existing
                else join_state_module.join_record(context)
            )
        assert record is not None
        assert record.context == context
        assert record.original_source_head == context.run_fork_commit
        # 初回保存と直接の読込の双方で、同じ配置照会の再起動を防ぐ。
        assert queries and max(queries.values()) == 1, queries
        return record

    record = inspect()
    assert not record.finished
    for load_existing in (False, True):
        assert not inspect(load_existing=load_existing).finished
    record.finished = True
    record.save()
    for load_existing in (False, True):
        assert inspect(load_existing=load_existing).finished

    # 記録が正常でも session の登録が変われば拒否し、復旧後は取り直す。
    run_git(context.session_worktree, "switch", "--detach")
    for load_existing in (False, True):
        with pytest.raises(CmocError, match="branch の worktree を特定できません"):
            inspect(load_existing=load_existing)
    run_git(context.session_worktree, "switch", context.session_branch)
    for load_existing in (False, True):
        assert inspect(load_existing=load_existing).finished


def test_resolve_active_run_rejects_run_branch_from_another_session(
    ready_run_session: tuple[Path, str, Path],
) -> None:
    """active run の branch が state の session と異なる場合は拒否する。"""
    _root, _session_branch, state_path = ready_run_session
    state = _state(state_path)
    state["run"] = {
        "state": "running",
        "kind": "decision_apply",
        "branch": f"cmoc/run/sess_000001_2026-09-29_15-04/{RUN_ID}",
        "fork_commit": state["session"]["session_fork_commit"],
    }
    state_path.write_text(json.dumps(state, indent=2) + "\n")

    with pytest.raises(CmocError, match="branch が session state と一致しません"):
        lifecycle_module.resolve_active_run({"running"})


def test_pending_join_restores_only_the_recorded_run(ready_run_session, monkeypatch):
    """ready 初期化後は、保存した session と run が一致する場合だけ復元する。"""
    context = _prepare_run(ready_run_session)
    record = join_state_module.join_record(context)
    state = SessionState.from_dict(_state(context.state_path))
    state.run = RunPart()
    write_state(context.state_path, state)
    ready = context.state_path.read_bytes()

    # 同じ session ID の別 run からも、他 session の run を指す記録からも戻さない。
    other_run = context.run_branch.replace("run_000000", "run_000001")
    with pytest.raises(CmocError, match="現在の branch"):
        join_state_module.restore_pending_join(context.repo, other_run)
    assert context.state_path.read_bytes() == ready
    other_session = SESSION_ID.replace("sess_000000", "sess_000001")
    replace(
        record,
        context=replace(
            context,
            run_branch=f"cmoc/run/{other_session}/{RUN_ID}",
            run_worktree=context.run_worktree.parents[1] / other_session / RUN_ID,
        ),
    ).save()
    with pytest.raises(CmocError, match="join 復旧記録"):
        join_state_module.restore_pending_join(context.repo, context.session_branch)
    assert context.state_path.read_bytes() == ready

    # 同じ未完了記録で両方の worktree から解決し、復元された実体と状態を比べる。
    record.save()
    for directory in (context.run_worktree, context.session_worktree):
        monkeypatch.chdir(directory)
        write_state(context.state_path, state)
        active, restored = lifecycle_module.resolve_active_run({"error"})
        assert active == replace(context, state_before="error")
        assert restored.run == RunPart(
            "error", context.kind, RUN_BRANCH, context.run_fork_commit
        )


def test_set_run_state_rejects_overwriting_terminal_state(
    stored_running_run: EditingRunContext,
) -> None:
    """公開済み terminal state を遅延 cleanup が別 state へ変更しない。"""
    context = replace(
        stored_running_run, kind="decision_apply", state_before="joinable"
    )
    state = SessionState.from_dict(_state(context.state_path))
    state.run.state = "joinable"
    state.run.kind = context.kind
    write_state(context.state_path, state)
    state_before = context.state_path.read_bytes()
    runtime_run_module.write_run_process_id(
        context.repo, context.session_id, os.getpid()
    )
    tracking_path = run_process_id_path(context.repo, context.session_id)
    tracking_before = tracking_path.read_bytes()

    with pytest.raises(CmocError, match="state が実行中に変更されました"):
        set_run_state(context, "error")

    assert context.state_path.read_bytes() == state_before
    assert tracking_path.read_bytes() == tracking_before


def test_run_join_preserves_unexpected_paths(
    join_after_preprocess: tuple[Path, str, Path], monkeypatch
) -> None:
    """想定外追加と rename を含む成果を保ち、回収と全体の破棄を区別する。"""
    # 通常名・glob 文字・rename を同じ run に揃え、Git 準備と join を共有する。
    # realization の変更・rename・削除の受理は accepts_realization_changes_* に残す。
    unexpected_additions = ("reference/unexpected.md", "reference/unexpected[1].md")
    rename_destination = "reference/renamed.md"
    unexpected_paths = (*unexpected_additions, rename_destination)
    root, _session_branch, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "result.txt").write_text("allowed\n")
    for unexpected_path in unexpected_additions:
        (context.run_worktree / unexpected_path).write_text("unexpected\n")
    (context.run_worktree / "README.md").rename(
        context.run_worktree / rename_destination
    )
    original = commit_work_unit(context.run_worktree, "mixed run changes")
    (root / "README.md").write_text("session change\n")
    baseline = commit_work_unit(root, "session change")
    monkeypatch.setattr(
        run_join_module,
        "merge_run",
        lambda *_args: pytest.fail("merge before validation"),
    )

    for _ in range(2):
        rejected = runner.invoke(app, ["run", "join"], catch_exceptions=False)
        assert rejected.exit_code == 1
        assert "run branch に想定外差分があります" in rejected.output
        assert _state(state_path)["run"]["state"] == "error"
        report = detail_path(terminal_primary_report(rejected)).read_text()
        metadata = report_metadata(report)
        assert set(metadata["unexpected_paths"]) == set(unexpected_paths)
        for path in unexpected_paths:
            reason = metadata["unexpected_reasons"][path]
            assert path in reason and "decision_apply" in reason and "対象外" in reason
        assert "README.md" in metadata["unexpected_reasons"][rename_destination]
        for text in (rejected.output, report_section(report, "次の操作")):
            assert "Codex CLI" in text and "cmoc run abandon" in text
            assert "cmoc run join`" not in text and "--force-resolve" not in text
        assert (
            run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip()
            == original
        )
        assert run_git(root, "rev-parse", "HEAD").stdout.strip() == baseline
        assert (context.run_worktree / rename_destination).read_text() == "# repo\n"
        assert not run_git(context.run_worktree, "status", "--porcelain").stdout

    abandoned = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)
    assert abandoned.exit_code == 0, abandoned.output
    assert not context.run_worktree.exists()
    assert run_git(root, "rev-parse", "HEAD").stdout.strip() == baseline
    assert (root / "README.md").read_text() == "session change\n"


@pytest.mark.usefixtures("apply_after_preprocess")
def test_unexpected_commit_blocks_automatic_and_manual_join(
    ready_content_session, monkeypatch
):
    """自動 join の直前に確定した範囲外差分を手動でも同じ範囲で検出する。"""
    root, _, path = ready_content_session
    original = []
    join = run_join_module.join_editing_run

    def inject(context, **kwargs):
        (context.run_worktree / "reference/foreign.md").write_text("unexpected\n")
        original.append(commit_work_unit(context.run_worktree, "mixed output"))
        return join(context, **kwargs)

    monkeypatch.setattr(apply_module, "join_editing_run", inject)
    monkeypatch.setattr(
        apply_module, "run_codex_exec", lambda parameter, **_: _apply_output(parameter)
    )
    monkeypatch.setattr(run_join_module, "doctor_preprocess_for_join", Mock())
    before = run_git(root, "rev-parse", "HEAD").stdout.strip()
    for command in (["decision", "apply"], ["run", "join"]):
        failed = runner.invoke(app, command, catch_exceptions=False)
        assert failed.exit_code == 1, failed.output
        report = detail_path(terminal_primary_report(failed)).read_text()
        metadata = report_metadata(report)
        assert metadata["original_run_head"] == original[0]
        assert metadata["run_fork_commit"] == before
        assert metadata["join_diff_validation"] == "failed"
        assert "取り込み対象の差分検査: 失敗" in report_section(report, "検証範囲")
        assert metadata["merge_status"] == "not_run"
        assert "reference/foreign.md" in report and "対象外" in report
        assert "cmoc run join" not in report_section(report, "次の操作")
        assert "Codex CLI" in failed.output
        assert _state(path)["run"]["state"] == "error"
        assert run_git(root, "rev-parse", "HEAD").stdout.strip() == before
        assert (
            run_git(root, "rev-parse", metadata["run_branch"]).stdout.strip()
            == original[0]
        )


@pytest.fixture
def cleanup_ready_report(tmp_path, monkeypatch):
    report = tmp_path / "report.md"
    report.write_text("saved result\n")
    monkeypatch.setattr(
        run_join_module,
        "load_state_for_branch",
        lambda *_args: (SESSION_ID, tmp_path / "state.json", SessionState()),
    )
    monkeypatch.setattr(
        run_join_module,
        "load_join_record",
        lambda *_args: SimpleNamespace(
            context=SimpleNamespace(
                run_branch=RUN_BRANCH,
                kind="decision_apply",
                run_fork_commit="run-fork",
                session_fork_commit="session-fork",
            ),
            workload_post_join=True,
            prepared_head="prepared",
        ),
    )
    monkeypatch.setattr(run_join_module, "confirm_import", lambda _record: True)
    monkeypatch.setattr(
        run_join_module, "_cleanup_run_matches_prepared", lambda *_args: True
    )
    return report


def test_run_join_cleanup_preserves_worktree_when_removal_leaves_path(
    tmp_path: Path,
    cleanup_ready_report: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worktree removal 後も path が残る場合は branch を削除しない。"""
    run_worktree = tmp_path / "run"
    run_worktree.mkdir()
    context = EditingRunContext(
        repo=tmp_path,
        session_worktree=tmp_path / "session",
        session_id=SESSION_ID,
        state_path=tmp_path / "state.json",
        session_branch=SESSION_BRANCH,
        session_fork_commit="session-fork",
        kind="decision_apply",
        run_branch=RUN_BRANCH,
        run_fork_commit="run-fork",
        run_worktree=run_worktree,
    )
    monkeypatch.setattr(
        run_join_module,
        "run_git",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr(
        run_join_module,
        "remove_worktree",
        lambda *_args: SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr(
        run_join_module,
        "branch_exists",
        lambda *_args: pytest.fail("branch must not be deleted"),
    )

    warnings: list[str] = []
    cleanup = run_join_module.cleanup_joined_run(
        context, warnings, cleanup_ready_report
    )

    assert cleanup == "preserved"
    assert warnings == ["run worktree cleanup failed"]


def test_run_join_cleanup_warns_when_worktree_removal_raises(
    tmp_path: Path,
    cleanup_ready_report: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worktree removal の例外時も run resource を保持して warning にする。"""
    context = EditingRunContext(
        repo=tmp_path,
        session_worktree=tmp_path / "session",
        session_id=SESSION_ID,
        state_path=tmp_path / "state.json",
        session_branch=SESSION_BRANCH,
        session_fork_commit="session-fork",
        kind="decision_apply",
        run_branch=RUN_BRANCH,
        run_fork_commit="run-fork",
        run_worktree=tmp_path / "run",
    )
    context.run_worktree.mkdir()
    monkeypatch.setattr(
        run_join_module,
        "run_git",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr(
        run_join_module,
        "remove_worktree",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("cleanup failed")),
    )
    monkeypatch.setattr(
        run_join_module,
        "branch_exists",
        lambda *_args: pytest.fail(
            "branch must not be inspected after removal failure"
        ),
    )

    warnings: list[str] = []
    cleanup = run_join_module.cleanup_joined_run(
        context, warnings, cleanup_ready_report
    )

    assert cleanup == "preserved"
    assert warnings == ["run worktree cleanup failed"]


def test_run_join_cleanup_checks_branch_deletion_postcondition(
    tmp_path: Path,
    cleanup_ready_report: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """branch 削除が成功を返しても残存を検出して warning にする。"""
    run_worktree = tmp_path / "run"
    session_worktree = tmp_path / "session"
    session_worktree.mkdir()
    context = EditingRunContext(
        repo=tmp_path,
        session_worktree=session_worktree,
        session_id=SESSION_ID,
        state_path=tmp_path / "state.json",
        session_branch=SESSION_BRANCH,
        session_fork_commit="session-fork",
        kind="decision_apply",
        run_branch=RUN_BRANCH,
        run_fork_commit="run-fork",
        run_worktree=run_worktree,
    )
    branch_checks = iter([True, True])
    deleted: list[str] = []
    monkeypatch.setattr(
        run_join_module,
        "run_git",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr(
        run_join_module,
        "remove_worktree",
        lambda *_args: SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr(
        run_join_module,
        "branch_exists",
        lambda *_args: next(branch_checks),
    )
    monkeypatch.setattr(
        run_join_module,
        "delete_branch",
        lambda _repo, branch: deleted.append(branch) or SimpleNamespace(returncode=0),
    )

    warnings: list[str] = []
    cleanup = run_join_module.cleanup_joined_run(
        context, warnings, cleanup_ready_report
    )

    assert cleanup == "branch_preserved"
    assert deleted == [context.run_branch]
    assert warnings == ["run branch cleanup failed"]


def test_run_join_rolls_back_preparation_when_sync_fails(
    join_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """post-join 同期失敗時は確定済み merge と run 資源を保持する。"""
    root, _session_branch, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    session_head = run_git(root, "rev-parse", "HEAD").stdout.strip()
    (context.run_worktree / "README.md").write_text("realized\n")
    commit_work_unit(context.run_worktree, "run change")
    monkeypatch.setattr(
        merge_module,
        "merge_refactor_states",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("sync failed")),
    )

    failed = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert failed.exit_code == 1
    assert run_git(root, "rev-parse", "HEAD").stdout.strip() == session_head
    assert (context.run_worktree / "README.md").read_text() == "realized\n"
    assert _state(state_path)["run"]["state"] == "error"
    assert _state(state_path)["session"]["last_joined_apply_fork_commit"] is None
    assert run_git(root, "branch", "--list", context.run_branch).stdout.strip()

    monkeypatch.setattr(merge_module, "merge_refactor_states", lambda *_args: None)
    joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert joined.exit_code == 0
    assert (root / "README.md").read_text() == "realized\n"
    assert _state(state_path)["session"]["last_joined_apply_fork_commit"] is None
    for output in (
        joined.output,
        detail_path(terminal_primary_report(joined)).read_text(),
    ):
        assert "session.last_joined_apply_fork_commit updated" not in output


@pytest.mark.parametrize(
    ("incidental", "already_modified", "agent_report"),
    [
        ("decision/spec.md", False, "統合しました。\n"),
        (".agents/extra", True, "変更しました。"),
        (".cmoc/gt/realization/refactor/state.json", False, ""),
        ("reference/input", True, "統合しました。"),
        ("spec/related.md", True, "未解消が残っています。テストに失敗しました。\n"),
    ],
)
def test_merge_resolution_checks_permissions_and_uses_structured_status(
    tmp_path, monkeypatch, incidental, already_modified, agent_report
):
    """編集禁止対象を拒否し、正式な status と自由文を区別する。"""
    # {{work-root}}/spec/app_spec/codex_common_rule.md の「agent call の差分検証」
    # Fake の違反編集で cmoc の検証境界を確認する。agent の編集権限は拡張しない。
    # Git 境界は double にし、snapshot の実際の本文比較を通す。
    # 実 Git との結合と失敗時の rollback は下の CLI test に残す。
    root = tmp_path
    conflict_relative = "src/conflict.py"
    conflict = root / conflict_relative
    conflict.parent.mkdir()
    conflict.write_text("<<<<<<< HEAD\n")
    changed = root / incidental
    changed.parent.mkdir(parents=True, exist_ok=True)
    if already_modified:
        changed.write_text("before\n")
    unchanged = root / "src/unchanged.py"
    unchanged.write_text("unchanged\n")
    parameter = AgentCallParameter(
        agent_call_kind="test_merge_resolution",
        file_access_mode=FileAccessMode.JOIN_CONFLICT_RESOLUTION,
        prompt="merge result",
        structured_output_schema_path=None,
        agent_call_cwd=root,
    )

    def resolved_codex(_parameter, **_kwargs):
        conflict.write_text("resolved\n")
        changed.write_text("{}\n")
        return SimpleNamespace(
            output_json={"status": "resolved", "report": agent_report},
            call_log_path=root / "call.json",
        )

    commands = []

    def git(args, git_cwd, check=True):
        assert git_cwd == root
        commands.append(args)
        paths = ""
        if args == ["rev-parse", "HEAD", "MERGE_HEAD"]:
            paths = "run\nsession\n"
        elif args[0] == "ls-files":
            if "--stage" in args:
                entries = [conflict_relative, "src/unchanged.py"]
                if already_modified:
                    entries.append(incidental)
                paths = "".join(f"100644 oid 0\t{name}\0" for name in entries)
            elif not already_modified and changed.exists():
                paths = incidental + "\0"
        return SimpleNamespace(returncode=0, stdout=paths, stderr="")

    monkeypatch.setattr(merge_conflict_module, "check_staged_merge", lambda _: [])
    monkeypatch.setattr(merge_conflict_module, "mixed_moves", lambda *_: {})
    monkeypatch.setattr(merge_conflict_module, "check_merged_documents", lambda *_: [])
    monkeypatch.setattr(merge_conflict_module, "repo_root", lambda _root: root)
    monkeypatch.setattr(
        merge_conflict_module, "status_path_statuses", lambda _: [("UU", conflict)]
    )
    monkeypatch.setattr(merge_conflict_module, "run_git", git)

    def resolve():
        return merge_conflict_module.resolve_merge_conflicts(
            root,
            lambda _: parameter,
            target_commit="run",
            source_commit="session",
            codex_exec=resolved_codex,
            purpose="test merge resolution",
            initial_conflicts=[conflict_relative],
        )

    if incidental.startswith("."):
        with pytest.raises(CmocError, match="編集禁止"):
            resolve()
        assert not any(args[0] in {"add", "commit"} for args in commands)
        return
    result = resolve()
    assert result["resolution_status"] == "resolved"
    assert result["agent_status"] == "completed"
    assert result["agent_report"] == agent_report
    assert result["call_log"] == str(root / "call.json")
    assert result["incidental_paths"] == [incidental]
    assert result["calls"][0]["changed_paths"] == sorted(
        [incidental, conflict_relative]
    )
    assert any(args[0] == "add" for args in commands)
    assert any(args[0] == "commit" for args in commands)


@pytest.mark.parametrize(
    ("automatic", "git_conflict"),
    [(False, True), (True, True), (True, False)],
    ids=["explicit", "automatic", "automatic-inspection"],
)
def test_run_join_conflict_launch_uses_shared_settings(
    join_after_preprocess,
    tmp_path,
    monkeypatch,
    nonpersistent_codex_ids,
    automatic,
    git_conflict,
):
    """自動・明示 join で、保存した共有設定を競合解消の argv まで渡す。"""
    root, _, state_path = join_after_preprocess
    # doctor の修復は test_doctor_cli.py、apply・join との結合は
    # test_decision_apply_automatically_joins_changes_and_noop と
    # test_run_join_from_run_worktree_tracks_main_doctor_repairs に残す。
    # 設定の保存・読込、実 builder、Git 競合と call log は本処理を通す。
    preprocess = Mock()
    monkeypatch.setattr(runtime_cli, "run_doctor_preprocess", preprocess)
    # 日時統合・entry 同期は test_join_merges_committed_timestamps_before_sync に残し、
    # 起動設定の検査で同じ Git snapshot 取得・全件列挙を繰り返さない。
    monkeypatch.setattr(merge_module, "merge_refactor_states", lambda *_args: None)
    setup_codex_home(tmp_path, monkeypatch)
    configure_join(root, load_config(root))
    commit_work_unit(root, "configure shared editing")

    def conflict(worktree):
        if git_conflict:
            (worktree / "README.md").write_text("run change\n")
            (root / "README.md").write_text("session change\n")
        (root / "spec").mkdir(exist_ok=True)
        (root / "spec/session.md").write_text("# [SPC-000077] Session\n")
        commit_work_unit(root, "concurrent session change")

    def new_item(worktree):
        (worktree / "spec").mkdir(exist_ok=True)
        (worktree / "spec/run.md").write_text("# [SPC-000077] Run\n")

    if not automatic:
        context = _prepare_run(join_after_preprocess)
        new_item(context.run_worktree)
        conflict(context.run_worktree)
        commit_work_unit(context.run_worktree, "run change")

    def during_call(index, call):
        if automatic and index == 1:
            assert call_decision_validation(call["argv"]) == {
                "status": "ok",
                "problems": [],
            }
        elif automatic and index == 2:
            new_item(Path(call["cwd"]))
        elif automatic and index == 3:
            conflict(Path(call["cwd"]))
        else:
            run_worktree = Path(call["cwd"])
            assert run_worktree != root
            assert_join_call(
                call,
                root,
                source=run_git(root, "rev-parse", "HEAD").stdout.strip(),
                target=run_git(run_worktree, "rev-parse", "HEAD").stdout.strip(),
            )
            if git_conflict and index == (4 if automatic else 1):
                assert "統合結果の検査で見つかった問題" not in call["prompt"]
                assert merge_conflict_module.unmerged_paths(run_worktree) == [
                    "README.md"
                ]
                (run_worktree / "README.md").write_text("session change\nrun change\n")
            else:
                assert "duplicate [SPC-000077]" in call["prompt"]
                assert not merge_conflict_module.unmerged_paths(run_worktree)
                (run_worktree / "spec/run.md").write_text("# [SPC-000078] Run\n")

    completed = '{"type":"turn.completed"}\n'
    edited = (0, completed, json.dumps({"status": "completed", "report": "変更完了"}))
    replies = [(0, completed, "validated"), edited, edited] if automatic else []
    if git_conflict:
        replies.append(
            (
                0,
                completed,
                json.dumps(
                    {"status": "resolved", "report": "本文を統合。検証は未実施。"}
                ),
            )
        )
    replies.append(
        (
            0,
            completed,
            json.dumps({"status": "resolved", "report": "両側の変更を統合しました。"}),
        )
    )
    calls = script_codex_calls(monkeypatch, replies, on_call=during_call)
    command = ["decision", "apply"] if automatic else ["run", "join"]

    result = runner.invoke(app, command, catch_exceptions=False)

    assert result.exit_code == 0, result.output
    if automatic:
        preprocess.assert_called_once_with(root)
    else:
        preprocess.assert_not_called()
    assert len(calls) == (4 if automatic else 1) + git_conflict
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "duplicate [SPC-000077]" in report and "両側の変更を統合しました。" in report
    assert (root / "spec/run.md").read_text() == "# [SPC-000078] Run\n"
    if git_conflict:
        assert "本文を統合。検証は未実施。" in report
        assert (root / "README.md").read_text() == "session change\nrun change\n"
        first, second = calls[-2:]
        assert first["cwd"] == second["cwd"]
        assert (
            first["prompt"].split("# place holder definition")[1]
            == second["prompt"].split("# place holder definition")[1]
        )
        assert "resume" not in second["argv"]
    assert _state(state_path)["run"]["state"] == "ready"
    logs = [
        json.loads(path.read_text())
        for path in (root / ".cmoc/gu/log/codex").glob("*/*_call.json")
    ]
    expected_kinds = {"build_merge_conflict_resolution_request"}
    if automatic:
        expected_kinds.update(
            ("build_decision_format_request", "spec_edit", "development_edit")
        )
    assert {log["agent_call_kind"] for log in logs} == expected_kinds
    assert len({log["agent_call_id"] for log in logs}) == len(calls)


def test_run_join_rolls_back_unresolved_content_conflict_and_accepts_retry(
    join_after_preprocess: tuple[Path, str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """未解消時は付随編集も戻し、同じ run の再実行で統合と付随編集を確定する。"""
    # rollback 後の clean tree を成功経路にも使い、Git 競合の準備を重ねない。
    # joinable/error による hook の違いは test_apply_join_hook_selects_diff_base と
    # 公開 CLI の代表例で検査する。
    root, _session_branch, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "README.md").write_text("run change\n")
    commit_work_unit(context.run_worktree, "run change")
    (root / "README.md").write_text("session change\n")
    run_git(root, "add", "README.md")
    run_git(root, "commit", "-m", "session change")
    run_head = run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip()
    session_head = run_git(root, "rev-parse", "HEAD").stdout.strip()
    calls: list[AgentCallParameter] = []
    recommendation = (
        "検証不足: 人間意図を確認できず、未解消が残っています。\n"
        "README.md の session 版と run 版で案内先が異なります。"
        "両方を利用するなら併記を推奨します。どちらの読者も手順を参照できますが、"
        "両方の更新が必要です。両方をサポートしますか？"
    )

    def unresolved_codex(parameter: AgentCallParameter, **_kwargs: object) -> object:
        calls.append(parameter)
        (context.run_worktree / "src" / "incidental.py").parent.mkdir(exist_ok=True)
        (context.run_worktree / "src" / "incidental.py").write_text("value = 1\n")
        return SimpleNamespace(
            output_json={
                "status": "unresolved",
                "report": recommendation,
            }
        )

    monkeypatch.setattr(merge_conflict_module, "run_codex_exec", unresolved_codex)
    failed = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert len(calls) == 1
    assert failed.exit_code == 1
    failed_report = detail_path(terminal_primary_report(failed)).read_text()
    assert recommendation in failed_report
    assert "cmoc run join" not in report_section(failed_report, "次の操作")
    assert "未解決の競合があります。" in failed_report
    assert "src/incidental.py" in failed_report
    assert run_git(root, "rev-parse", "HEAD").stdout.strip() == session_head
    assert (root / "README.md").read_text() == "session change\n"
    assert not (root / "src" / "incidental.py").exists()
    assert run_git(root, "status", "--porcelain").stdout == ""
    assert _state(state_path)["run"]["state"] == "error"
    assert run_git(root, "branch", "--list", context.run_branch).stdout.strip()
    assert context.run_worktree.is_dir()
    assert run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip() == run_head
    assert run_git(context.run_worktree, "status", "--porcelain").stdout == ""
    assert not (context.run_worktree / "src" / "incidental.py").exists()

    [patch] = (root / ".cmoc/gu/join").glob("*/changes.patch")
    assert str(patch) in failed_report
    metadata = json.loads(patch.with_name("proposal.json").read_text())
    assert metadata["target_commit"] == run_head
    assert metadata["source_commit"] == session_head
    assert metadata["paths"] == ["src/incidental.py"]
    assert metadata["calls"][0]["resolution_status"] == "unresolved"
    assert metadata["calls"][0]["agent_report"] == recommendation
    assert "README.md" not in patch.read_text()
    run_git(context.run_worktree, "apply", "--check", str(patch))

    # 保持された run の競合を再び解消し、成功時の cwd・commit 参照も確かめる。
    def resolved_codex(parameter: AgentCallParameter, **_kwargs: object) -> object:
        calls.append(parameter)
        assert parameter.file_access_mode == FileAccessMode.JOIN_CONFLICT_RESOLUTION
        assert parameter.agent_call_cwd == context.run_worktree
        assert run_head in parameter.prompt
        assert session_head in parameter.prompt
        (context.run_worktree / "README.md").write_text("session change\nrun change\n")
        (context.run_worktree / "src" / "related.py").parent.mkdir(exist_ok=True)
        (context.run_worktree / "src" / "related.py").write_text("value = 1\n")
        return SimpleNamespace(
            output_json={
                "status": "resolved",
                "report": "検証: 両側の内容を確認しました。\n",
            }
        )

    monkeypatch.setattr(merge_conflict_module, "run_codex_exec", resolved_codex)
    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert len(calls) == 2
    assert result.exit_code == 0, result.output
    assert (root / "README.md").read_text() == "session change\nrun change\n"
    assert (root / "src" / "related.py").read_text() == "value = 1\n"
    assert _state(state_path)["run"]["state"] == "ready"
    assert "src/related.py" in detail_path(terminal_primary_report(result)).read_text()
    assert patch.is_file()


def test_run_join_keeps_completed_merge_when_final_report_update_fails(
    join_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cleanup 後の report 更新失敗でも保存済み report と merge を保持する。"""
    # doctor の修復は代表の fork→join test に残し、report 更新失敗の前提だけ用意する。
    root, _session_branch, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "README.md").write_text("realized\n")
    commit_work_unit(context.run_worktree, "run change")
    original_write_report = run_join_module.write_lifecycle_report

    def fail_final_report(
        _report_context: EditingRunContext,
        _operation: str,
        **kwargs: object,
    ) -> Path:
        """cleanup 前の report 保存後に行う最終更新失敗を再現する。"""
        if kwargs.get("report_path") is not None:
            raise RuntimeError("final report update failed")
        return original_write_report(_report_context, _operation, **kwargs)

    monkeypatch.setattr(run_join_module, "write_lifecycle_report", fail_final_report)

    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert result.exit_code == 1, result.output
    assert (root / "README.md").read_text() == "realized\n"
    assert "final report update failed" in result.output
    assert _state(state_path)["run"]["state"] == "error"
    assert (
        _state(state_path)["session"]["last_joined_apply_fork_commit"]
        == context.run_fork_commit
    )
    assert not context.run_worktree.exists()
    assert not run_git(root, "branch", "--list", context.run_branch).stdout.strip()
    reports = list(root.joinpath(".cmoc", "gu", "report", "run", "join").glob("*.md"))
    assert reports == [terminal_primary_report(result)]
    rendered = detail_path(reports[0]).read_text()
    assert 'terminal_classification: "error"' in rendered
    assert 'state_after: "error"' in rendered
    assert 'cleanup: "completed"' in rendered
    assert "final join result save" in rendered


def test_run_join_preserves_active_state_when_cleanup_fails(
    ready_content_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取り込み後の cleanup 失敗では abandon を拒否し、後処理だけ再開する。"""
    root, _session_branch, state_path = ready_content_session
    context = _prepare_run(ready_content_session)
    (context.run_worktree / "README.md").write_text("realized\n")
    commit_work_unit(context.run_worktree, "run change")
    cleanup = run_join_module.cleanup_joined_run
    monkeypatch.setattr(
        run_join_module,
        "cleanup_joined_run",
        lambda _context, warnings, _report: (
            warnings.append("cleanup pending") or "preserved"
        ),
    )

    joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert joined.exit_code == 1, joined.output
    state = _state(state_path)
    assert state["run"] == {
        "state": "error",
        "kind": "decision_apply",
        "branch": context.run_branch,
        "fork_commit": context.run_fork_commit,
    }
    assert state["session"]["last_joined_apply_fork_commit"] == context.run_fork_commit
    assert context.run_worktree.exists()
    assert run_git(root, "branch", "--list", context.run_branch).stdout.strip()

    # 停止・cleanup test で省いた doctor と abandon の結合をここで検査する。
    preprocess = Mock(wraps=run_abandon_module.run_doctor_preprocess)
    monkeypatch.setattr(run_abandon_module, "run_doctor_preprocess", preprocess)

    abandoned = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)

    assert abandoned.exit_code == 1, abandoned.output
    assert "取り込み済み" in abandoned.output and "cmoc run join" in abandoned.output
    preprocess.assert_called_once_with(root)
    assert _state(state_path)["run"]["state"] == "error"
    assert context.run_worktree.exists()
    monkeypatch.setattr(run_join_module, "cleanup_joined_run", cleanup)
    retried = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert retried.exit_code == 0, retried.output
    assert _state(state_path)["run"]["state"] == "ready"
    assert not context.run_worktree.exists()
    assert not run_git(root, "branch", "--list", context.run_branch).stdout.strip()


def test_refactor_fork_commits_mixed_results_until_user_interruption(
    ready_content_session: tuple[Path, str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    real_refactor_builder,
) -> None:
    """各結果の停止・確定順序と、作業報告・未解決事項・warning の保存を検証する。"""
    # 変更のない一巡を共有し、停止順序・警告保存のためだけの巡回を重複させない。
    root, _session_branch, state_path = ready_content_session
    reviewed: list[str] = []
    events: list[str] = []
    cleanup_warning = "run child process already stopped: 789"
    original_commit = refactor_module.commit_work_unit
    call_log = (tmp_path / "unresolved_call.json").resolve()
    call_log.write_text("{}\n")
    # 代表的な一巡では実 builder を使い、run cwd と target の引き渡しを検査する。
    monkeypatch.setattr(
        refactor_module,
        "build_refactor_request",
        real_refactor_builder,
    )

    def record_stop(*_args: object) -> list[str]:
        """tracked child の停止位置を記録する。"""
        events.append("stop")
        return [cleanup_warning]

    def record_commit(
        worktree: Path,
        message: str,
        **kwargs: object,
    ) -> str | None:
        """処理単位 commit の位置を記録して本来の commit を実行する。"""
        events.append("commit")
        return original_commit(worktree, message, **kwargs)

    def fake_refactor(
        parameter: AgentCallParameter,
        **kwargs: object,
    ) -> SimpleNamespace:
        """差分のない作業単位で、状態と紛らわしい語を報告に含める。"""
        purpose = str(kwargs["purpose"])
        target = purpose.removeprefix("refactor: ")
        run_branch = _state(state_path)["run"]["branch"]
        worktree = root / ".cmoc/gu/worktree" / Path(*run_branch.split("/")[2:])
        assert parameter.agent_call_cwd == worktree
        definitions = assert_prompt_roots(parameter.prompt, root, worktree)
        assert definitions["{{target-path}}"] == str(worktree / target)
        reviewed.append(target)
        events.append("review")
        unresolved = target == "README.md"
        return SimpleNamespace(
            returncode=0,
            call_log_path=call_log,
            output_json={
                "status": "completed_with_unresolved" if unresolved else "completed",
                "changed_paths": [],
                "report": "completed にするには人間の判断が必要"
                if unresolved
                else "incomplete の例を確認。変更不要。",
            },
        )

    monkeypatch.setattr(refactor_module, "stop_tracked_codex_children", record_stop)
    monkeypatch.setattr(refactor_module, "commit_work_unit", record_commit)
    monkeypatch.setattr(refactor_module, "run_codex_exec", fake_refactor)
    _stop_after_cycles(monkeypatch)

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    state = _state(state_path)
    assert state["run"]["state"] == "ready"
    review_positions = [
        index for index, event in enumerate(events) if event == "review"
    ]
    assert len(review_positions) > 1
    assert all(
        events[index + 1 : index + 3] == ["stop", "commit"]
        for index in review_positions
    )
    worktree = root
    refactor_state = load_refactor_state(worktree)
    assert reviewed == sorted(refactor_state)
    assert reviewed.count("README.md") == 1
    assert reviewed.index("reference/spec.md") > reviewed.index("README.md")
    assert all(
        entry["last_investigated_at"] is not None for entry in refactor_state.values()
    )
    assert all(
        set(entry) == {"last_investigated_at"} for entry in refactor_state.values()
    )
    assert "- completion_reason: `user_interruption`" in result.output
    assert "- unresolved targets: `1`" in result.output
    report = terminal_primary_report(result)
    assert list(report.parent.glob("*.md")) == [report]
    report_text = detail_path(report).read_text()
    assert cleanup_warning in report_text
    assert "- `.gitignore`: completed" in report_text
    assert "- `reference/spec.md`: completed" in report_text
    assert "- `README.md`: completed_with_unresolved" in report_text
    assert "- cycle changed units: 0" in report_text
    assert 'command: "cmoc refactor"' in report_text
    assert 'terminal_classification: "user_interruption"' in report_text
    assert 'completion_reason: "user_interruption"' in report_text
    assert "exit_code: 0" in report_text
    assert "## Related logs" in report_text
    assert f"- processed targets: {len(refactor_state)}" in report_text
    assert "- uninvestigated targets: 0" in report_text
    assert "- count: 1" in report_text
    unresolved = report_section(report_text, "Latest unresolved reports")
    assert "人間の判断が必要" in unresolved and "変更不要" not in unresolved
    assert f"Codex call log: {inline_code(str(call_log))}" in unresolved
    assert "## Change summary\n\n- none\n" in report_text
    assert "成果物の変更はありません" in report.read_text()
    assert "## Refactor state" not in report_text
    assert "investigation_required" not in report_text


def test_refactor_interrupt_after_run_publish_is_joinable(
    refactor_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run 公開直後の中断を joinable state として report する。"""
    _root, _session_branch, state_path = refactor_after_preprocess
    opened = []
    monkeypatch.setattr(runtime_cli, "open_primary_report_in_editor", opened.append)
    original_start = refactor_module.start_editing_run

    def interrupt_after_start(kind: str) -> EditingRunContext:
        """run を作成した直後に利用者中断を送出する。"""
        original_start(kind)
        raise KeyboardInterrupt()

    monkeypatch.setattr(refactor_module, "start_editing_run", interrupt_after_start)
    notifications: list[tuple[str, str]] = []
    monkeypatch.setattr(
        runtime_cli,
        "notify_terminal_result",
        lambda command, _root, state: notifications.append((command, state)),
    )

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0
    assert _state(state_path)["run"]["state"] == "ready"
    report = terminal_primary_report(result)
    assert opened == [report] and "中断完了" in report.read_text()
    assert result.output.count(str(report)) == 1
    assert 'completion_reason: "user_interruption"' in detail_path(report).read_text()
    assert notifications == [("refactor", "interrupted")]


@pytest.mark.usefixtures("nonpersistent_run_ids")
@pytest.mark.parametrize(
    "kind", ["decision_apply", "realization_refactor", "feedback_report"]
)
def test_start_run_prepares_work_directories_before_publishing_state(
    ready_run_session, monkeypatch, kind
):
    """全 editing workload の新 worktree を running state の公開前に補完する。"""
    root, _session_branch, state_path = ready_run_session
    original_write = lifecycle_module.write_state
    observed = []
    queries = Counter()
    original_run = git_module.subprocess.run

    def record_query(argv, *args, **kwargs):
        if argv[0] == "git":
            queries[(kwargs.get("cwd"), tuple(argv[1:]))] += 1
        return original_run(argv, *args, **kwargs)

    def observe_running(path, state):
        if state.run.state == "running":
            run_worktree = runtime_run_module.worktree_for_branch(
                root, state.run.branch
            )
            assert all(
                (run_worktree / relative).is_dir() for relative in _WORK_DIRECTORIES
            )
            assert run_git(run_worktree, "status", "--short").stdout == ""
            observed.append(run_worktree)
        original_write(path, state)

    monkeypatch.setattr(lifecycle_module, "write_state", observe_running)
    monkeypatch.setattr(git_module.subprocess, "run", record_query)

    context = start_editing_run(kind)

    assert observed == [context.run_worktree]
    assert context.run_worktree != root
    assert all(
        not list((context.run_worktree / relative).iterdir())
        for relative in _WORK_DIRECTORIES
    )
    stored_run = _state(state_path)["run"]
    assert stored_run["state"] == "running"
    assert stored_run["kind"] == kind
    # 事前検査と lock 内で branch は再検査し、同じ配置の探索を重ねない。
    assert queries[(root, ("branch", "--show-current"))] == 2
    # 新しい run 自身からの照合は、作成後に初めて可能になる。
    root_queries = Counter()
    for (git_cwd, argv), count in queries.items():
        if "--show-toplevel" in argv:
            root_queries[git_cwd] += count
    assert root_queries == {root: 2, context.run_worktree: 1}


@pytest.mark.usefixtures("nonpersistent_run_ids")
def test_start_run_directory_conflict_cleans_unpublished_resources(
    ready_run_session, monkeypatch
):
    """配置先の衝突で開始に失敗した場合、session の内容と ready state を保つ。"""
    root, session_branch, state_path = ready_run_session
    collision = root / "decision"
    collision.rmdir()
    collision.write_text("kept tracked collision\n")
    run_git(root, "add", "decision")
    run_git(root, "commit", "-m", "track conflicting placement")
    state_before = state_path.read_bytes()
    original_target = lifecycle_module.new_run_target
    targets = []

    def record_target(*args):
        target = original_target(*args)
        targets.append(target)
        return target

    monkeypatch.setattr(lifecycle_module, "new_run_target", record_target)

    # 各失敗で ready state と衝突内容が保たれることを確認し、session 準備を共用する。
    for kind in ("decision_apply", "realization_refactor", "feedback_report"):
        targets.clear()
        with pytest.raises(CmocError) as exc_info:
            start_editing_run(kind)

        [(run_branch, run_worktree)] = targets
        assert "作業用配置先" in exc_info.value.summary, kind
        assert f"work-root: {run_worktree}" in exc_info.value.detail, kind
        assert f"path: {run_worktree / 'decision'}" in exc_info.value.detail, kind
        assert state_path.read_bytes() == state_before, kind
        assert collision.read_text() == "kept tracked collision\n", kind
        assert not run_worktree.exists(), kind
        assert not lifecycle_module.branch_exists(root, run_branch), kind
        assert not run_process_id_path(
            root, session_branch.removeprefix("cmoc/session/")
        ).exists(), kind


@pytest.mark.usefixtures("nonpersistent_run_ids")
@pytest.mark.parametrize("conflict", ["occupied", "detached"])
def test_start_run_preserves_unverified_target(
    ready_run_session, monkeypatch, conflict
):
    """作成時に帰属を確認できない作業先には書き込まず、初期化や削除も行わない。"""
    # ID 発行後に同じ配置を先に使われた場合と、作成直後の branch 変更を再現する。
    root, _, state_path = ready_run_session
    target = git_module.expected_run_worktree(root, RUN_BRANCH)
    monkeypatch.setattr(lifecycle_module, "new_id", lambda *_: RUN_ID)
    original_create = lifecycle_module.create_run_worktree
    original_git = git_module.run_git

    def occupy_then_create(*args, **kwargs):
        run_git(root, "worktree", "add", "-b", RUN_BRANCH, str(target), "HEAD")
        return original_create(*args, **kwargs)

    def detach_after_add(args, *other, **kwargs):
        result = original_git(args, *other, **kwargs)
        if args[:2] == ["worktree", "add"]:
            run_git(target, "switch", "--detach")
        return result

    if conflict == "occupied":
        monkeypatch.setattr(lifecycle_module, "create_run_worktree", occupy_then_create)
    else:
        monkeypatch.setattr(git_module, "run_git", detach_after_add)

    with pytest.raises(CmocError, match="worktree") as error:
        start_editing_run("realization_refactor")
    assert str(target) in error.value.detail
    assert not (target / "decision").exists()
    assert (target / ".git").is_file()
    assert git_module.branch_exists(root, RUN_BRANCH)
    assert _state(state_path)["run"]["state"] == "ready"


@pytest.mark.usefixtures("nonpersistent_run_ids")
def test_start_run_interrupt_during_worktree_creation_cleans_partial_resources(
    ready_run_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run worktree の作成途中で中断しても未公開 resource を残さない。"""
    root, _session_branch, _state_path = ready_run_session
    original_create = lifecycle_module.create_run_worktree
    created_target: dict[str, Path | str] = {}

    def create_then_interrupt(
        repository: Path,
        branch: str,
        worktree: Path,
        *,
        start_point: str,
    ) -> None:
        """git resource 作成後、lifecycle の ownership 記録前に中断する。"""
        original_create(repository, branch, worktree, start_point=start_point)
        created_target.update(branch=branch, worktree=worktree)
        raise KeyboardInterrupt()

    monkeypatch.setattr(
        lifecycle_module,
        "create_run_worktree",
        create_then_interrupt,
    )

    with pytest.raises(KeyboardInterrupt):
        start_editing_run("realization_refactor")

    created_worktree = Path(str(created_target["worktree"]))
    assert not created_worktree.exists()
    assert not created_worktree.is_symlink()
    assert not lifecycle_module.branch_exists(root, str(created_target["branch"]))


@pytest.mark.usefixtures("nonpersistent_run_ids")
def test_start_run_interrupt_after_state_write_restores_ready_state(
    ready_run_session: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """state 公開直後の中断で resource と running state を残さない。"""
    root, _session_branch, state_path = ready_run_session
    original_write_state = lifecycle_module.write_state
    write_count = 0

    def write_then_interrupt(path: Path, state: SessionState) -> None:
        """running state の保存後、公開 flag 更新前に中断する。"""
        nonlocal write_count
        original_write_state(path, state)
        write_count += 1
        if write_count == 1:
            raise KeyboardInterrupt()

    monkeypatch.setattr(lifecycle_module, "write_state", write_then_interrupt)

    with pytest.raises(KeyboardInterrupt):
        start_editing_run("realization_refactor")

    assert _state(state_path)["run"] == {
        "state": "ready",
        "kind": None,
        "branch": None,
        "fork_commit": None,
    }
    assert list((root / ".cmoc" / "gu" / "worktree").glob("*/*")) == []
    run_entries = run_git(root, "branch", "--list", "cmoc/run/*").stdout
    assert run_entries.strip() == ""


def test_refactor_start_failure_after_run_publish_is_reported(
    refactor_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run 公開後の初期化失敗を error report として保存する。"""
    _root, _session_branch, state_path = refactor_after_preprocess
    original_start = refactor_module.start_editing_run

    def fail_after_start(kind: str) -> EditingRunContext:
        """run 公開直後に通常例外を送出する。"""
        original_start(kind)
        raise RuntimeError("start failed after publish")

    monkeypatch.setattr(refactor_module, "start_editing_run", fail_after_start)

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1
    assert _state(state_path)["run"]["state"] == "error"
    report = terminal_primary_report(result)
    assert 'completion_reason: "error"' in detail_path(report).read_text()
    assert 'state_before: "ready"' in detail_path(report).read_text()


def test_refactor_start_interruption_with_broken_tracking_reports_existing_run(
    refactor_after_preprocess, monkeypatch
):
    """成立済み run の追跡失敗を「run 未成立」とせず、資源を残して error にする。"""
    root, session_branch, state_path = refactor_after_preprocess
    session_id = session_branch.removeprefix("cmoc/session/")
    tracking = run_process_id_path(root, session_id)

    def interrupted_tracking(*_args):
        tracking.parent.mkdir(parents=True, exist_ok=True)
        tracking.write_bytes(b"\xff")
        signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(lifecycle_module, "write_run_process_id", interrupted_tracking)
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    run = _state(state_path)["run"]
    assert run["state"] == "error"
    worktree = root / ".cmoc/gu/worktree" / Path(*run["branch"].split("/")[2:])
    assert worktree.is_dir()
    assert tracking.read_bytes() == b"\xff"
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "run not established" not in report
    assert "Codex child stop failed" in report
    assert "rollback not attempted" in report


def test_refactor_interrupt_rolls_back_current_unit_and_is_joinable(
    refactor_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """agent 中断で子の停止後に差分を戻し、joinable と終了記録を公開する。"""
    # doctor・採番の実結合は fixture の参照先に残し、中断後の順序と保持を検査する。
    root, _session_branch, state_path = refactor_after_preprocess
    # child 停止と実 rollback は同じ中断で確認し、run の準備と CLI 実行を共有する。
    # 巡の初期化前の停止と、停止・rollback 失敗はそれぞれの専用 test に残す。
    child = SimpleNamespace(process_id=123, start_time=456, process_group_id=123)
    tracked = SimpleNamespace(child_processes=(child,))
    stopped: list[object] = []
    monkeypatch.setattr(
        runtime_run_module,
        "read_run_process_id",
        lambda *_args: tracked,
    )
    monkeypatch.setattr(
        runtime_run_module,
        "stop_child_process_group",
        lambda process: stopped.append(process),
    )
    rollback = refactor_module.rollback_work_unit

    def rollback_after_child_stop(worktree: Path) -> None:
        """停止確認を済ませてから実 Git の rollback に進む。"""
        assert stopped and all(item == child for item in stopped)
        rollback(worktree)

    monkeypatch.setattr(
        refactor_module, "rollback_work_unit", rollback_after_child_stop
    )

    def interrupting_agent(
        parameter: AgentCallParameter,
        **kwargs: object,
    ) -> NoReturn:
        """差分を作成した処理単位の途中で利用者中断を再現する。"""
        worktree = parameter.agent_call_cwd
        (worktree / "README.md").write_text("interrupted\n")
        raise KeyboardInterrupt()

    monkeypatch.setattr(
        refactor_module,
        "run_codex_exec",
        interrupting_agent,
    )

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0
    assert stopped and all(item == child for item in stopped)
    state = _state(state_path)
    assert state["run"]["state"] == "ready"
    run_worktree = root
    assert (run_worktree / "README.md").read_text() == "# repo\n"
    assert not worktree_change_paths(run_worktree)
    report = terminal_primary_report(result)
    assert 'completion_reason: "user_interruption"' in detail_path(report).read_text()
    assert "- completion_reason: `user_interruption`" in result.output
    assert "- unresolved targets: `0`" in result.output
    # {{work-root}}/spec/app_spec/sub_command/realization_refactor.md
    events = [
        json.loads(line)
        for path in (root / ".cmoc" / "gu" / "log" / "sub_command").glob("*.jsonl")
        for line in path.read_text().splitlines()
    ]
    completion = next(
        event
        for event in events
        if event["event"] == "command_finished" and event["command"] == "refactor"
    )
    assert completion["completion_reason"] == "user_interruption"
    assert {"name": "unresolved targets", "value": 0} in completion["terminal_result"][
        "details"
    ]
    assert completion["primary_report_path"] == str(report.resolve())


def test_refactor_interrupt_before_run_creation_is_normal_completion(
    cli_terminal_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run 作成前の fork lifecycle 中断も正常終了として記録する。"""
    # {{work-root}}/spec/app_spec/subcommand_interruption.md
    # Git 配置・run 作成は lifecycle test、doctor の中断・rollback は
    # test_doctor_cli.py に残し、ここでは完了済み前処理からの停止境界を検査する。
    root = cli_terminal_directory
    saved_state_path = state_path(root, SESSION_ID)
    write_state(
        saved_state_path,
        SessionState(
            session=SessionPart(
                session_home_branch="main", session_fork_commit="session-fork"
            )
        ),
    )
    saved_state = saved_state_path.read_bytes()
    monkeypatch.setattr(refactor_module, "work_root", lambda: root)
    monkeypatch.setattr(
        refactor_module, "run_doctor_preprocess", lambda *_args, **_kwargs: None
    )

    def unexpected_run_start(*_args: object, **_kwargs: object) -> NoReturn:
        """中断後の run 作成を許可しない。"""
        pytest.fail("run must not start after interruption")

    monkeypatch.setattr(refactor_module, "start_editing_run", unexpected_run_start)
    original_step = refactor_module.start_subcommand_step

    def interrupt_before_run(
        index: int | str,
        description: str,
        log_description: str | None = None,
    ) -> None:
        """run 作成 step の開始直前に利用者中断を再現する。"""
        if index == 2:
            raise KeyboardInterrupt()
        original_step(index, description, log_description)

    monkeypatch.setattr(refactor_module, "start_subcommand_step", interrupt_before_run)

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0
    assert saved_state_path.read_bytes() == saved_state
    assert not (root / ".cmoc/gu/worktree").exists()
    assert "# 失敗" not in result.output
    report = terminal_primary_report(result)
    report_text = detail_path(report).read_text()
    assert 'terminal_classification: "user_interruption"' in report_text
    assert 'completion_reason: "user_interruption"' in report_text
    assert 'refactor_stage: "create run"' in report_text
    assert "run not established" in report_text
    events = [
        json.loads(line)
        for path in (root / ".cmoc" / "gu" / "log" / "sub_command").glob("*.jsonl")
        for line in path.read_text().splitlines()
    ]
    assert any(
        event.get("event") == "user_interruption"
        and event.get("result") == "interrupted"
        for event in events
    )
    completion = events[-1]
    assert completion["event"] == "command_finished"
    assert completion["returncode"] == 0
    assert completion["classification"] == "user_interruption"
    assert completion["completion_reason"] == "user_interruption"
    assert completion["primary_report_path"] == str(report.resolve())


@pytest.mark.parametrize("interrupt_point", ["commit", "post_commit_record"])
@pytest.mark.usefixtures("join_after_preprocess")
def test_refactor_interrupt_after_unit_commit_reports_confirmed_unit(
    refactor_after_preprocess: tuple[Path, str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupt_point: str,
) -> None:
    """処理単位の commit または確定記録後に中断しても進捗を report する。"""
    # 開始・join 前の修復検査は両 fixture の参照先に残す。
    # ここでは実 commit・自動 join と、確定済み成果・report の保持を検査する。
    root, _session_branch, state_path = refactor_after_preprocess
    call_log = (tmp_path / "unresolved_call.json").resolve()
    call_log.write_text("{}\n")

    # 全対象の選択順序は repeats_cycles_with_oldest_timestamp_priority に残し、
    # 中断前の余分な call と state-only commit を省く。未処理 target は残し、
    # 一巡の途中で中断する条件を保つ。
    monkeypatch.setattr(
        refactor_module,
        "refactor_cycle_targets",
        lambda _state: ["README.md", "reference/spec.md"],
    )
    reviewed = []
    interruptions = []

    def fake_refactor(
        parameter: AgentCallParameter,
        **kwargs: object,
    ) -> SimpleNamespace:
        """README の調査で変更と未解決事項を残す。"""
        assert kwargs["purpose"] == "refactor: README.md"
        reviewed.append("README.md")
        worktree = parameter.agent_call_cwd
        (worktree / "README.md").write_text("# repo\n\nfixed\n")
        return SimpleNamespace(
            returncode=0,
            call_log_path=call_log,
            output_json={
                "status": "completed_with_unresolved",
                "changed_paths": ["README.md"],
                "report": "検証済み。残る問題は人間の判断が必要",
            },
        )

    original_commit = refactor_module.commit_work_unit
    emit = refactor_module._emit_refactor_progress

    def commit_then_interrupt(
        worktree: Path,
        message: str,
        **kwargs: object,
    ) -> str | None:
        """README の処理単位を commit した直後に中断する。"""
        result = original_commit(worktree, message, **kwargs)
        if interrupt_point == "commit" and message == "cmoc refactor README.md":
            interruptions.append("commit")
            raise KeyboardInterrupt()
        return result

    def interrupt_after_recording(progress):
        """確定記録を保存した直後、次の起点に移る前に中断する。"""
        if interrupt_point == "post_commit_record" and progress.phase.startswith(
            "confirmed:"
        ):
            interruptions.append("post_commit_record")
            raise KeyboardInterrupt()
        emit(progress)

    monkeypatch.setattr(refactor_module, "run_codex_exec", fake_refactor)
    _stop_after_cycles(monkeypatch)
    monkeypatch.setattr(refactor_module, "commit_work_unit", commit_then_interrupt)
    monkeypatch.setattr(
        refactor_module, "_emit_refactor_progress", interrupt_after_recording
    )

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    assert interruptions == [interrupt_point]
    assert reviewed == ["README.md"]
    state = _state(state_path)
    assert state["run"]["state"] == "ready"
    run_worktree = root
    assert (run_worktree / "README.md").read_text() == "# repo\n\nfixed\n"
    assert (
        run_git(
            run_worktree, "log", "-1", "--format=%s", "--", "README.md"
        ).stdout.strip()
        == "cmoc refactor README.md"
    )
    report = terminal_primary_report(result)
    report_text = detail_path(report).read_text()
    assert "- processed targets: 1" in report_text
    assert "- completed cycles: 0" in report_text
    assert "- `README.md`: completed_with_unresolved" in report_text
    assert "- count: 1" in report_text
    assert "人間の判断が必要" in report_section(
        report_text, "Latest unresolved reports"
    )
    metadata = report_metadata(report_text)
    assert metadata["changed_unit_count"] == metadata["unresolved_target_count"] == 1
    events = [
        json.loads(line)
        for line in Path(metadata["subcommand_log_path"]).read_text().splitlines()
    ]
    finished = next(event for event in events if event["event"] == "command_finished")
    assert finished["changed_unit_count"] == finished["unresolved_target_count"] == 1
    assert "- changed units: `1`" in result.output


def test_refactor_interrupt_cleanup_failure_sets_error_and_reports(
    refactor_after_preprocess: tuple[Path, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """中断時 cleanup 失敗を error state と report に反映する。"""
    _root, _session_branch, state_path = refactor_after_preprocess
    monkeypatch.setattr(
        refactor_module,
        "run_codex_exec",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    monkeypatch.setattr(
        refactor_module,
        "rollback_work_unit",
        lambda _worktree: (_ for _ in ()).throw(RuntimeError("rollback failed")),
    )

    result = runner.invoke(
        app,
        ["refactor"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1
    assert _state(state_path)["run"]["state"] == "error"
    report = terminal_primary_report(result)
    report_text = detail_path(report).read_text()
    assert 'completion_reason: "error"' in report_text
    assert "rollback failed" in report_text


def test_refactor_second_interruption_during_auto_join_is_error(
    refactor_after_preprocess,
    monkeypatch,
):
    """本命処理の正常な停止と、自動 join の新しい取消を区別する。"""
    root, _, state_path = refactor_after_preprocess
    monkeypatch.setattr(
        refactor_module,
        "_initialize_cycle",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    validations = []

    def cancel_join(*_args, **_kwargs):
        validations.append("join")
        signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(run_join_module, "validate_run_join", cancel_join)
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    assert validations == ["join"]
    saved = _state(state_path)
    assert saved["run"]["state"] == "error"
    metadata = report_metadata(detail_path(terminal_primary_report(result)).read_text())
    assert metadata["completion_reason"] == "error"
    assert metadata["failure_stage"] == "join diff validation"
    assert metadata["unresolved_target_count"] == 0
    events = [
        json.loads(line)
        for line in Path(metadata["subcommand_log_path"]).read_text().splitlines()
    ]
    finished = next(event for event in events if event["event"] == "command_finished")
    assert {"name": "unresolved targets", "value": 0} in finished["terminal_result"][
        "details"
    ]
    assert Path(metadata["run_worktree"]).exists()
    assert not run_git(root, "status", "--porcelain").stdout


@pytest.mark.usefixtures("apply_after_preprocess")
@pytest.mark.parametrize("staged", [False, True])
def test_apply_auto_join_rechecks_session_changes(
    ready_content_session, monkeypatch, staged
):
    """作業中に生じた session 側の未確定差分を残し、自動 join を停止する。"""
    # doctor・実 builder の結合は代表 test に残し、ここでは本命終了後の
    # 再検査と差分の保持に必要な実 Git・state・report だけを通す。
    root, _, state_path = ready_content_session
    user_diff = []

    def apply(parameter, **_kwargs):
        if _kwargs["purpose"] != "decision apply realization":
            return _apply_output(parameter)
        (parameter.agent_call_cwd / "result.txt").write_text("committed result\n")
        (root / "README.md").write_text("user edit during apply\n")
        if staged:
            run_git(root, "add", "README.md")
        user_diff.append(
            run_git(root, "diff", "--cached" if staged else "--", "README.md").stdout
        )
        return _apply_output(parameter)

    monkeypatch.setattr(apply_module, "run_codex_exec", apply)
    result = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    state = _state(state_path)
    assert state["run"]["state"] == "error"
    assert state["session"]["last_joined_apply_fork_commit"] is None
    assert (root / "README.md").read_text() == "user edit during apply\n"
    assert (
        run_git(root, "diff", "--cached" if staged else "--", "README.md").stdout
        == user_diff[0]
    )
    assert not (root / "result.txt").exists()
    metadata = report_metadata(detail_path(terminal_primary_report(result)).read_text())
    assert metadata["merge_status"] == "not_run"
    assert metadata["failure_stage"] == "join preconditions"
    assert "cmoc run join" not in result.output
    assert "cmoc run abandon" not in result.output
    assert "未確定差分" in result.output
    worktree = Path(metadata["run_worktree"])
    assert (worktree / "result.txt").read_text() == "committed result\n"
    assert not run_git(worktree, "status", "--porcelain").stdout


@pytest.mark.usefixtures("join_after_preprocess")
def test_refactor_interruption_allows_only_join_conflict_call(
    refactor_after_preprocess, monkeypatch
):
    """停止後の取消状態を本命に再利用せず、join の競合解消を実行できる。"""
    # doctor の修復と永続採番は各 fixture の参照先に残す。
    # SIGINT、実 Git の競合、実 builder、統合・state・report は本処理を通す。
    root, _, state_path = refactor_after_preprocess
    stopped = False
    reviewed = []
    conflicts = []

    def review(parameter, **_kwargs):
        nonlocal stopped
        assert not stopped
        current = parameter.target_path.relative_to(parameter.agent_call_cwd).as_posix()
        reviewed.append(current)
        if current == "README.md":
            (parameter.agent_call_cwd / "README.md").write_text("refactor result\n")
            (root / "README.md").write_text("session result\n")
            commit_work_unit(root, "concurrent session change")
            changed_paths = ["README.md"]
        elif "README.md" in reviewed:
            stopped = True
            signal.raise_signal(signal.SIGINT)
            pytest.fail("work resumed after interruption")
        else:
            changed_paths = []
        return SimpleNamespace(
            returncode=0,
            call_log_path=root / "call.json",
            output_json={
                "status": "completed",
                "changed_paths": changed_paths,
                "report": "full gate passed",
            },
        )

    def resolve(parameter, **kwargs):
        assert stopped
        check_recovery_interruption()
        assert parameter.agent_call_cwd != root
        conflicts.append(kwargs["purpose"])
        (parameter.agent_call_cwd / "README.md").write_text(
            "session result\nrefactor result\n"
        )
        return SimpleNamespace(
            returncode=0,
            output_json={
                "status": "resolved",
                "report": "Both intents retained; verification passed.",
            },
        )

    monkeypatch.setattr(refactor_module, "run_codex_exec", review)
    monkeypatch.setattr(
        refactor_module,
        "build_refactor_request",
        lambda target, worktree: SimpleNamespace(
            agent_call_cwd=worktree, target_path=target
        ),
    )
    monkeypatch.setattr(merge_conflict_module, "run_codex_exec", resolve)
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert conflicts == ["join conflict resolution"]
    assert (root / "README.md").read_text() == "session result\nrefactor result\n"
    assert _state(state_path)["run"]["state"] == "ready"
    metadata = report_metadata(detail_path(terminal_primary_report(result)).read_text())
    assert metadata["conflict_resolution"]["agent_status"] == "completed"
    assert not (root / ".cmoc/gu/report/run/join").exists()


def test_join_rejects_abandon_after_noop_during_stop(ready_abandon_run, monkeypatch):
    """停止確認の途中に成立した no-op を、破棄に入る前の再照合で検出する。"""
    from commons.runtime_run_join_state import join_record

    context = ready_abandon_run
    head = context.run_fork_commit

    def import_while_stopping(active, _warnings):
        record = join_record(active)
        record.target_head = record.prepared_head = record.target_commit = head
        record.target_tree = merge_module.tree_id(active.repo, head)
        record.import_started = record.imported = True
        record.save()
        return "stopped"

    monkeypatch.setattr(run_abandon_module, "_stop_joinable_run", import_while_stopping)
    result = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)
    assert result.exit_code == 1 and "取り込み済み" in result.output
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "cmoc run join" in report_section(report, "次の操作")
    assert "破棄条件の検査: 成立を確認できません" in report_section(report, "検証範囲")
    assert context.run_worktree.is_dir()
    assert _state(context.state_path)["run"]["branch"] == context.run_branch


def test_run_join_reads_only_empty_obsolete_recovery_fields(ready_join_session):
    """停止中の旧操作を続行せず、通常記録からは空の旧項目だけを除く。"""
    root, _, state_path = ready_join_session
    context = _prepare_run(ready_join_session)
    record = join_state_module.join_record(context)
    path = state_path.parent / "join" / state_path.name
    data = json.loads(path.read_text())
    data["force_paths"] = ["reference/keep.md"]
    path.write_text(json.dumps(data))
    with pytest.raises(CmocError, match="復旧記録"):
        join_state_module.load_join_record(root, SESSION_ID)
    data["force_paths"] = []
    path.write_text(json.dumps(data))
    restored = join_state_module.load_join_record(root, SESSION_ID)
    assert restored == record
    restored.save()
    assert "force_paths" not in json.loads(path.read_text())


def test_join_preserves_resources_when_import_receipt_is_invalid(
    ready_join_session, monkeypatch
):
    """取り込み成否が不明なときは、再取り込み、準備の取消、破棄をしない。"""
    from commons.runtime_run_join_state import join_record

    root, _, path = ready_join_session
    context = _prepare_run(ready_join_session)
    (context.run_worktree / "result.txt").write_text("preserve\n")
    head = commit_work_unit(context.run_worktree, "result")
    record = join_record(context)
    record.target_head = context.run_fork_commit
    record.prepared_head = head
    record.preparation_started = record.import_started = record.imported = True
    record.save()
    monkeypatch.setattr(
        run_join_module, "doctor_preprocess_for_join", lambda: pytest.fail("doctor")
    )
    for command in (
        ["run", "join"],
        ["run", "abandon"],
        ["feedback", "close", "fbc_000000_2026-10-08_00-00", "--reason", "test"],
    ):
        result = runner.invoke(app, command, catch_exceptions=False)
        assert result.exit_code == 1 and "Codex CLI" in result.output
        report = detail_path(terminal_primary_report(result)).read_text()
        assert "取り込み記録が不完全" in report
        assert report_metadata(report)["merge_status"] == "not_confirmed"
        assert "cmoc run" not in report_section(report, "次の操作")
        assert "close を再実行" not in report
        if command[:2] == ["feedback", "close"]:
            assert "Codex CLI" in report_metadata(report)["next_operation"]
        assert _state(path)["run"]["state"] == "error"
        assert (
            run_git(root, "rev-parse", "HEAD").stdout.strip() == context.run_fork_commit
        )
        assert run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip() == head


def test_join_keeps_merge_when_writer_stop_unconfirmed(
    join_after_preprocess, monkeypatch
):
    """解消 agent の停止未確認では、merge 中止・再試行の案内・破棄をしない。"""
    root, _, path = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "README.md").write_text("run\n")
    commit_work_unit(context.run_worktree, "result")
    (root / "README.md").write_text("session\n")
    baseline = commit_work_unit(root, "session")

    def resolve(*_args, **_kwargs):
        (context.run_worktree / "README.md").write_text("pending\n")
        return Mock(output_json={"status": "resolved", "report": "both"})

    monkeypatch.setattr(merge_conflict_module, "run_codex_exec", resolve)
    stop = Mock(side_effect=OSError("writer alive"))
    monkeypatch.setattr(merge_module, "stop_tracked_codex_children", stop)
    failed = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert failed.exit_code == 1 and "Codex CLI" in failed.output
    stop.assert_called_once()
    report = detail_path(terminal_primary_report(failed)).read_text()
    assert "writer alive" in report and "README.md" in report
    assert "cmoc run" not in report_section(report, "次の操作")
    assert _state(path)["run"]["state"] == "error"
    assert (context.run_worktree / "README.md").read_text() == "pending\n"
    assert (
        run_git(context.run_worktree, "rev-parse", "MERGE_HEAD").stdout.strip()
        == baseline
    )
    assert run_git(root, "rev-parse", "HEAD").stdout.strip() == baseline

    # 停止後に人間が作った merge は、両親が一致しても今回の準備 commit ではない。
    (context.run_worktree / "README.md").write_text("human resolution\n")
    run_git(context.run_worktree, "add", "README.md")
    run_git(context.run_worktree, "commit", "-m", "manual resolution")
    human_head = run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip()
    # 同一 process の CLI runner で、前回の親 process が終了済みの状態にする。
    run_join_module.delete_run_process_id(root, context.session_id)
    stop.side_effect = None
    stop.return_value = []
    retry = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert (
        run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip() == human_head
    )
    assert run_git(root, "rev-parse", "HEAD").stdout.strip() == baseline
    assert retry.exit_code == 1 and "Codex CLI" in retry.output
    assert "帰属" in detail_path(terminal_primary_report(retry)).read_text()


def test_join_partial_cleanup_failure_keeps_identity_and_recovery_actions(
    join_after_preprocess, monkeypatch
):
    """worktree 削除後の branch 削除失敗でも、成立済み成果と復旧情報を保持する。"""
    root, _, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "README.md").write_text("joined\n")
    commit_work_unit(context.run_worktree, "result")
    monkeypatch.setattr(
        run_join_module, "delete_branch", lambda *_args: SimpleNamespace(returncode=1)
    )
    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    assert (root / "README.md").read_text() == "joined\n"
    assert _state(state_path)["run"]["state"] == "error"
    assert (
        _state(state_path)["session"]["last_joined_apply_fork_commit"]
        == context.run_fork_commit
    )
    assert not context.run_worktree.exists()
    metadata = report_metadata(detail_path(terminal_primary_report(result)).read_text())
    assert metadata["remaining_resources"] == {"branch": True, "worktree": False}
    actions = report_section(
        detail_path(terminal_primary_report(result)).read_text(), "次の操作"
    )
    assert "cmoc run join" in actions
    assert "cmoc run abandon" not in actions
    abandoned = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)
    assert abandoned.exit_code == 1, abandoned.output
    assert _state(state_path)["run"]["state"] == "error"
    assert run_git(root, "branch", "--list", context.run_branch).stdout.strip()
    assert (root / "README.md").read_text() == "joined\n"


def test_join_holds_lifecycle_lock_until_outer_report_is_displayed(
    join_after_preprocess, monkeypatch
):
    """ready 初期化後も、最外側の終了記録中には別の lifecycle を重ねない。"""
    root, _, state_path = join_after_preprocess
    _prepare_run(join_after_preprocess)
    checked = []

    def display(_report):
        assert _state(state_path)["run"]["state"] == "ready"
        lock_path = git_module.git_common_dir(root) / "cmoc-session-fork.lock"
        with lock_path.open("a+") as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        checked.append(True)

    monkeypatch.setattr(runtime_cli, "open_primary_report_in_editor", display)
    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert checked == [True]
    with (git_module.git_common_dir(root) / "cmoc-session-fork.lock").open(
        "a+"
    ) as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


@pytest.mark.parametrize("command", [["refactor"], ["feedback", "report"]])
def test_interruption_while_publishing_run_tracking_automatically_joins(
    ready_join_session, nonpersistent_run_ids, monkeypatch, command
):
    """共通開始処理が context を返す前の中断でも、成立済み run を整合して取り込む。"""
    root, _, state_path = ready_join_session
    # 修復は doctor test、開始から join までの結合は
    # mixed_results_until_user_interruption と feedback の
    # repairs_sequential_waves_and_preserves_late_intake に残す。
    # join の前処理を選ぶ state 検査、SIGINT、tracking・Git・保存・cleanup は通す。
    preprocess = Mock()
    monkeypatch.setattr(refactor_module, "run_doctor_preprocess", preprocess)
    monkeypatch.setattr(run_join_module, "run_doctor_preprocess", preprocess)
    write_tracking = lifecycle_module.write_run_process_id

    def track_then_interrupt(*args):
        write_tracking(*args)
        signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(lifecycle_module, "write_run_process_id", track_then_interrupt)
    result = runner.invoke(app, command, catch_exceptions=False)
    assert result.exit_code == 0, result.output
    start_options = {"rollback_on_interruption": True}
    if command == ["feedback", "report"]:
        start_options["sync_refactor_entries"] = True
    assert preprocess.call_args_list == [
        mock_call(root, **start_options),
        mock_call(root, sync_refactor_entries=False, run_join_preparation=True),
    ]
    assert _state(state_path)["run"]["state"] == "ready"
    metadata = report_metadata(detail_path(terminal_primary_report(result)).read_text())
    assert metadata["terminal_classification"] == "user_interruption"
    assert metadata["state_before"] == "ready"
    assert metadata["state_after"] == "ready"
    assert metadata["cleanup"] == "completed"
    assert not Path(metadata["run_worktree"]).exists()
    assert not run_git(root, "status", "--porcelain").stdout


@pytest.mark.parametrize("guard", ["record", "active", "report", "reachability"])
def test_join_cleanup_defers_when_a_required_guard_is_unconfirmed(
    tmp_path, cleanup_ready_report, monkeypatch, guard
):
    """復旧記録・state・report・到達可能性を一つずつ欠かして削除拒否を検証する。"""
    # 他の条件を満たしておき、復旧記録の欠落だけで全ケースが終了するのを防ぐ。
    # 実 Git の取り込み・削除・report 保存との結合は
    # test_run_join_report_tracks_cleanup_and_child_stop_warnings、
    # 到達可能性の照合は test_runtime_run_join_state.py に残す。
    context = EditingRunContext(
        repo=tmp_path,
        session_worktree=tmp_path / "session",
        session_id=SESSION_ID,
        state_path=tmp_path / "state.json",
        session_branch=SESSION_BRANCH,
        session_fork_commit="session-fork",
        kind="decision_apply",
        run_branch=RUN_BRANCH,
        run_fork_commit="run-fork",
        run_worktree=tmp_path / "run",
    )
    context.run_worktree.mkdir()
    if guard == "record":
        monkeypatch.setattr(run_join_module, "load_join_record", lambda *_args: None)
    elif guard == "active":
        state = SessionState(
            run=RunPart(
                "joinable", context.kind, context.run_branch, context.run_fork_commit
            )
        )
        monkeypatch.setattr(
            run_join_module,
            "load_state_for_branch",
            lambda *_args: (SESSION_ID, context.state_path, state),
        )
    queries = Mock(
        return_value=SimpleNamespace(returncode=1 if guard == "reachability" else 0)
    )
    monkeypatch.setattr(run_join_module, "run_git", queries)
    remove_worktree = Mock()
    delete_branch = Mock()
    monkeypatch.setattr(run_join_module, "remove_worktree", remove_worktree)
    monkeypatch.setattr(run_join_module, "delete_branch", delete_branch)
    warnings = []
    # 取り込み自体を照合できない場合だけ、後処理全体の停止を要求する。
    if guard == "record":
        with pytest.raises(
            merge_module.JoinRecoveryError, match="取り込みを確認できません"
        ):
            run_join_module.cleanup_joined_run(context, warnings, cleanup_ready_report)
    else:
        cleanup = run_join_module.cleanup_joined_run(
            context, warnings, None if guard == "report" else cleanup_ready_report
        )
        assert cleanup == "deferred"
    assert warnings
    remove_worktree.assert_not_called()
    delete_branch.assert_not_called()
    assert context.run_worktree.exists()
    # 到達可能性のケースが、先行条件で早期終了していないことも確認する。
    if guard == "reachability":
        queries.assert_called_once()
    else:
        queries.assert_not_called()


@pytest.mark.parametrize(
    ("kind", "failure"),
    [("decision_apply", "cancel"), ("realization_refactor", "call")],
)
def test_review_failure_preserves_completed_join_state_and_artifacts(
    join_after_preprocess, monkeypatch, kind, failure
):
    """確認の取消・失敗後も、両 run 種別の取り込み済み成果と state を保つ。"""
    # 確認失敗の共通処理は test_primary_report_review.py の
    # preserves_main_outcome_except_required_finalization で両失敗を検査する。
    # ここでは両 run 種別との結合を残し、種別に依存しない失敗との直積を作らない。
    root, _, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess, kind=kind)
    (context.run_worktree / "README.md").write_text("joined\n")
    commit_work_unit(context.run_worktree, "result")

    def fail_review(*args, **kwargs):
        # cleanup 済みの run を使わず、実際の state と成果を含む全文を確認する。
        assert not context.run_worktree.exists()
        assert _state(state_path)["run"]["state"] == "ready"
        frozen = (
            root
            / ".cmoc/gu/report/detail"
            / (kwargs["subcommand_logger"].execution_id + ".md")
        )
        metadata = report_metadata(frozen.read_text())
        assert metadata["run_kind"] == kind
        assert metadata["state_after"] == "ready" and metadata["cleanup"] == "completed"
        if failure == "cancel":
            raise KeyboardInterrupt
        raise CmocError("review failed", [], "cannot resume")

    monkeypatch.setattr(review_module, "run_codex_exec", fail_review)
    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    state = _state(state_path)
    assert state["run"] == SessionState().to_dict()["run"]
    assert state["session"]["last_joined_apply_fork_commit"] == (
        context.run_fork_commit if kind == "decision_apply" else None
    )
    assert (root / "README.md").read_text() == "joined\n"
    assert not context.run_worktree.exists()
    assert not run_git(root, "branch", "--list", context.run_branch).stdout.strip()
    assert (
        "エージェントによる重要事項の確認は完了していません。"
        in detail_path(terminal_primary_report(result)).read_text()
    )


def test_outer_report_save_failure_restores_joined_run_error(
    join_after_preprocess, monkeypatch
):
    """終了時の最後の保存に失敗しても、比較始点を戻さず active run を復元する。"""
    root, _, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "README.md").write_text("joined\n")
    commit_work_unit(context.run_worktree, "result")
    monkeypatch.setattr(
        primary_report_module,
        "rewrite_primary_report",
        lambda *_args: (_ for _ in ()).throw(OSError("outer report save failed")),
    )
    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    assert _state(state_path)["run"]["state"] == "error"
    assert (
        _state(state_path)["session"]["last_joined_apply_fork_commit"]
        == context.run_fork_commit
    )
    assert (root / "README.md").read_text() == "joined\n"
    assert not context.run_worktree.exists()
    assert "詳細記録の保存に失敗" in terminal_primary_report(result).read_text()
    assert "state_after: `error`" in result.output
    assert "cmoc run abandon" not in result.output
    assert "cmoc run join" in result.output


def test_refactor_with_no_targets_keeps_synchronizing(
    refactor_after_preprocess, monkeypatch
):
    """空対象でも巡を継続し、ユーザー停止だけで終了する。"""
    _root, _, state_path = refactor_after_preprocess
    synchronized = []

    def empty_state(root):
        synchronized.append(root)
        write_refactor_state(root, {})
        return {}

    monkeypatch.setattr(refactor_module, "sync_refactor_state", empty_state)
    monkeypatch.setattr(
        refactor_module,
        "run_codex_exec",
        lambda *_args, **_kwargs: pytest.fail("agent call without a target"),
    )
    # 空巡の継続・同期・停止を検証し、負荷抑制のための実待機だけを省く。
    monkeypatch.setattr(
        refactor_module, "time", SimpleNamespace(sleep=lambda _seconds: None)
    )
    _stop_after_cycles(monkeypatch, cycles=2)
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert len(synchronized) == 2
    assert _state(state_path)["run"]["state"] == "ready"
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "- completed cycles: 2" in report
    assert "- cycle targets: 0" in report
    assert "- committed processing units: 0" in report


def test_refactor_summary_distinguishes_net_artifacts_from_unit_history(
    refactor_after_preprocess, monkeypatch, refactor_unit_diff_queries
):
    """削除は成果に含め、後の巡で戻した変更は net 成果へ数えない。"""
    root, _, state_path = refactor_after_preprocess
    # 別 file の削除と差し戻しを同じ run で検査し、session/run 作成を共有する。
    deleted_path = "src/deleted.py"
    # 全件の巡回・公平性は repeats_cycles_with_oldest_timestamp_priority に残す。
    # 要約の検査に不要な file の state-only commit は繰り返さない。
    monkeypatch.setattr(
        refactor_module,
        "refactor_cycle_targets",
        lambda state: [
            target for target in ("README.md", deleted_path) if target in state
        ],
    )
    (root / deleted_path).parent.mkdir(exist_ok=True)
    (root / deleted_path).write_text("VALUE = 1\n")
    run_git(root, "add", deleted_path)
    run_git(root, "commit", "-m", "add deletion target")
    reviewed = Counter()

    def review(parameter, **kwargs):
        target = kwargs["purpose"].removeprefix("refactor: ")
        assert target in {"README.md", deleted_path}
        reviewed[target] += 1
        path = parameter.agent_call_cwd / target
        if target == deleted_path:
            change_kind = "delete"
            path.unlink()
        else:
            change_kind = "revert"
            path.write_text("changed\n" if reviewed[target] == 1 else "# repo\n")
        return SimpleNamespace(
            returncode=0,
            call_log_path=root / "call.json",
            output_json={
                "status": "completed",
                "changed_paths": [target],
                "report": f"{change_kind}: confirmed change, full gate passed",
            },
        )

    monkeypatch.setattr(refactor_module, "run_codex_exec", review)
    _stop_after_cycles(monkeypatch, cycles=2)
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert refactor_unit_diff_queries == []
    assert _state(state_path)["run"]["state"] == "ready"
    worktree = root
    report = detail_path(terminal_primary_report(result)).read_text()
    summary = report.split("## Change summary\n", 1)[1].split("## Test timing", 1)[0]
    assert not (worktree / deleted_path).exists()
    assert (worktree / "README.md").read_text() == "# repo\n"
    assert reviewed == {"README.md": 2, deleted_path: 1}
    assert f"  - `{deleted_path}`" in summary
    assert "delete: confirmed change" in summary
    assert "revert:" not in summary and "README.md" not in summary
    assert "revert: confirmed change" in report_section(report, "Processing units")
    assert "full gate passed" in report


@pytest.mark.parametrize("during_commit", [False, True])
def test_refactor_cycle_interruption_respects_state_commit_boundary(
    refactor_after_preprocess, monkeypatch, during_commit
):
    """巡開始の state 準備は rollback、確定区間の停止要求は記録まで完了する。"""
    # doctor の停止・rollback は test_doctor_cli.py に残し、巡開始の境界を検査する。
    root, _, state_path = refactor_after_preprocess
    _mark_refactor_target_investigated(root, "README.md")
    previous = load_refactor_state(root)["README.md"].copy()
    # 同期の差分を作り、巡開始時の state 確定を実際に必要とする。
    (root / "new.txt").write_text("new file\n")
    commit_work_unit(root, "add unsynchronized target")
    if during_commit:
        commit = refactor_module.commit_work_unit

        def commit_then_interrupt(*args, **kwargs):
            result = commit(*args, **kwargs)
            signal.raise_signal(signal.SIGINT)
            return result

        monkeypatch.setattr(refactor_module, "commit_work_unit", commit_then_interrupt)
    else:
        write = refactor_module.sync_refactor_state

        def prepare_then_interrupt(*args):
            result = write(*args)
            signal.raise_signal(signal.SIGINT)
            return result

        monkeypatch.setattr(
            refactor_module, "sync_refactor_state", prepare_then_interrupt
        )
    monkeypatch.setattr(
        refactor_module,
        "run_codex_exec",
        lambda *_args, **_kwargs: pytest.fail("new call after interruption"),
    )
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert _state(state_path)["run"]["state"] == "ready"
    worktree = root
    state = load_refactor_state(worktree)
    assert state["README.md"] == previous
    assert state["new.txt"] == {"last_investigated_at": None}
    assert not worktree_change_paths(worktree)
    report = detail_path(terminal_primary_report(result)).read_text()
    assert f"- current cycle: {int(during_commit)}" in report
    assert "- cycle confirmed investigations: 0" in report
    # 巡回で確定した管理更新だけを記録し、join 時の同期や成果物と区別する。
    changed = report_section(report, "Changed paths")
    assert (".cmoc/gt/realization/refactor/state.json" in changed) is during_commit
    assert report_section(report, "Change summary").strip() == "- none"


def test_refactor_keeps_unresolved_reports_when_next_cycle_start_is_interrupted(
    refactor_after_preprocess,
    monkeypatch,
    refactor_unit_diff_queries,
):
    """次巡開始の中断で巡内集合をリセットしても、前巡の未解決を失わない。"""
    _root, _, state_path = refactor_after_preprocess
    reviewed = []
    # 全対象の順序・再調査は下の二巡 test に残す。
    monkeypatch.setattr(
        refactor_module, "refactor_cycle_targets", lambda _state: ["README.md"]
    )
    initialize = refactor_module._initialize_cycle

    def interrupt_second_cycle(context, **kwargs):
        pending = initialize(context, **kwargs)
        if kwargs["progress"].cycle == 2:
            signal.raise_signal(signal.SIGINT)
        return pending

    monkeypatch.setattr(refactor_module, "_initialize_cycle", interrupt_second_cycle)

    def review(parameter, **kwargs):
        target = kwargs["purpose"].removeprefix("refactor: ")
        reviewed.append(target)
        return SimpleNamespace(
            returncode=0,
            call_log_path=parameter.agent_call_cwd / "call.json",
            output_json={
                "status": "completed_with_unresolved",
                "changed_paths": [],
                "report": "try next cycle",
            },
        )

    monkeypatch.setattr(refactor_module, "run_codex_exec", review)
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert refactor_unit_diff_queries == []
    assert _state(state_path)["run"]["state"] == "ready"
    report = detail_path(terminal_primary_report(result)).read_text()
    assert reviewed == ["README.md"]
    assert "- completed cycles: 1" in report
    assert "- current cycle: 2" in report
    assert "- cycle confirmed investigations: 0" in report
    assert "- cycle unresolved targets: 0" in report
    assert "## Latest unresolved reports\n\n- `README.md`" in report
    assert "try next cycle" in report


def test_refactor_repeats_cycles_with_oldest_timestamp_priority(
    refactor_after_preprocess, monkeypatch, refactor_unit_diff_queries
):
    """旧履歴・関連編集を実績にせず、追加・未解決も日時順で公平に再調査する。"""
    root, _, state_path = refactor_after_preprocess
    # 二巡の順序・未解決の再調査と、関連編集・追加を同じ run で検査する。
    # それぞれのために run 作成・state-only commit・自動 join を繰り返さない。
    _mark_refactor_target_investigated(root, "README.md")
    initial_targets = set(load_refactor_state(root))
    reviewed = []
    classified = Counter()
    classify = lifecycle_module.classified_file_paths

    def record_classification(root, paths, roles, **kwargs):
        classified.update(path.relative_to(root).as_posix() for path in paths)
        return classify(root, paths, roles, **kwargs)

    monkeypatch.setattr(
        lifecycle_module, "classified_file_paths", record_classification
    )

    def review(parameter, **kwargs):
        target = kwargs["purpose"].removeprefix("refactor: ")
        reviewed.append(target)
        paths = []
        if len(reviewed) == 1:
            assert target == ".gitignore"
            (parameter.agent_call_cwd / "src").mkdir(exist_ok=True)
            (parameter.agent_call_cwd / "src/new.py").write_text("VALUE = 1\n")
            (parameter.agent_call_cwd / "README.md").write_text("related edit\n")
            paths = ["src/new.py", "README.md"]
        unresolved = target == "README.md" and reviewed.count(target) == 1
        return SimpleNamespace(
            returncode=0,
            call_log_path=parameter.agent_call_cwd / "call.json",
            output_json={
                "status": "completed_with_unresolved" if unresolved else "completed",
                "changed_paths": paths,
                "report": "try next cycle" if unresolved else "full gate passed",
            },
        )

    monkeypatch.setattr(refactor_module, "run_codex_exec", review)
    _stop_after_cycles(monkeypatch, cycles=2)
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert refactor_unit_diff_queries == []
    assert _state(state_path)["run"]["state"] == "ready"
    # 本命の単位と取り込み時の検査の両方で変更 path が分類される。
    assert set(classified) == {"README.md", "src/new.py"}
    assert reviewed == [
        ".gitignore",
        "reference/spec.md",
        "README.md",
        "src/new.py",
        ".gitignore",
        "reference/spec.md",
        "README.md",
    ]
    state = load_refactor_state(root)
    assert set(reviewed[: len(initial_targets)]) == initial_targets
    assert set(reviewed[len(initial_targets) :]) == set(state)
    assert all(reviewed.count(target) == 2 for target in initial_targets)
    assert reviewed.count("src/new.py") == 1
    assert (root / "README.md").read_text() == "related edit\n"
    assert (root / "src/new.py").read_text() == "VALUE = 1\n"
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "- completed cycles: 2" in report
    assert "- processed targets: 4" in report
    assert "- committed processing units: 7" in report
    assert "## Latest unresolved reports\n\n- none" in report
    assert "test timing: unavailable" in result.output


def test_refactor_latest_resolution_survives_commit_inspection_failure(
    refactor_after_preprocess, monkeypatch
):
    """確定後の差分確認が失敗しても、最新結果で解消した過去の未解決を復活させない。"""
    root, _, state_path = refactor_after_preprocess
    # 次巡での再調査・最新結果の保持だけを検査し、無関係な file の確定を省く。
    # 全対象の順序と unresolved の次巡選択は repeats_cycles_with_oldest_timestamp_priority に残す。
    monkeypatch.setattr(
        refactor_module, "refactor_cycle_targets", lambda _state: ["README.md"]
    )
    reviewed = 0

    def review(parameter, **kwargs):
        nonlocal reviewed
        assert kwargs["purpose"] == "refactor: README.md"
        reviewed += 1
        if reviewed == 2:
            (parameter.agent_call_cwd / "README.md").write_text("resolved\n")
        return SimpleNamespace(
            returncode=0,
            call_log_path=parameter.agent_call_cwd / "call.json",
            output_json={
                "status": "completed_with_unresolved" if reviewed == 1 else "completed",
                "changed_paths": [] if reviewed == 1 else ["README.md"],
                "report": "未解決" if reviewed == 1 else "resolved",
            },
        )

    # 各確定時の rename 追跡は不要。終了報告での net 差分照会だけ失敗させる。
    def failed_inspection(*args):
        raise RuntimeError("committed unit inspection failed")

    monkeypatch.setattr(refactor_module, "run_codex_exec", review)
    monkeypatch.setattr(refactor_module, "tree_changes", failed_inspection)
    _stop_after_cycles(monkeypatch, cycles=2)
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert reviewed == 2
    assert _state(state_path)["run"]["state"] == "ready"
    worktree = root
    assert (
        load_refactor_state(worktree)["README.md"]["last_investigated_at"] is not None
    )
    assert (worktree / "README.md").read_text() == "resolved\n"
    assert not worktree_change_paths(worktree)
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "## Latest unresolved reports\n\n- none" in report
    assert "committed unit inspection failed" in report


@pytest.mark.parametrize("keep_spec", [True, False])
def test_refactor_summary_excludes_reverted_artifacts_and_session_edits(
    refactor_cli, monkeypatch, keep_spec
):
    """仕様だけが残る場合も、両区分の変更を戻した場合も、join 前の成果を示す。"""
    root, _, _ = refactor_cli
    spec = "spec/behavior.md"
    change = "# [SPC-000001] Behavior\n"

    def edit(index, call):
        worktree = call["cwd"]
        if index == 1:
            (worktree / "README.md").write_text("temporary\n")
            (worktree / spec).write_text(change)
        elif index == 2:
            (worktree / "README.md").write_bytes((root / "README.md").read_bytes())
            if not keep_spec:
                (worktree / spec).unlink()
            # 後から session で確定した同一パスの変更は巡回の成果に含めない。
            (root / "README.md").write_text("session only\n")
            commit_work_unit(root, "concurrent session edit")

    calls = script_codex_calls(
        monkeypatch,
        [
            _review_reply("completed", ["README.md", spec], "両区分の変更と検証"),
            _review_reply(
                "completed",
                ["README.md"] if keep_spec else ["README.md", spec],
                "差し戻しと検証",
            ),
            KeyboardInterrupt(),
        ],
        on_call=edit,
    )
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 0 and len(calls) == 3, result.output
    assert (root / "README.md").read_text() == "session only\n"
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "差し戻しと検証" in report_section(report, "Processing units")
    summary = report_section(report, "Change summary")
    if keep_spec:
        assert (root / spec).read_text() == change
        assert spec in summary and "両区分の変更と検証" in summary
        assert "README.md" not in summary and "差し戻しと検証" not in summary
    else:
        assert not (root / spec).exists()
        assert summary.strip() == "- none"


@pytest.mark.parametrize("destination", [None, "new.md", "spec/new.md"])
def test_refactor_corrects_paths_but_never_corrects_accepted_incomplete(
    refactor_cli, monkeypatch, destination
):
    """補正前の移動も照合し、未完了を受理した時点で更新せずに終了する。"""
    root, _, state_path = refactor_cli
    move = destination is not None
    paths = ["README.md", destination] if move else []
    reason = (
        "completed には通常検証が不足。追加検証の明示なし。"
        if move
        else "読み取り権限がなく、参照元の調査が未完了です。"
    )

    def edit(index, call):
        if index == 1 and move:
            (call["cwd"] / "README.md").rename(call["cwd"] / destination)

    # 移動直後に quota 待ちを挟み、再開と補正の両方で初回開始時から比較する。
    recovery = []
    if move:
        monkeypatch.setattr(
            refactor_module,
            "run_codex_exec",
            partial(run_codex_exec, quota_poll_interval_sec=0),
        )
        recovery = [
            (
                1,
                '{"type":"thread.started","thread_id":"019efe07-4886-7423-b252-625febbe31eb"}\n'
                '{"type":"error","message":"Quota exceeded"}\n',
                "移動済み",
            ),
            (0, '{"type":"turn.completed"}\n', PROBE_RESPONSE),
        ]
    calls = script_codex_calls(
        monkeypatch,
        [
            *recovery,
            _review_reply("incomplete", paths[1:], reason if move else " \t\n　"),
            _review_reply("incomplete", [*paths, "extra.py"], reason),
            _review_reply("incomplete", paths, reason),
        ],
        on_call=edit,
    )
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 1 and len(calls) == len(recovery) + 3, result.output
    assert all("resume" in call["argv"] for call in calls[2 if move else 1 :])
    assert ("README.md" if move else "report") in calls[-2]["prompt"]
    assert "extra.py" in calls[-1]["prompt"]
    run = _state(state_path)["run"]
    assert run["state"] == "error"
    worktree = calls[0]["cwd"]
    assert (worktree / "README.md").read_text() == "# repo\n"
    if move:
        assert not (worktree / destination).exists()
    assert run_git(worktree, "rev-parse", "HEAD").stdout.strip() == run["fork_commit"]
    assert load_refactor_state(worktree) == load_refactor_state(root)
    assert not worktree_change_paths(worktree)
    report = detail_path(terminal_primary_report(result)).read_text()
    assert reason in report_section(
        report, "Accepted incomplete report (not committed)"
    )
    assert reason in terminal_primary_report(result).read_text()
    assert "品質検証が完了していません" in report
    assert "未完了の申告" in report_section(report, "検証範囲")
    assert report_metadata(report)["completion_reason"] == "error"
    assert "- committed processing units: 0" in report
    assert report_section(report, "Change summary").strip() == "- none"


def test_refactor_snapshot_failure_rejects_output_without_correction(
    refactor_cli, monkeypatch
):
    """出力時の差分を取得できない場合は、申告が空でも受理せず診断を残す。"""
    root, _, state_path = refactor_cli

    def fail_snapshot(index, call):
        assert index == 1
        (call["cwd"] / "README.md").write_text("unconfirmed")
        monkeypatch.setattr(
            "commons.runtime_codex_exec.capture_worktree_snapshot",
            Mock(side_effect=OSError("snapshot unavailable")),
        )

    calls = script_codex_calls(
        monkeypatch,
        [_review_reply("completed", [], "差分なしと申告")],
        on_call=fail_snapshot,
    )
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 1 and len(calls) == 1
    assert _state(state_path)["run"]["state"] == "error"
    assert not worktree_change_paths(calls[0]["cwd"])
    assert load_refactor_state(calls[0]["cwd"]) == load_refactor_state(root)
    report = detail_path(terminal_primary_report(result)).read_text()
    metadata = report_metadata(report)
    events = [
        json.loads(line)
        for line in Path(metadata["subcommand_log_path"]).read_text().splitlines()
    ]
    [failure] = [
        event
        for event in events
        if event["event"] == "codex.structured_output_validation_exhausted"
    ]
    assert failure["last_failure_stage"] == "deterministic_postcondition"
    assert "差分なしと申告" in report_section(report, "実行記録")
    assert report_section(report, "Processing units").strip() == "- none"


def test_refactor_counts_confirmed_units_and_rechecks_both_unresolved_targets(
    refactor_cli, monkeypatch
):
    """一巡の四通りと次巡で解消・取消した二起点を同じ run で確認する。"""
    root, _, state_path = refactor_cli
    spec_path = "spec/rule.md"
    (root / spec_path).write_text("# [SPC-000001] Before\n")
    refactor_module.sync_refactor_state(root)
    commit_work_unit(root, "four targets")
    targets = [".gitignore", "README.md", "reference/spec.md", spec_path]
    reviewed = []
    first_state = {}

    def edit(index, call):
        worktree = call["cwd"]
        target = targets[(index - 1) % len(targets)]
        definitions = assert_prompt_roots(call["prompt"], root, worktree)
        assert definitions["{{target-path}}"] == str(worktree / target)
        reviewed.append(target)
        if index == 1:
            (worktree / spec_path).write_text("# [SPC-000001] Confirmed\n")
        elif index == 3:
            (worktree / spec_path).write_text("# [SPC-000001] Verified\n")
            (worktree / "README.md").write_text("verified\n")
        elif index == 4:
            # 両区分と巡回記録が一つの commit になってから次の起点に進む。
            paths = run_git(worktree, "show", "--format=", "--name-only", "HEAD")
            assert set(paths.stdout.splitlines()) == {
                spec_path,
                "README.md",
                ".cmoc/gt/realization/refactor/state.json",
            }
        elif index == 5:
            first_state.update(load_refactor_state(worktree))
        elif index == 6:
            (worktree / spec_path).unlink()
            (worktree / "README.md").write_text("rolled back\n")

    calls = script_codex_calls(
        monkeypatch,
        [
            _review_reply(
                "completed_with_unresolved", [spec_path], "仕様のみ修正。A は資料不足"
            ),
            _review_reply("completed_with_unresolved", [], "B は人間の判断待ち"),
            _review_reply(
                "completed", [spec_path, "README.md"], "検証済み。incomplete ではない"
            ),
            _review_reply(
                "completed", [], "変更不要。completed_with_unresolved の例を調査"
            ),
            _review_reply("completed", [], "A は解消済み"),
            KeyboardInterrupt(),
        ],
        on_call=edit,
    )
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 0 and len(calls) == 6, result.output
    assert reviewed == targets + targets[:2]
    assert _state(state_path)["run"]["state"] == "ready"
    assert (root / spec_path).read_text() == "# [SPC-000001] Verified\n"
    assert (root / "README.md").read_text() == "verified\n"
    assert all(item["last_investigated_at"] for item in first_state.values())
    assert load_refactor_state(root)["README.md"] == first_state["README.md"]
    report = detail_path(terminal_primary_report(result)).read_text()
    metadata = report_metadata(report)
    events = [
        json.loads(line)
        for line in Path(metadata["subcommand_log_path"]).read_text().splitlines()
    ]
    cycle = next(
        event
        for event in events
        if event["event"] == "refactor_progress" and event["phase"] == "cycle completed"
    )
    assert (cycle["total"], cycle["confirmed"], cycle["pending"]) == (4, 4, 0)
    assert (cycle["changed_unit_count"], cycle["unresolved_target_count"]) == (2, 2)
    assert "changed units=2, unresolved targets=2" in result.output
    committed = report_section(report, "Processing units")
    assert metadata["command"] == "cmoc refactor"
    assert metadata["run_kind"] == "realization_refactor"
    assert metadata["join_diff_validation"] == "completed"
    summary = report_section(report, "Change summary")
    assert "仕様のみ修正" in summary and "検証済み" in summary
    assert spec_path in summary and "README.md" in summary
    assert "state.json" not in summary
    assert committed.count("cycle: 1, commit:") == 4
    assert committed.count("cycle: 2, commit:") == 1
    assert committed.count(": completed_with_unresolved\n") == 2
    assert committed.count("actual paths: []") == 3
    assert (
        "- processed targets: 4" in report
        and "- committed processing units: 5" in report
    )
    assert "- cycle confirmed investigations: 1" in report
    assert "- cycle pending targets: 3" in report
    assert "- cycle unresolved targets: 0" in report
    latest = report_section(report, "Latest unresolved reports")
    assert "A は資料不足" not in latest and ".gitignore" not in latest
    assert "README.md" in latest and "B は人間の判断待ち" in latest
    # README.md の最終確定は初巡の 2 回目。次巡で取り消した call と区別する。
    output = Path(codex_arg_value(calls[1]["argv"], "--output-last-message"))
    call_log = output.with_name(output.name.removesuffix("_output.json") + "_call.json")
    assert call_log.is_relative_to(root) and call_log.is_file()
    assert f"Codex call log: {inline_code(str(call_log))}" in latest
    finished = next(event for event in events if event["event"] == "command_finished")
    assert finished["completion_reason"] == "user_interruption"
    assert finished["changed_unit_count"] == finished["unresolved_target_count"] == 0


def test_refactor_stop_failure_preserves_uncommitted_work(
    refactor_after_preprocess, monkeypatch
):
    """子の停止を確認できなければ rollback と joinable 公開を行わない。"""
    root, _, state_path = refactor_after_preprocess

    def interrupted_review(parameter, **kwargs):
        (parameter.agent_call_cwd / "README.md").write_text("still owned by child\n")
        raise KeyboardInterrupt

    monkeypatch.setattr(refactor_module, "run_codex_exec", interrupted_review)
    monkeypatch.setattr(
        refactor_module,
        "stop_tracked_codex_children",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("stop unavailable")),
    )
    monkeypatch.setattr(
        refactor_module,
        "rollback_work_unit",
        lambda *_args: pytest.fail("rollback before stop confirmation"),
    )
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 1
    run = _state(state_path)["run"]
    assert run["state"] == "error"
    worktree = root / ".cmoc/gu/worktree" / Path(*run["branch"].split("/")[2:])
    assert (worktree / "README.md").read_text() == "still owned by child\n"
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "rollback not attempted" in report
    assert "observed uncommitted paths" in report
    assert "  - `README.md`" in report
    assert "停止と未確定差分の解消を確認してから" in result.output


def test_refactor_interrupted_agent_commit_rolls_back_remaining_untracked_files(
    refactor_after_preprocess, monkeypatch
):
    """agent の禁止 commit を除去した後も、未確定の追加 file を残さない。"""
    root, _, state_path = refactor_after_preprocess

    def interrupted_review(parameter, **_kwargs):
        worktree = parameter.agent_call_cwd
        (worktree / "README.md").write_text("forbidden commit\n")
        run_git(worktree, "add", "README.md")
        run_git(worktree, "commit", "-m", "forbidden agent commit")
        (worktree / "src/untracked.py").write_text("VALUE = 1\n")
        signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(refactor_module, "run_codex_exec", interrupted_review)
    result = runner.invoke(app, ["refactor"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    run = _state(state_path)["run"]
    assert run["state"] == "error"
    worktree = root / ".cmoc/gu/worktree" / Path(*run["branch"].split("/")[2:])
    assert (worktree / "README.md").read_text() == "# repo\n"
    assert not (worktree / "src/untracked.py").exists()
    assert not worktree_change_paths(worktree)
    assert (
        "forbidden agent commit" not in run_git(worktree, "log", "--format=%s").stdout
    )
    report = detail_path(terminal_primary_report(result)).read_text()
    assert "- committed processing units: 0" in report
    assert "uncommitted work rolled back" in report


@pytest.mark.parametrize(
    "kind", ["decision_apply", "realization_refactor", "feedback_report"]
)
def test_join_prepares_and_syncs_run_before_import(
    join_after_preprocess, monkeypatch, kind
):
    """session の reference も run 上で統合・同期し、その tree を一度取り込む。"""
    root, _, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess, kind=kind)
    (context.run_worktree / "result.txt").write_text("run result\n")
    if kind == "realization_refactor":
        spec = context.run_worktree / "spec/result.md"
        spec.parent.mkdir(exist_ok=True)
        spec.write_text("# [SPC-000001] Result\n")
        refactor_module.sync_refactor_state(
            context.run_worktree, investigated_target="README.md"
        )
    original = commit_work_unit(context.run_worktree, "workload result")
    (root / "reference/new.md").write_text("session reference\n")
    baseline = commit_work_unit(root, "session reference")
    sync = merge_module.merge_refactor_states
    observed = []

    # merge・同期後と取り込み直前の再検査は残し、同じ HEAD の重複照会を制限する。
    merge = run_join_module.merge_run
    subprocess_run = git_module.subprocess.run
    head_queries = []

    def record_query(argv, *args, **kwargs):
        if (
            argv == ["git", "rev-parse", "HEAD"]
            and kwargs.get("cwd") == context.run_worktree
        ):
            head_queries.append(argv)
        return subprocess_run(argv, *args, **kwargs)

    def merge_with_bounded_queries(*args, **kwargs):
        with monkeypatch.context() as probe:
            probe.setattr(git_module.subprocess, "run", record_query)
            return merge(*args, **kwargs)

    def sync_run(worktree, refs):
        assert worktree == context.run_worktree
        assert run_git(root, "rev-parse", "HEAD").stdout.strip() == baseline
        assert (worktree / "reference/new.md").read_text() == "session reference\n"
        observed.append(worktree)
        return sync(worktree, refs)

    monkeypatch.setattr(merge_module, "merge_refactor_states", sync_run)
    monkeypatch.setattr(run_join_module, "merge_run", merge_with_bounded_queries)
    joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert joined.exit_code == 0, joined.output
    from commons.runtime_join import tree_id
    from commons.runtime_run_join_state import load_join_record

    record = load_join_record(root, SESSION_ID)
    assert record.original_source_head == original
    assert record.target_head == baseline
    assert record.context.run_fork_commit == context.run_fork_commit
    assert record.target_tree == tree_id(root, record.prepared_head)
    assert run_git(
        root, "show", "-s", "--format=%P", record.join_commit
    ).stdout.split() == [baseline, record.prepared_head]
    assert observed == [context.run_worktree]
    assert "reference/new.md" in load_refactor_state(root)
    if kind == "realization_refactor":
        assert (root / "result.txt").read_text() == "run result\n"
        assert (root / "spec/result.md").read_text() == "# [SPC-000001] Result\n"
        assert load_refactor_state(root)["README.md"]["last_investigated_at"]
    assert 0 < len(head_queries) <= 5


@pytest.mark.parametrize("conflicting", [False, True], ids=["automatic", "conflict"])
def test_join_merges_committed_timestamps_before_sync(
    join_after_preprocess, monkeypatch, conflicting
):
    """Git の自動統合・競合解消のどちらでも新しい日時を残して集合を同期する。"""
    # 新旧が逆になる二つの entry を同じ join で検査し、履歴・worktree を重ねない。
    # 自動統合では片側だけ、競合では両側の日時を共通祖先から変更する。
    root, _, state_path = join_after_preprocess
    older = "2026-10-18_00-00-00_001"
    newer = "2026-10-18_00-00-00_002"
    initial = "2026-10-18_00-00-00_000" if conflicting else newer
    (root / "retired.txt").write_text("old target\n")
    state = refactor_module.sync_refactor_state(root)
    state["README.md"]["last_investigated_at"] = initial
    state[".gitignore"]["last_investigated_at"] = initial
    state["retired.txt"]["last_investigated_at"] = newer
    write_refactor_state(root, state)
    commit_work_unit(root, "seed investigated targets")
    context = _prepare_run(join_after_preprocess, kind="realization_refactor")

    run_root = context.run_worktree
    (run_root / "retired.txt").unlink()
    (run_root / "result.txt").write_text("run result\n")
    state = refactor_module.sync_refactor_state(run_root)
    state["README.md"]["last_investigated_at"] = older
    state[".gitignore"]["last_investigated_at"] = newer
    state["result.txt"]["last_investigated_at"] = newer
    write_refactor_state(run_root, state)
    commit_work_unit(run_root, "run investigations and deletion")

    (root / "reference/new.md").write_text("session reference\n")
    state = refactor_module.sync_refactor_state(root)
    state["README.md"]["last_investigated_at"] = newer
    state[".gitignore"]["last_investigated_at"] = older
    state["reference/new.md"]["last_investigated_at"] = older
    write_refactor_state(root, state)
    commit_work_unit(root, "session investigations")
    monkeypatch.setattr(
        merge_conflict_module,
        "run_codex_exec",
        lambda *_args, **_kwargs: pytest.fail("managed state needs no agent call"),
    )
    monkeypatch.setattr(
        "reference.request_builder.run.join.conflict_resolution.build_run_join_conflict_resolution_request",
        lambda *_args, **_kwargs: pytest.fail("managed state needs no agent parameter"),
    )

    joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)

    assert joined.exit_code == 0, joined.output
    assert _state(state_path)["run"]["state"] == "ready"
    resolution = report_metadata(
        detail_path(terminal_primary_report(joined)).read_text()
    )["conflict_resolution"]
    assert resolution["initial_conflicts"] == (
        [".cmoc/gt/realization/refactor/state.json"] if conflicting else []
    )
    assert resolution["agent_status"] == "not_needed"
    state = load_refactor_state(root)
    assert state["README.md"] == {"last_investigated_at": newer}
    assert state[".gitignore"] == {"last_investigated_at": newer}
    assert state["result.txt"] == {"last_investigated_at": newer}
    assert state["reference/new.md"] == {"last_investigated_at": older}
    assert state["reference/spec.md"] == {"last_investigated_at": None}
    assert "retired.txt" not in state
    assert not worktree_change_paths(root)


def test_join_sync_commit_rolls_back_to_original_result(
    join_after_preprocess, monkeypatch
):
    """同期 commit 後の失敗でも、準備変更だけを戻す。"""
    root, _, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "result.txt").write_text("result\n")
    original = commit_work_unit(context.run_worktree, "workload result")
    baseline = run_git(root, "rev-parse", "HEAD").stdout.strip()
    commit = merge_module.commit_work_unit

    def fail_after_sync(worktree, message):
        result = commit(worktree, message)
        if "sync before join" in message:
            assert result is not None
            raise OSError("stop after synchronization commit")
        return result

    with monkeypatch.context() as failure:
        failure.setattr(merge_module, "commit_work_unit", fail_after_sync)
        failed = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert failed.exit_code == 1
    assert run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip() == original
    assert run_git(context.run_worktree, "status", "--porcelain").stdout == ""
    assert run_git(root, "rev-parse", "HEAD").stdout.strip() == baseline
    assert _state(state_path)["session"]["last_joined_apply_fork_commit"] is None
    joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert joined.exit_code == 0, joined.output
    assert (root / "result.txt").read_text() == "result\n"


def test_join_rejects_session_commit_during_diff_validation(
    join_after_preprocess, monkeypatch
):
    """差分検査前の基準を保ち、検査中の session 更新を次回の試行に回す。"""
    root, _, _ = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "result.txt").write_text("result")
    original = commit_work_unit(context.run_worktree, "run result")
    validate = run_join_module.validate_run_join

    def concurrent_commit(*args, **kwargs):
        validate(*args, **kwargs)
        (root / "later.txt").write_text("session")
        commit_work_unit(root, "concurrent update")

    monkeypatch.setattr(run_join_module, "validate_run_join", concurrent_commit)
    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    assert (root / "later.txt").read_text() == "session"
    assert not (root / "result.txt").exists()
    assert run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip() == original


def test_join_preserves_session_updates_during_preparation(
    join_after_preprocess, monkeypatch
):
    """準備中の session 更新と人間の未確定差分を保持し、次回に統合し直す。"""
    root, _, _ = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "result.txt").write_text("result\n")
    original = commit_work_unit(context.run_worktree, "workload result")
    sync = merge_module.merge_refactor_states

    def concurrent_update(worktree, refs):
        result = sync(worktree, refs)
        (root / "reference/later.md").write_text("later reference\n")
        commit_work_unit(root, "concurrent session update")
        (root / "human.txt").write_text("uncommitted human input\n")
        return result

    with monkeypatch.context() as updating:
        updating.setattr(merge_module, "merge_refactor_states", concurrent_update)
        failed = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert failed.exit_code == 1
    assert (root / "human.txt").read_text() == "uncommitted human input\n"
    assert (root / "reference/later.md").read_text() == "later reference\n"
    assert run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip() == original
    commit_work_unit(root, "keep human input")
    joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert joined.exit_code == 0, joined.output
    assert (root / "result.txt").read_text() == "result\n"


def test_join_recovers_import_after_missing_receipt_and_partial_cleanup(
    join_after_preprocess, monkeypatch
):
    """取り込み直後の停止を履歴から復元し、ready と資源欠落後も後処理だけ進める。"""
    root, _, state_path = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "result.txt").write_text("result\n")
    commit_work_unit(context.run_worktree, "workload result")
    git = run_join_module.run_git

    def stop_after_import(args, worktree, **kwargs):
        result = git(args, worktree, **kwargs)
        if args == ["commit", "--no-edit"] and worktree == root:
            raise OSError("stop immediately after import")
        return result

    with monkeypatch.context() as failure:
        failure.setattr(merge_module, "run_git", stop_after_import)
        failed = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert failed.exit_code == 1
    imported = run_git(root, "rev-parse", "HEAD").stdout.strip()
    # ready 初期化直後に停止し、worktree と branch の回収だけが済んだ状態。
    state = SessionState.from_dict(_state(state_path))
    state.run = RunPart()
    write_state(state_path, state)
    run_git(root, "worktree", "remove", str(context.run_worktree))
    run_git(root, "branch", "-D", context.run_branch)
    for module, name in (
        (merge_module, "merge_refactor_states"),
        (run_join_module, "doctor_preprocess_for_join"),
        (run_join_module, "validate_run_join"),
    ):
        monkeypatch.setattr(
            module,
            name,
            lambda *_args, **_kwargs: pytest.fail(
                "post-join recovery repeated preparation"
            ),
        )
    joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert joined.exit_code == 0, joined.output
    report = detail_path(terminal_primary_report(joined)).read_text()
    checks = report_section(report, "検証範囲")
    assert "取り込みの事前条件: 以前の実行で完了" in checks
    assert "取り込み対象の差分検査: 以前の検査結果を使用" in checks
    assert "準備済みの成果の一致を確認" in checks
    metadata = report_metadata(report)
    assert metadata["run_join_commit"] == imported
    assert metadata["join_recovery"] == "post_join"
    assert run_git(root, "rev-parse", "HEAD").stdout.strip() == imported
    # 取り込みが成立した join の開始時点は joinable と記録されている。
    assert (
        _state(state_path)["session"]["last_joined_apply_fork_commit"]
        == context.run_fork_commit
    )


@pytest.mark.parametrize("needs_sync", [False, True])
def test_initial_reachable_run_checks_sync_before_noop(
    join_after_preprocess, monkeypatch, needs_sync
):
    """元の成果が到達可能でも同期を行い、差分がない場合だけ no-op とする。"""
    root, _, _ = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (root / "reference/new.md").write_text("new reference\n")
    if not needs_sync:
        refactor_module.sync_refactor_state(root)
    baseline = commit_work_unit(root, "session advances")
    monkeypatch.setattr(
        merge_conflict_module,
        "run_codex_exec",
        lambda *_args, **_kwargs: pytest.fail("no-op must not resolve conflicts"),
    )
    joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert joined.exit_code == 0, joined.output
    from commons.runtime_run_join_state import load_join_record

    record = load_join_record(root, SESSION_ID)
    assert record.original_source_head == context.run_fork_commit
    if needs_sync:
        assert record.join_commit is not None
        assert record.sync_commit == record.prepared_head
    else:
        assert record.join_commit is record.sync_commit is None
        assert record.prepared_head == record.target_commit == baseline
        assert run_git(root, "rev-parse", "HEAD").stdout.strip() == baseline


@pytest.mark.parametrize("operation_failed", [False, True])
def test_join_preserves_unattributed_run_commit(
    join_after_preprocess, monkeypatch, operation_failed
):
    """準備と判別できない run commit があれば rollback や cleanup をしない。"""
    root, _, _ = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "result.txt").write_text("result\n")
    commit_work_unit(context.run_worktree, "workload result")
    commit = merge_module.commit_work_unit
    unexpected = []

    def foreign_commit(worktree, message):
        result = commit(worktree, message)
        if "sync before join" in message:
            (worktree / "foreign.txt").write_text("unknown owner\n")
            unexpected.append(commit(worktree, "unattributed change"))
            if operation_failed:
                raise OSError("stop after foreign commit")
        return result

    monkeypatch.setattr(merge_module, "commit_work_unit", foreign_commit)
    failed = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert failed.exit_code == 1
    assert (
        run_git(context.run_worktree, "rev-parse", "HEAD").stdout.strip()
        == unexpected[0]
    )
    assert (context.run_worktree / "foreign.txt").read_text() == "unknown owner\n"
    report = detail_path(terminal_primary_report(failed)).read_text()
    assert "帰属" in report and "Codex CLI" in report_section(report, "次の操作")
    assert "cmoc run join" not in report_section(report, "次の操作")
    assert "cmoc run abandon" not in failed.output
    rejected = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)
    assert rejected.exit_code == 1 and "Codex CLI" in rejected.output
    assert (context.run_worktree / "foreign.txt").read_text() == "unknown owner\n"


def test_join_identifies_import_before_later_session_commit(
    join_after_preprocess, monkeypatch
):
    """取り込み後に session が進んでも、取り込み成立の commit を保持する。"""
    root, _, _ = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "result.txt").write_text("result\n")
    commit_work_unit(context.run_worktree, "workload result")
    git = run_join_module.run_git
    imported = []
    confirm_import = merge_module.confirm_import
    confirmation_queries = []

    def confirm_with_bounded_queries(record):
        discovering = not record.imported and record.prepared_head is not None
        with monkeypatch.context() as probe:
            queries = Mock(wraps=merge_module.run_git)
            probe.setattr(merge_module, "run_git", queries)
            confirmed = confirm_import(record)
        if discovering:
            confirmation_queries.append(queries.call_count)
        return confirmed

    def later_session_commit(args, worktree, **kwargs):
        result = git(args, worktree, **kwargs)
        if args == ["commit", "--no-edit"] and worktree == root:
            imported.append(run_git(root, "rev-parse", "HEAD").stdout.strip())
            (root / "human.txt").write_text("later human change\n")
            commit_work_unit(root, "later human commit")
        return result

    monkeypatch.setattr(merge_module, "run_git", later_session_commit)
    monkeypatch.setattr(merge_module, "confirm_import", confirm_with_bounded_queries)
    joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert joined.exit_code == 0, joined.output
    metadata = report_metadata(detail_path(terminal_primary_report(joined)).read_text())
    assert metadata["run_join_commit"] == imported[0]
    assert run_git(root, "rev-parse", "HEAD").stdout.strip() != imported[0]
    assert (root / "human.txt").read_text() == "later human change\n"
    # 時間閾値を置かず、履歴の親一覧と両 tree の照会だけで確認できることを守る。
    assert confirmation_queries and max(confirmation_queries) <= 3


def test_explicit_doctor_keeps_normal_sync_after_pending_join(
    join_after_preprocess, monkeypatch
):
    """後処理の復旧時の同期抑止を、独立した通常 doctor へ広げない。"""
    root, _, _ = join_after_preprocess
    context = _prepare_run(join_after_preprocess)
    (context.run_worktree / "result.txt").write_text("result\n")
    commit_work_unit(context.run_worktree, "workload result")
    with monkeypatch.context() as failure:
        failure.setattr(
            run_join_module, "cleanup_joined_run", lambda *_args: "preserved"
        )
        failed = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert failed.exit_code == 1
    (root / "reference/later.md").write_text("later reference\n")
    commit_work_unit(root, "later reference")
    from commons.runtime_doctor import run_doctor_preprocess

    run_doctor_preprocess(root, explicit_doctor=True)
    assert "reference/later.md" in load_refactor_state(root)


@pytest.mark.parametrize("failed", ["decision", "spec", "realization", None])
def test_apply_confirms_only_complete_units_and_reuses_original_baseline(
    ready_join_session, monkeypatch, failed
):
    """各終点を進め、手動で途中成果を取り込んだ後も比較始点を保つ。"""
    root, _, state_path = ready_join_session
    base = _state(state_path)["session"]["session_fork_commit"]
    (root / "decision/input.md").write_text("# 要求\n")
    refactor_module.sync_refactor_state(root)
    fork = commit_work_unit(root, "commit human decision")
    calls = []
    ends = {}

    def execute(parameter, **kwargs):
        worktree = parameter.agent_call_cwd
        role = kwargs["purpose"].split()[-1]
        calls.append(role)
        head = run_git(worktree, "rev-parse", "HEAD").stdout.strip()
        ends[role] = head
        if role == "decision":
            assert head == fork
            (worktree / "decision/input.md").write_text("# [DEC-000001] 要求\n")
        else:
            assert f"- 始点: `{base}`" in parameter.prompt
            assert f"- 終点: `{head}`" in parameter.prompt
            if role == "spec":
                assert head != fork
                assert parameter.file_access_mode == FileAccessMode.SPEC_WRITE
                (worktree / "spec/result.md").write_text(
                    "# [SPC-000001] 仕様 [DEC-000001]\n"
                )
            else:
                assert head != ends["spec"]
                assert parameter.file_access_mode == FileAccessMode.REALIZATION_WRITE
                (worktree / "result.txt").write_text("実装\n")
        output = _apply_output(parameter)
        if failed == role:
            if role == "decision":
                (worktree / "decision/input.md").write_text(
                    "# [DEC-000002] 検証後の変更\n"
                )
            else:
                output.output_json = {
                    "status": "incomplete",
                    "report": "今回の確認は未完了です。",
                }
        return output

    monkeypatch.setattr(apply_module, "run_codex_exec", execute)
    result = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
    assert result.exit_code == (1 if failed else 0), result.output
    report = detail_path(terminal_primary_report(result)).read_text()
    metadata = report_metadata(report)
    stages = metadata["apply_stages"]
    order = ["decision", "spec", "realization"]
    count = order.index(failed) if failed else 3
    assert calls == order[: count + 1]
    assert metadata["diff_base_commit"] == base
    for index, role in enumerate(order):
        stage = stages[role]
        if index < count:
            assert stage["confirmed"] and stage["commit"]
        if role not in calls:
            assert stage["status"] == "not_started"
        elif role != "decision":
            assert (
                stage["diff_end_commit"]
                == stages[order[index - 1]]["commit"]
                == ends[role]
            )
    if failed:
        assert _state(state_path)["run"]["state"] == "error"
        assert run_git(root, "rev-parse", "HEAD").stdout.strip() == fork
        if failed != "decision":
            assert stages[failed]["status"] == "incomplete"
            assert "今回の確認は未完了です。" in report
        worktree = Path(metadata["run_worktree"])
        assert run_git(worktree, "status", "--porcelain").stdout == ""
        joined = runner.invoke(app, ["run", "join"], catch_exceptions=False)
        assert joined.exit_code == 0, joined.output
    assert _state(state_path)["session"]["last_joined_apply_fork_commit"] == (
        None if failed else fork
    )
    assert (root / "decision/input.md").read_text() == (
        "# [DEC-000001] 要求\n" if count >= 1 else "# 要求\n"
    )
    assert (root / "spec/result.md").exists() == (count >= 2)
    assert (root / "result.txt").exists() == (count == 3)
    if failed == "realization":
        # spec に追加変更のない次回でも、既に取り込んだ spec を始点から比較する。
        retry_head = run_git(root, "rev-parse", "HEAD").stdout.strip()
        retry = []

        def verify_retry(parameter, **kwargs):
            retry.append(parameter.agent_call_kind)
            if len(retry) > 1:
                assert f"- 始点: `{base}`" in parameter.prompt
                assert f"- 終点: `{retry_head}`" in parameter.prompt
                assert (parameter.agent_call_cwd / "spec/result.md").is_file()
            return _apply_output(parameter)

        monkeypatch.setattr(apply_module, "run_codex_exec", verify_retry)
        result = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
        assert result.exit_code == 0, result.output
        assert retry == [
            "build_decision_format_request",
            "spec_edit",
            "development_edit",
        ]
        assert (
            _state(state_path)["session"]["last_joined_apply_fork_commit"] == retry_head
        )


@pytest.mark.parametrize(
    ("role", "forbidden"),
    [
        ("decision", "spec/forbidden.md"),
        ("spec", "decision/forbidden.md"),
        ("spec", "spec/code.py"),
        ("realization", "spec/forbidden.md"),
        ("realization", "reference/forbidden"),
    ],
)
def test_apply_rejects_cross_role_edits_before_each_commit(
    ready_run_session, apply_after_preprocess, monkeypatch, role, forbidden
):
    """後続段階の許可を先取りせず、違反した単位を戻す。"""
    _, _, state_path = ready_run_session
    calls = []

    def edit(parameter, **kwargs):
        stage = kwargs["purpose"].split()[-1]
        calls.append(stage)
        if stage == role:
            (parameter.agent_call_cwd / forbidden).write_text("# [DEC-000001] edit\n")
        return _apply_output(parameter)

    monkeypatch.setattr(apply_module, "run_codex_exec", edit)
    failed = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
    assert failed.exit_code == 1
    assert calls[-1] == role
    report = detail_path(terminal_primary_report(failed)).read_text()
    assert forbidden in report
    assert _state(state_path)["run"]["state"] == "error"
    assert not (Path(report_metadata(report)["run_worktree"]) / forbidden).exists()


@pytest.mark.parametrize(
    "case",
    [
        "duplicate",
        "dangling",
        "nesting",
        "existing",
        "conflict",
        "move",
        "unchanged_move",
    ],
)
def test_join_validates_automatic_merges_and_human_owned_conflicts(
    join_after_preprocess, monkeypatch, case, tmp_path, nonpersistent_codex_ids
):
    """Git が自動統合した文書・移動と人間所有の競合を取り込み前に検査する。"""
    root, _, state_path = join_after_preprocess
    source_path = "spec/original.md"
    (root / "spec").mkdir(exist_ok=True)
    (root / "decision").mkdir(exist_ok=True)
    original = "# [SPC-000001] Item\n" + "本文です。\n" * 12
    (root / source_path).write_text(original)
    (root / "decision/a.md").write_text("# [DEC-000001] Human\n")
    if case == "existing":
        (root / "spec/old.md").write_text("# [SPC-000003] Old [DEC-000007]\n")
    commit_work_unit(root, "common content")
    context = _prepare_run(join_after_preprocess)
    worktree = context.run_worktree
    expected = ""
    if case == "duplicate":
        (worktree / "spec/left.md").write_text("# [SPC-000002] Left\n")
        (root / "spec/right.md").write_text("# [SPC-000002] Right\n")
        expected = "duplicate [SPC-000002]"
    elif case == "dangling":
        # 表題・引用・深いリストとその後の参照を、それぞれ原文の行で案内する。
        (worktree / "spec/new.md").write_text(
            "# [SPC-000003] refers [DEC-000001]\n> \u3000\n> 参照 [DEC-000001]\n\n"
            + "- " * 10
            + "参照 [DEC-000001]\n\n続き [DEC-000001]\n"
        )
        (root / "decision/a.md").unlink()
        expected = "[SPC-000003] -> missing [DEC-000001]"
    elif case == "nesting":
        # 文書全体を検査できなければ、解消を依頼せず両側の成果を保つ。
        (worktree / "spec/new.md").write_text(
            "# [SPC-000003] Item\n\n" + "- " * 50 + "参照 [DEC-000001]\n"
        )
        (root / "decision/a.md").unlink()
    elif case == "existing":
        (worktree / "spec/old.md").unlink()
        (worktree / "spec/new.md").write_text(
            "# [SPC-000003] New [DEC-000007]\n`[DEC-000008]`\n"
            "![コード例 `[SPC-000001]`](example.png)\n"
        )
        # もう一方が例示した項目を削除しても、参照切れの解消依頼は不要。
        (root / source_path).unlink()
        (root / "decision/extra.md").write_text("# [DEC-000003] unrelated\n")
    elif case == "conflict":
        (root / "decision/a.md").write_text("# [DEC-000001] human edit\n")
        (worktree / "decision/a.md").write_text("# [DEC-000001] format edit\n")
        expected = "decision/a.md"
    else:
        (root / "reference").mkdir(exist_ok=True)
        (root / source_path).rename(root / "reference/moved.md")
        if case == "move":
            (worktree / source_path).write_text(original + "other side\n")
            expected = "reference/moved.md"
        else:
            (worktree / "result.txt").write_text("independent edit\n")
    left = commit_work_unit(worktree, "run edits")
    right = commit_work_unit(root, "session edits")
    setup_codex_home(tmp_path, monkeypatch)

    def repair(index, call):
        assert index == 1 and Path(call["cwd"]) == worktree
        prompt = call["prompt"]
        definitions = assert_prompt_roots(prompt, root, worktree)
        assert definitions["{{source_commit}}"] == right
        assert definitions["{{target_commit}}"] == left
        assert "# file access policy (join_conflict_resolution)" in prompt
        if case == "conflict":
            assert "統合結果の検査で見つかった問題" not in prompt
            assert "decision/a.md" not in prompt
            (worktree / "decision/a.md").write_text(
                "# [DEC-000001] human format edit\n"
            )
        else:
            assert expected in prompt.split("# 統合結果の検査で見つかった問題")[1]
            assert not merge_conflict_module.unmerged_paths(worktree)
            if case == "duplicate":
                assert "spec/right.md:1" in prompt and "spec/left.md:1" in prompt
                (worktree / "spec/left.md").write_text("# [SPC-000004] Left\n")
            elif case == "move":
                (worktree / "reference/moved.md").write_text(original)
                (worktree / "spec").mkdir(exist_ok=True)
                (worktree / "spec/related.md").write_text("other side\n")

    response = {
        "status": "unresolved" if case == "dangling" else "resolved",
        "report": "参照意図が不明" if case == "dangling" else "確定分を統合",
    }
    calls = script_codex_calls(
        monkeypatch,
        [(0, '{"type":"turn.completed"}\n', json.dumps(response))] if expected else [],
        on_call=repair,
    )
    result = runner.invoke(app, ["run", "join"], catch_exceptions=False)
    assert len(calls) == bool(expected), result.output
    if case == "dangling":
        for line in (1, 3, 5, 7):
            assert f"spec/new.md:{line}: {expected}" in calls[0]["prompt"]
    report = detail_path(terminal_primary_report(result)).read_text()
    if expected:
        assert expected in report and response["report"] in report
    if case == "nesting":
        blob = run_git(worktree, "rev-parse", f"{left}:spec/new.md").stdout.strip()
        assert "spec/new.md: Markdown block nesting limit reached at line 3" in report
        assert f"(blob {blob})" in report
    if case not in {"dangling", "nesting"}:
        assert result.exit_code == 0, result.output
        assert _state(state_path)["run"]["state"] == "ready"
        if case == "duplicate":
            assert "[SPC-000004]" in (root / "spec/left.md").read_text()
            assert "[SPC-000002]" in (root / "spec/right.md").read_text()
        elif case == "existing":
            assert not (root / source_path).exists()
            assert "`[SPC-000001]`" in (root / "spec/new.md").read_text()
        elif case == "move":
            assert (root / "reference/moved.md").read_text() == original
            assert (root / "spec/related.md").read_text() == "other side\n"
        elif case == "conflict":
            assert "human format edit" in (root / "decision/a.md").read_text()
        return
    assert result.exit_code == 1, result.output
    assert "changes.patch" not in report
    assert _state(state_path)["run"]["state"] == "error"
    for path, original_head in ((root, right), (worktree, left)):
        assert run_git(path, "rev-parse", "HEAD").stdout.strip() == original_head
        assert run_git(path, "status", "--porcelain").stdout == ""


@pytest.mark.parametrize("reviewed", [True, False])
def test_apply_reports_verification_and_review_when_spec_sync_is_incomplete(
    ready_join_session,
    tmp_path,
    monkeypatch,
    nonpersistent_codex_ids,
    primary_report_review_runner,
    primary_report_review_builder,
    reviewed,
):
    """同期の正常終了・未完了申告と、確認用 call が拾う未確認事項を分ける。"""
    root, _, state_path = ready_join_session
    setup_codex_home(tmp_path, monkeypatch)
    monkeypatch.setattr(review_module, "run_codex_exec", primary_report_review_runner)
    completed = '{"type":"turn.completed"}\n'
    quote = "sandbox で読み取りが制限され、承認要求も却下されたため、別ファイルの参照は未確認です。"
    location = "spec 同期 (incomplete)"
    finding = {
        "kind": "verification_gap",
        "summary": "同期で確認できなかった参照があります。",
        "evidence": [{"location": location, "quote": quote}],
    }
    review_result = {
        "status": "findings" if reviewed else "incomplete",
        "outcomes": [],
        "verification": [],
        "findings": [finding] if reviewed else [],
    }
    if not reviewed:
        review_result.update(
            reason="詳細記録の読み取りが拒否されました。",
            reviewed_scope="全文が未確認です。",
        )

    def inspect(index, call):
        # 承認却下後は権限を緩めて再送せず、未完了のまま報告の確認へ進む。
        assert_no_permission_overrides(call["argv"], call["env"])
        if index == 1:
            assert call_decision_validation(call["argv"]) == {
                "status": "ok",
                "problems": [],
            }
        elif index == 3:
            assert call["cwd"] == root
            assert "詳細記録のパス" in call["prompt"]
            assert (
                quote
                in next((root / ".cmoc/gu/report/detail").glob("*.md")).read_text()
            )

    calls = script_codex_calls(
        monkeypatch,
        [
            (0, completed, "形式を検証しました。"),
            (0, completed, json.dumps({"status": "incomplete", "report": quote})),
            (0, completed, json.dumps({"result": review_result})),
        ],
        on_call=inspect,
    )
    result = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    assert len(calls) == 3
    assert _state(state_path)["run"]["state"] == "error"
    report = detail_path(terminal_primary_report(result)).read_text()
    metadata = report_metadata(report)
    assert metadata["exit_code"] == 1 and metadata["terminal_classification"] == "error"
    assert metadata["apply_stages"]["spec"]["returncode"] == 0
    assert metadata["apply_stages"]["realization"]["status"] == "not_started"

    # 重要事項の抽出前から、機械生成した冒頭だけで各段階を識別できる。
    frozen = detail_path(terminal_primary_report(result))
    assert str(frozen) in calls[-1]["prompt"]
    source = frozen.read_text()
    assert quote in report_section(source, location)
    execution = report_section(source, "実行結果")
    assert "失敗" in execution and "spec 同期: 未完了" in execution
    assert "realization 追従: 未実行" in execution
    checks = report_section(source, "検証範囲")
    assert "decision 全体の形式検証（検証 MCP）: 合格" in checks
    assert "spec 同期に必要な確認・検証: 未完了" in checks
    assert "realization 追従に必要な確認・検証: 未実行" in checks
    primary = terminal_primary_report(result).read_text()
    assert "失敗" in primary and "spec 同期: 未完了" in primary
    assert "realization 追従: 未実行" in primary
    assert "decision 全体の形式検証（検証 MCP）: 合格" in primary
    assert primary.count(quote) == 1
    if reviewed:
        assert primary.count(finding["summary"]) == 1
        review = report_section(primary, "検証範囲")
        assert finding["summary"] in review and location in review and quote in review
    else:
        assert review_result["reason"] in primary
        assert quote in report_section(primary, "成果と残る課題")


@pytest.mark.parametrize("builder", [build_decision_assist_request, build_tui_request])
def test_spec_only_apply_uses_shared_base_and_never_reuses_another_validation(
    ready_join_session, tmp_path, monkeypatch, nonpersistent_codex_ids, builder
):
    """spec 単独の差分でも追従し、未完了の正規回答と次回の検証漏れを別々に扱う。"""
    root, _, state_path = ready_join_session
    base = _state(state_path)["session"]["session_fork_commit"]
    (root / "spec/new.md").write_text("# [SPC-000089] 仕様\n")
    refactor_module.sync_refactor_state(root)
    fork = commit_work_unit(root, "spec only")
    setup_codex_home(tmp_path, monkeypatch)
    completed = '{"type":"turn.completed"}\n'
    reason = "一時領域への書き込みが拒否され、テストは未実施です。"

    def validate_first_apply_and_dialog(index, call):
        if index in (1, 4):
            assert (Path(call["cwd"]) == root) == (index == 4)
            assert call_decision_validation(call["argv"]) == {
                "status": "ok",
                "problems": [],
            }

    calls = script_codex_calls(
        monkeypatch,
        [
            (0, completed, "format verified"),
            (
                0,
                completed,
                json.dumps({"status": "completed", "report": "追加の同期は不要"}),
            ),
            (
                0,
                completed,
                json.dumps({"status": "incomplete", "report": reason}),
            ),
            (
                0,
                '{"type":"thread.started","thread_id":"019efe07-4886-7423-b252-625febbe31eb"}\n'
                + completed,
                "対話で検証",
            ),
            (0, completed, "検証済みと申告"),
        ],
        on_call=validate_first_apply_and_dialog,
    )
    first = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
    assert first.exit_code == 1, first.output
    assert len(calls) == 3
    report = detail_path(terminal_primary_report(first)).read_text()
    metadata = report_metadata(report)
    assert metadata["diff_base_commit"] == base
    for role in ("spec", "realization"):
        stage = metadata["apply_stages"][role]
        assert stage["diff_end_commit"] == fork
        assert f"{role} 終点: {fork}" in report
        assert stage["commit"] is None
    assert metadata["apply_stages"]["realization"]["status"] == "incomplete"
    # 確認用 call が拾えない場合も、受理した未完了の理由を要約に残す。
    assert reason in terminal_primary_report(first).read_text()
    assert _state(state_path)["session"]["last_joined_apply_fork_commit"] is None
    assert _state(state_path)["run"]["state"] == "error"
    abandon = runner.invoke(app, ["run", "abandon"], catch_exceptions=False)
    assert abandon.exit_code == 0, abandon.output
    # 同じ内容でも、main での対話の合格は次の apply の検証を代替しない。
    run_codex_exec(
        builder("決定を検証してください"),
        root=root,
        config=load_config(root),
    )
    assert len(calls) == 4
    second = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
    assert second.exit_code == 1 and len(calls) == 5
    failed_report = detail_path(terminal_primary_report(second)).read_text()
    assert "検証 MCP の実行結果がありません" in failed_report
    assert "合格" not in report_section(failed_report, "検証範囲")
    assert "spec 同期: 未実行" in report_section(failed_report, "実行結果")
    assert _state(state_path)["session"]["last_joined_apply_fork_commit"] is None


@pytest.mark.parametrize("release", ["1.10.0", "1.9.0", TimeoutError()])
def test_apply_update_is_separate_from_correction_recovery_join_and_review(
    ready_join_session,
    tmp_path,
    monkeypatch,
    nonpersistent_codex_ids,
    primary_report_review_runner,
    primary_report_review_builder,
    fake_codex_update,
    release,
):
    # 同期の補正中に quota 待ちへ入り、probe・再開・自動 join・確認まで実行する。
    root, _, state_path = ready_join_session
    setup_codex_home(tmp_path, monkeypatch)
    monkeypatch.setattr(review_module, "run_codex_exec", primary_report_review_runner)
    monkeypatch.setattr(
        apply_module,
        "run_codex_exec",
        partial(run_codex_exec, quota_poll_interval_sec=0),
    )
    toast = Mock()
    monkeypatch.setattr(runtime_cli, "notify_terminal_result", toast)
    update = fake_codex_update
    update.latest = release
    session = '{"type":"thread.started","thread_id":"apply-session"}\n'
    success = session + '{"type":"turn.completed"}\n'
    done = '{"status":"completed","report":"同期済み"}'
    review = '{"result":{"status":"no_findings","outcomes":[],"verification":[],"findings":[]}}'

    def observe(index, call):
        if index == 1:
            assert call_decision_validation(call["argv"])["status"] == "ok"
        if index == 3:
            update.pending.pop()()
        if index == 6:
            (call["cwd"] / "README.md").write_text("更新済み\n")

    calls = script_codex_calls(
        monkeypatch,
        [
            (0, success, "形式を確認"),
            (0, success, "補正対象"),
            (1, session + '{"type":"error","message":"Quota exceeded"}\n', None),
            (0, '{"type":"turn.completed"}\n', PROBE_RESPONSE),
            (0, success, done),
            (0, success, done),
            (0, success, review),
        ],
        on_call=observe,
    )
    result = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert len(calls) == 7 and calls[-1]["cwd"] == root
    assert ["resume" in call["argv"] for call in calls[2:5]] == [True, False, True]
    assert len(update.calls) == 2 and not update.pending
    assert result.stderr.count("Codex CLI 1.9.0 → 1.10.0") == int(release == "1.10.0")
    primary = terminal_primary_report(result)
    for source in (
        result.stdout,
        primary.read_text(),
        detail_path(primary).read_text(),
    ):
        assert "Codex CLI 1.9.0" not in source
    assert _state(state_path)["run"]["state"] == "ready"
    assert (root / "README.md").read_text() == "更新済み\n"
    toast.assert_called_once_with("decision apply", root, "completed")


def test_apply_reviews_final_detail_once_and_links_all_evidence(
    ready_join_session,
    tmp_path,
    monkeypatch,
    nonpersistent_codex_ids,
    primary_report_review_runner,
    primary_report_review_builder,
):
    """補正と自動 join を含め、確定分と要約の根拠を端末からたどる。"""
    root, _, state_path = ready_join_session
    setup_codex_home(tmp_path, monkeypatch)
    monkeypatch.setattr(review_module, "run_codex_exec", primary_report_review_runner)
    opened = []
    monkeypatch.setattr(runtime_cli, "open_primary_report_in_editor", opened.append)
    completed = '{"type":"thread.started","thread_id":"apply-session"}\n{"type":"turn.completed"}\n'
    choice = "既定値は A と B。互換性を保つ A を推奨。B は移行が必要です。"
    evidence = [
        {"location": "spec 同期 (completed)", "quote": "選択肢は A と B"},
        {
            "location": "realization 追従 (completed)",
            "quote": "A は互換、B は移行が必要",
        },
    ]
    summary = {
        "status": "findings",
        "outcomes": [
            {
                "summary": "表示を更新しました。",
                "evidence": [
                    {"location": "realization 追従 (completed)", "quote": "表示更新"}
                ],
            }
        ],
        "verification": [
            {
                "summary": "表示の検査に合格。",
                "evidence": [
                    {
                        "location": "realization 追従 (completed)",
                        "quote": "表示テスト合格",
                    }
                ],
            }
        ],
        "findings": [
            {"kind": kind, "summary": choice, "evidence": [item]}
            for kind, item in zip(("caution", "decision"), evidence, strict=True)
        ],
    }
    frozen = []
    calls = []

    def observe(index, call):
        calls.append(call)
        if index == 1:
            assert call_decision_validation(call["argv"])["status"] == "ok"
        if index == 4:
            (call["cwd"] / "README.md").write_text("更新\n")
        if index in (5, 6):
            assert call["cwd"] == root and not calls[0]["cwd"].exists()
            assert _state(state_path)["run"]["state"] == "ready"
            detail = next((root / ".cmoc/gu/report/detail").glob("*.md"))
            snapshot = detail.read_text()
            frozen.append(snapshot)
            parameter = build_primary_report_review_request(detail, root)
            assert_output_schema(
                call["argv"], root, parameter.structured_output_schema_path.read_bytes()
            )
            if index == 5:
                assert call["prompt"] == parameter.prompt
            else:
                assert "resume" in call["argv"]
            assert report_metadata(snapshot)["cleanup"] == "completed"
            assert "検証不合格" in snapshot and "補正前の回答" in snapshot
            assert snapshot.count("受理。処理単位を確定しました。") == 3
            assert "不受理。この回答を成果に採用していません。" in snapshot
            assert (
                "表示テスト合格" in snapshot
                and "重要事項確認の実行記録" not in snapshot
            )
            for prior in calls[:4]:
                assert prior["prompt"] in snapshot

    replies = [
        "形式を確認",
        "補正前の回答。取り消した変更。cmoc run abandon",
        json.dumps({"status": "completed", "report": "選択肢は A と B"}),
        json.dumps(
            {
                "status": "completed",
                "report": "表示更新。表示テスト合格。A は互換、B は移行が必要",
            }
        ),
        "確認の不受理出力",
        json.dumps({"result": summary}),
    ]
    script_codex_calls(
        monkeypatch, [(0, completed, text) for text in replies], on_call=observe
    )
    result = runner.invoke(app, ["decision", "apply"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert len(calls) == 6 and frozen[0] == frozen[1]
    primary = terminal_primary_report(result)
    assert opened == [primary] and "人間の判断" in result.output
    assert result.output.count(str(primary)) == 1
    text = primary.read_text()
    assert text.index("完了") < text.index("次の操作") < text.index(choice)
    assert text.count(choice) == 1 and choice in report_section(text, "人間の判断")
    assert "表示を更新しました。" in text and "表示の検査に合格。" in text
    assert "取り消した変更" not in text and "cmoc run abandon" not in text
    assert "確認の不受理出力" not in text
    record = detail_path(primary).read_text()
    assert record.startswith(frozen[0])
    suffix = record[len(frozen[0]) :]
    assert (
        "確認の不受理出力" in suffix
        and calls[4]["prompt"] in suffix
        and calls[5]["prompt"] in suffix
    )
    for item in evidence:
        assert item["location"] in text and item["quote"] in text
        assert item["quote"] in report_section(record, item["location"])
    assert (root / "README.md").read_text() == "更新\n"
