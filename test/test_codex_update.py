"""Codex CLI の更新確認と端末表示 [SPC-000655] の期限・失敗・並列実行を検査する。"""

import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from unittest.mock import Mock

import pytest
import typer
from _codex_support import (
    codex_override_config,
    codex_parameter,
    script_codex_calls,
    setup_codex_home,
)
from _command_support import write_python_executable

import commons.runtime_cli as cli
import commons.runtime_codex_update as updates
from commons.runtime_codex_exec import run_codex_exec
from config.cmoc_config import CmocConfig


@pytest.mark.parametrize(
    ("current", "latest", "newer"),
    [
        ("1.9.0", "1.10.0", True),
        ("2.1.9", "2.1.10", True),
        ("1.10.0", "1.10.0", False),
        ("1.10.0", "1.9.0", False),
        ("0.0.0", "1.0.0", False),
        ("unknown", "2.0.0", False),
        ("1.0.0", "2.0.0-beta.1", False),
        ("1.0.0", "2.0.0\n別の案内", False),
        ("1.0.0", "2.0", False),
    ],
)
def test_only_newer_distribution_is_announced_after_id(
    cli_terminal_directory,
    tmp_path,
    monkeypatch,
    capsys,
    fake_codex_update,
    current,
    latest,
    newer,
):
    home = setup_codex_home(tmp_path, monkeypatch)
    fake = fake_codex_update
    fake.current, fake.latest = current, latest

    def body():
        fake.pending.pop()()
        assert bool(fake.writes) is newer

    cli.run_cli_subcommand(body, doctor_preprocess=False)
    out, err = capsys.readouterr()
    assert "実行 ID" in err.splitlines()[0]
    assert "更新" not in out and "任意" not in out
    assert err.count("更新できます") == int(newer)
    if newer:
        assert f"Codex CLI {current} → {latest} に更新できます（任意）" in err
    assert not list(home.iterdir())
    assert [argv[-1] for argv in fake.calls if argv[0] == "codex"] == ["--version"]
    assert codex_override_config(fake.calls[0])["check_for_update_on_startup"] is False


@pytest.mark.parametrize("phase", ["timeout", "closed", "write", "same"])
@pytest.mark.parametrize("outcome", ["success", "interruption", "error"])
def test_failed_and_late_updates_never_change_outcome(
    cli_terminal_directory,
    tmp_path,
    monkeypatch,
    capsys,
    fake_codex_update,
    phase,
    outcome,
):
    setup_codex_home(tmp_path, monkeypatch)
    fake = fake_codex_update
    write = Mock(side_effect=BrokenPipeError())
    if phase == "write":
        monkeypatch.setattr(updates, "_write_notice", write)
    if phase == "same":
        fake.latest = fake.current

    def body():
        if phase == "timeout":
            fake.now += 60
        if phase != "closed":
            fake.pending.pop()()
        if outcome == "interruption":
            cli.mark_current_subcommand_interrupted()
        return 17 if outcome == "error" else 0

    if outcome == "error":
        with pytest.raises(typer.Exit) as exit_info:
            cli.run_cli_subcommand(body, doctor_preprocess=False)
        assert exit_info.value.exit_code == 17
    else:
        cli.run_cli_subcommand(body, doctor_preprocess=False)
    if phase == "closed":
        fake.pending.pop()()
    out, err = capsys.readouterr()
    assert "更新" not in out + err and "warning:" not in out + err
    assert write.call_count == int(phase == "write")
    heading = {"success": "完了", "interruption": "中断完了", "error": "失敗"}[outcome]
    assert f"# {heading}: cmoc body" in (err if outcome == "error" else out)


def test_parallel_calls_share_one_check(
    committed_repository,
    tmp_path,
    monkeypatch,
    fake_codex_update,
    capsys,
    feedback_without_transport,
):
    root = committed_repository
    monkeypatch.chdir(root)
    setup_codex_home(tmp_path, monkeypatch)
    gate = threading.Barrier(
        2, action=lambda: fake_codex_update.pending.pop()(), timeout=5
    )
    calls = script_codex_calls(
        monkeypatch,
        [(0, '{"type":"turn.completed"}\n', "done")] * 2,
        on_call=lambda *_: gate.wait(),
    )

    def body():
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(
                    copy_context().run,
                    run_codex_exec,
                    codex_parameter(agent_call_cwd=root),
                    root=root,
                    config=CmocConfig(),
                )
                for _ in range(2)
            ]
            assert all(job.result().output_text == "done" for job in jobs)

    cli.run_cli_subcommand(body, doctor_preprocess=False)
    assert len(calls) == 2 and not fake_codex_update.pending
    assert len(fake_codex_update.calls) == 2
    assert capsys.readouterr().err.count("Codex CLI 1.9.0") == 1


@pytest.mark.parametrize(
    "response", ["valid", "unavailable", "invalid", "hang", "at_limit", "oversize"]
)
def test_isolated_lookup_and_terminal_writer(
    cli_terminal_directory,
    tmp_path,
    monkeypatch,
    capfd,
    isolated_codex_update,
    response,
):
    # 実 thread と子 process を通し、配布元への接続だけをローカル応答に置換する。
    setup_codex_home(tmp_path, monkeypatch)
    # 末尾の改行も含めて上限ちょうどと 1 byte 超過を試す。
    width = {"at_limit": updates._MAX_RESPONSE - 1, "oversize": updates._MAX_RESPONSE}
    write_python_executable(
        tmp_path / "codex",
        [
            "import sys",
            "assert sys.argv[-1] == '--version' and not sys.stdin.read()",
            f"print('codex-cli 1.9.0'.ljust({width.get(response, 0)}))",
            "print('private diagnostic', file=sys.stderr)",
        ],
    )
    monkeypatch.setenv("PATH", str(tmp_path))
    asset = f"codex-{os.uname().machine}-unknown-linux-musl.tar.gz"
    release = {
        "tag_name": "rust-v1.10.0",
        "draft": False,
        "prerelease": False,
        "assets": [{"name": asset, "state": "uploaded"}]
        if response != "unavailable"
        else [],
    }
    answer = "{" if response == "invalid" else json.dumps(release)
    helper = tmp_path / "release.py"
    ready = tmp_path / "ready"
    helper.write_text(
        f"""import io, pathlib, runpy, time, urllib.request
def fetch(url, *, timeout):
    assert url == 'https://api.github.com/repos/openai/codex/releases/latest'
    assert 0 < timeout <= 3
    pathlib.Path({str(ready)!r}).touch()
    if {response == "hang"}:
        time.sleep(30)
    stream = io.BytesIO({answer.encode()!r})
    stream.status = 200
    return stream
urllib.request.urlopen = fetch
runpy.run_path({updates.__file__!r}, run_name="__main__")
"""
    )
    monkeypatch.setattr(updates, "__file__", str(helper))
    monkeypatch.setattr(updates.CodexUpdate, "start", isolated_codex_update)
    finished = threading.Event()
    check = updates.CodexUpdate._check

    def checked(*args):
        try:
            check(*args)
        finally:
            finished.set()

    monkeypatch.setattr(updates.CodexUpdate, "_check", checked)

    def body():
        # 無応答でも本命を開始でき、終了時には応答を待たずに回収できる。
        if response == "hang":
            for _ in range(200):
                if ready.exists() or finished.wait(0.01):
                    break
            assert ready.exists() and not finished.is_set()
        else:
            assert finished.wait(5)

    cli.run_cli_subcommand(body, doctor_preprocess=False)
    assert finished.wait(1)
    assert ready.exists() == (response != "oversize")
    out, err = capfd.readouterr()
    assert "private diagnostic" not in out + err and "Codex CLI" not in out
    assert err.count("Codex CLI 1.9.0 → 1.10.0") == int(
        response in ("valid", "at_limit")
    )


@pytest.mark.parametrize("scenario", ["stop", "leader_exited", "stdout_closed"])
def test_unresponsive_version_lookup_stops_process_group(
    tmp_path, monkeypatch, scenario
):
    # 起動元と出力を引き継ぐ子が残る場合に加え、終了と EOF の片方だけも再現する。
    setup_codex_home(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", str(tmp_path))
    write_python_executable(
        tmp_path / "codex",
        [
            "import os, pathlib, sys, time",
            "assert sys.argv[-1] == '--version'",
            f"if {scenario == 'stdout_closed'}:",
            "    os.close(1)",
            "elif os.fork():",
            f"    if {scenario == 'stop'}: os.wait()",
            "    os._exit(0)",
            "pathlib.Path('pid').write_text(str(os.getpid()))",
            "os.rename('pid', 'ready')",
            "time.sleep(30)",
        ],
    )
    ready = tmp_path / "ready"
    update = updates.CodexUpdate()
    deadline = time.monotonic() + (5 if scenario == "stop" else 0.5)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(update._check, tmp_path, deadline)
        while not ready.exists() and not worker.done() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists()
        child = os.pidfd_open(int(ready.read_text()))
        try:
            # 親だけの停止では、stdout を保持した子が生き残る。
            if scenario == "stop":
                update.stop()
            assert select.select([child], [], [], 2)[0]
            worker.result(timeout=1)
        finally:
            try:
                signal.pidfd_send_signal(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                os.close(child)


def test_stop_skips_lookup_when_leader_is_no_longer_our_child(monkeypatch):
    # PID が既に再利用可能な場合、group にも個別の PID にも送らない。
    update = updates.CodexUpdate()
    process = Mock()
    update._process = process
    monkeypatch.setattr(os, "waitid", Mock(side_effect=ChildProcessError))
    kill_group = Mock()
    monkeypatch.setattr(os, "killpg", kill_group)

    update.stop()

    kill_group.assert_not_called()
    process.kill.assert_not_called()


def test_stalled_stderr_writer_times_out(monkeypatch):
    # 読み手のいない満杯の pipe で、時間切れ後に書き込みが残らないことを確認する。
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as source, os.fdopen(writer, "w") as sink:
        os.set_blocking(writer, False)
        with pytest.raises(BlockingIOError):
            while True:
                os.write(writer, b"." * 4096)
        os.set_blocking(writer, True)
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stderr", sink)
            with pytest.raises(subprocess.TimeoutExpired):
                updates._write_notice("更新案内")
        sink.close()
        assert source.read().strip(b".") == b""
