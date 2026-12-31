import json
import os
import subprocess
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from basic.acp import AgentCallParameter, FileAccessMode

# {{work-root}}/spec/app_spec/codex_common_rule.md
# {{work-root}}/spec/app_spec/codex_exec_rule.md


class FakeCodexResult:
    """Structured Codex result を置き換える最小の共有 test double。"""

    def __init__(self, output_json: object | None = None) -> None:
        """structured outputの検証対象を初期化する。"""
        self.output_json = output_json


def call_decision_validation(argv: list[str], *, expect_error: bool = False) -> dict:
    """Fake Codex に渡された設定で実際の検証 MCP に接続する。"""
    server = codex_override_config(argv)["mcp_servers"]["cmoc_decision_validation"]
    assert server["enabled"] and server["required"]
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "validate", "arguments": {}},
    }
    reply = subprocess.run(
        [server["command"], *server["args"]],
        cwd=server["cwd"],
        env={**os.environ, **server["env"]},
        input=json.dumps(request) + "\n",
        text=True,
        capture_output=True,
        check=True,
    )
    result = json.loads(reply.stdout)["result"]
    assert result["isError"] is expect_error
    return result["structuredContent"]


def setup_codex_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """test-root 内に provider 固有の認証を仮定しない Codex 環境を準備する。"""
    # {{work-root}}/spec/dev_rule/test_rule.md
    home = tmp_path / "home"
    home.mkdir()
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    return codex_home


def codex_parameter(
    mode: FileAccessMode = FileAccessMode.READONLY,
    *,
    agent_call_cwd: Path,
) -> AgentCallParameter:
    """runtime wrapper test で使う小さな既定 Codex parameter を作る。"""
    return AgentCallParameter(
        agent_call_kind="build_feedback_issue_normalization_request",
        file_access_mode=mode,
        prompt="prompt",
        structured_output_schema_path=None,
        agent_call_cwd=agent_call_cwd,
    )


def codex_arg_value(args: list[str], flag: str) -> str | None:
    """単一値 Codex CLI flag の直後にある value を返す。"""
    return args[args.index(flag) + 1] if flag in args else None


def _codex_overrides(argv: list[str]) -> Iterator[tuple[str, str]]:
    # 上書きの順序と重複を保ち、専用引数と設定値を区別する。
    for index, arg in enumerate(argv):
        if arg in {"--config", "-c"}:
            yield arg, argv[index + 1]
        elif arg.startswith("--config="):
            yield arg, arg.removeprefix("--config=")
        elif arg.startswith("-c"):
            yield arg, arg[2:].removeprefix("=")


def assert_agent_sandbox(argv: list[str]) -> None:
    """Fake が受け取った argv の sandbox 設定が全作業で共通か確かめる。"""
    # 専用引数の重複や、別の引数による権限の切り替えも検出する。
    options = [arg.partition("=")[0] for arg in argv]
    assert options.count("--sandbox") == 1
    assert codex_arg_value(argv, "--sandbox") == "workspace-write"
    assert not any(arg.startswith(("-s", "-p")) for arg in argv)
    assert not set(options) & {
        "--add-dir",
        "--profile",
        "--approve-for-me",
        "--not-so-yolo",
        "--dangerously-bypass-approvals-and-sandbox",
        "--yolo",
    }

    # 同じ設定の再指定も検出できるよう、TOML を統合する前に照合する。
    overrides = []
    for arg, value in _codex_overrides(argv):
        if any(
            key.startswith(("sandbox", "permission", "default_permissions"))
            for key in tomllib.loads(value)
        ):
            overrides.append((arg, value))
    assert overrides == [
        ("--config", "sandbox_workspace_write.exclude_slash_tmp=false")
    ]


def codex_override_config(args: list[str]) -> dict[str, object]:
    """assertion 用に Codex の `--config` と `-c` の設定を統合する。"""
    result: dict[str, object] = {}

    def merge(target: dict[str, object], source: dict[str, object]) -> None:
        """nested dictを再帰的にmergeする。"""
        for key, value in source.items():
            current = target.get(key)
            if isinstance(current, dict) and isinstance(value, dict):
                merge(current, value)
            else:
                target[key] = value

    for _, value in _codex_overrides(args):
        merge(result, tomllib.loads(value))
    return result


def stub_codex_overrides(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """subprocess control を対象にする test で安定した Codex override argv を使う。"""
    import commons.runtime_codex_exec as exec_module
    import commons.runtime_codex_tui as tui_module

    override_args = [
        "--ask-for-approval",
        "on-request",
        "--model",
        "fake",
        "--config",
        'approvals_reviewer="auto_review"',
        "--config",
        'model_reasoning_effort="low"',
        "--sandbox",
        "workspace-write",
        "--no-daemon",
        "--config",
        "sandbox_workspace_write.exclude_slash_tmp=false",
    ]

    def fake_prepare(*_args: object, **_kwargs: object) -> list[str]:
        """Codex overrideを固定値で返す。"""
        return list(override_args)

    monkeypatch.setattr(exec_module, "prepare_codex_override_args", fake_prepare)
    monkeypatch.setattr(tui_module, "prepare_codex_override_args", fake_prepare)
    return override_args


def script_codex_calls(monkeypatch, responses, *, on_call=None, stderr=""):
    """CLI 応答を置換し、出力の bytes、回復・再開とログ保存は実処理する。"""
    import commons.runtime_codex_exec as exec_module

    calls = []
    replies = iter(responses)

    def run(argv, **kwargs):
        prompt = kwargs["stdin"].read()
        calls.append(
            {
                "argv": argv,
                "prompt": prompt,
                "cwd": kwargs["cwd"],
                "env": kwargs["env"],
                "timeout": kwargs.get("timeout"),
            }
        )
        if on_call is not None:
            on_call(len(calls), calls[-1])
        response = next(replies)
        if isinstance(response, BaseException):
            raise response
        # 試行ごとに stderr を変える場合だけ、共通値を上書きする。
        if len(response) == 4:
            returncode, stdout, output, call_stderr = response
        else:
            returncode, stdout, output = response
            call_stderr = stderr
        if callback := kwargs.get("process_started_callback"):
            callback()
        if isinstance(stdout, str):
            stdout = stdout.encode()
        if isinstance(call_stderr, str):
            call_stderr = call_stderr.encode()
        if sink := kwargs.get("stdout"):
            sink.write(stdout)
        if sink := kwargs.get("stderr"):
            sink.write(call_stderr)
        if callback := kwargs.get("stdout_line_callback"):
            for line in stdout.splitlines(keepends=True):
                callback(line)
        if output is not None:
            output_path = Path(codex_arg_value(argv, "--output-last-message"))
            if isinstance(output, bytes):
                output_path.write_bytes(output)
            else:
                output_path.write_text(output)
        return subprocess.CompletedProcess(argv, returncode, stdout, call_stderr)

    monkeypatch.setattr(exec_module, "run_codex_subprocess", run)
    return calls
