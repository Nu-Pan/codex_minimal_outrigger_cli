"""Windows toast の内容、transport、Codex callback 境界を検証する。

根拠: {{work-root}}/spec/app_spec/windows_toast_notification.md
"""

import base64
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

import pytest

import commons.runtime_windows_toast as runtime_windows_toast

_REAL_WINDOWS_TOAST_TRANSPORT = runtime_windows_toast._run_windows_toast_transport


@pytest.mark.parametrize(
    ("state", "state_text"),
    [
        ("completed", "完了"),
        ("failed", "エラー終了"),
        ("interrupted", "ユーザー中断完了"),
        ("cancelled", "起動取消（作業未完了）"),
    ],
)
def test_terminal_result_uses_only_short_required_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    state_text: str,
) -> None:
    """toast が command、repository、状態だけを一行の短い内容にする。"""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        runtime_windows_toast,
        "_run_windows_toast_transport",
        lambda title, message: calls.append((title, message)) or True,
    )
    repository = tmp_path / "secret-parent" / "repository\nname"

    runtime_windows_toast.notify_terminal_result(
        "feedback\treport",
        repository,
        state,
    )

    assert calls == [("cmoc feedback report", f"repository name — {state_text}")]
    rendered = "\n".join(calls[0])
    assert str(repository) not in rendered
    assert "secret-parent" not in rendered


def test_sensitive_repository_label_is_safe_in_all_notifications(
    tmp_path, monkeypatch, toast_clock
):
    """非対話・TUI の起動・応答・異常終了で同じ安全な識別子を使う。"""
    # リポジトリ名と callback 本文の両方に通知できない文字列を置く。
    calls = []
    monkeypatch.setattr(
        runtime_windows_toast,
        "_run_windows_toast_transport",
        lambda title, message: calls.append((title, message)) or True,
    )
    secret = "ghp_123456789012345678901234"
    root = tmp_path / f"project-{secret}"
    label = runtime_windows_toast.repository_label(root)
    assert label and label != runtime_windows_toast.repository_label(tmp_path / secret)
    assert secret not in label and str(tmp_path) not in label
    runtime_windows_toast.notify_terminal_result("doctor", root, "completed")
    callback = runtime_windows_toast.create_tui_notification_callback(
        "tui", root, "session"
    )
    assert callback is not None
    try:
        # callback 起動時点でも、元のリポジトリ名を引数に含めない。
        assert secret not in repr(callback.command)
        runtime_windows_toast.notify_terminal_result("tui", root, "initial_completed")
        payload = json.dumps(
            {
                "type": "agent-turn-complete",
                "thread-id": "session",
                "turn-id": "turn",
                "input-messages": ["private request"],
                "last-assistant-message": f"private answer {root}",
            }
        )
        runtime_windows_toast.main([*callback.command[-5:], payload])
        runtime_windows_toast.notify_terminal_result("tui", root, "failed")
    finally:
        callback.close()
    assert calls == [
        ("cmoc doctor", f"{label} — 完了"),
        ("cmoc tui", f"{label} — 初回処理完了"),
        ("cmoc tui", f"{label} — 応答完了"),
        ("cmoc tui", f"{label} — エラー終了"),
    ]


def test_transport_passes_notification_as_json_stdin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """通知文字列を shell/PowerShell code へ連結せず JSON data として渡す。"""
    calls: list[tuple[list[str], dict[str, object]]] = []
    monkeypatch.setattr(
        runtime_windows_toast,
        "_powershell_executable",
        lambda: Path("/windows/powershell.exe"),
    )

    def fake_run(
        args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        """PowerShell process の argv と stdin を記録する。"""
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(runtime_windows_toast.subprocess, "run", fake_run)
    title = "cmoc '; Write-Error injected"
    message = 'repo </text><text id="2">secret'

    # suite 全体の toast 隔離 fixture を越えて、実 transport の組み立てを検証する。
    assert _REAL_WINDOWS_TOAST_TRANSPORT(title, message) is True

    [(args, kwargs)] = calls
    assert args[:5] == [
        "/windows/powershell.exe",
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-EncodedCommand",
    ]
    assert title not in "\n".join(args)
    assert message not in "\n".join(args)
    encoded_script = args[5]
    script = base64.b64decode(encoded_script).decode("utf-16-le")
    assert title not in script
    assert message not in script
    assert "[Console]::In.ReadToEnd()" in script
    payload = kwargs["input"]
    assert isinstance(payload, bytes)
    assert json.loads(payload) == {"title": title, "message": message}
    assert kwargs["timeout"] == runtime_windows_toast._POWERSHELL_TIMEOUT_SEC
    assert kwargs["check"] is False
    assert "shell" not in kwargs


def test_notification_failure_does_not_escape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """transport の timeout を terminal result の失敗へ変換しない。"""
    calls: list[tuple[str, str]] = []

    def fail_transport(title: str, message: str) -> bool:
        """有限時間超過した transport を再現する。"""
        calls.append((title, message))
        raise subprocess.TimeoutExpired(["powershell.exe"], 5)

    monkeypatch.setattr(
        runtime_windows_toast,
        "_run_windows_toast_transport",
        fail_transport,
    )

    runtime_windows_toast.notify_terminal_result("doctor", tmp_path, "failed")
    assert calls == [("cmoc doctor", f"{tmp_path.name} — エラー終了")]


def test_completion_marker_disables_notification_initialization_and_transport(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """completion probe では callback state と transport を初期化しない。"""
    monkeypatch.setenv("_CMOC_COMPLETE", "")
    transport_checks: list[str] = []
    monkeypatch.setattr(
        runtime_windows_toast,
        "_powershell_executable",
        lambda: transport_checks.append("checked") or Path("powershell.exe"),
    )

    assert (
        runtime_windows_toast.create_tui_notification_callback(
            "doctor",
            tmp_path,
            "root-session",
        )
        is None
    )
    runtime_windows_toast.notify_terminal_result("doctor", tmp_path, "completed")
    assert _REAL_WINDOWS_TOAST_TRANSPORT("title", "message") is False
    assert transport_checks == []


def test_codex_callback_notifies_only_fixed_session_turn_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """固定した ID の turn だけを一度通知し、本文を通知へ渡さない。"""
    state_root = tmp_path / "callback-state"
    state_root.mkdir()
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        runtime_windows_toast,
        "_run_windows_toast_transport",
        lambda title, message: calls.append((title, message)) or True,
    )
    payload = json.dumps(
        {
            "type": "agent-turn-complete",
            "thread-id": "root-session",
            "turn-id": "turn-1",
            "input-messages": ["prompt secret"],
            "last-assistant-message": "assistant secret",
        }
    )
    arguments = [
        "codex-tui-callback",
        str(state_root),
        "decision assist",
        "repository",
        "root-session",
        payload,
    ]

    child_payload = json.loads(payload)
    child_payload["thread-id"] = "child-session"
    child_arguments = [*arguments[:5], json.dumps(child_payload)]
    assert runtime_windows_toast._run_codex_tui_callback(child_arguments) == 0
    assert calls == []

    # 同じ turn を受け取る二者で競合を作り、開始を揃えて重複排除を検証する。
    ready = Barrier(2)

    def notify_same_turn():
        ready.wait(timeout=5)
        return runtime_windows_toast._run_codex_tui_callback(arguments)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(notify_same_turn) for _ in range(2)]
        results = [future.result() for future in futures]

    assert results == [0, 0]
    assert calls == [("cmoc decision assist", "repository — 応答完了")]
    assert "prompt secret" not in repr(calls)
    assert "assistant secret" not in repr(calls)

    next_payload = json.loads(payload)
    next_payload["turn-id"] = "turn-2"
    assert (
        runtime_windows_toast._run_codex_tui_callback(
            [*arguments[:5], json.dumps(next_payload)]
        )
        == 0
    )
    assert calls[-1] == ("cmoc decision assist", "repository — 応答完了")
    assert len(calls) == 2

    # 切り替え先から callback が来ても、通知対象の ID は固定したままにする。
    switched = {**json.loads(payload), "thread-id": "new-root-session"}
    runtime_windows_toast.main([*arguments[:5], json.dumps(switched)])
    assert len(calls) == 2


def test_tui_callback_state_is_invocation_local(tmp_path: Path, toast_clock) -> None:
    """callback state を TUI invocation 終了時に永続化せず破棄する。"""
    callback = runtime_windows_toast.create_tui_notification_callback(
        "tui",
        tmp_path / "repository",
        "root-session",
    )

    assert callback is not None
    launcher = callback.command[:-5]
    assert launcher[0] == sys.executable
    assert Path(launcher[-1]) == Path(runtime_windows_toast.__file__).resolve()
    assert callback.command[-5] == "codex-tui-callback"
    state_root = Path(callback.command[-4])
    assert state_root.is_dir()
    assert callback.command[-3:] == ["tui", "repository", "root-session"]
    # 重複排除 state や別用途の active file は callback の活動と見なさない。
    (
        state_root / f"{runtime_windows_toast._TUI_CALLBACK_MARKER_PREFIX}turn.seen"
    ).touch()
    (state_root / "unrelated.active").touch()
    started_at = toast_clock.now
    callback.close()

    assert not state_root.exists()
    assert toast_clock.now - started_at == pytest.approx(
        runtime_windows_toast._TUI_CALLBACK_STARTUP_GRACE_SEC
    )
    closed_at = toast_clock.now
    callback.close()
    assert toast_clock.now == closed_at


def test_tui_callback_close_drains_running_callback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    toast_clock,
) -> None:
    """Codex process 終了後も実行中 callback の通知完了を待って cleanup する。"""
    callback = runtime_windows_toast.create_tui_notification_callback(
        "tui",
        tmp_path / "repository",
        "root-session",
    )
    assert callback is not None
    state_root = Path(callback.command[-4])
    payload = json.dumps(
        {
            "type": "agent-turn-complete",
            "thread-id": "root-session",
            "turn-id": "turn-1",
        }
    )
    arguments = [
        "codex-tui-callback",
        str(state_root),
        "tui",
        "repository",
        "root-session",
        payload,
    ]
    callback_started = Event()
    release_callback = Event()
    started_at = toast_clock.now
    finished_at = None
    advance = toast_clock.sleep

    def sleep_during_callback(seconds):
        nonlocal finished_at
        advance(seconds)
        # 最初の起動猶予を過ぎても、実行中 lease が cleanup を止めることを確かめる。
        if finished_at is None and toast_clock.now - started_at >= (
            2 * runtime_windows_toast._TUI_CALLBACK_STARTUP_GRACE_SEC
        ):
            assert state_root.is_dir()
            assert not callback_future.done()
            release_callback.set()
            assert callback_future.result(timeout=5) == 0
            finished_at = toast_clock.now

    monkeypatch.setattr(toast_clock, "sleep", sleep_during_callback)

    def block_notification(title: str, message: str) -> bool:
        """通知処理中の callback を再現する。"""
        del title, message
        callback_started.set()
        assert release_callback.wait(timeout=5)
        return True

    monkeypatch.setattr(
        runtime_windows_toast,
        "_run_windows_toast_transport",
        block_notification,
    )

    # drain は呼び出し元で進め、通知だけを別 thread にする。
    with ThreadPoolExecutor(max_workers=1) as executor:
        callback_future = executor.submit(
            runtime_windows_toast._run_codex_tui_callback,
            arguments,
        )
        try:
            assert callback_started.wait(timeout=2)
            callback.close()
            assert finished_at is not None
            grace = runtime_windows_toast._TUI_CALLBACK_STARTUP_GRACE_SEC
            poll = runtime_windows_toast._TUI_CALLBACK_DRAIN_POLL_SEC
            # 実 marker の削除を認識し、全 timeout ではなく完了後の猶予で戻る。
            quiet_period = toast_clock.now - finished_at
            assert grace - poll <= quiet_period <= grace + poll
            assert not state_root.exists()
        finally:
            # assertion failure でも executor の終了待ちより先に callback を解放する。
            release_callback.set()
            callback.close()


@pytest.mark.parametrize("callback_finishes", [True, False], ids=["finishes", "stuck"])
def test_tui_callback_drain_handles_late_start_with_finite_wait(
    monkeypatch: pytest.MonkeyPatch, toast_clock, callback_finishes
) -> None:
    """遅れて始まる callback の完了後に猶予を置き、停止しても期限で戻る。"""
    # 実 marker の生成・削除と drain の結合は上の並行ケースに残す。
    # ここでは活動状態の検査を置換し、仮想時間の各 poll での実 file I/O を省く。
    grace = runtime_windows_toast._TUI_CALLBACK_STARTUP_GRACE_SEC
    poll = runtime_windows_toast._TUI_CALLBACK_DRAIN_POLL_SEC
    timeout = runtime_windows_toast._TUI_CALLBACK_DRAIN_TIMEOUT_SEC
    started_at = toast_clock.now
    activity = []

    def callback_is_active(_state_root):
        elapsed = toast_clock.now - started_at
        active = elapsed >= grace / 2 and (not callback_finishes or elapsed < 2 * grace)
        activity.append(active)
        return active

    monkeypatch.setattr(
        runtime_windows_toast, "_has_active_tui_callback", callback_is_active
    )
    runtime_windows_toast._wait_for_tui_callback_drain(Path("callback-state"))
    assert True in activity
    elapsed = toast_clock.now - started_at
    if callback_finishes:
        quiet_period = elapsed - 2 * grace
        assert grace - poll <= quiet_period <= grace + poll
        assert elapsed < timeout
    else:
        assert elapsed == pytest.approx(timeout)


@pytest.mark.parametrize(
    ("state_kind", "expected_active"),
    [("missing", False), ("file", False), ("unreadable", True)],
    ids=["missing", "file", "unreadable"],
)
def test_tui_callback_activity_handles_unavailable_state(
    tmp_path, monkeypatch, state_kind, expected_active
):
    """消失した state は活動なしとし、走査不能な state は活動中と見なす。"""
    # poll・猶予・期限は late-start/stuck、実 marker と cleanup は並行ケースで検証する。
    # ここでは state の分類だけを検証し、各 poll で同じ file I/O を繰り返さない。
    state_root = tmp_path / "callback-state"
    with monkeypatch.context() as patch:
        if state_kind == "file":
            state_root.touch()
        elif state_kind == "unreadable":
            state_root.mkdir()

            def deny_scan(_path):
                raise PermissionError("callback state is unreadable")

            patch.setattr(runtime_windows_toast.os, "scandir", deny_scan)
        active = runtime_windows_toast._has_active_tui_callback(state_root)
    assert active is expected_active


def test_tui_callback_commands_run_as_standalone_scripts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    toast_clock,
) -> None:
    """stdin/argv の standalone 境界と process 間の重複排除を検証する。"""
    callback = runtime_windows_toast.create_tui_notification_callback(
        "decision assist",
        tmp_path / "repository",
        "root-session",
    )
    assert callback is not None
    turn_payload = json.dumps(
        {
            "type": "agent-turn-complete",
            "thread-id": "root-session",
            "turn-id": "turn-1",
        }
    )
    state_root = Path(callback.command[-4])
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    recorded_toast = tmp_path / "toast.jsonl"
    # 一行の ASCII JSON の記録には shell builtin だけを使い、Python を起動しない。
    powershell = bin_dir / "powershell.exe"
    powershell.write_text(
        "#!/bin/sh\n"
        "IFS= read -r payload\n"
        'printf \'%s\\n\' "$payload" >> "$CMOC_TEST_TOAST_LOG"\n',
        encoding="utf-8",
    )
    powershell.chmod(0o755)
    environment = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "CMOC_TEST_TOAST_LOG": str(recorded_toast),
        "PYTHONPATH": str(bin_dir),
    }
    # 標準ライブラリだけの helper に、site 初期化や外部 package の準備は不要。
    # 起動時に site を読み込む回帰は、二つの既存 process の stderr で検出する。
    (bin_dir / "sitecustomize.py").write_text(
        "raise RuntimeError('notification helper initialized site')\n",
        encoding="utf-8",
    )

    try:
        result = subprocess.run(
            [*callback.command, turn_payload],
            env=environment,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0
        assert result.stdout == ""
        assert result.stderr == ""

        # 子 process が残した state を親の実入口から読み、再起動なしで重複を確かめる。
        duplicate_notifications: list[tuple[str, str]] = []
        monkeypatch.setattr(
            runtime_windows_toast,
            "_run_windows_toast_transport",
            lambda title, message: (
                duplicate_notifications.append((title, message)) or True
            ),
        )
        assert runtime_windows_toast.main([*callback.command[-5:], turn_payload]) == 0
        assert duplicate_notifications == []
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == ""
        assert len(list(state_root.glob("*.seen"))) == 1
        assert [
            json.loads(line) for line in recorded_toast.read_text().splitlines()
        ] == [
            {
                "title": "cmoc decision assist",
                "message": "repository — 応答完了",
            }
        ]
    finally:
        callback.close()


@pytest.mark.parametrize(
    "payload", ["{", "[]", '{"type":"other"}', '{"type":"agent-turn-complete"}']
)
def test_tui_callback_malformed_payload_is_nonfatal(tmp_path, capsys, payload):
    state_root = tmp_path / "callback-state"
    state_root.mkdir()
    assert (
        runtime_windows_toast.main(
            [
                "codex-tui-callback",
                str(state_root),
                "tui",
                "repository",
                "root-session",
                payload,
            ]
        )
        == 0
    )
    assert not list(state_root.iterdir())
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""
