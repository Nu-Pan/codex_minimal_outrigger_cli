"""TUI の初回 exec、保存記録、取消と公開 resume の制御を検証する。"""

import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from contextvars import copy_context
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from uuid import NAMESPACE_URL, uuid5

import pytest
import reference.other.path_model as path_model_module
import typer
from _cli_support import runner
from _codex_support import (
    assert_no_permission_overrides,
    call_decision_validation,
    codex_arg_value,
    codex_override_config,
    codex_stdout_lines,
    setup_codex_home,
    stub_codex_overrides,
)
from _command_support import write_python_executable
from _git_support import run_git
from _handoff_support import handoff_input
from _request_builder_support import (
    assert_assist_investigation,
    assert_request_review_policy,
    objective_sections,
    split_prompt_fences,
)
from reference.mcp.editor_input_handoff.body import build_editor_input_handoff_body
from reference.mcp.editor_input_handoff.guide import build_editor_input_handoff_guide
from reference.other.cmoc_config import CodexCallConfig
from reference.other.struct_doc import SDHeader
from reference.request_builder.decision.assist.build_request import (
    build_decision_assist_request,
)
from reference.request_builder.tui.build_request import build_tui_request

import commons.runtime_cli as runtime_cli
import commons.runtime_codex_exec as exec_module
import commons.runtime_codex_tui as tui_module
import commons.runtime_editor_input_handoff_mcp as handoff_mcp
import commons.runtime_logging as logging_module
import commons.runtime_tui_input as tui_input
import commons.runtime_windows_toast as toast_module
from basic.acp import AgentCallParameter, FileAccessMode
from commons.runtime_codex_profile import process_group_has_running_member
from commons.runtime_codex_recovery import install_recovery_interruption
from commons.runtime_codex_session import CodexSessionLease
from commons.runtime_config import write_config
from commons.runtime_editor_input_handoff import start_editor_input_handoff
from commons.runtime_editor_input_handoff_protocol import (
    EDITOR_INPUT_REPOSITORY_ENV,
    EDITOR_INPUT_SOURCE_ENV,
)
from commons.runtime_errors import CmocError, TuiStartupCancelled
from commons.runtime_logging import (
    SubcommandLogger,
    reset_current_subcommand_logger,
    set_current_subcommand_logger,
)
from commons.runtime_paths import logs_dir
from commons.runtime_results import CommandResult
from config.cmoc_config import CmocConfig
from main import app

SESSION_ID = "019efe07-4886-7423-b252-625febbe31eb"
SUCCESS = (
    json.dumps({"type": "thread.started", "thread_id": SESSION_ID})
    + "\n"
    + json.dumps({"type": "turn.completed"})
    + "\n"
)
BUILDERS = [
    pytest.param(build_tui_request, "tui", id="tui"),
    pytest.param(
        build_decision_assist_request,
        "decision assist",
        id="assist",
    ),
]


@pytest.fixture
def directory(tmp_path, monkeypatch, nonpersistent_execution_ids):
    # 永続採番とログ保存の結合は test_codex_runtime_paths.py に残す。
    # TUI の制御検査では、ログ間の ID 対応を保って採番用 DB の準備を省く。
    for module in (exec_module, tui_module):
        monkeypatch.setattr(module, "new_id", logging_module.new_id)
    # この Fake は通知 callback を起動しないため、空の state の drain は省く。
    # 待機の期限・遅延起動・実 marker と cleanup の結合は test_windows_toast.py に残す。
    monkeypatch.setattr(
        toast_module, "_wait_for_tui_callback_drain", lambda _root: None
    )
    root = tmp_path / "repo"
    root.mkdir()
    setup_codex_home(tmp_path, monkeypatch)
    monkeypatch.chdir(root)
    monkeypatch.delenv("_CMOC_COMPLETE", raising=False)
    monkeypatch.setattr(
        path_model_module, "_resolve_git_worktree_roots", lambda _cwd=None: (root, root)
    )
    monkeypatch.setattr(
        runtime_cli, "start_feedback_invocation", lambda *_args: (None, None)
    )
    monkeypatch.setattr(runtime_cli, "run_doctor_preprocess", lambda _root: None)
    # 保存設定は公開 resume のケースで用意し、制御検査には設定を直接渡す。
    fake_tui(monkeypatch)
    return root


@pytest.fixture(
    params=[build_tui_request, build_decision_assist_request], ids=["tui", "assist"]
)
def initial_request(directory, monkeypatch, request):
    """制御検査には実 builder の設定と短い入力本文を渡す。"""
    # 完全文面は builder 専用 test、保存・stdin との結合は下の complete_prompt で検査する。
    # 本文を評価しないケースでは規定の構築・描画・保存を重ねない。
    # 置換は初回構築中だけに限定し、起動管理側の再開 builder は実処理を通す。
    builder = request.param
    with monkeypatch.context() as patch:
        patch.setattr(
            f"{builder.__module__}.build_complete_prompt",
            lambda **_kwargs: [SDHeader("task", "request")],
        )
        return builder("request")


def initial_command(parameter):
    if parameter.agent_call_kind == build_decision_assist_request.__name__:
        return "decision assist"
    return "tui"


@contextmanager
def call_log(root, command="tui"):
    logger = SubcommandLogger(root, command)
    token = set_current_subcommand_logger(logger)
    try:
        yield logger
    finally:
        reset_current_subcommand_logger(token)


def events(logger):
    return [json.loads(line) for line in logger.path.read_text().splitlines()]


def fake_tui(monkeypatch, *, returncode=0, spawn_error=None, on_call=None):
    calls = []

    def run(argv, **kwargs):
        assert not {
            "stdin",
            "input",
            "stdout",
            "stderr",
            "capture_output",
            "stdout_line_callback",
        }.intersection(kwargs)
        if spawn_error is not None:
            raise spawn_error
        kwargs["process_started_callback"]()
        call = {"argv": argv, "env": kwargs["env"], "cwd": kwargs["cwd"]}
        calls.append(call)
        if on_call is not None:
            on_call(call)
        return subprocess.CompletedProcess(argv, returncode, None, None)

    monkeypatch.setattr(tui_module, "run_codex_subprocess", run)
    return calls


def fake_initial(
    monkeypatch,
    *,
    stdout=SUCCESS,
    returncode=0,
    output="initial answer",
    on_call=None,
    unique_sessions=False,
):
    calls = []

    def run(argv, **kwargs):
        kwargs["process_started_callback"]()
        prompt = kwargs["stdin"].read()
        # 並行する call の追記後も、この呼び出し自身を callback へ渡す。
        call = {"argv": argv, "prompt": prompt, "env": kwargs["env"]}
        calls.append(call)
        stream = stdout
        if unique_sessions:
            source = json.loads(kwargs["env"][EDITOR_INPUT_SOURCE_ENV])
            stream = stdout.replace(
                SESSION_ID, str(uuid5(NAMESPACE_URL, source["codex_call_id"]))
            )
        raw = stream.encode(errors="surrogateescape")
        kwargs["stdout"].write(raw)
        kwargs["stdout"].flush()
        for line in codex_stdout_lines(raw):
            kwargs["stdout_line_callback"](line)
        kwargs["stderr"].write(b"diagnostic only")
        if output is not None:
            Path(codex_arg_value(argv, "--output-last-message")).write_text(output)
        if on_call is not None:
            on_call(call)
        return subprocess.CompletedProcess(argv, returncode, None, None)

    monkeypatch.setattr(exec_module, "run_codex_subprocess", run)
    return calls


@pytest.mark.parametrize(("builder", "command"), BUILDERS)
def test_complete_prompt_and_initial_handoff_use_saved_stdin_and_actual_call(
    directory, monkeypatch, capsys, builder, command
):
    parameter = builder("long request " * 10000 + "\r\noriginal instruction")
    # 起動準備の root はログにも再利用し、別 process の context は個別に導出する。
    path_contexts = Mock(wraps=tui_module.AgentCallPathContext)
    monkeypatch.setattr(tui_module, "AgentCallPathContext", path_contexts)
    stale = directory / ".cmoc/gu/log/editor_input/input_orig.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("unrelated editor contents")
    read = Path.read_text

    def read_without_original(path, *args, **kwargs):
        assert path != stale, "editor input must not be read again"
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_without_original)
    monkeypatch.setenv(EDITOR_INPUT_SOURCE_ENV, "stale-parent-source")
    with call_log(directory, command) as logger:

        def observe(call):
            assert path_contexts.call_count == 1
            source = json.loads(call["env"][EDITOR_INPUT_SOURCE_ENV])
            handoff = next(
                row
                for row in events(logger)
                if row["event"] == "editor_input_handoff_source"
            )
            assert {key: handoff[key] for key in source} == source
            initial = json.loads(Path(handoff["call_log_path"]).read_text())
            assert initial["codex_call_id"] == source["codex_call_id"]
            assert source["execution_id"] == logger.execution_id
            assert source["subcommand"] == command
            assert source["sub_command_log_path"] == str(logger.path.resolve())
            assert (
                Path(initial["prompt_log_path"]).read_bytes() == call["prompt"].encode()
            )

        calls = fake_initial(monkeypatch, on_call=observe)
        dialogs = fake_tui(monkeypatch)
        result = tui_module.run_codex_tui(
            parameter, root=directory, config=CmocConfig()
        )
        assert result.returncode == 0
        [dialog] = dialogs
        assert_no_permission_overrides(calls[0]["argv"], calls[0]["env"])
        assert_no_permission_overrides(dialog["argv"], dialog["env"])
        initial = [row for row in events(logger) if row["event"] == "tui_initial_exec"]
        assert [row["process_state"] for row in initial] == [
            "prepared",
            "started",
            "started",
            "exited",
        ]
        assert initial[-1]["status"] == "succeeded"
        assert initial[-1]["returncode"] == 0
        assert initial[-1]["codex_session_id"] == SESSION_ID
        [prepared] = [
            row for row in events(logger) if row["event"] == "tui_process_prepared"
        ]
        assert prepared["agent_call_id"] != initial[-1]["agent_call_id"]
        assert prepared["codex_call_id"] != initial[-1]["codex_call_id"]
        assert prepared["execution_id"] == logger.execution_id
        assert prepared["fixed_session_id"] == SESSION_ID
        assert "codex_session_id" not in prepared
        assert "conversation_state" not in prepared
        assert prepared["prompt_log_path"] is None
        resume_call = json.loads(Path(prepared["call_log_path"]).read_text())
        for argv in (calls[0]["argv"], resume_call["argv"]):
            validation = codex_override_config(argv)["mcp_servers"][
                "cmoc_decision_validation"
            ]
            assert validation["enabled"] is True
            assert (
                "cmoc_document_search" not in codex_override_config(argv)["mcp_servers"]
            )
        assert resume_call["argv"][-2:] == ["resume", SESSION_ID]
        assert "--json" not in resume_call["argv"]
        assert "--output-last-message" not in resume_call["argv"]
        assert list(Path(prepared["call_log_path"]).parent.glob("*_prompt.md")) == [
            Path(initial[-1]["prompt_log_path"])
        ]
    assert path_contexts.call_count == 2
    assert len(calls) == 1
    assert calls[0]["prompt"] == parameter.prompt
    assert calls[0]["argv"][0] == "codex"
    assert "exec" in calls[0]["argv"]
    assert calls[0]["argv"][-1] == "-"
    assert parameter.prompt not in calls[0]["argv"]
    assert "--output-schema" not in calls[0]["argv"]
    assert codex_override_config(calls[0]["argv"])["notify"] == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "初回応答を生成中" in captured.err
    assert "initial answer" not in captured.err
    assert "diagnostic only" not in captured.err


@pytest.mark.parametrize(
    ("stdout", "returncode"),
    [
        ("", 0),
        (json.dumps({"type": "thread.started", "thread_id": SESSION_ID}) + "\n", 0),
        (SUCCESS, 7),
        (
            SUCCESS
            + json.dumps(
                {"type": "turn.failed", "error": {"message": "Quota exceeded"}}
            )
            + "\n",
            0,
        ),
        (
            json.dumps({"type": "turn.failed", "error": {"message": "Quota exceeded"}})
            + "\n",
            1,
        ),
        (
            json.dumps(
                {
                    "type": "turn.failed",
                    "error": {"message": "Selected model is at capacity"},
                }
            )
            + "\n",
            1,
        ),
    ],
)
def test_initial_terminal_failure_never_retries_or_transitions(
    directory, monkeypatch, initial_request, stdout, returncode
):
    # argv・MCP 設定の結合は complete_prompt と share_start_time_settings のケースに残す。
    # ここでは終端判定・ログ保存・移行禁止を検査し、起動設定の構築を繰り返さない。
    stub_codex_overrides(monkeypatch)
    calls = fake_initial(monkeypatch, stdout=stdout, returncode=returncode)
    transition = Mock(side_effect=AssertionError("must not resume TUI"))
    recovery = Mock(side_effect=AssertionError("must not probe or wait"))
    monkeypatch.setattr(tui_module, "_run_codex_tui_process", transition)
    monkeypatch.setattr(exec_module, "wait_for_recovery", recovery)
    with call_log(directory, initial_command(initial_request)) as logger:
        with pytest.raises(CmocError, match="Codex CLI 呼び出しが失敗"):
            tui_module.run_codex_tui(
                initial_request,
                root=directory,
                config=CmocConfig(),
            )
        assert [row for row in events(logger) if row["event"] == "tui_initial_exec"][
            -1
        ]["status"] == "failed"
    assert len(calls) == 1
    transition.assert_not_called()
    recovery.assert_not_called()


@pytest.mark.parametrize(
    ("stdout", "output"),
    [
        (json.dumps({"type": "turn.completed"}) + "\n", "reply"),
        (SUCCESS.replace(SESSION_ID, "not-a-uuid"), "reply"),
        (SUCCESS, None),
    ],
)
def test_initial_success_requires_saved_output_and_unique_uuid(
    directory, monkeypatch, initial_request, stdout, output
):
    calls = fake_initial(monkeypatch, stdout=stdout, output=output)
    transition = Mock()
    monkeypatch.setattr(tui_module, "_run_codex_tui_process", transition)
    with pytest.raises(CmocError, match="再開に必要な記録"):
        tui_module.run_codex_tui(
            initial_request,
            root=directory,
            config=CmocConfig(),
        )
    assert len(calls) == 1
    transition.assert_not_called()


def test_initial_free_text_can_exceed_json_integer_limit(
    directory, monkeypatch, initial_request
):
    # 自由記述が Python の既定の整数変換上限を超える数字列でも、同じ対話を開く。
    answer = "7" * 5000
    calls = fake_initial(monkeypatch, output=answer)
    dialogs = fake_tui(monkeypatch)
    with call_log(directory, initial_command(initial_request)) as logger:
        result = tui_module.run_codex_tui(
            initial_request, root=directory, config=CmocConfig()
        )
    assert result.returncode == 0
    assert len(calls) == len(dialogs) == 1
    assert dialogs[0]["argv"][-2:] == ["resume", SESSION_ID]
    [initial] = logger.codex_call_records()
    assert initial["status"] == "succeeded"
    assert Path(initial["output_path"]).read_text() == answer


@pytest.mark.parametrize(
    "line",
    [
        "",
        "not-json",
        "[]",
        "\udcff",
        '{"type":"thread.started","thread_id":"019efe07-4886-7423-b252-625febbe31ec"}',
    ],
)
def test_invalid_initial_stream_keeps_evidence_without_transition(
    directory, monkeypatch, initial_request, line
):
    # UUID、成功終端、回答があっても、壊れた中間行を無視して対話を開かない。
    stub_codex_overrides(monkeypatch)
    stdout = SUCCESS.replace("\n", f"\n{line}\n", 1)
    initial = fake_initial(monkeypatch, stdout=stdout)
    dialogs = fake_tui(monkeypatch)
    with call_log(directory, initial_command(initial_request)) as logger:
        with pytest.raises(CmocError, match="Codex CLI 呼び出しが失敗"):
            tui_module.run_codex_tui(
                initial_request, root=directory, config=CmocConfig()
            )
    assert len(initial) == 1 and not dialogs
    [event] = logger.codex_call_records()
    assert "line 2:" in event["error"]
    assert Path(event["stdout_log_path"]).read_bytes() == stdout.encode(
        errors="surrogateescape"
    )
    assert Path(event["output_path"]).read_text() == "initial answer"


def test_prompt_save_failure_starts_no_process(directory, monkeypatch, initial_request):
    process = Mock()
    monkeypatch.setattr(exec_module, "run_codex_subprocess", process)
    monkeypatch.setattr(
        exec_module, "write_codex_prompt_log", Mock(side_effect=OSError("disk full"))
    )
    with pytest.raises(OSError, match="disk full"):
        tui_module.run_codex_tui(
            initial_request,
            root=directory,
            config=CmocConfig(),
        )
    process.assert_not_called()


def test_initial_and_transition_share_start_time_settings(
    directory, monkeypatch, initial_request
):
    parameter = initial_request
    config = CmocConfig()
    config.codex.agent_calls[parameter.agent_call_kind] = CodexCallConfig(
        "openai", "initial-model", "low"
    )

    def change_config(_call):
        config.codex.agent_calls[parameter.agent_call_kind] = CodexCallConfig(
            "openai", "changed-model", "high"
        )
        config.codex.model_providers["openai"].settings["base_url"] = (
            "https://changed.invalid"
        )
        write_config(directory / ".cmoc/gt/config.json", config)

    calls = fake_initial(monkeypatch, on_call=change_config)

    def resume(parameter, **kwargs):
        assert parameter.prompt is None
        assert parameter.tui_resume_session_id == SESSION_ID
        assert (
            kwargs["config"].codex.agent_calls[parameter.agent_call_kind].model
            == "initial-model"
        )
        assert (
            "base_url" not in kwargs["config"].codex.model_providers["openai"].settings
        )
        return CommandResult(0, "", "")

    transition = Mock(side_effect=resume)
    monkeypatch.setattr(tui_module, "_run_codex_tui_process", transition)
    result = tui_module.run_codex_tui(parameter, root=directory, config=config)
    assert result.returncode == 0
    assert codex_arg_value(calls[0]["argv"], "--model") == "initial-model"
    transition.assert_called_once()


def test_resume_keeps_workload_when_codex_permissions_change(
    directory, tmp_path, monkeypatch, initial_request
):
    """初回、対話への移行、公開 resume で異なる設定を CLI に委ねる。"""
    # 両方の対話で、元の作業のアクセスモードと MCP を照合する。
    user = tmp_path / "codex_home/config.toml"
    project = directory / ".codex/config.toml"
    project.parent.mkdir()
    config = CmocConfig()
    write_config(directory / ".cmoc/gt/config.json", config)
    user.write_text('approval_policy = "on-request"\napprovals_reviewer = "user"\n')
    project.write_text('sandbox_mode = "read-only"\n')
    original = user.read_bytes(), project.read_bytes()

    def change_before_transition(call):
        # 初回 exec の終了直前にユーザーが変更した場合を模擬する。
        assert (user.read_bytes(), project.read_bytes()) == original
        user.write_text('approval_policy = "never"\n')
        project.write_text('sandbox_mode = "workspace-write"\n')

    calls = fake_initial(monkeypatch, on_call=change_before_transition)
    dialogs = fake_tui(monkeypatch)
    command = initial_command(initial_request)
    runtime_cli.run_cli_subcommand(
        lambda: (
            tui_module.run_codex_tui(
                initial_request, root=directory, config=config
            ).returncode
        ),
        command_name=command,
        command_argv=["cmoc", *command.split()],
        doctor_preprocess=False,
        tui_process=True,
    )
    [source] = logs_dir(directory).glob("*.jsonl")
    assert user.read_bytes() == b'approval_policy = "never"\n'
    assert project.read_bytes() == b'sandbox_mode = "workspace-write"\n'

    # 公開 resume の時点でも保存や復元はせず、指定した会話だけを開く。
    user.write_text('approvals_reviewer = "auto_review"\n')
    project.write_text('sandbox_mode = "danger-full-access"\n')
    runtime_cli.run_cli_subcommand(
        lambda: tui_module.resume_codex_tui(source.stem, directory).returncode,
        command_name="resume",
        command_argv=["cmoc", "resume", source.stem],
        doctor_preprocess=False,
        tui_process=True,
    )
    [resumed] = set(logs_dir(directory).glob("*.jsonl")) - {source}
    assert user.read_bytes() == b'approvals_reviewer = "auto_review"\n'
    assert project.read_bytes() == b'sandbox_mode = "danger-full-access"\n'
    assert len(calls) == 1 and len(dialogs) == 2
    for call in calls + dialogs:
        assert_no_permission_overrides(call["argv"], call["env"])
        servers = codex_override_config(call["argv"])["mcp_servers"]
        assert servers["cmoc_feedback"]["enabled"]
        assert servers["cmoc_editor_input"]["enabled"]
        assert (
            servers["cmoc_decision_validation"]["enabled"]
            == initial_request.enable_decision_validation_mcp
        )
    for log, dialog in zip((source, resumed), dialogs, strict=True):
        assert dialog["argv"][-2:] == ["resume", SESSION_ID]
        assert dialog["cwd"] == initial_request.agent_call_cwd
        rows = map(json.loads, log.read_text().splitlines())
        [prepared] = [row for row in rows if row["event"] == "tui_process_prepared"]
        assert prepared["file_access_mode"] == initial_request.file_access_mode.value
        assert prepared["agent_call_kind"] == initial_request.agent_call_kind


@pytest.mark.parametrize(
    "change",
    [
        {"file_access_mode": FileAccessMode.READONLY},
        {"enable_decision_validation_mcp": False},
        {"enable_editor_input_handoff_mcp": False},
        {"enable_feedback_reporting": False},
    ],
)
def test_transition_rejects_different_initial_permissions(
    directory, monkeypatch, initial_request, change
):
    """初回の権限が再開用 builder と異なる場合は、自動移行で広げない。"""
    initial = fake_initial(monkeypatch)
    dialogs = fake_tui(monkeypatch)
    parameter = replace(initial_request, **change)
    with pytest.raises(CmocError, match="元の権限") as error:
        tui_module.run_codex_tui(parameter, root=directory, config=CmocConfig())
    assert ("cmoc tui" in str(error.value.next_actions)) == (
        initial_command(parameter) == "tui"
    )
    assert len(initial) == 1
    assert not dialogs


def test_auto_transition_checks_saved_mcp_target(
    directory, monkeypatch, initial_request
):
    """初回で記録した検証先が異なれば、同じ提供フラグでも対話へ移行しない。"""

    def redirect(call):
        # 提供は有効なまま、検証先だけが異なる起動記録を作る。
        path = Path(codex_arg_value(call["argv"], "--output-last-message")).parent
        [log] = path.glob("*_call.json")
        saved = json.loads(log.read_text())
        saved["argv"] = [
            arg.replace(str(directory), str(directory / "other"))
            if arg.startswith("mcp_servers.cmoc_decision_validation=")
            else arg
            for arg in saved["argv"]
        ]
        log.write_text(json.dumps(saved))

    initial = fake_initial(monkeypatch, on_call=redirect)
    dialogs = fake_tui(monkeypatch)
    with pytest.raises(CmocError, match="元の権限"):
        tui_module.run_codex_tui(initial_request, root=directory, config=CmocConfig())
    assert len(initial) == 1 and not dialogs


def test_accepted_cancellation_wins_over_success(
    directory, monkeypatch, initial_request
):
    def cancel(_call):
        exec_module.current_recovery_cancellation().set()

    calls = fake_initial(monkeypatch, on_call=cancel)
    transition = Mock()
    monkeypatch.setattr(tui_module, "_run_codex_tui_process", transition)
    notify = Mock()
    monkeypatch.setattr(tui_module, "notify_terminal_result", notify)
    with call_log(directory, initial_command(initial_request)) as logger:
        with pytest.raises(TuiStartupCancelled):
            tui_module.run_codex_tui(
                initial_request,
                root=directory,
                config=CmocConfig(),
            )
        final = [row for row in events(logger) if row["event"] == "tui_initial_exec"][
            -1
        ]
        assert final["process_state"] == "exited"
        assert final["status"] == "cancelled"
        assert not any(row.get("phase") == "resume_prepared" for row in events(logger))
    assert len(calls) == 1
    transition.assert_not_called()
    notify.assert_not_called()


@pytest.fixture
def process_only_codex(tmp_path, monkeypatch):
    # 実効設定は test_runtime_codex_profile.py で検査する。
    # この Fake は exec または対話専用で、mcp get は処理しない。
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin")
    monkeypatch.setattr(
        "commons.runtime_codex_profile._verify_mcp_server", lambda *args, **kwargs: None
    )
    return bin_dir / "codex"


def test_cancel_stops_fake_process_and_preserves_partial_logs(
    directory, tmp_path, process_only_codex
):
    pid_file = tmp_path / "ready"
    write_python_executable(
        process_only_codex,
        [
            "import json, os, pathlib, subprocess, sys, time",
            "sys.stdin.read()",
            "child = subprocess.Popen([sys.executable, '-S', '-c', 'import time; time.sleep(100)'])",
            f"print(json.dumps({{'type': 'thread.started', 'thread_id': {SESSION_ID!r}}}), flush=True)",
            "print('partial diagnostic', file=sys.stderr, flush=True)",
            f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()) + ' ' + str(child.pid))",
            "time.sleep(100)",
        ],
    )
    parameter = build_tui_request("request")
    restore = install_recovery_interruption()
    cancellation = exec_module.current_recovery_cancellation()
    try:
        with call_log(directory) as logger, ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                copy_context().run,
                tui_module.run_codex_tui,
                parameter,
                root=directory,
                config=CmocConfig(),
            )
            try:
                deadline = time.monotonic() + 5
                while not pid_file.exists():
                    if time.monotonic() >= deadline:
                        pytest.fail("fake Codex did not start")
                    cancellation.wait(0.01)
                process_id, _child_id = map(int, pid_file.read_text().split())
                assert not future.done()
                cancellation.set()
                with pytest.raises(TuiStartupCancelled):
                    future.result(timeout=10)
                assert not process_group_has_running_member(process_id)
                final = [
                    row for row in events(logger) if row["event"] == "tui_initial_exec"
                ][-1]
                assert final["status"] == "cancelled"
                assert final["process_state"] == "exited"
                assert SESSION_ID in Path(final["stdout_log_path"]).read_text()
                assert (
                    "partial diagnostic" in Path(final["stderr_log_path"]).read_text()
                )
            finally:
                cancellation.set()
    finally:
        restore()


def failed_initial_success(
    directory, monkeypatch, builder=build_tui_request, command="tui"
):
    calls = fake_initial(monkeypatch)
    with monkeypatch.context() as patch:
        fake_tui(patch, spawn_error=OSError("failed to spawn"))
        with pytest.raises(typer.Exit):
            runtime_cli.run_cli_subcommand(
                lambda: tui_module.run_codex_tui(
                    builder("initial work"), root=directory, config=CmocConfig()
                ),
                command_name=command,
                command_argv=["cmoc", *command.split()],
                doctor_preprocess=False,
                tui_process=True,
            )
    [source] = list(logs_dir(directory).glob("*.jsonl"))
    return calls, source


@pytest.mark.parametrize("command", [["tui"], ["decision", "assist"]])
@pytest.mark.parametrize("failure", [False, True], ids=["update", "offline"])
def test_update_waits_for_editor_and_public_resume_to_return_terminal(
    committed_repository,
    tmp_path,
    monkeypatch,
    feedback_without_transport,
    fake_codex_update,
    command,
    failure,
):
    # 初回はエディタ中、公開 resume では対話中に応答を返し、期限後まで端末を使う。
    root = committed_repository
    monkeypatch.chdir(root)
    home = setup_codex_home(tmp_path, monkeypatch)
    saved = home / "config.toml"
    original = "check_for_update_on_startup = true\n"
    saved.write_text(original)
    write_config(root / ".cmoc/gt/config.json", CmocConfig())
    monkeypatch.setattr(runtime_cli, "run_doctor_preprocess", lambda _: None)
    update = fake_codex_update
    if failure:
        update.latest = TimeoutError()

    def receive():
        before = list(update.writes)
        update.pending.pop()()
        update.now += 60
        assert update.writes == before

    def edit(repository, path, skeleton):
        path.write_text("相談します")
        receive()

    def initial(call):
        assert len(update.writes) == int(not failure)

    def dialog(call):
        if len(dialogs) == 2:
            receive()
        assert len(update.writes) == int(not failure)

    monkeypatch.setattr(tui_input, "edit_prompt_editor_input", edit)
    calls = fake_initial(monkeypatch, on_call=initial)
    dialogs = fake_tui(monkeypatch, on_call=dialog)
    first = runner.invoke(app, command, catch_exceptions=False)
    assert first.exit_code == 0, first.output
    [source] = logs_dir(root).glob("*.jsonl")
    resumed = runner.invoke(app, ["resume", source.stem], catch_exceptions=False)
    assert resumed.exit_code == 0, resumed.output
    assert len(calls) == 1 and len(dialogs) == 2
    for call in calls + dialogs:
        assert (
            codex_override_config(call["argv"])["check_for_update_on_startup"] is False
        )
    assert len(update.calls) == 4 and not update.pending
    for result in (first, resumed):
        assert result.stderr.count("Codex CLI 1.9.0 → 1.10.0") == int(not failure)
        assert not result.stdout
    assert saved.read_text() == original
    assert not list((root / ".cmoc/gu/report").rglob("*.md"))


@pytest.mark.parametrize(("builder", "command"), BUILDERS)
def test_public_resume_uses_current_settings_and_self_contained_logs(
    directory, monkeypatch, builder, command
):
    calls, source = failed_initial_success(directory, monkeypatch, builder, command)
    dialogs = fake_tui(monkeypatch)
    path_contexts = Mock(wraps=tui_module.AgentCallPathContext)
    monkeypatch.setattr(tui_module, "AgentCallPathContext", path_contexts)
    source_text = source.read_text()
    config = CmocConfig()
    config.codex.agent_calls[builder.__name__] = CodexCallConfig(
        "openai", "public-resume-model", "high"
    )
    write_config(directory / ".cmoc/gt/config.json", config)

    def resume(execution_id):
        path_contexts.reset_mock()
        existing = set(logs_dir(directory).glob("*.jsonl"))
        runtime_cli.run_cli_subcommand(
            lambda: tui_module.resume_codex_tui(execution_id, directory).returncode,
            command_name="resume",
            command_argv=["cmoc", "resume", execution_id],
            doctor_preprocess=False,
            tui_process=True,
        )
        # 適格性の検査・今回の準備・対話 process の導出を保ち、ログ用には増やさない。
        assert path_contexts.call_count == 3
        assert_no_permission_overrides(dialogs[-1]["argv"], dialogs[-1]["env"])
        [current] = set(logs_dir(directory).glob("*.jsonl")) - existing
        rows = [json.loads(line) for line in current.read_text().splitlines()]
        prepared = next(row for row in rows if row["event"] == "tui_process_prepared")
        assert prepared["subcommand"] == "resume"
        assert prepared["execution_id"] == current.stem != execution_id
        assert prepared["initial_execution_id"] == source.stem
        call = json.loads(Path(prepared["call_log_path"]).read_text())
        assert call["model"] == "public-resume-model"
        assert call["argv"][-2:] == ["resume", SESSION_ID]
        assert call["prompt_log_path"] is None
        assert not list(Path(prepared["call_log_path"]).parent.glob("*_prompt.md"))
        return current

    resumed = resume(source.stem)
    open_path = Path.open

    def no_chain(path, *args, **kwargs):
        assert path != source, "resume must not walk earlier subcommand logs"
        return open_path(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", no_chain)
        resume(resumed.stem)
    assert source.read_text() == source_text
    # 初回成功の根拠は今回のログに引き継がれ、再開元の保存物を再読しない。
    initial = next(
        row
        for row in map(json.loads, source_text.splitlines())
        if row.get("event") == "tui_initial_exec"
    )
    for path in Path(initial["call_log_path"]).parent.iterdir():
        path.unlink()
    source.unlink()
    resume(resumed.stem)
    assert len(calls) == 1


def test_public_resume_rejects_ineligible_source(directory, monkeypatch, tmp_path):
    # 拒否条件だけが異なる検査の正常記録は一度作る。
    calls, source = failed_initial_success(directory, monkeypatch)
    source_text = source.read_text()
    other_home = tmp_path / "other_home"
    other_home.mkdir()
    tui_calls = fake_tui(monkeypatch)
    # 正常な共通記録は一度検査し、変更した保存物だけ条件ごとに復元する。
    tui_module._validated_resume_record(source.stem, directory)

    for condition in (
        "unfinished",
        "failed",
        "cancelled",
        "unknown_exit",
        "unknown_session",
        "missing_kind",
        "inconsistent_kind",
        "initial_access_mode",
        "missing_output",
        "bad_uuid",
        "home_changed",
        "broken_json",
        "initial_exit_unknown",
        "missing_tui_call",
        "different_requested_session",
    ):
        # JSON は保存本文から再構築し、通常 file と環境は変更時だけ復元を予約する。
        rows = [json.loads(line) for line in source_text.splitlines()]
        record = next(row for row in reversed(rows) if row["event"] == "tui_startup")
        with monkeypatch.context() as patch, ExitStack() as restore_files:
            if condition == "unfinished":
                rows.pop()
            elif condition in {"failed", "cancelled"}:
                record["initial_status"] = condition
            elif condition == "unknown_exit":
                record["tui_process_state"] = "unknown"
            elif condition == "unknown_session":
                record["fixed_session_id"] = None
            elif condition == "missing_kind":
                del record["tui_kind"]
            elif condition == "inconsistent_kind":
                record["tui_kind"] = "decision_assist"
            elif condition == "initial_access_mode":
                initial = next(
                    row for row in rows if row["event"] == "tui_initial_exec"
                )
                initial["file_access_mode"] = "decision_plan"
            elif condition == "missing_output":
                path = Path(record["initial_output_path"])
                restore_files.callback(path.write_bytes, path.read_bytes())
                path.unlink()
            elif condition == "bad_uuid":
                record["initial_session_id"] = "unknown-session"
            elif condition == "home_changed":
                patch.setenv("CODEX_HOME", str(other_home))
            elif condition == "initial_exit_unknown":
                initial = [row for row in rows if row["event"] == "tui_initial_exec"][
                    -1
                ]
                initial["process_state"] = "unknown"
            elif condition in {"missing_tui_call", "different_requested_session"}:
                prepared = next(
                    row for row in rows if row["event"] == "tui_process_prepared"
                )
                path = Path(prepared["call_log_path"])
                restore_files.callback(path.write_bytes, path.read_bytes())
                if condition == "missing_tui_call":
                    path.unlink()
                else:
                    call = json.loads(path.read_text())
                    call["argv"][-1] = "019efe07-4886-7423-b252-625febbe31ec"
                    path.write_text(json.dumps(call))
            source.write_text(
                "invalid JSON\n"
                if condition == "broken_json"
                else "".join(json.dumps(row) + "\n" for row in rows)
            )
            with pytest.raises(CmocError, match="再開条件を満たしません"):
                tui_module.resume_codex_tui(source.stem, directory)
        assert len(calls) == 1, condition
        assert tui_calls == [], condition


def test_public_resume_requires_consistent_startup_history(directory, monkeypatch):
    """段階ごとの記録がそろっていても、矛盾する実行履歴からは再開しない。"""
    # 初回成功後の生成失敗と、その実行を再開して正常終了したログを一度ずつ作る。
    write_config(directory / ".cmoc/gt/config.json", CmocConfig())
    calls, source = failed_initial_success(directory, monkeypatch)
    dialogs = fake_tui(monkeypatch)
    result = runner.invoke(app, ["resume", source.stem], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    [resumed] = set(logs_dir(directory).glob("*.jsonl")) - {source}
    tui_module._validated_resume_record(resumed.stem, directory)

    def reject(log, rows):
        # 正常なログに対する変更を各ケースで独立させ、再起動も初期入力の再送も防ぐ。
        log.write_text("".join(json.dumps(row) + "\n" for row in rows))
        with pytest.raises(CmocError, match="再開条件を満たしません") as error:
            tui_module.resume_codex_tui(log.stem, directory)
        assert log.stem in error.value.detail
        assert len(calls) == len(dialogs) == 1

    def changed(rows, target, **fields):
        # 指定行だけを差し替え、元の行は次の検査にも使う。
        return [row | fields if row is target else row for row in rows]

    # 初回成功の記録を対話準備より後へ移し、個々の process 内の順序は保つ。
    rows = [json.loads(line) for line in source.read_text().splitlines()]
    running = next(row for row in rows if row.get("phase") == "initial_running")
    call = next(row for row in rows if row["event"] == "codex_call")
    success = next(
        row
        for row in rows
        if row["event"] == "tui_initial_exec" and row["process_state"] == "exited"
    )
    prepared = next(row for row in rows if row.get("phase") == "resume_prepared")
    swapped = rows.copy()
    i, j = rows.index(success), rows.index(prepared)
    swapped[i], swapped[j] = prepared, success
    reject(source, swapped)
    reject(source, changed(rows, running, initial_status="failed"))
    reject(source, changed(rows, call, status="failed"))
    reject(source, changed(rows, call, resume_session_id=SESSION_ID))
    reject(source, changed(rows, success, codex_session_id=None))
    reject(source, changed(rows, success, enable_decision_validation_mcp=False))
    reject(source, [row for row in rows if row is not running])
    reject(source, [row for row in rows if row is not call])

    # 公開 resume 自身の記録を一か所ずつ壊し、過去の実行から補えないことを確認する。
    rows = [json.loads(line) for line in resumed.read_text().splitlines()]
    prepared = next(row for row in rows if row.get("phase") == "resume_prepared")
    started = next(row for row in rows if row["event"] == "tui_process_started")
    finished = next(row for row in rows if row.get("phase") == "tui_finished")
    reject(resumed, rows[1:])
    reject(resumed, [row for row in rows if row is not prepared])
    reject(resumed, [*rows[:-1], finished, rows[-1]])
    reject(resumed, changed(rows, rows[0], command="decision assist"))
    reject(resumed, changed(rows, prepared, phase="initial_cancelled"))
    reject(resumed, changed(rows, prepared, initial_returncode=False))
    reject(resumed, changed(rows, started, call_log_path="other.json"))
    reject(resumed, changed(rows, started, enable_feedback_reporting=1))
    reject(resumed, changed(rows, finished, phase="tui_failed"))
    reject(resumed, changed(rows, finished, tui_returncode=False))

    # JSONL と対話の call 記録に残った、初回成功の根拠も一致する必要がある。
    path = Path(started["call_log_path"])
    original = path.read_bytes()
    path.write_text(json.dumps(json.loads(original) | {"initial_status": "failed"}))
    reject(resumed, rows)
    path.write_bytes(original)
    del started["file_access_mode"]
    reject(resumed, rows)


def test_public_resume_checks_json_and_line_boundaries(directory, monkeypatch):
    # 初回成功後に対話の起動が失敗した再開可能な記録を一度だけ用意する。
    write_config(directory / ".cmoc/gt/config.json", CmocConfig())
    calls, source = failed_initial_success(directory, monkeypatch)
    dialogs = fake_tui(monkeypatch)
    _, record = tui_module._validated_resume_record(source.stem, directory)
    with source.open("rb") as stream:
        prepared = next(
            row
            for row in map(json.loads, stream)
            if row["event"] == "tui_process_prepared"
        )
    stdout = Path(record["initial_stdout_log_path"])
    initial = Path(record["initial_call_log_path"])
    dialog = Path(prepared["call_log_path"])

    # 保存物を一つずつ壊す。JSON 仕様外の定数や、単独の CR で連結したイベントを拒む。
    for path in (source, stdout, initial, dialog):
        original = path.read_bytes()
        damaged = [original.replace(b"{", b'{"value":NaN,', 1)]
        if path in (source, stdout):
            damaged.append(original.replace(b"\n", b"\r", 1))
        for content in damaged:
            path.write_bytes(content)
            with pytest.raises(CmocError, match="再開条件を満たしません"):
                tui_module.resume_codex_tui(source.stem, directory)
            assert len(calls) == 1 and not dialogs
        path.write_bytes(original)

    # 有効な JSON 文字列内の Unicode 行区切りはイベントの一部として扱う。
    source.write_bytes(
        source.read_bytes().replace(b"{", '{"note":"a\u2028b",'.encode(), 1)
    )
    with call_log(directory, "resume"):
        assert tui_module.resume_codex_tui(source.stem, directory).returncode == 0
    assert len(calls) == len(dialogs) == 1
    assert dialogs[0]["argv"][-2:] == ["resume", SESSION_ID]


def test_resume_log_rejects_non_object_and_excessive_nesting(recursive_json_decoder):
    # 再開条件を確認できない記録は、一律に検査エラーとして扱う。
    with pytest.raises(ValueError, match="expected a JSON object"):
        tui_module._parse_log_record("[]")
    with pytest.raises(ValueError, match="too deeply nested"):
        tui_module._parse_log_record('{"value":' + "[" * 10_000 + "]" * 10_000 + "}")


@pytest.mark.parametrize(("builder", "command"), BUILDERS)
def test_resume_checks_mcp_tools_and_legacy_access_for_each_execution_id(
    directory, monkeypatch, builder, command
):
    """初回・再開後の ID ごとに、当該実行の記録だけで権限を確認する。"""
    initial, source = failed_initial_success(directory, monkeypatch, builder, command)
    write_config(directory / ".cmoc/gt/config.json", CmocConfig())
    dialogs = fake_tui(monkeypatch)
    result = runner.invoke(app, ["resume", source.stem], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    [resumed] = set(logs_dir(directory).glob("*.jsonl")) - {source}
    assert len(dialogs) == 1
    dialogs.clear()

    def reject(log):
        saved = log.read_bytes()
        result = runner.invoke(app, ["resume", log.stem], catch_exceptions=False)
        assert result.exit_code != 0
        assert "元の権限" in result.output and log.stem in result.output
        assert ("cmoc tui を新規に起動" in result.output) == (command == "tui")
        assert log.read_bytes() == saved
        assert not dialogs and len(initial) == 1

    for log in (source, resumed):
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        files = {Path(row["call_log_path"]) for row in rows if "call_log_path" in row}
        calls = {path: json.loads(path.read_text()) for path in files}
        # mode・記録上の提供フラグが同じでも、実際の tool 指定の欠落は拒否する。
        for path, call in calls.items():
            argv = call["argv"].copy()
            index = next(
                i
                for i, arg in enumerate(argv)
                if arg.startswith("mcp_servers.cmoc_decision_validation=")
            )
            del argv[index - 1 : index + 1]
            path.write_text(json.dumps({**call, "argv": argv}))
            reject(log)
            path.write_text(json.dumps(call))

        def save(changes, *, legacy=False):
            # 旧版の記録は提供フラグがなく、call の argv にだけ MCP 指定がある。
            def encode(row):
                return json.dumps(
                    {
                        key: changes.get(key, value)
                        for key, value in row.items()
                        if not (legacy and key in tui_module.TUI_MCP_FIELDS)
                    }
                )

            log.write_text("".join(encode(row) + "\n" for row in rows))
            for path, call in calls.items():
                path.write_text(encode(call))

        save({"enable_decision_validation_mcp": False})
        reject(log)
        old = {"tui_record_version": 3}
        if command == "tui":
            save({"file_access_mode": FileAccessMode.SPEC_AND_REALIZATION_WRITE.value})
            reject(log)
            old["file_access_mode"] = FileAccessMode.SPEC_AND_REALIZATION_WRITE.value
            save(old, legacy=True)
            reject(log)
        else:
            save(old, legacy=True)
            parameter, _ = tui_module._validated_resume_record(log.stem, directory)
            assert parameter.enable_decision_validation_mcp


def test_tui_mcp_configuration_failure_explains_new_start(directory, monkeypatch):
    """起動直前に実効設定が合わない場合も人間に新規起動を案内する。"""
    initial, source = failed_initial_success(directory, monkeypatch)
    write_config(directory / ".cmoc/gt/config.json", CmocConfig())
    dialogs = fake_tui(
        monkeypatch,
        spawn_error=tui_module.McpConfigurationError(
            "MCP の実効設定が一致しません。", [], ""
        ),
    )
    result = runner.invoke(app, ["resume", source.stem], catch_exceptions=False)
    assert result.exit_code != 0
    assert (
        "MCP の実効設定" in result.output and "cmoc tui を新規に起動" in result.output
    )
    assert not dialogs and len(initial) == 1


def test_assist_rejects_old_read_only_conversations_and_mismatched_permissions(
    directory, monkeypatch
):
    """旧コマンドとその再開履歴を、現在の権限で開かない。"""
    _, source = failed_initial_success(
        directory, monkeypatch, build_decision_assist_request, "decision assist"
    )
    write_config(directory / ".cmoc/gt/config.json", CmocConfig())
    runtime_cli.run_cli_subcommand(
        lambda: tui_module.resume_codex_tui(source.stem, directory).returncode,
        command_name="resume",
        doctor_preprocess=False,
        tui_process=True,
    )
    [resumed] = set(logs_dir(directory).glob("*.jsonl")) - {source}
    dialogs = fake_tui(monkeypatch)
    for log in (source, resumed):
        # JSONL と call log の値をそろえ、記録どうしが一致しても拒否することを確認する。
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        files = {Path(row["call_log_path"]) for row in rows if "call_log_path" in row}
        calls = {path: json.loads(path.read_text()) for path in files}
        for changes in (
            {"file_access_mode": "decision_plan"},
            {"agent_call_kind": "build_decision_plan_request"},
            {
                "tui_kind": "decision_plan",
                "agent_call_kind": "build_decision_plan_request",
                "file_access_mode": "decision_plan",
                **(
                    {"subcommand": "decision plan", "command": "decision plan"}
                    if log == source
                    else {}
                ),
            },
        ):

            def update(row):
                return json.dumps(
                    {key: changes.get(key, value) for key, value in row.items()}
                )

            log.write_text("".join(update(row) + "\n" for row in rows))
            for path, call in calls.items():
                path.write_text(update(call))
            with pytest.raises(CmocError, match="再開条件を満たしません"):
                tui_module.resume_codex_tui(log.stem, directory)
            assert dialogs == []


def test_public_resume_rejects_non_tui_and_invalid_id(directory):
    with call_log(directory, "decision apply") as logger:
        logger.event("command_finished")
    for execution_id in (
        logger.execution_id,
        "../memo/anything",
        "not-an-execution-id",
    ):
        with pytest.raises(CmocError, match="再開条件を満たしません"):
            tui_module.resume_codex_tui(execution_id, directory)


def test_completion_probe_prepares_no_calls(tmp_path, monkeypatch, capsys):
    """補完は通常起動の環境を要求せず、資源・出力・process を作らない。"""
    # builder の本文は test_request_builder_tui_parameters.py で検査する。
    # この早期終了に不要な通常起動 fixture と完全 prompt の構築は行わない。
    parameter = AgentCallParameter(
        agent_call_kind=build_tui_request.__name__,
        file_access_mode=FileAccessMode.TUI_WRITE,
        prompt="request",
        structured_output_schema_path=None,
        agent_call_cwd=tmp_path,
        enable_editor_input_handoff_mcp=True,
        enable_decision_validation_mcp=True,
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex_home"))
    run = Mock(side_effect=AssertionError("completion must not launch Codex"))
    monkeypatch.setattr(tui_module, "run_codex_exec", run)
    monkeypatch.setattr(tui_module, "run_codex_subprocess", run)
    monkeypatch.setenv("_CMOC_COMPLETE", "")

    result = tui_module.run_codex_tui(parameter, root=tmp_path)

    assert result == CommandResult(0, "", "")
    run.assert_not_called()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    assert list(tmp_path.iterdir()) == []


def test_initial_completion_waits_for_process_exit(
    directory, tmp_path, process_only_codex
):
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    write_python_executable(
        process_only_codex,
        [
            "import pathlib, sys, time",
            "sys.stdin.read()",
            f"print({SUCCESS!r}, end='', flush=True)",
            "args = sys.argv[1:]",
            "pathlib.Path(args[args.index('--output-last-message') + 1]).write_text('saved reply')",
            f"pathlib.Path({str(ready)!r}).touch()",
            "for _ in range(500):",
            f"    if pathlib.Path({str(release)!r}).exists(): break",
            "    time.sleep(0.01)",
        ],
    )
    parameter = build_tui_request("request")
    with call_log(directory) as logger, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            copy_context().run,
            tui_module.run_codex_tui,
            parameter,
            root=directory,
            config=CmocConfig(),
        )
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() or not any(
                row.get("codex_session_id") == SESSION_ID for row in events(logger)
            ):
                if future.done() or time.monotonic() >= deadline:
                    pytest.fail("fake initial exec did not reach terminal information")
                time.sleep(0.01)
            assert not future.done()
            assert not any(
                row.get("phase") == "resume_prepared" for row in events(logger)
            )
            with closing(
                CodexSessionLease(tui_module.resolve_codex_home(directory))
            ) as contender:
                with pytest.raises(CmocError, match="使用中"):
                    contender.acquire(SESSION_ID)
            release.touch()
            assert future.result(timeout=5).returncode == 0
            rows = events(logger)
            initial_exited = next(
                i
                for i, row in enumerate(rows)
                if row["event"] == "tui_initial_exec"
                and row["process_state"] == "exited"
            )
            resume_prepared = next(
                i for i, row in enumerate(rows) if row.get("phase") == "resume_prepared"
            )
            assert initial_exited < resume_prepared
        finally:
            release.touch()


# 永続採番と target の結合は test_editor_input_handoff.py に残す。
# ここでは採番 DB を準備せず、並行する実 MCP process の送信元分離を検査する。
@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_concurrent_initial_handoffs_keep_process_sources(directory, monkeypatch):
    barrier = threading.Barrier(2)
    observed = {}

    def handoff(call):
        source = json.loads(call["env"][EDITOR_INPUT_SOURCE_ENV])
        work = (
            directory / ".cmoc/gu/log/editor_input" / (source["codex_call_id"] + ".md")
        )
        work.parent.mkdir(parents=True, exist_ok=True)
        work.write_text("initial")
        target = start_editor_input_handoff(directory, work, "{{original-prompt-here}}")
        try:
            target.begin_editor_wait()
            barrier.wait(timeout=5)
            server = codex_override_config(call["argv"])["mcp_servers"][
                "cmoc_editor_input"
            ]
            request = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "overwrite",
                    "arguments": handoff_input(target.target_id, "request context"),
                },
            }
            result = subprocess.run(
                [server["command"], *server["args"]],
                cwd=directory,
                env={
                    "PATH": call["env"]["PATH"],
                    "PYTHONDONTWRITEBYTECODE": "1",
                    **{name: call["env"][name] for name in server["env_vars"]},
                    **server["env"],
                },
                input=json.dumps(request) + "\n",
                text=True,
                capture_output=True,
                timeout=10,
                check=True,
            )
            assert json.loads(result.stdout)["result"]["structuredContent"] == {
                "status": "accepted"
            }
            body = work.read_text()
            assert all(value in body for value in source.values())
            assert "送信元 Codex process" in body
            observed[source["subcommand"]] = source
        finally:
            target.close()

    calls = fake_initial(monkeypatch, on_call=handoff, unique_sessions=True)

    def launch(item):
        builder, command = item
        with call_log(directory, command) as logger:
            assert (
                tui_module.run_codex_tui(
                    builder("request"), root=directory, config=CmocConfig()
                ).returncode
                == 0
            )
            source = observed[command]
            initial = next(
                row for row in events(logger) if row["event"] == "tui_initial_exec"
            )
            assert initial["codex_call_id"] == source["codex_call_id"]
            assert initial["execution_id"] == source["execution_id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(
            pool.map(
                launch,
                [
                    (build_tui_request, "tui"),
                    (
                        build_decision_assist_request,
                        "decision assist",
                    ),
                ],
            )
        )
    assert len(calls) == 2
    assert len({source["codex_call_id"] for source in observed.values()}) == 2


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_unsuccessful_initial_exec_blocks_transition_and_public_resume(
    directory, monkeypatch, initial_request, outcome
):
    """初回の失敗・取消を通知し、成功情報や UUID が残っても対話を開かない。"""
    # 初回成功後の起動失敗と同じ条件で、再開元の正式な終了記録まで作る。
    stub_codex_overrides(monkeypatch)
    write_config(directory / ".cmoc/gt/config.json", CmocConfig())
    command = initial_command(initial_request)
    notify = Mock()
    monkeypatch.setattr(tui_module, "notify_terminal_result", notify)
    monkeypatch.setattr(runtime_cli, "notify_terminal_result", notify)

    def cancel(_call):
        # UUID と成功の終端が届いた直後、初回 process の終了前に取り消す。
        exec_module.current_recovery_cancellation().set()

    initial = fake_initial(
        monkeypatch,
        returncode=7 if outcome == "failed" else 0,
        on_call=cancel if outcome == "cancelled" else None,
    )
    dialogs = fake_tui(monkeypatch)
    with pytest.raises(typer.Exit):
        runtime_cli.run_cli_subcommand(
            lambda: (
                tui_module.run_codex_tui(
                    initial_request, root=directory, config=CmocConfig()
                ).returncode
            ),
            command_name=command,
            doctor_preprocess=False,
            tui_process=True,
        )

    # 初回完了通知も再開時の再送も許さない。
    [source] = logs_dir(directory).glob("*.jsonl")
    with pytest.raises(CmocError, match="再開条件を満たしません"):
        tui_module.resume_codex_tui(source.stem, directory)
    notify.assert_called_once_with(command, directory, outcome)
    assert len(initial) == 1 and not dialogs


@pytest.mark.parametrize(("builder", "command"), BUILDERS)
@pytest.mark.parametrize("outcome", ["completed", "abnormal", "preparation", "spawn"])
def test_public_resume_accepts_fixed_id_after_initial_success(
    directory, monkeypatch, builder, command, outcome
):
    write_config(directory / ".cmoc/gt/config.json", CmocConfig())
    # 同じ UUID の再通知なら一意な初回会話として移行・公開再開できる。
    fake_initial(monkeypatch, stdout=SUCCESS.splitlines()[0] + "\n" + SUCCESS)
    notifications = []

    def notify(name, root, state):
        notifications.append((name, root, state))

    monkeypatch.setattr(tui_module, "notify_terminal_result", notify)
    monkeypatch.setattr(runtime_cli, "notify_terminal_result", notify)
    with monkeypatch.context() as patch:
        if outcome == "preparation":
            patch.setattr(
                tui_module,
                "prepare_codex_override_args",
                Mock(side_effect=OSError("configuration unavailable")),
            )
        fake_tui(
            patch,
            returncode=17 if outcome == "abnormal" else 0,
            spawn_error=OSError("spawn failed") if outcome == "spawn" else None,
        )

        def body():
            return tui_module.run_codex_tui(
                builder("request"), root=directory, config=CmocConfig()
            ).returncode

        if outcome == "completed":
            runtime_cli.run_cli_subcommand(
                body, command_name=command, doctor_preprocess=False, tui_process=True
            )
        else:
            with pytest.raises(typer.Exit):
                runtime_cli.run_cli_subcommand(
                    body,
                    command_name=command,
                    doctor_preprocess=False,
                    tui_process=True,
                )
    [source] = list(logs_dir(directory).glob("*.jsonl"))
    rows = [json.loads(line) for line in source.read_text().splitlines()]
    record = next(row for row in reversed(rows) if row["event"] == "tui_startup")
    assert record["fixed_session_id"] == SESSION_ID
    assert "conversation_state" not in record
    expected = []
    if outcome in {"completed", "abnormal"}:
        expected.append((command, directory, "initial_completed"))
        assert record["tui_process_state"] == "exited"
        assert record["tui_returncode"] == (17 if outcome == "abnormal" else 0)
    else:
        assert record["tui_process_state"] == (
            "not_started" if outcome == "preparation" else "spawn_failed"
        )
        assert record["tui_returncode"] is None
        if outcome == "spawn":
            [failure] = [row for row in rows if row["event"] == "tui_process_finished"]
            call = json.loads(Path(failure["call_log_path"]).read_text())
            assert failure["error"] == call["error"] == "spawn failed"
            assert (
                call["process_state"] == "spawn_failed" and call["returncode"] is None
            )
            for key in ("agent_call_id", "codex_call_id", "fixed_session_id"):
                assert call[key] == failure[key]
    if outcome != "completed":
        expected.append((command, directory, "failed"))
    assert notifications == expected
    notifications.clear()
    calls = fake_tui(monkeypatch)
    with call_log(directory, "resume"):
        assert tui_module.resume_codex_tui(source.stem, directory).returncode == 0
    assert len(calls) == 1
    assert calls[0]["argv"][-2:] == ["resume", SESSION_ID]
    assert notifications == []


@pytest.mark.parametrize(
    "failure", ["prepare", "configure", "send", "cleanup", "unavailable"]
)
def test_notification_failure_preserves_tui_execution(directory, monkeypatch, failure):
    fake_initial(monkeypatch)
    calls = fake_tui(monkeypatch)
    callback = Mock(command=["notification-helper"])
    if failure == "cleanup":
        callback.close.side_effect = OSError("cleanup failed")
    if failure == "configure":
        # 実際の TOML 符号化を失敗させ、通知なしの設定へ戻れることを確かめる。
        callback.command = [None]
    if failure == "prepare":
        creator = Mock(side_effect=OSError("notification context failed"))
    else:
        creator = Mock(return_value=None if failure == "unavailable" else callback)
    monkeypatch.setattr(tui_module, "create_tui_notification_callback", creator)
    if failure == "send":
        monkeypatch.setattr(
            tui_module,
            "notify_terminal_result",
            Mock(side_effect=OSError("transport failed")),
        )
    with call_log(directory):
        assert (
            tui_module.run_codex_tui(
                build_tui_request("request"),
                root=directory,
                config=CmocConfig(),
            ).returncode
            == 0
        )
    assert len(calls) == 1
    assert (
        "cmoc_document_search"
        not in codex_override_config(calls[0]["argv"])["mcp_servers"]
    )
    if failure in {"prepare", "configure", "unavailable"}:
        assert codex_override_config(calls[0]["argv"])["notify"] == []
    else:
        assert codex_override_config(calls[0]["argv"])["notify"] == callback.command
    if failure not in {"prepare", "unavailable"}:
        callback.close.assert_called_once()


@pytest.mark.parametrize(("builder", "command"), BUILDERS)
def test_initial_and_tui_keep_separate_process_resources(
    directory, monkeypatch, builder, command
):
    contexts = []
    closed = []

    def begin(**fields):
        index = len(contexts)
        contexts.append(fields)
        call = Mock()
        call.subprocess_env.side_effect = lambda base: {
            **base,
            "CALL_CONTEXT": str(index),
        }
        call.close.side_effect = lambda: closed.append(index)
        return call

    monkeypatch.setattr(exec_module, "begin_feedback_call", begin)
    monkeypatch.setattr(tui_module, "begin_feedback_call", begin)
    initial = fake_initial(monkeypatch)

    def observe(call):
        assert closed == [0]
        assert call["env"]["CALL_CONTEXT"] == "1"
        source = json.loads(call["env"][EDITOR_INPUT_SOURCE_ENV])
        assert source["codex_call_id"] == contexts[1]["codex_call_id"]
        assert (
            "cmoc_document_search"
            not in codex_override_config(call["argv"])["mcp_servers"]
        )
        assert contexts[0]["codex_call_id"] != contexts[1]["codex_call_id"]
        assert contexts[0]["agent_call_id"] != contexts[1]["agent_call_id"]
        assert contexts[1]["codex_session_id"] == SESSION_ID

    fake_tui(monkeypatch, on_call=observe)
    with call_log(directory, command):
        tui_module.run_codex_tui(
            builder("request"),
            root=directory,
            config=CmocConfig(),
        )
    assert initial[0]["env"]["CALL_CONTEXT"] == "0"
    assert closed == [0, 1]


def test_session_lease_covers_initial_transition_and_public_validation(
    directory, monkeypatch, initial_request
):
    write_config(directory / ".cmoc/gt/config.json", CmocConfig())
    home = tui_module.resolve_codex_home(directory)

    def contested(_call):
        with closing(CodexSessionLease(home)) as contender:
            with pytest.raises(CmocError, match="使用中"):
                contender.acquire(SESSION_ID)

    # JSON の空白の CR と文字列内の Unicode 行区切りで UUID 通知を分断しない。
    stdout = (
        f'{{"type":"thread.started",\r"thread_id":"{SESSION_ID}","note":"a\u2028b"}}\r\n'
        '{"type":"turn.completed"}'
    )
    fake_initial(monkeypatch, stdout=stdout, on_call=contested)
    fake_tui(monkeypatch, on_call=contested)
    runtime_cli.run_cli_subcommand(
        lambda: tui_module.run_codex_tui(initial_request, root=directory).returncode,
        command_name=initial_command(initial_request),
        doctor_preprocess=False,
        tui_process=True,
    )
    [source] = list(logs_dir(directory).glob("*.jsonl"))
    validate = tui_module._validated_resume_record

    def validate_under_lock(*args):
        contested(None)
        return validate(*args)

    monkeypatch.setattr(tui_module, "_validated_resume_record", validate_under_lock)
    with call_log(directory, "resume"):
        assert tui_module.resume_codex_tui(source.stem, directory).returncode == 0
    with closing(CodexSessionLease(home)) as next_use:
        next_use.acquire(SESSION_ID)


def test_unknown_process_exit_keeps_session_unavailable(
    directory, monkeypatch, initial_request
):
    fake_initial(monkeypatch)

    def run(argv, **kwargs):
        kwargs["process_started_callback"]()
        raise OSError("process exit cannot be confirmed")

    monkeypatch.setattr(tui_module, "run_codex_subprocess", run)
    with call_log(directory) as logger:
        with pytest.raises(OSError, match="exit cannot be confirmed"):
            tui_module.run_codex_tui(
                initial_request,
                root=directory,
                config=CmocConfig(),
            )
        final = [row for row in events(logger) if row.get("phase") == "tui_failed"][-1]
        assert final["tui_process_state"] == "unknown"
        assert final["tui_returncode"] is None
    with closing(
        CodexSessionLease(tui_module.resolve_codex_home(directory))
    ) as contender:
        with pytest.raises(CmocError, match="終了未確認"):
            contender.acquire(SESSION_ID)


def test_tui_process_waits_with_inherited_output_and_records_exit(
    directory, monkeypatch, tmp_path, capfd, process_only_codex
):
    import commons.runtime_codex_profile as profile

    # 初回 process の終了待ちは test_initial_completion_waits_for_process_exit に残す。
    # 正常終了の結果・ログ・再開適格性は public_resume_accepts_fixed_id_after_initial_success
    # で検査する。端末継承と終了待ちは非ゼロ終了の実 process に集約し、異常終了も検出する。
    initial_calls = fake_initial(monkeypatch)
    ready = tmp_path / "tui-ready"
    release = tmp_path / "tui-release"
    write_python_executable(
        process_only_codex,
        [
            "import pathlib, sys, time",
            "args = sys.argv[1:]",
            f"assert args[-2:] == ['resume', {SESSION_ID!r}]",
            "print('fake interactive output', flush=True)",
            f"pathlib.Path({str(ready)!r}).touch()",
            "for _ in range(1000):",
            f"    if pathlib.Path({str(release)!r}).exists(): break",
            "    time.sleep(0.01)",
            "sys.exit(19)",
        ],
    )
    monkeypatch.setattr(
        tui_module, "run_codex_subprocess", profile.run_codex_subprocess
    )
    with call_log(directory) as logger, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            copy_context().run,
            tui_module.run_codex_tui,
            build_tui_request("request"),
            root=directory,
            config=CmocConfig(),
        )
        try:
            deadline = time.monotonic() + 5
            while not ready.exists():
                if future.done() or time.monotonic() >= deadline:
                    pytest.fail("fake interactive process did not start")
                time.sleep(0.01)
            assert not future.done()
            assert not any(
                row["event"] == "tui_process_finished" for row in events(logger)
            )
            release.touch()
            with pytest.raises(CmocError, match="異常終了"):
                future.result(timeout=5)
            [finished] = [
                row for row in events(logger) if row["event"] == "tui_process_finished"
            ]
            assert finished["process_state"] == "exited"
            assert finished["returncode"] == 19
        finally:
            release.touch()
    assert len(initial_calls) == 1
    assert "fake interactive output" in capfd.readouterr().out


@pytest.mark.parametrize(
    ("command", "instruction", "validation"),
    [
        (
            "decision assist",
            "自分の変更案です。相談だけです。引用「自分です。」は編集しないでください。\n# spec policy",
            "unused",
        ),
        (
            "decision assist",
            "決定が分かりにくい。\r\n````text\r# spec policy\r\r    例\n````\n",
            "violations",
        ),
        (
            "decision assist",
            "編集の要否も方法も任せるので、必要なら決定を直してください。",
            "error",
        ),
        ("tui", "起動しない原因の調査だけをお願いします。", "unused"),
        ("tui", "仕様だけを修正し、実装への影響を調べてください。", "unused"),
        ("tui", "実装だけを修正してください。", "unused"),
        ("tui", "コンパイルエラーを直してください。", "violations"),
        ("tui", "出力を日本語にする要求に変更し、実装まで反映してください。", "error"),
    ],
)
def test_prompt_and_validation_do_not_gate_transition_or_resume(
    committed_repository,
    tmp_path,
    monkeypatch,
    feedback_without_transport,
    handoff_source,
    command,
    instruction,
    validation,
):
    """形式違反のある main で初回・移行・再開の作業先と MCP を確かめる。"""
    builder = build_tui_request if command == "tui" else build_decision_assist_request
    mode = (
        FileAccessMode.TUI_WRITE if command == "tui" else FileAccessMode.DECISION_ASSIST
    )
    root = committed_repository
    monkeypatch.chdir(root)
    home = setup_codex_home(tmp_path, monkeypatch)
    write_config(root / ".cmoc/gt/config.json", CmocConfig())
    (root / "decision").mkdir()
    document = root / "decision/bad.md"
    document.write_bytes(b"\xff" if validation == "error" else b"# missing ID\n")
    # 同名の設定があっても、各プロセスで main に固定した検証先を渡す。
    (home / "config.toml").write_text(
        '[mcp_servers.cmoc_decision_validation]\ncommand = "external"\n'
    )
    monkeypatch.setattr(runtime_cli, "run_doctor_preprocess", lambda _: None)

    def edit(repository, path, skeleton):
        nonlocal instruction
        assert skeleton == builder(tui_input.ORIGINAL_PROMPT_PLACEHOLDER).prompt
        if command == "tui":
            _assert_tui_instructions(split_prompt_fences(skeleton)[0])
        if validation != "violations":
            path.write_text(f"  {instruction}\n")
            return
        # 実際のガイドを読み、直接入力と同じ確定手順を通す。
        monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(repository))
        with closing(start_editor_input_handoff(repository, path, skeleton)) as target:
            target.begin_editor_wait()
            guide = handoff_mcp._get_handoff_guide({"target_id": target.target_id})
            assert guide["status"] == "ok"
            assert guide["guide_text"] == build_editor_input_handoff_guide(skeleton)
            values = handoff_input(target.target_id, instruction)
            fields = (
                "goal",
                "instructions",
                "background",
                "decisions",
                "open_questions",
            )
            for name in fields:
                values[name] += f" 自分の{name}です。引用「自分で確認してください。」"
            assert handoff_mcp._submit(values)["status"] == "accepted"
            instruction = path.read_text(encoding="utf-8", newline="").strip()
            values.pop("target_id")
            assert (
                instruction
                == build_editor_input_handoff_body(
                    **values, source=handoff_source
                ).strip()
            )
            # 項目内にフェンスや同名の見出しがあっても、各項目の原文と順序を保つ。
            _, fences = split_prompt_fences(instruction)
            assert fences["markdown"] == [values[name] + "\n" for name in fields]

    monkeypatch.setattr(tui_input, "edit_prompt_editor_input", edit)
    records = []

    def observe(call):
        servers = codex_override_config(call["argv"])["mcp_servers"]
        assert "cmoc_document_search" not in servers
        for name in ("cmoc_feedback", "cmoc_editor_input"):
            assert servers[name]["enabled"]
        server = servers["cmoc_decision_validation"]
        assert server["enabled"] and server["required"]
        assert server["cwd"] == server["args"][-2] == str(root)
        assert server["command"] != "external"
        record = Path(server["args"][-1])
        assert record.is_file() and not record.read_bytes() and record not in records
        records.append(record)
        if validation != "unused":
            value = call_decision_validation(
                call["argv"], expect_error=validation == "error"
            )
            if validation == "error":
                assert value["status"] == "error"
            else:
                assert value["status"] == "ok" and value["problems"]

    initial = fake_initial(monkeypatch, on_call=observe)
    dialogs = fake_tui(monkeypatch, on_call=observe)
    result = runner.invoke(app, command.split(), catch_exceptions=False)
    assert result.exit_code == 0, result.output
    [source] = logs_dir(root).glob("*.jsonl")
    resumed = runner.invoke(app, ["resume", source.stem], catch_exceptions=False)
    assert resumed.exit_code == 0, resumed.output
    assert len(records) == 3 and len(dialogs) == 2
    assert all(call["argv"][-2:] == ["resume", SESSION_ID] for call in dialogs)
    [call] = initial
    assert call["prompt"] == builder(instruction).prompt
    for path in logs_dir(root).glob("*.jsonl"):
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for row in rows:
            if row["event"] in {"tui_initial_exec", "tui_process_prepared"}:
                assert row["agent_call_kind"] == builder.__name__
                assert row["file_access_mode"] == mode.value
                assert row["enable_decision_validation_mcp"] is True
                assert row["enable_editor_input_handoff_mcp"] is True
                assert row["enable_feedback_reporting"] is True
                assert row["enable_feedback_remediation_mcp"] is False
                assert row["cwd"] == str(root)
    # 依頼本文の表現や引用した見出しは、送り手が用意した規定と分けて調べる。
    prompt, fences = split_prompt_fences(call["prompt"])
    assert fences["markdown"] == [instruction + "\n"]
    assert f"# file access policy ({mode.value})" in prompt
    assert "# reference integrity policy" in prompt
    assert "# decision policy" not in prompt
    assert_request_review_policy(prompt, selected=True)
    assert "依頼外の違反は修正せず報告" in prompt
    assert "検証できなければ理由を示す" in prompt
    if command == "tui":
        _assert_tui_instructions(prompt)
    else:
        _assert_assist_instructions(prompt)


def _assert_tui_instructions(prompt):
    # ガイドの雛形・初回入力の両方で、共通規定と固有の判断基準を照合する。
    assert "decision, reference は書き込み禁止" not in prompt
    assert "一時作業領域を禁止・制限事項の迂回に使ってはいけない" in prompt
    assert (
        "依頼の範囲で decision・reference・spec・realization の四区分すべて" in prompt
    )
    objective = objective_sections(prompt)
    assert (
        "区分やファイルの指定がなくても、必要な変更を自ら判断して修正・検証"
        in objective["task"]
    )
    scope = objective["scope"]
    assert (
        "調査や提案だけの依頼、または編集を任されたと判断できない場合は変更しない"
        in scope
    )
    assert "spec だけの変更なら spec だけ" in scope
    assert "実装だけの変更なら現行の spec に従って realization だけ" in scope
    criteria = objective["completion criteria"]
    assert "調査結果と根拠を示し、提案、元からの変更、今回の編集を区別" in criteria
    assert "委任元の decision、委任先の箇所、委ねた事項と変更の影響" in criteria
    assert "元の問題が解消したかを確かめ、検証結果" in criteria
    assert "見送った変更や未確認の点があればその理由" in criteria

    common, rules = prompt.split("# 要求の確認と区分をまたぐ修正\n")
    assert "# spec policy" in common and "# realization policy" in common
    rules, validation = rules.split("# 決定の識別と検証\n")
    assert "固定した要求の意図を保てるなら" in rules
    assert (
        "reference の定義と realization の呼び出し側を一緒に直し、再度コンパイル"
        in rules
    )
    assert "要求の変更を任された場合" in rules
    assert "コンパイルやテストを通すためだけに要求を緩めてはいけない" in rules
    assert "人間の意図を特定でき、解消を任された範囲で両者を先に整合" in rules
    assert "人間の判断が必要なら、その点を確認" in rules
    assert "不整合に依存する仕様や実装の変更を見送り、理由を報告" in rules
    validation, _ = validation.split('<cmoc_block id="original_prompt">')
    assert "改題・移動では形式が正しい一意な既存 ID を保つ" in validation
    assert (
        "最後の保存後に MCP tool `cmoc_decision_validation.validate` で decision 全体"
        in validation
    )
    assert "依頼外の違反は修正せず報告" in validation
    assert "検証できなければ理由を示す" in validation
    assert "参照の意図や decision と spec の参照関係" in validation
    assert "検証結果だけで判断せず原文で確認" in validation


def _assert_assist_instructions(prompt):
    assert "# spec policy" not in prompt and "# realization policy" not in prompt
    objective = objective_sections(prompt)
    scope = objective["scope"]
    assert_assist_investigation(prompt, scope)
    assert "相談や案の提示だけ" in scope
    assert "編集を委ねる意思が読み取れない場合は、調査・提案にとどめる" in scope
    assert (
        "編集を依頼されたと判断できない場合は、形式修正を含め decision, reference, spec を変更してはいけない"
        in prompt
    )
    assert "最初からでも、相談の途中からでも" in scope
    assert (
        "編集を依頼されたらその範囲で decision・reference の変更や参照の修正" in scope
    )
    assert "編集の要否や方法まで任された場合は、それらも自ら判断する" in scope
    assert "決定についての相談に答えること。" in prompt
    assert (
        "エージェントが補った条件は spec に書かれただけでは人間の決定にならない"
        in prompt
    )
    assert "realization は読み書き禁止" in prompt
    assert (
        "参照関係の修正を依頼された範囲で decision・spec への参照先 ID と付随する短い説明"
        in prompt
    )
    assert "見出し先頭の項目 ID や仕様の内容を変更してはいけない" in prompt
    assert (
        "参照の意図と DEC・SPC の参照関係は検証結果だけで判断せず、原文で確認" in prompt
    )
    assert "ステージ済み・未ステージ・未追跡の変更を保つ" in prompt
    assert "退避・巻き戻し・ステージ・commit は行わず" in prompt
    criteria = objective["completion criteria"]
    assert "提案と実際の変更が区別" in criteria
    assert "編集したファイルと該当する項目 ID が元からの変更と区別" in criteria
    assert (
        "decision を編集した場合は、最後の保存後に MCP tool `cmoc_decision_validation.validate` で decision 全体の形式を検証し、結果を示す"
        in prompt
    )


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
@pytest.mark.parametrize("command", ["tui", "decision assist"])
def test_dialog_leaves_user_changes_and_saved_edits(
    committed_repository,
    tmp_path,
    monkeypatch,
    feedback_without_transport,
    outcome,
    command,
):
    """前処理後の作業内容と、停止前に保存した編集を main に残す。"""
    root = committed_repository
    monkeypatch.chdir(root)
    setup_codex_home(tmp_path, monkeypatch)
    write_config(root / ".cmoc/gt/config.json", CmocConfig())
    (root / "decision").mkdir()
    doc = root / "decision/item.md"
    doc.write_text("# [DEC-000010] staged\n")
    run_git(root, "add", "decision/item.md")
    doc.write_text("# [DEC-000010] unstaged\n")
    untracked = root / "new.txt"
    untracked.write_text("user\n")
    if command == "tui":
        instruction = "コンパイルエラーを直してください"
        (root / "reference").mkdir()
        source = root / "reference/definition.py"
        caller = root / "caller.py"
        source.write_text("# user definition\n")
        caller.write_text("# user caller\n")
        edits = {
            source: "value = 1\n",
            caller: "from reference.definition import value\n",
        }
    else:
        instruction = "item.md に決定を追記してください"
        edits = {doc: "追加の決定\n"}
    original = {path: path.read_text() for path in edits}
    head = run_git(root, "rev-parse", "HEAD").stdout
    index = run_git(root, "ls-files", "--stage").stdout
    monkeypatch.setattr(runtime_cli, "run_doctor_preprocess", lambda _: None)
    monkeypatch.setattr(
        tui_input,
        "edit_prompt_editor_input",
        lambda _, path, guide: path.write_text(instruction),
    )

    def edit(call):
        assert instruction in call["prompt"]
        assert doc.read_text() == "# [DEC-000010] unstaged\n"
        assert untracked.read_text() == "user\n"
        for path, change in edits.items():
            with path.open("a") as stream:
                stream.write(change)
        if outcome == "cancel":
            exec_module.current_recovery_cancellation().set()

    initial = fake_initial(
        monkeypatch, returncode=7 if outcome == "failure" else 0, on_call=edit
    )
    dialogs = fake_tui(monkeypatch)
    result = runner.invoke(app, command.split(), catch_exceptions=False)
    assert (result.exit_code == 0) == (outcome == "success"), result.output
    assert len(initial) == 1 and len(dialogs) == (outcome == "success")
    assert run_git(root, "rev-parse", "HEAD").stdout == head
    assert run_git(root, "ls-files", "--stage").stdout == index
    assert doc.read_text() == "# [DEC-000010] unstaged\n" + edits.get(doc, "")
    for path, change in edits.items():
        assert path.read_text() == original[path] + change
    assert untracked.read_text() == "user\n"
    assert not list((root / ".cmoc/gu/worktree").glob("*"))
    assert not list((root / ".cmoc/gu/session").glob("*.json"))
    if outcome != "success":
        [source] = logs_dir(root).glob("*.jsonl")
        with pytest.raises(CmocError, match="再開条件を満たしません"):
            tui_module.resume_codex_tui(source.stem, root)
        assert not dialogs


@pytest.mark.parametrize(("builder", "command"), BUILDERS)
def test_initial_success_log_write_failure_blocks_transition_and_resume(
    directory, monkeypatch, builder, command
):
    """初回終了の成功を保存できなければ、移行・完了通知・再開を認めない。"""
    original = SubcommandLogger.event
    failed = []

    def event(logger, kind, **fields):
        if kind == "tui_initial_exec" and fields.get("status") == "succeeded":
            failed.append(fields["process_state"])
            raise OSError("log write failed")
        original(logger, kind, **fields)

    monkeypatch.setattr(SubcommandLogger, "event", event)
    notify = Mock()
    monkeypatch.setattr(tui_module, "notify_terminal_result", notify)
    fake_initial(monkeypatch)
    dialogs = fake_tui(monkeypatch)
    with pytest.raises(typer.Exit):
        runtime_cli.run_cli_subcommand(
            lambda: tui_module.run_codex_tui(
                builder("request"), root=directory, config=CmocConfig()
            ),
            command_name=command,
            doctor_preprocess=False,
            tui_process=True,
        )
    [source] = logs_dir(directory).glob("*.jsonl")
    assert failed == ["exited"]
    with pytest.raises(CmocError, match="再開条件を満たしません"):
        tui_module.resume_codex_tui(source.stem, directory)
    notify.assert_not_called()
    assert not dialogs
