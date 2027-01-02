"""最外側の実行ごとに Codex CLI の新版を調べ、端末だけに案内する。"""

import json
import os
import re
import selectors
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from time import monotonic

_LOOKUP_TIMEOUT = 3.0
_WRITE_TIMEOUT = 0.05
_RELEASE_URL = "https://api.github.com/repos/openai/codex/releases/latest"
_MAX_RESPONSE = 1024 * 1024


def _version(value: str) -> tuple[int, ...] | None:
    # 公式 CLI と同じく安定版の数値 3 要素を比較し、ソースビルドは除外する。
    # https://github.com/openai/codex/blob/cc8ab2ea5654c15673ca3095fee461c88429a0c3/codex-rs/tui/src/update_versions.rs#L1-L20
    # https://github.com/openai/codex/blob/cc8ab2ea5654c15673ca3095fee461c88429a0c3/codex-rs/tui/src/update_versions.rs#L63-L70
    if not re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,20}){2}", value):
        return None
    parts = tuple(map(int, value.split(".")))
    if not 0 < max(parts) < 2**64 or ".".join(map(str, parts)) != value:
        return None
    return parts


def _release_version(data: bytes) -> str | None:
    # WSL で使える公式 Linux 配布物がある公開済みリリースに限る。
    # https://github.com/openai/codex/blob/cc8ab2ea5654c15673ca3095fee461c88429a0c3/codex-rs/tui/src/updates.rs#L113-L116
    # https://github.com/openai/codex/blob/cc8ab2ea5654c15673ca3095fee461c88429a0c3/.github/workflows/rust-release.yml#L126-L145
    release = json.loads(data)
    tag = release.get("tag_name")
    if (
        release.get("draft") is not False
        or release.get("prerelease") is not False
        or not isinstance(tag, str)
        or not tag.startswith("rust-v")
    ):
        return None
    name = f"codex-{os.uname().machine}-unknown-linux-musl.tar.gz"
    if any(
        asset.get("name") == name and asset.get("state") == "uploaded"
        for asset in release["assets"]
    ):
        return tag.removeprefix("rust-v")
    return None


def _write_notice(message: str) -> None:
    # 端末や pipe が詰まっても打ち切れるよう、stderr の設定を変えずに子から書く。
    if sys.stderr is None:
        return
    subprocess.run(
        ["/usr/bin/printf", "%s\n", message],
        stdin=subprocess.DEVNULL,
        stdout=sys.stderr,
        stderr=subprocess.DEVNULL,
        timeout=_WRITE_TIMEOUT,
        check=True,
    )


def _read_lookup_output(process: subprocess.Popen[bytes], deadline: float) -> bytes:
    # stdout の EOF と起動元の終了はどちらが先でもよい。停止対象の間は回収しない。
    assert process.stdout is not None
    output = bytearray()
    with selectors.PollSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        pidfd = os.pidfd_open(process.pid)
        try:
            selector.register(pidfd, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - monotonic()
                if remaining <= 0 or not (ready := selector.select(remaining)):
                    raise TimeoutError
                for key, _ in ready:
                    if key.fd == pidfd:
                        selector.unregister(pidfd)
                    elif chunk := os.read(key.fd, 65536):
                        # 版の照会でも、壊れた応答を無制限に蓄積しない。
                        output.extend(chunk)
                        if len(output) > _MAX_RESPONSE:
                            raise ValueError
                    else:
                        selector.unregister(key.fd)
        finally:
            os.close(pidfd)
    return bytes(output)


class CodexUpdate:
    """一度の取得結果を、端末の貸し出しと終了処理に同期して表示する。"""

    def __init__(self) -> None:
        # 本命処理と共有するのは表示権と停止対象だけ。通信中は lock を取らない。
        self._lock = threading.Lock()
        self._closed = False
        self._busy = False
        self._pending: str | None = None
        self._process: subprocess.Popen[bytes] | None = None

    def start(self, cmoc_process_cwd: Path) -> None:
        """実行 ID を表示した直後に、doctor の検査から独立して取得を始める。"""
        # worker を起動できなくてもコマンドの開始を妨げない。
        if "_CMOC_COMPLETE" in os.environ:
            return
        with suppress(Exception):
            deadline = monotonic() + _LOOKUP_TIMEOUT
            threading.Thread(
                target=self._check, args=(cmoc_process_cwd, deadline), daemon=True
            ).start()

    def _stop_lookup(self) -> None:
        # lock 内で停止対象を一度だけ取り出し、回収前に専用 group を止める。
        # 版の照会を引き継いだ子が stdout を保持したまま残る場合もある。
        process, self._process = self._process, None
        if process is None:
            return
        try:
            os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            os.killpg(process.pid, signal.SIGKILL)
        except ChildProcessError:
            # 未回収の子だと確認できなければ、再利用され得る ID には送らない。
            return
        except OSError:
            with suppress(OSError):
                process.kill()

    def _read(
        self, argv: list[str], root: Path, env: dict[str, str], deadline: float
    ) -> bytes:
        # 起動待ちを本命の処理に持ち込まない。起動中に終了した場合も子を回収する。
        with self._lock:
            if self._closed or monotonic() >= deadline:
                raise TimeoutError
        with subprocess.Popen(
            argv,
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as process:
            output = None
            try:
                with self._lock:
                    self._process = process
                    if self._closed:
                        raise TimeoutError
                output = _read_lookup_output(process, deadline)
            finally:
                # stop() から外してから Popen.__exit__ で回収し、PGID の再利用を防ぐ。
                with self._lock:
                    if output is None:
                        self._stop_lookup()
                    else:
                        self._process = None
        if process.returncode:
            raise OSError
        return output

    def _check(self, cmoc_process_cwd: Path, deadline: float) -> None:
        # 配布情報の取得専用 process では cmoc の依存を読み込まない。
        try:
            from .runtime_codex_profile import codex_version_command

            argv, env = codex_version_command("codex", cmoc_process_cwd)
            output = self._read(argv, cmoc_process_cwd, env, deadline)
            match = re.fullmatch(r"codex(?:-cli)? (\S+)", output.decode().strip())
            if not match or not (current := _version(match[1])):
                return

            # 保存済み情報に依存せず、対話・非対話とも今回の配布状況を調べる。
            data = self._read(
                [sys.executable, "-I", "-S", __file__], cmoc_process_cwd, env, deadline
            )
            latest = _release_version(data)
            if not latest or not (version := _version(latest)) or version <= current:
                return
            with self._lock:
                if not self._closed and monotonic() < deadline:
                    self._pending = (
                        f"Codex CLI {match[1]} → {latest} に更新できます（任意）。"
                    )
                    self._show()
        except Exception:
            # 取得失敗は本命処理の警告・回復・記録に含めない。
            return

    def _show(self) -> None:
        # lock 内で一度だけ消費する。表示失敗でも再送しない。
        if self._pending and not self._busy:
            message, self._pending = self._pending, None
            with suppress(Exception):
                _write_notice(message)

    @contextmanager
    def defer(self) -> Iterator[None]:
        """入力エディタや対話が端末を返したら、期限内に判明した新版を案内する。"""
        # 取得の期限は保留中の案内に適用しない。
        with self._lock:
            self._busy = True
        try:
            yield
        finally:
            with self._lock:
                self._busy = False
                self._show()

    def stop(self) -> None:
        """報告処理を始める前に通知を閉じ、未着の応答を待たずに破棄する。"""
        # 先に表示を禁止してから、通信中の子があれば打ち切る。
        with self._lock:
            self._closed = True
            self._pending = None
            self._stop_lookup()


if __name__ == "__main__":
    # 取得だけを隔離する。応答の解析と表示可否の判断は親で行う。
    from urllib.request import urlopen

    with urlopen(_RELEASE_URL, timeout=_LOOKUP_TIMEOUT) as response:
        body = response.read(_MAX_RESPONSE + 1)
        if response.status == 200 and len(body) <= _MAX_RESPONSE:
            sys.stdout.buffer.write(body)
