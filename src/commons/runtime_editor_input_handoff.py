"""prompt editor input handoff の一時 target と IPC 境界。"""

import json
import os
import secrets
import socket
import stat
import threading
from pathlib import Path
from typing import BinaryIO

from reference.mcp.editor_input_handoff.guide import build_editor_input_handoff_guide

from .runtime_editor_input_handoff_protocol import (
    EDITOR_INPUT_HANDOFF_AUTHENTICATED_TIMEOUT_SECONDS,
    EDITOR_INPUT_HANDOFF_HOST,
    EDITOR_INPUT_HANDOFF_PROTOCOL_VERSION,
    EDITOR_INPUT_HANDOFF_TOKEN_BYTES,
    EDITOR_INPUT_HANDOFF_UNAUTHENTICATED_TIMEOUT_SECONDS,
    authenticate_editor_input_handoff_server,
    build_editor_input_handoff_target_id,
    read_handoff_message,
    remove_editor_input_handoff_target_route,
)
from .runtime_errors import CmocError
from .runtime_logging import current_execution_id, current_subcommand_logger
from .runtime_paths import editor_input_log_dir


def validate_editor_input_file(root: Path, path: Path) -> None:
    """対象を所定 editor input directory 内の regular non-symlink file に限る。"""
    expected_dir = editor_input_log_dir(root)
    try:
        resolved_dir = expected_dir.resolve(strict=True)
        mode = path.lstat().st_mode
        # leaf の symlink は後段の regular 判定で拒否し、親だけを追加検査する。
        current = path.parent.absolute()
        while True:
            if stat.S_ISLNK(current.lstat().st_mode):
                raise _invalid_editor_input_file(
                    path,
                    "path uses a symlink component",
                )
            if current == current.parent:
                break
            current = current.parent
    except (OSError, RuntimeError) as exc:
        raise _invalid_editor_input_file(path, "path is not readable") from exc
    if not stat.S_ISREG(mode):
        raise _invalid_editor_input_file(path, "path is not a regular file")
    try:
        resolved_path = path.resolve(strict=True)
        resolved_path.relative_to(resolved_dir)
    except (OSError, RuntimeError, ValueError) as exc:
        raise _invalid_editor_input_file(
            path,
            f"path is outside editor input directory: {expected_dir}",
        ) from exc


def _invalid_editor_input_file(path: Path, reason: str) -> CmocError:
    """不正な editor input file 用の利用者向けエラーを構築する。"""
    return CmocError(
        "editor input file を読み取れません。",
        ["復旧用に残った editor input file を確認してから再実行してください。"],
        f"path: {path}\nreason: {reason}",
    )


def _accepted() -> dict[str, object]:
    """content を含まない handoff 成功結果を返す。"""
    return {"status": "accepted"}


def _rejected(code: str, message: str, retryable: bool) -> dict[str, object]:
    """content を含まない handoff 失敗結果を返す。"""
    return {
        "status": "rejected",
        "code": code,
        "message": message,
        "retryable": retryable,
    }


class EditorInputHandoffTarget:
    """登録中はガイドを公開し、editor 待機中だけ本文の上書きを受け付ける。"""

    def __init__(self, repository: Path, input_path: Path) -> None:
        """target identity と一時 transport state を初期化する。"""
        # ガイドの作成に成功するまでは、同名の既存ファイルを削除対象にしない。
        self.repository = repository.resolve()
        self.input_path = input_path
        self.handoff_guide_path = input_path.with_suffix(".guide.md")
        self._guide_bytes: bytes | None = None
        self._guide_file: BinaryIO | None = None
        self._handoff_guide_directory_fd: int | None = None
        self._token = secrets.token_bytes(EDITOR_INPUT_HANDOFF_TOKEN_BYTES)
        self._target_id: str | None = None
        self.execution_id: str | None = None
        self._state_lock = threading.Lock()
        self._listener: socket.socket | None = None
        self._server_thread: threading.Thread | None = None
        self._current_connection: socket.socket | None = None
        self._current_submission_accepted = False
        self._waiting_for_editor = False
        self._closed = False

    @property
    def target_id(self) -> str:
        """active target の共通 ID を返す。"""
        if self._target_id is None:
            raise RuntimeError("editor input handoff target is not active")
        return self._target_id

    def start(self, complete_prompt_skeleton: str) -> None:
        """editor の起動前に target を登録し、ガイドを取得可能にする。"""
        # 本文を検証し、ガイドの作成を済ませてから target ID を発行する。
        validate_editor_input_file(self.repository, self.input_path)
        self._create_handoff_guide(complete_prompt_skeleton)

        # Codex CLI 0.151.0 の ProxyRouted sandbox は AF_INET を許可し、
        # AF_UNIX socket の生成を拒否する。
        # https://github.com/openai/codex/blob/78c290807ce710180111df227df3b7a4fe845452/codex-rs/linux-sandbox/src/landlock.rs#L170-L248
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind((EDITOR_INPUT_HANDOFF_HOST, 0))
            listener.listen()
            listener.settimeout(0.1)
            bound_address = listener.getsockname()
            assert isinstance(bound_address, tuple)
            port = bound_address[1]
            assert isinstance(port, int)
            execution_id = current_execution_id(self.repository)
            target_id = build_editor_input_handoff_target_id(
                self.repository,
                port,
                self._token,
                execution_id=execution_id,
            )
        except BaseException:
            listener.close()
            raise
        with self._state_lock:
            self._listener = listener
            self._target_id = target_id
            self.execution_id = execution_id
        logger = current_subcommand_logger()
        if logger is not None:
            logger.event(
                "editor_input_handoff_target_registered",
                target_id=target_id,
                target_execution_id=self.execution_id,
                input_path=str(self.input_path.resolve()),
                guide_path=str(self.handoff_guide_path.resolve()),
            )
        self._server_thread = threading.Thread(
            target=self._serve,
            name=f"cmoc-editor-input-loopback-{port}",
            daemon=True,
        )
        self._server_thread.start()

    def begin_editor_wait(self) -> None:
        """editor の起動成功後、待機終了時の close まで本文の上書きを許可する。"""
        # 受付の判断と停止を同じ lock で直列化する。
        with self._state_lock:
            if self._closed or self._target_id is None:
                raise RuntimeError("editor input handoff target is not active")
            self._waiting_for_editor = True

    def close(self) -> None:
        """新規受付を止め、受付済み submission 完了後に target を無効化する。"""
        # 受付済みの取得・上書きだけを最後まで処理する。
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self._waiting_for_editor = False
            listener = self._listener
            pending_connection = (
                self._current_connection
                if not self._current_submission_accepted
                else None
            )
        if listener is not None:
            # close だけでは別 thread の accept が timeout まで残るため、先に解除する。
            try:
                listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                # shutdown 不可の listener は既存の accept timeout で回収する。
                pass
            listener.close()
        if pending_connection is not None:
            try:
                pending_connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        # 登録中に中断された場合は未起動の thread を join しない。
        if self._server_thread is not None and self._server_thread.ident is not None:
            self._server_thread.join()
        # route の削除に失敗しても、独立したガイドとその directory fd は回収する。
        try:
            if self._target_id is not None:
                remove_editor_input_handoff_target_route(
                    self.repository, self._target_id
                )
        finally:
            self._remove_handoff_guide()

    def _serve(self) -> None:
        """submission を一接続ずつ処理して同一 target の上書きを直列化する。"""
        assert self._listener is not None
        while True:
            with self._state_lock:
                if self._closed:
                    return
            try:
                connection, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self._state_lock:
                if self._closed:
                    connection.close()
                    return
                self._current_connection = connection
                self._current_submission_accepted = False
            try:
                with connection:
                    if not authenticate_editor_input_handoff_server(
                        connection,
                        self._token,
                        EDITOR_INPUT_HANDOFF_UNAUTHENTICATED_TIMEOUT_SECONDS,
                    ):
                        continue
                    result = self._handle_connection(
                        connection,
                        EDITOR_INPUT_HANDOFF_AUTHENTICATED_TIMEOUT_SECONDS,
                    )
                    connection.settimeout(
                        EDITOR_INPUT_HANDOFF_AUTHENTICATED_TIMEOUT_SECONDS
                    )
                    connection.sendall(
                        json.dumps(
                            result,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ).encode("utf-8")
                        + b"\n"
                    )
            except OSError:
                pass
            finally:
                with self._state_lock:
                    self._current_connection = None
                    self._current_submission_accepted = False

    def _handle_connection(
        self,
        connection: socket.socket,
        timeout_seconds: float,
    ) -> dict[str, object]:
        """一つの IPC request を検証し、active target へ適用する。"""
        # frame の読み取りと absolute deadline は応答側と同じ経路で扱う。
        try:
            request = read_handoff_message(connection, timeout_seconds, max_bytes=None)
        except OSError:
            return _rejected("protocol_mismatch", "invalid handoff request", False)
        if request is None:
            return _rejected("protocol_mismatch", "invalid handoff request", False)
        if request.get("protocol") != EDITOR_INPUT_HANDOFF_PROTOCOL_VERSION:
            return _rejected("protocol_mismatch", "handoff protocol mismatch", False)
        if request.get("repository") != str(self.repository):
            return _rejected(
                "repository_mismatch",
                "target belongs to a different repository",
                False,
            )
        payload = request.get("payload")
        # agent-facing schema は MCP が検査済み。取得と上書きの IPC 形状だけを検査する。
        if (
            not isinstance(payload, dict)
            or payload.keys() not in ({"target_id"}, {"target_id", "content"})
            or not isinstance(payload["target_id"], str)
            or ("content" in payload and not isinstance(payload["content"], str))
        ):
            return _rejected("invalid_input", "invalid handoff body request", False)
        if payload["target_id"] != self.target_id:
            return _rejected("target_unavailable", "target is not active", False)
        # 登録だけで利用できるのはガイド取得に限る。起動前の上書きは保留しない。
        with self._state_lock:
            if self._closed:
                return _rejected("target_unavailable", "target is not active", False)
            if "content" in payload and not self._waiting_for_editor:
                return _rejected("target_unavailable", "editor is not waiting", False)
            self._current_submission_accepted = True
        if "content" not in payload:
            return self._guide_result()
        content = payload["content"]
        assert isinstance(content, str)
        try:
            self._overwrite(content)
        except CmocError, OSError, UnicodeError:
            return _rejected("write_failed", "editor input overwrite failed", False)
        return _accepted()

    def _create_handoff_guide(self, complete_prompt_skeleton: str) -> None:
        """作成したガイドと親ディレクトリを、登録失敗時も回収できるよう保持する。"""
        # 文面は受信先の雛形だけから生成し、そのまま取得時の照合にも使う。
        guide_bytes = build_editor_input_handoff_guide(complete_prompt_skeleton).encode(
            "utf-8"
        )
        try:
            # 作成と削除に同じ親を使い、ガイドも開いたままにして inode の再利用を防ぐ。
            directory_fd = os.open(
                self.handoff_guide_path.parent,
                getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW,
            )
            self._handoff_guide_directory_fd = directory_fd
            # 通常の open("xb") と同じ作成モードに umask を適用する。
            self._guide_file = open(
                self.handoff_guide_path.name,
                "xb",
                opener=lambda name, flags: os.open(
                    name, flags, 0o666, dir_fd=directory_fd
                ),
            )
            self._guide_file.write(guide_bytes)
            self._guide_file.flush()
            self._guide_bytes = guide_bytes
        except OSError as exc:
            raise CmocError(
                "handoff ガイドを作成できませんでした。",
                ["保存先の権限と同名ファイルの有無を確認して再実行してください。"],
                f"path: {self.handoff_guide_path}\nreason: {exc}",
            ) from exc

    def _guide_result(self) -> dict[str, object]:
        """登録時のガイドと一致する文面だけを返し、差し替えられた本文を公開しない。"""
        # 末尾の追記も検出しつつ、差し替え後のファイルを無制限に読み込まない。
        expected = self._guide_bytes
        assert expected is not None
        try:
            validate_editor_input_file(self.repository, self.handoff_guide_path)
            with self.handoff_guide_path.open("rb") as guide:
                data = guide.read(len(expected) + 1)
        except CmocError, OSError:
            data = None
        if data != expected:
            return {"status": "error", "message": "handoff guide is unavailable"}
        return {"status": "ok", "guide_text": expected.decode("utf-8")}

    def _overwrite(self, content: str) -> None:
        """target を再検証し、同じ regular file 全体を UTF-8 content で置換する。"""
        content_bytes = content.encode("utf-8")
        validate_editor_input_file(self.repository, self.input_path)
        flags = (
            os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
        descriptor = os.open(self.input_path, flags)
        try:
            # 切り詰める前に、開いた本文自体がガイドの別名でないことを確認する。
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise OSError("editor input target is not a regular file")
            assert self._guide_file is not None
            if os.path.samestat(opened, os.fstat(self._guide_file.fileno())):
                raise OSError("editor input target is the handoff guide")
            os.ftruncate(descriptor, 0)
            remaining = memoryview(content_bytes)
            while remaining:
                written = os.write(descriptor, remaining)
                if written == 0:
                    raise OSError("editor input overwrite made no progress")
                remaining = remaining[written:]
        finally:
            os.close(descriptor)

    def _remove_handoff_guide(self) -> None:
        """作成したガイドだけを削除し、後始末を確認できなければ入力確定を止める。"""
        # 作成前の失敗や同名衝突では、取得済みの資源だけを解放する。
        directory_fd = self._handoff_guide_directory_fd
        self._handoff_guide_directory_fd = None
        if directory_fd is None:
            return
        try:
            if self._guide_file is None:
                return
            with self._guide_file as guide:
                # 文面が同じでも、差し替えられた別ファイルには触れない。
                created = os.fstat(guide.fileno())
                if created.st_nlink == 0:
                    return
                name = self.handoff_guide_path.name
                current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                if not os.path.samestat(created, current):
                    raise OSError("handoff guide was replaced")
                os.unlink(name, dir_fd=directory_fd)
                if os.fstat(guide.fileno()).st_nlink:
                    raise OSError("handoff guide still has another link")
        except OSError as exc:
            raise CmocError(
                "handoff ガイドの削除を確認できませんでした。",
                ["ガイドの保存先と復旧用の入力を確認して再実行してください。"],
                f"path: {self.handoff_guide_path}\nreason: {exc}",
            ) from exc
        finally:
            os.close(directory_fd)


def start_editor_input_handoff(
    repository: Path,
    input_path: Path,
    complete_prompt_skeleton: str,
) -> EditorInputHandoffTarget:
    """一時 target を登録する。上書きの受付は begin_editor_wait で開始する。"""
    # 登録が途中で失敗しても作成済みのガイドと route を回収する。
    target = EditorInputHandoffTarget(repository, input_path)
    try:
        target.start(complete_prompt_skeleton)
    except BaseException as exc:
        target.close()
        # 割り込みや保存先の診断を通信エラーに変換しない。
        if not isinstance(exc, Exception) or isinstance(exc, CmocError):
            raise
        raise CmocError(
            "editor input handoff target を開始できませんでした。",
            [
                "local transport の状態を確認してから cmoc コマンドを再実行してください。"
            ],
            f"transport: {EDITOR_INPUT_HANDOFF_HOST} の一時 port",
        ) from exc
    return target
