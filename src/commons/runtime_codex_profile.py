"""Codex CLI 起動前後の argv/env/schema/error 判定をまとめる境界。

責務境界は Codex CLI に渡す実行環境と Codex CLI から返る機械的な実行結果の
解釈に閉じている。sandbox/argv/cwd、
CODEX_HOME、child process tracking、schema 配置、JSONL error 判定は同じ
subprocess 境界の不変条件を共有するため、分割すると呼び出し側が同時に読むべき
失敗時文脈が増える。現状は Codex subprocess 境界として一箇所に保つ方が凝集性が高い。
根拠: {{work-root}}/spec/app_spec/file_roles.md の
「realization file を扱う判断基準」
"""

import errno
import fcntl
import json
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from io import StringIO
from pathlib import Path
from types import FrameType
from typing import Any

from reference.mcp.decision_validation import (
    VALIDATION_MCP_SERVER,
    VALIDATION_TOOL_NAME,
)
from reference.mcp.document_search import SEARCH_MCP_SERVER, SEARCH_TOOL_NAME
from reference.mcp.feedback.remediation import REMEDIATION_MCP_SERVER, RemediationTool

from basic.acp import AgentCallParameter, FileAccessMode
from basic.path_model import AgentCallPathContext
from config.cmoc_config import CmocConfig, JsonTomlValue

from .runtime_codex_logging import format_codex_call_error
from .runtime_codex_recovery import CodexOutcome
from .runtime_config import validate_json_toml_value
from .runtime_content import write_hashed_file
from .runtime_document_search_observation import mcp_tool_timeout_seconds
from .runtime_editor_input_handoff_protocol import (
    EDITOR_INPUT_REPOSITORY_ENV,
    EDITOR_INPUT_SOURCE_ENV,
)
from .runtime_errors import CmocError, CodexProcessStopError
from .runtime_feedback_protocol import (
    FEEDBACK_CAPABILITY_ENV,
    FEEDBACK_COLLECTOR_PORT_ENV,
    FEEDBACK_PROTOCOL_ENV,
)
from .runtime_feedback_remediation_mcp import REMEDIATION_CONNECTION_ENV
from .runtime_json_schema import reject_non_json_constant
from .runtime_logging import SubcommandLogger, current_subcommand_logger
from .runtime_paths import schema_store_dir

RUN_PROCESS_TRACKING_ENV = "CMOC_RUN_PROCESS_ID_PATH"
_APPROVAL_ARGS = ("--ask-for-approval", "on-request")
_active_run_process_tracking_path: Path | None = None


def _first_symlink_component(path: Path) -> Path | None:
    """path を順にたどり、最初に見つかった symlink component を返す。"""
    absolute = path.absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        if part in {"", "."}:
            continue
        if part == "..":
            current = current.parent
            continue
        current /= part
        if current.is_symlink():
            return current
    return None


def _validate_process_tracking_path(path: Path) -> None:
    """tracking file と lock を管理領域内の通常 file として扱えるか検証する。"""
    lock_path = path.with_name(f"{path.name}.lock")
    # {{work-root}}/spec/app_spec/run_isolation.md
    # process tracking は repo-root 側に置く cmoc 管理データなので、symlink 経由の
    # 外部 read/write と lock の外部化を許可しない。
    for candidate in (path, lock_path):
        if symlink := _first_symlink_component(candidate):
            raise CmocError(
                "run process tracking path は symlink 経由で扱えません。",
                [
                    "tracking file と親 directory を通常の file/directory に戻してから再実行してください。"
                ],
                f"path: {candidate}\nsymlink: {symlink}",
            )
    for candidate in (path, lock_path):
        if candidate.exists() and not candidate.is_file():
            raise CmocError(
                "run process tracking path は通常 file ではありません。",
                [
                    "tracking file と lock file を通常の file に戻してから再実行してください。"
                ],
                str(candidate),
            )


def _is_valid_process_id(process_id: int) -> bool:
    """OS の process API へ安全に渡せる pid_t 範囲か判定する。"""
    # {{work-root}}/spec/app_spec/sub_command/editing_run.md
    return 0 < process_id <= 2**31 - 1


@contextmanager
def run_process_id_file_lock(path: Path) -> Iterator[None]:
    """editing run の process tracking file を直列化する。"""
    _validate_process_tracking_path(path)
    lock_path = path.with_name(f"{path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as lock_file:
        # {{work-root}}/spec/app_spec/sub_command/editing_run.md
        # abandon が Codex child 起動直後の未記録状態を読まないよう、
        # parent/child pid file 操作は同じ advisory lock に集約する。
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _read_tracked_process_file(path: Path) -> list[str]:
    """tracking file を読み、形式を検証した非空行を返す。"""
    # {{work-root}}/spec/app_spec/sub_command/editing_run.md
    # abandon は壊れた tracking file を停止対象なしとして扱うため、壊れた既存 state に
    # child 行だけを追記すると、実行中 process を cleanup できないまま worktree を破棄する。
    lines = [
        line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    parent = lines[0].split() if lines else []
    if len(parent) not in {1, 2}:
        raise OSError(f"invalid run process tracking file: {path}")
    try:
        parent_id = int(parent[0])
        parent_start_time = int(parent[1]) if len(parent) == 2 else None
        if not _is_valid_process_id(parent_id) or (
            parent_start_time is not None and parent_start_time < 0
        ):
            raise ValueError
        for line in lines[1:]:
            parts = line.split()
            if len(parts) not in {3, 4} or parts[0] != "child":
                raise ValueError
            child_id = int(parts[1])
            child_start_time = int(parts[2])
            group_id = int(parts[3]) if len(parts) == 4 else None
            if (
                not _is_valid_process_id(child_id)
                or child_start_time < 0
                or (
                    group_id is not None
                    and (not _is_valid_process_id(group_id) or group_id != child_id)
                )
            ):
                raise ValueError
    except (IndexError, ValueError) as exc:
        raise OSError(f"invalid run process tracking file: {path}") from exc
    return lines


def open_process_fd(process_id: int, process_name: str = "run process") -> int | None:
    """pidfd 対応環境でだけ race を避けた process 参照を開く。"""
    if not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
        raise CmocError(
            f"{process_name} の同一性を安全に確認できません。",
            [f"{process_name} を手動で停止してから再実行してください。"],
            f"pid: {process_id}",
        )
    try:
        return os.pidfd_open(process_id)
    except ProcessLookupError:
        return None
    except PermissionError as exc:
        raise CmocError(
            f"実行中 {process_name} の確認権限がありません。",
            [f"{process_name} を手動で確認してから再実行してください。"],
            f"pid: {process_id}",
        ) from exc
    except OSError as exc:
        if exc.errno == errno.EINVAL:
            # {{work-root}}/spec/app_spec/run_isolation.md
            # pidfd を開けない場合は呼び出し側の start time/group 検証へ渡し、
            # leader が消えた group を数値 PGID だけで停止しない。
            return None
        raise


def send_process_signal(
    process_fd: int,
    process_id: int,
    sig: signal.Signals,
    process_name: str = "run process",
) -> None:
    """pidfd 経由で process へ signal を送り、PID reuse を避ける。"""
    try:
        signal.pidfd_send_signal(process_fd, sig)
    except ProcessLookupError:
        return
    except PermissionError as exc:
        raise CmocError(
            f"実行中 {process_name} を停止する権限がありません。",
            [f"{process_name} を手動で停止してから再実行してください。"],
            f"pid: {process_id}",
        ) from exc


def wait_process_fd_exit(process_fd: int, timeout_sec: float) -> bool:
    """pidfd の readable 化を process 終了として待つ。"""
    readable, _, _ = select.select([process_fd], [], [], timeout_sec)
    return bool(readable)


def _process_stat(process_id: int) -> list[str] | None:
    """Linux proc statを読み、検証可能なfield列だけを返す。"""
    try:
        stat = Path(f"/proc/{process_id}/stat").read_text()
    except OSError:
        return None
    try:
        fields = stat.rsplit(") ", 1)[1].split()
    except IndexError:
        return None
    return fields if len(fields) > 19 else None


def process_start_time(process_id: int) -> int | None:
    """pid 再利用を検出するため Linux proc stat の starttime を読む。"""
    fields = _process_stat(process_id)
    if fields is None:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def process_group_members(
    process_group_id: int,
) -> tuple[tuple[int, int], ...] | None:
    """group 内の非 zombie process を PID と starttime の組で列挙する。"""
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    members: list[tuple[int, int]] = []
    try:
        entries = tuple(proc.iterdir())
    except OSError:
        return None
    for path in entries:
        if not path.name.isdigit():
            continue
        fields = _process_stat(int(path.name))
        if fields is None:
            continue
        try:
            state = fields[0]
            member_group_id = int(fields[2])
            start_time = int(fields[19])
        except ValueError:
            continue
        if member_group_id == process_group_id and state != "Z":
            members.append((int(path.name), start_time))
    return tuple(members)


def process_group_has_running_member(process_group_id: int) -> bool:
    """group 内に停止対象となる process が残っているか確認する。"""
    members = process_group_members(process_group_id)
    return members is None or bool(members)


def _signal_process_members(
    members: tuple[tuple[int, int], ...], sig: signal.Signals
) -> None:
    """snapshot の member を個別 pidfd で再検証して signal を送る。"""
    for process_id, expected_start_time in members:
        process_fd = open_process_fd(process_id, "Codex subprocess")
        if process_fd is None:
            continue
        try:
            # stat 読み取りと pidfd_open の間の PID reuse も signal 前に捨てる。
            if process_start_time(process_id) != expected_start_time:
                continue
            send_process_signal(
                process_fd,
                process_id,
                sig,
                "Codex subprocess",
            )
        finally:
            os.close(process_fd)


def signal_process_group_members(process_group_id: int, sig: signal.Signals) -> None:
    """group member を個別 pidfd で再検証して signal を送る。"""
    members = process_group_members(process_group_id)
    if members is None:
        raise CmocError(
            "実行中 Codex subprocess の process group を確認できません。",
            ["Codex subprocess を手動で停止してから再実行してください。"],
            f"pgid: {process_group_id}",
        )
    _signal_process_members(members, sig)


def _wait_tracked_process_group_exit(
    process_group_id: int,
    known_members: set[tuple[int, int]],
    timeout_sec: float,
) -> bool:
    """初回 snapshot と同じ group が終了するまで待つ。"""
    deadline = time.monotonic() + timeout_sec
    while True:
        members = process_group_members(process_group_id)
        if members is None:
            return False
        if not any(member in known_members for member in members):
            if members:
                raise _unverified_process_group_error(process_group_id)
            return True
        # group が存続している間に増えた descendant も、同じ group の identity として
        # 次の signal 対象へ加える。元の全 member が消えた後の PGID 再利用は追加しない。
        known_members.update(members)
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _unverified_process_group_error(process_group_id: int) -> CmocError:
    """既知の member が消えた後に残る未検証 group の error を作る。

    根拠: {{work-root}}/spec/app_spec/sub_command/editing_run.md
    """
    return CmocError(
        "実行中 Codex subprocess の同一性を確認できません。",
        ["Codex subprocess を手動で停止してから再実行してください。"],
        f"pgid: {process_group_id}",
    )


def _current_tracked_process_group_members(
    process_group_id: int, known_members: set[tuple[int, int]]
) -> tuple[tuple[int, int], ...] | None:
    """既知の group identity が残る場合だけ現在の member snapshot を返す。"""
    members = process_group_members(process_group_id)
    if members is None:
        return None
    if not any(member in known_members for member in members):
        if members:
            raise _unverified_process_group_error(process_group_id)
        return ()
    known_members.update(members)
    return members


def stop_process_group(
    process_group_id: int,
    expected_leader: tuple[int, int] | None = None,
    expected_members: tuple[tuple[int, int], ...] | None = None,
) -> None:
    """Codex と tool の process tree を同一性を固定して停止・回収する。"""
    # {{work-root}}/spec/app_spec/sub_command/editing_run.md
    # PGID は member discovery にだけ使い、signal delivery は pidfd に固定する。
    # 初回 snapshot と同じ group identity が消えた後の PGID 再利用へ signal を送らない。
    # leader が検証直後に終了しても、停止前 snapshot と現在の member に重なりが
    # あれば同じ group とみなす。ただし leader が現在の snapshot にいない場合は、
    # 保存済み snapshot にも leader が含まれることを確認し、別 group の member overlap
    # だけで停止を許可しない。
    initial_members = process_group_members(process_group_id)
    if initial_members is None:
        raise CmocError(
            "実行中 Codex subprocess の process group を確認できません。",
            ["Codex subprocess を手動で停止してから再実行してください。"],
            f"pgid: {process_group_id}",
        )
    if expected_leader is not None and (
        # 空 snapshot は leader の終了と観測欠落を区別できないため、停止済み扱いにしない。
        expected_members is None
        or expected_leader not in expected_members
        or not initial_members
    ):
        raise CmocError(
            "実行中 Codex subprocess の同一性を確認できません。",
            ["Codex subprocess を手動で停止してから再実行してください。"],
            f"pid: {expected_leader[0]}\npgid: {process_group_id}",
        )
    if (
        expected_members is not None
        and initial_members
        and not any(member in expected_members for member in initial_members)
    ):
        raise CmocError(
            "実行中 Codex subprocess の同一性を確認できません。",
            ["Codex subprocess を手動で停止してから再実行してください。"],
            f"pgid: {process_group_id}",
        )
    if (
        expected_leader is not None
        and initial_members
        and expected_leader not in initial_members
        and (
            expected_members is None
            or expected_leader not in expected_members
            or not any(member in expected_members for member in initial_members)
        )
    ):
        raise CmocError(
            "実行中 Codex subprocess の同一性を確認できません。",
            ["Codex subprocess を手動で停止してから再実行してください。"],
            f"pid: {expected_leader[0]}\npgid: {process_group_id}",
        )
    known_members = set(initial_members)
    # CLI の tool/test は別 session に配置されるため、CLI group だけでは止まらない。
    # Codex 0.160.0 の実装で確認した境界:
    # https://github.com/openai/codex/blob/a956835d020762cb2b570053af06f643a11c0ecc/codex-rs/core/src/spawn.rs#L87-L105
    # https://github.com/openai/codex/blob/a956835d020762cb2b570053af06f643a11c0ecc/codex-rs/utils/pty/src/process_group.rs#L43-L54
    if _stop_codex_process_tree(initial_members):
        if _wait_tracked_process_group_exit(process_group_id, known_members, 5.0):
            return
        raise CmocError(
            "実行中 Codex subprocess の process group を停止確認できません。",
            ["残存 process を確認して停止してください。"],
            f"pgid: {process_group_id}",
        )
    _signal_process_members(initial_members, signal.SIGTERM)
    if _wait_tracked_process_group_exit(process_group_id, known_members, 5.0):
        return
    current_members = _current_tracked_process_group_members(
        process_group_id, known_members
    )
    if current_members is None:
        raise CmocError(
            "実行中 Codex subprocess の process group を確認できません。",
            ["Codex subprocess を手動で停止してから再実行してください。"],
            f"pgid: {process_group_id}",
        )
    if not current_members:
        return
    _signal_process_members(current_members, signal.SIGKILL)
    if _wait_tracked_process_group_exit(process_group_id, known_members, 5.0):
        return
    raise CmocError(
        "実行中 Codex subprocess を停止できません。",
        ["Codex subprocess を確認して停止後に再実行してください。"],
        f"pgid: {process_group_id}",
    )


def _descendant_processes(
    parents: set[tuple[int, int]],
) -> tuple[tuple[int, int], ...]:
    # parent の starttime を再確認し、別 process の子を取り込まない。
    parent_ids = {pid for pid, start in parents if process_start_time(pid) == start}
    if not parent_ids:
        return ()
    descendants: list[tuple[int, int]] = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        fields = _process_stat(int(path.name))
        if fields is not None and fields[0] != "Z" and int(fields[1]) in parent_ids:
            descendants.append((int(path.name), int(fields[19])))
    return tuple(descendants)


def _stop_codex_process_tree(members: tuple[tuple[int, int], ...]) -> bool:
    # 親を先に凍結し、子 session も pidfd で固定してから停止を確認する。
    # /proc の読取失敗を process の終了として扱わない。
    process_fds: dict[tuple[int, int], int] = {}
    deadline = time.monotonic() + 2.0
    known: set[tuple[int, int]] = set()
    pending = set(members)
    try:
        while pending:
            for identity in pending:
                pid, start = identity
                process_fd = _open_codex_member_fd(pid, start)
                if process_fd is not None:
                    process_fds[identity] = process_fd
                    send_process_signal(process_fd, pid, signal.SIGSTOP, "Codex tool")
            known.update(pending)
            # STOP の配送を確認してから子を列挙し、worker 生成との競合を閉じる。
            for (pid, start), process_fd in process_fds.items():
                while not wait_process_fd_exit(process_fd, 0):
                    fields = _process_stat(pid)
                    if fields is None or int(fields[19]) != start:
                        raise CmocError(
                            "Codex tool の子 process を確認できません。",
                            ["残存 process を確認して停止してください。"],
                            f"pid: {pid}",
                        )
                    if fields[0] in {"T", "t", "Z"}:
                        break
                    if time.monotonic() >= deadline:
                        raise CmocError(
                            "Codex tool の子 process を停止確認できません。",
                            ["残存 process を確認して停止してください。"],
                            f"process identities: {sorted(known)}",
                        )
                    time.sleep(0.01)
            pending = set(_descendant_processes(known)) - known
        # 子の列挙を終えたら親も再開せず終了させ、worker の追加を防ぐ。
        for pid, start in process_fds:
            send_process_signal(
                process_fds[(pid, start)], pid, signal.SIGKILL, "Codex tool"
            )
        for pid, start in process_fds:
            if not wait_process_fd_exit(
                process_fds[(pid, start)], max(0, deadline - time.monotonic())
            ):
                raise CmocError(
                    "Codex tool の子 process を回収できません。",
                    ["残存 process を確認して停止してください。"],
                    f"process identities: {sorted(process_fds)}",
                )
        return bool(process_fds)
    finally:
        for process_fd in process_fds.values():
            os.close(process_fd)


def _open_codex_member_fd(pid: int, expected_start: int) -> int | None:
    """終了・PID 再利用と確認不能を分けて、停止対象の pidfd を固定する。"""
    process_fd = open_process_fd(pid, "Codex tool")
    if process_fd is None:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
    current_start = process_start_time(pid)
    if current_start is not None and current_start != expected_start:
        if process_fd is not None:
            os.close(process_fd)
        return None
    if process_fd is not None and current_start == expected_start:
        return process_fd
    exited = process_fd is not None and wait_process_fd_exit(process_fd, 0)
    if process_fd is not None:
        os.close(process_fd)
    if exited:
        return None
    raise CmocError(
        "Codex tool の子 process を安全に確認・停止できません。",
        ["残存 process を確認して停止してください。"],
        f"pid: {pid}",
    )


def file_access_to_sandbox_mode(mode: FileAccessMode) -> str:
    """file access mode を検証し、全 agent call 共通の sandbox を返す。"""
    # 作業別の制限はプロンプトで伝える [DEC-000144]。
    match mode:
        case (
            FileAccessMode.READONLY
            | FileAccessMode.DECISION_ASSIST
            | FileAccessMode.DECISION_WRITE
            | FileAccessMode.SPEC_WRITE
            | FileAccessMode.REALIZATION_WRITE
            | FileAccessMode.SPEC_AND_REALIZATION_WRITE
            | FileAccessMode.JOIN_CONFLICT_RESOLUTION
        ):
            return "workspace-write"
        case _:
            raise CmocError("不明な FileAccessMode です。", [], str(mode))


def _is_bare_toml_key_segment(value: str) -> bool:
    """Codex CLI の dotted override path で bare に渡せる key か判定する。"""
    return re.fullmatch(r"[A-Za-z0-9_-]+", value) is not None


def _toml_key_segment(value: str) -> str:
    """provider ID/key を意味を保つ単一の TOML key segment にする。"""
    # {{work-root}}/spec/app_spec/codex_common_rule.md
    # Codex CLI の dotted override path は bare key を引用せず渡す必要がある。
    if _is_bare_toml_key_segment(value):
        return value
    return _toml_value(value)


def _toml_value(value: JsonTomlValue) -> str:
    """null 以外の JSON value を一意な TOML value へ変換する。"""
    # 入れ子全体を一度だけ検証し、子の符号化で同じ部分木を再検証しない。
    return _encode_toml_value(validate_json_toml_value(value))


def _encode_toml_value(value: JsonTomlValue) -> str:
    """検証・正規化済みの値を再検証せず TOML に符号化する。"""
    # JSON が raw のまま残す DEL は TOML basic string では escape が必要になる。
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007F")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_encode_toml_value(item) for item in value) + "]"
    return (
        "{"
        + ", ".join(
            f"{_toml_key_segment(key)} = {_encode_toml_value(item)}"
            for key, item in value.items()
        )
        + "}"
    )


def _config_override(key: str, toml_value: str) -> list[str]:
    """Codex CLI の単一 config override を argv fragment にする。"""
    return ["--config", f"{key}={toml_value}"]


def _model_provider_override_args(
    provider_id: str,
    config: CmocConfig,
) -> list[str]:
    """選択した provider と provider-local 設定だけを argv にする。"""
    try:
        provider = config.codex.model_providers[provider_id]
    except KeyError as exc:
        raise CmocError(
            "Codex model provider が未定義です。",
            [
                "{{work-root}}/.cmoc/gt/config.json の codex.model_providers を確認してください。"
            ],
            f"model provider ID: {provider_id!r}",
        ) from exc
    try:
        provider_key = f"model_providers.{_toml_key_segment(provider_id)}"
        provider_value = _toml_value(provider_id)
    except TypeError as exc:
        raise CmocError(
            "Codex model provider ID が不正です。",
            [
                "model provider ID を Codex CLI が解釈できる TOML key/value に修正してください。"
            ],
            f"model provider ID: {provider_id!r}",
        ) from exc
    args = _config_override("model_provider", provider_value)
    normalized_settings: dict[str, JsonTomlValue] = {}
    has_non_bare_segment = not _is_bare_toml_key_segment(provider_id)
    for key, value in provider.settings.items():
        if not isinstance(key, str):
            raise CmocError(
                "Codex model provider 設定が不正です。",
                [
                    "{{work-root}}/.cmoc/gt/config.json の provider-local key を確認してください。"
                ],
                f"model provider ID: {provider_id!r}\nkey: {key!r}",
            )
        try:
            validate_json_toml_value(key)
            normalized_value = validate_json_toml_value(value)
        except TypeError as exc:
            raise CmocError(
                "Codex model provider 設定が不正です。",
                [
                    "provider-local setting を null 以外の JSON/TOML 共通値へ修正してください。"
                ],
                f"model provider ID: {provider_id!r}\nkey: {key!r}",
            ) from exc
        normalized_settings[key] = normalized_value
        has_non_bare_segment |= not _is_bare_toml_key_segment(key)
    if has_non_bare_segment and normalized_settings:
        # {{work-root}}/spec/app_spec/codex_common_rule.md
        # Codex CLI の dotted override parser は quoted key segment を path として解釈せず、
        # provider ID/key に dot を含む設定を壊す。inline TOML table なら同じ
        # provider-local key を一つの config override として意味を保てる。
        args.extend(
            _config_override(
                "model_providers",
                _encode_toml_value({provider_id: normalized_settings}),
            )
        )
        return args
    for key, value in normalized_settings.items():
        args.extend(
            _config_override(f"{provider_key}.{key}", _encode_toml_value(value))
        )
    return args


def _feedback_mcp_override_args(enable_feedback_reporting: bool) -> list[str]:
    """cmoc_feedback server の effective configuration 全体を支配する。"""
    # {{work-root}}/spec/app_spec/codex_common_rule.md
    # capability value は argv に載せず、Codex process の local environment から
    # reporter process だけが whitelist 名で継承する。
    server: dict[str, JsonTomlValue] = {
        "command": sys.executable,
        "args": ["-m", "commons.runtime_feedback_reporter"],
        # 共有 venv でも collector と同じ版の申告検査を使う。
        "env": {"PYTHONPATH": _mcp_python_path()},
        "env_vars": [
            FEEDBACK_CAPABILITY_ENV,
            FEEDBACK_COLLECTOR_PORT_ENV,
            FEEDBACK_PROTOCOL_ENV,
        ],
        "enabled": enable_feedback_reporting,
        "required": False,
        "enabled_tools": (["submit_observation"] if enable_feedback_reporting else []),
        "disabled_tools": ([] if enable_feedback_reporting else ["submit_observation"]),
        "startup_timeout_sec": 5,
        "tool_timeout_sec": 15,
        "default_tools_approval_mode": "approve",
        "tools": {"submit_observation": {"approval_mode": "approve"}},
    }
    args = _config_override("mcp_servers.cmoc_feedback", _toml_value(server))
    # MCP process への env_vars 転送には Codex process の環境が必要だが、同じ値を
    # agent が起動する shell command へ継承させてはならない。
    for name in (
        FEEDBACK_CAPABILITY_ENV,
        FEEDBACK_COLLECTOR_PORT_ENV,
        FEEDBACK_PROTOCOL_ENV,
    ):
        args.extend(
            _config_override(
                f"shell_environment_policy.filters.{name}",
                _toml_value("exclude"),
            )
        )
    return args


def _remediation_mcp_override_args(parameter: AgentCallParameter) -> list[str]:
    # 無効時も同名の外部設定を上書きし、接続情報は shell へ渡さない。
    enabled = parameter.enable_feedback_remediation_mcp
    names: list[JsonTomlValue] = [tool.value for tool in RemediationTool]
    server: dict[str, JsonTomlValue] = {
        "command": sys.executable,
        "args": ["-P", "-m", "commons.runtime_feedback_remediation_mcp"],
        "enabled": enabled,
        "required": enabled,
        "enabled_tools": names if enabled else [],
        "disabled_tools": [] if enabled else names,
    }
    if enabled:
        server.update(
            {
                "cwd": str(parameter.agent_call_cwd),
                "env": {"PYTHONPATH": _mcp_python_path()},
                "env_vars": [REMEDIATION_CONNECTION_ENV],
                "default_tools_approval_mode": "approve",
                "tools": {
                    tool.value: {"approval_mode": "approve"} for tool in RemediationTool
                },
            }
        )
    return [
        *_config_override(f"mcp_servers.{REMEDIATION_MCP_SERVER}", _toml_value(server)),
        *_config_override(
            f"shell_environment_policy.filters.{REMEDIATION_CONNECTION_ENV}",
            _toml_value("exclude"),
        ),
    ]


def _editor_input_handoff_mcp_override_args(enabled: bool) -> list[str]:
    """cmoc_editor_input server をガイド取得と上書きへ呼び出し単位で固定する。"""
    # disabled でも transport の検証は行われるため、常に完全な設定を渡す。
    # 0.163.0 の設定検証と、無効な接続を起動しない境界:
    # https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/config/src/mcp_types.rs#L448-L503
    # https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/codex-mcp/src/connection_manager.rs#L314-L317
    # Codex 0.154.0 は env_vars の値を起動元の環境から MCP child へ渡す。
    # https://github.com/openai/codex/blob/6b9826e3aa83b1a5947db50f4332cb9c65f1b340/codex-rs/rmcp-client/src/utils.rs#L14-L24
    # https://github.com/openai/codex/blob/6b9826e3aa83b1a5947db50f4332cb9c65f1b340/codex-rs/rmcp-client/src/stdio_server_launcher.rs#L236-L260
    # 0.155.1 でも enabled_tools は tool の元の名前で filter される。
    # https://github.com/openai/codex/blob/be2951ea34f0d295ed0becf97079f92fa5f6950e/codex-rs/codex-mcp/src/tools.rs#L59-L97
    server: dict[str, JsonTomlValue] = {
        "command": sys.executable,
        "args": ["-m", "commons.runtime_editor_input_handoff_mcp"],
        # 共有 venv の editable install が別 checkout を指していても起動元と揃える。
        "env": {"PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        "env_vars": [EDITOR_INPUT_REPOSITORY_ENV, EDITOR_INPUT_SOURCE_ENV],
        "enabled": enabled,
        # handoff の利用可否は TUI agent call 自体の成功条件を変更しない。
        "required": False,
        "enabled_tools": ["get_handoff_guide", "overwrite"] if enabled else [],
        "disabled_tools": [] if enabled else ["get_handoff_guide", "overwrite"],
        "startup_timeout_sec": 5,
        "tool_timeout_sec": 15,
        "default_tools_approval_mode": "approve",
        "tools": {
            "get_handoff_guide": {"approval_mode": "approve"},
            "overwrite": {"approval_mode": "approve"},
        },
    }
    args = _config_override("mcp_servers.cmoc_editor_input", _toml_value(server))
    for name in (EDITOR_INPUT_REPOSITORY_ENV, EDITOR_INPUT_SOURCE_ENV):
        args.extend(
            _config_override(
                f"shell_environment_policy.filters.{name}",
                _toml_value("exclude"),
            )
        )
    return args


def document_search_mcp_override_args(
    parameter: AgentCallParameter,
    config: CmocConfig,
    *,
    path_context: AgentCallPathContext | None = None,
    codex_call_id: str | None = None,
    logger: SubcommandLogger | None = None,
) -> list[str]:
    """同名の外部設定を遮断し、call 固定の検索接続だけを注入する。"""
    if not parameter.enable_document_search_mcp:
        server: dict[str, JsonTomlValue] = {
            "command": sys.executable,
            "args": ["-m", "commons.runtime_document_search_mcp", "{}"],
            "enabled": False,
            "required": False,
            "enabled_tools": [],
            "disabled_tools": [SEARCH_TOOL_NAME],
        }
    else:
        # runtime が確定した context を使い、単独の argv 構築時だけ root を導出する。
        context = path_context or AgentCallPathContext(parameter.agent_call_cwd)
        search_config = config.document_search
        caller = logger or current_subcommand_logger()
        log_context = (
            {
                "path": str(caller.path.resolve()),
                "command": caller.command,
                "execution_id": caller.execution_id,
                "codex_call_id": codex_call_id,
            }
            if caller is not None and codex_call_id is not None
            else None
        )
        server = {
            "command": sys.executable,
            "args": [
                "-m",
                "commons.runtime_document_search_mcp",
                json.dumps(
                    {
                        "work_root": str(context.work_root),
                        "config": asdict(search_config) if search_config else None,
                        "log_context": log_context,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            ],
            "cwd": str(context.work_root),
            "env": {"PYTHONPATH": _mcp_python_path()},
            "enabled": True,
            "required": True,
            "enabled_tools": [SEARCH_TOOL_NAME],
            "disabled_tools": [],
            "default_tools_approval_mode": "approve",
            "tools": {SEARCH_TOOL_NAME: {"approval_mode": "approve"}},
        }
        if search_config is not None:
            server["startup_timeout_sec"] = search_config.startup_timeout_seconds
            # 0.159.2 は接続設定の期限を call_tool へ渡し、要求側の期限があれば短い方を使う。
            # https://github.com/openai/codex/blob/ff6aec96948b70d94983af2641a6b67c94faeff5/codex-rs/codex-mcp/src/connection_manager.rs#L1014-L1028
            # 実際の待機は同版 rmcp-client の active_time_timeout で計測する。
            # https://github.com/openai/codex/blob/ff6aec96948b70d94983af2641a6b67c94faeff5/codex-rs/rmcp-client/src/rmcp_client.rs#L1470-L1492
            server["tool_timeout_sec"] = mcp_tool_timeout_seconds(search_config)
    return _config_override(f"mcp_servers.{SEARCH_MCP_SERVER}", _toml_value(server))


def _mcp_python_path() -> str:
    # 開発中は同じ checkout、配布後は同じ installation のみを優先する。
    src = Path(__file__).resolve().parents[1]
    sources = [src]
    reference = src.parent / "reference/src"
    if src.name == "src" and reference.is_dir():
        sources.append(reference)
    return os.pathsep.join(map(str, sources))


def reserve_validation_record(
    parameter: AgentCallParameter, directory: Path, agent_call_id: str
) -> Path | None:
    """検証 MCP を提供する呼び出しに専用の記録先を確保する。"""
    # apply の同一 call 内の回復に限り同じ記録を使い、対話移行時には作り直す。
    if not parameter.enable_decision_validation_mcp:
        return None
    record = directory / f"{agent_call_id}_decision_validation.json"
    record.touch(exist_ok=False)
    return record


def _validation_mcp_override_args(
    parameter: AgentCallParameter, record: Path | None
) -> list[str]:
    # 無効な呼び出しでも同名の外部設定を上書きする。
    enabled = parameter.enable_decision_validation_mcp
    server: dict[str, JsonTomlValue] = {
        "command": sys.executable,
        "args": ["-m", "commons.runtime_decision_validation_mcp"],
        "enabled": enabled,
        "required": enabled,
        "enabled_tools": [VALIDATION_TOOL_NAME] if enabled else [],
        "disabled_tools": [] if enabled else [VALIDATION_TOOL_NAME],
    }
    if enabled:
        if record is None:
            raise CmocError("decision 検証結果の記録先がありません。", [], "")
        root = str(parameter.agent_call_cwd)
        server.update(
            {
                "args": [
                    "-P",
                    "-m",
                    "commons.runtime_decision_validation_mcp",
                    root,
                    str(record),
                ],
                "cwd": root,
                "env": {"PYTHONPATH": _mcp_python_path()},
                "default_tools_approval_mode": "approve",
                "tools": {VALIDATION_TOOL_NAME: {"approval_mode": "approve"}},
            }
        )
    return _config_override(f"mcp_servers.{VALIDATION_MCP_SERVER}", _toml_value(server))


def build_codex_override_args(
    parameter: AgentCallParameter,
    config: CmocConfig,
    *,
    path_context: AgentCallPathContext | None = None,
    notification_command: Sequence[str] | None = None,
    include_document_search: bool = True,
    validation_record_path: Path | None = None,
) -> list[str]:
    """agent call の直接設定を sandbox と config argv にする。"""
    sandbox_mode = file_access_to_sandbox_mode(parameter.file_access_mode)
    try:
        call_config = config.codex.agent_calls[parameter.agent_call_kind]
    except KeyError as exc:
        raise CmocError(
            "Codex agent call 設定が未定義です。",
            [
                "{{work-root}}/.cmoc/gt/config.json の codex.agent_calls を確認してください。"
            ],
            f"agent call kind: {parameter.agent_call_kind!r}",
        ) from exc
    # 0.162.1 の notify は argv 配列で設定され、空配列では callback を起動しない。
    # https://github.com/openai/codex/blob/092d3acd6bec3e3a14bdc7e7a2810ab628ab759d/codex-rs/core/src/config/mod.rs#L753-L773
    notification_argv: list[JsonTomlValue] = list(notification_command or ())
    args = [
        *_APPROVAL_ARGS,
        "--model",
        call_config.model,
        "--sandbox",
        sandbox_mode,
        "--no-daemon",
        *_config_override("sandbox_workspace_write.exclude_slash_tmp", "false"),
        *_config_override("approvals_reviewer", _toml_value("auto_review")),
        *_config_override(
            "model_reasoning_effort", _toml_value(call_config.reasoning_effort)
        ),
        # {{work-root}}/spec/app_spec/windows_toast_notification.md
        # 固定した session ID は通知専用処理へ渡し、TUI の状態監視に使わない。
        *_config_override("notify", _toml_value(notification_argv)),
        *_config_override("tui.notifications", "false"),
        *_feedback_mcp_override_args(parameter.enable_feedback_reporting),
        *_remediation_mcp_override_args(parameter),
        *_validation_mcp_override_args(parameter, validation_record_path),
        *_editor_input_handoff_mcp_override_args(
            parameter.enable_editor_input_handoff_mcp
        ),
    ]
    # call 固有の検索 context を後で付ける runtime では、汎用設定を重ねない。
    if include_document_search:
        args.extend(
            document_search_mcp_override_args(
                parameter, config, path_context=path_context
            )
        )
    args.extend(_model_provider_override_args(call_config.model_provider, config))
    return args


def resolve_codex_home(agent_call_cwd: Path) -> Path:
    """CODEX_HOME の相対指定を Codex subprocess の cwd 基準で解決する。"""
    value = os.environ.get("CODEX_HOME")
    if value is not None:
        raw_path = Path(value)
        return raw_path if raw_path.is_absolute() else agent_call_cwd / raw_path
    return (Path.home() / ".codex").resolve()


def validate_codex_home(codex_home: Path) -> None:
    """Codex 起動前に CODEX_HOME が directory であることだけを検査する。"""
    if not codex_home.exists():
        raise CmocError(
            "Codex home が存在しません。",
            [
                "Codex CLI の通常利用環境を初期化してください。",
                "既存の Codex home を指すように CODEX_HOME を設定してください。",
            ],
            f"CODEX_HOME: {codex_home}\nfailed condition: CODEX_HOME exists",
        )
    if not codex_home.is_dir():
        raise CmocError(
            "Codex home がディレクトリではありません。",
            [
                "CODEX_HOME が既存ディレクトリを指すように修正してください。",
                "CODEX_HOME のファイル種別を確認してください。",
            ],
            f"CODEX_HOME: {codex_home}\nfailed condition: CODEX_HOME is directory",
        )


def prepare_codex_override_args(
    parameter: AgentCallParameter,
    config: CmocConfig | None = None,
    *,
    path_context: AgentCallPathContext | None = None,
    notification_command: Sequence[str] | None = None,
    include_document_search: bool = True,
    validation_record_path: Path | None = None,
) -> list[str]:
    """CmocConfig と任意の invocation-local callback から Codex argv を返す。"""
    resolved_config = config or CmocConfig()
    return build_codex_override_args(
        parameter,
        resolved_config,
        path_context=path_context,
        notification_command=notification_command,
        include_document_search=include_document_search,
        validation_record_path=validation_record_path,
    )


def codex_subprocess_env(codex_home: Path) -> dict[str, str]:
    """Codex subprocess に渡す CODEX_HOME を、利用者指定があればそのまま保つ。"""
    value = os.environ.get("CODEX_HOME")
    if value is None:
        value = str(codex_home)
    # {{work-root}}/spec/app_spec/codex_common_rule.md
    # 別の Codex call や親 process の MCP context を継承させず、現在 call が
    # 明示的に有効化した context だけを後から追加できるようにする。
    call_context_env_names = {
        REMEDIATION_CONNECTION_ENV,
        FEEDBACK_CAPABILITY_ENV,
        FEEDBACK_COLLECTOR_PORT_ENV,
        FEEDBACK_PROTOCOL_ENV,
        EDITOR_INPUT_REPOSITORY_ENV,
        EDITOR_INPUT_SOURCE_ENV,
    }
    environment = {
        name: environment_value
        for name, environment_value in os.environ.items()
        if name not in call_context_env_names
    }
    return {**environment, "CODEX_HOME": value}


def _verify_mcp_server(
    argv: list[str],
    *,
    server_name: str,
    cwd: Path | None,
    env: Mapping[str, str] | None,
) -> None:
    """CLI の実効 MCP transport が予約済み server の設定 と一致するか調べる。"""
    if argv[:1] != ["codex"]:
        return
    label = {
        SEARCH_MCP_SERVER: "文書検索",
        VALIDATION_MCP_SERVER: "decision 検証",
        REMEDIATION_MCP_SERVER: "feedback 修正",
    }[server_name]
    overrides: list[str] = []
    expected: dict[str, Any] | None = None
    server_key = f"mcp_servers.{server_name}"
    for position, argument in enumerate(argv[:-1]):
        if argument not in {"-c", "--config"}:
            continue
        assignment = argv[position + 1]
        # 動作確認用の sandbox [SPC-000013] には agent の書き込み用設定を渡さない。
        if assignment.startswith("sandbox_workspace_write."):
            continue
        overrides.extend(("-c", assignment))
        if assignment.startswith(server_key + "="):
            expected = tomllib.loads("server = " + assignment.split("=", 1)[1])[
                "server"
            ]
    if expected is None:
        return
    if not expected["enabled"]:
        return
    try:
        result = subprocess.run(
            [
                "codex",
                "--no-daemon",
                "--sandbox",
                "read-only",
                *_APPROVAL_ARGS,
                *overrides,
                "mcp",
                "get",
                server_name,
                "--json",
            ],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        parsed: object = json.loads(result.stdout) if result.returncode == 0 else None
        actual = parsed if isinstance(parsed, dict) else {}
    except FileNotFoundError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise CmocError(
            f"{label} MCP の実効設定を確認できません。",
            [f"Codex CLI と{label} MCP の設定を確認してください。"],
            f"server: {server_name}",
        ) from exc
    transport = actual.get("transport")
    if not isinstance(transport, dict) or (
        actual.get("name") != server_name
        or actual.get("enabled") is not expected["enabled"]
        or transport.get("type") != "stdio"
        or transport.get("command") != expected["command"]
        or transport.get("args") != expected["args"]
        or (transport.get("env") or {}) != expected.get("env", {})
        or transport.get("env_vars") != expected.get("env_vars", [])
        or transport.get("cwd") != expected.get("cwd")
        or actual.get("enabled_tools") != expected["enabled_tools"]
        or actual.get("disabled_tools") != expected["disabled_tools"]
        or any(
            actual.get(name) != expected[name]
            for name in ("startup_timeout_sec", "tool_timeout_sec")
            if name in expected
        )
    ):
        raise CmocError(
            f"{label} MCP の実効設定が call 固定値と一致しません。",
            ["user/project の同名 MCP 設定を取り除いてから再実行してください。"],
            f"server: {server_name}",
        )


def run_codex_subprocess(
    argv: list[str],
    *,
    process_started_callback: Callable[[], None] | None = None,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Codex CLI 不在を Python の生例外ではなく cmoc の実行時エラーにそろえる。"""
    cancellation = kwargs.pop("cancellation", None)
    stdout_line_callback = kwargs.get("stdout_line_callback")
    if cancellation is not None and cancellation.is_set():
        raise KeyboardInterrupt
    try:
        for server_name in (
            SEARCH_MCP_SERVER,
            VALIDATION_MCP_SERVER,
            REMEDIATION_MCP_SERVER,
        ):
            _verify_mcp_server(
                argv,
                server_name=server_name,
                cwd=kwargs.get("cwd"),
                env=kwargs.get("env"),
            )
        # {{work-root}}/spec/app_spec/sub_command/editing_run.md
        # tracking は editing run の内部 state なので、継承した env var だけで無関係な Codex
        # call を stale または別 process の pid file へ向けてはならない。
        if _active_run_process_tracking_path is not None and argv[:1] == ["codex"]:
            return run_tracked_codex_subprocess(
                argv,
                _active_run_process_tracking_path,
                process_started_callback=process_started_callback,
                cancellation=cancellation,
                **kwargs,
            )
        if (
            process_started_callback is not None
            or stdout_line_callback is not None
            or cancellation is not None
            or kwargs.get("timeout") is not None
        ):
            return _run_subprocess_with_started_callback(
                argv, process_started_callback, cancellation=cancellation, **kwargs
            )
        with _process_start_errors():
            return subprocess.run(argv, **kwargs)
    except FileNotFoundError as exc:
        if not _is_missing_codex_executable(exc, argv, kwargs):
            raise
        # {{work-root}}/spec/app_spec/codex_exec_rule.md
        # Codex CLI missing は想定外の exec 失敗として即時に利用者向け失敗にする。
        raise CmocError(
            "Codex CLI が見つかりません。",
            ["Codex CLI をインストールし、PATH に codex を含めてください。"],
            f"argv: {argv}\nerror: {exc}",
        ) from exc


@contextmanager
def _process_start_errors() -> Iterator[None]:
    # tracking と CLI 不在の処理に元の OS 例外を渡し、起動後の失敗と区別する。
    try:
        yield
    except OSError as exc:
        setattr(exc, "cmoc_process_start_failed", True)
        raise


def _run_subprocess_with_started_callback(
    argv: list[str],
    process_started_callback: Callable[[], None] | None,
    *,
    cancellation: threading.Event | None = None,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Popen 後に TUI の process 起動境界を通知してから Codex を待つ。"""
    input_data = kwargs.pop("input", None)
    capture_output = kwargs.pop("capture_output", False)
    check = kwargs.pop("check", False)
    timeout = kwargs.pop("timeout", None)
    stdout_line_callback = kwargs.pop("stdout_line_callback", None)
    stdout_destination = None
    if stdout_line_callback is not None:
        stdout_destination = kwargs["stdout"]
        kwargs["stdout"] = subprocess.PIPE
    if input_data is not None:
        if kwargs.get("stdin") is not None:
            raise ValueError("stdin and input arguments may not both be used.")
        kwargs["stdin"] = subprocess.PIPE
    if capture_output:
        if kwargs.get("stdout") is not None or kwargs.get("stderr") is not None:
            raise ValueError(
                "stdout and stderr arguments may not be used with capture_output."
            )
        kwargs.setdefault("stdout", subprocess.PIPE)
        kwargs.setdefault("stderr", subprocess.PIPE)

    if cancellation is not None or timeout is not None:
        kwargs["start_new_session"] = True
    try:
        with _process_start_errors():
            process = subprocess.Popen(argv, **kwargs)
    except FileNotFoundError:
        # CLI 不在と cwd 不在の区別は外側の共通判定を維持する。
        raise
    except OSError as exc:
        raise CmocError(
            "Codex subprocess を起動できませんでした。",
            ["Codex CLI の実行権限と実行環境を確認してください。"],
            repr(exc),
        ) from exc
    try:
        try:
            # {{work-root}}/spec/app_spec/windows_toast_notification.md
            # Popen が成功した後だけ TUI process 起動済みとして扱い、起動前の
            # KeyboardInterrupt を terminal failure notification の対象に残す。
            if process_started_callback is not None:
                process_started_callback()
            stdout, stderr = _communicate_codex_process(
                process,
                input_data,
                timeout,
                cancellation,
                stdout_line_callback=stdout_line_callback,
                stdout_destination=stdout_destination,
            )
        except BaseException as exc:
            if kwargs.get("start_new_session"):
                try:
                    _kill_codex_process_group(process)
                except Exception as stop_error:
                    detail = format_codex_call_error(stop_error)
                    # group の停止不能を成功へ変換せず、直接所有する child だけ回収する。
                    # Popen.__exit__ の無期限 wait へ渡して自然完了を待たない。
                    try:
                        if process.poll() is None:
                            process.kill()
                        process.wait(timeout=5)
                    except Exception as reap_error:
                        detail += f"\nchild reap failed: {reap_error!r}"
                    raise CodexProcessStopError(
                        "Codex subprocess の停止を確認できませんでした。",
                        ["残存 process と診断ログを確認してください。"],
                        f"pid: {process.pid}\n{detail}",
                    ) from stop_error
            else:
                process.kill()
            _collect_stopped_process(process, exc)
            raise

        returncode = process.wait()
        if check and returncode:
            raise subprocess.CalledProcessError(
                returncode,
                argv,
                output=stdout,
                stderr=stderr,
            )
    finally:
        # communicate を完遂できなかった経路も、親が所有する pipe は閉じる。
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _collect_stopped_process(
    process: subprocess.Popen[Any], error: BaseException
) -> None:
    # tracking の有無にかかわらず、停止後に回収できた診断と終了状態を引き継ぐ。
    stdout, stderr = process.communicate()
    setattr(error, "cmoc_process_returncode", process.returncode)
    setattr(error, "cmoc_process_stdout", stdout)
    setattr(error, "cmoc_process_stderr", stderr)


def _kill_codex_process_group(process: subprocess.Popen[Any]) -> None:
    # communicate は KeyboardInterrupt の配送前に child を reap し得る。
    # 終了済み leader の PGID を再利用された group へ送ってはいけない。
    if process.poll() is not None:
        if process_group_has_running_member(process.pid):
            raise _unverified_process_group_error(process.pid)
        return
    # Native CLI の test/tool は別 group なので、親を壊す前に子も停止・確認する。
    start = process_start_time(process.pid)
    if start is None:
        raise _unverified_process_group_error(process.pid)
    stop_process_group(
        process.pid,
        expected_leader=(process.pid, start),
        expected_members=((process.pid, start),),
    )


def _communicate_codex_process(
    process: subprocess.Popen[Any],
    input_data: Any,
    timeout: float | None,
    cancellation: threading.Event | None,
    *,
    stdout_line_callback: Callable[[bytes], None] | None = None,
    stdout_destination: Any = None,
) -> tuple[Any, Any]:
    # 初回 exec の UUID は process 終了を待たず保存・確保する。TUI は監視しない。
    if stdout_line_callback is not None:
        assert input_data is None and process.stdout is not None
        deadline = time.monotonic() + timeout if timeout is not None else None
        pending = b""
        while True:
            if cancellation is not None and cancellation.is_set():
                raise KeyboardInterrupt
            if deadline is not None and time.monotonic() >= deadline:
                assert timeout is not None
                raise subprocess.TimeoutExpired(process.args, timeout)
            readable, _, _ = select.select([process.stdout], [], [], 0.1)
            if not readable:
                continue
            chunk = os.read(process.stdout.fileno(), 65536)
            # デコード前に記録し、文字の途中で分割された chunk も行単位で渡す。
            stdout_destination.write(chunk)
            stdout_destination.flush()
            pending += chunk
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                stdout_line_callback(line)
            if not chunk:
                if pending:
                    stdout_line_callback(pending)
                break
        # stdout の EOF だけで process 終了を代用しない。
        while process.poll() is None:
            if cancellation is not None and cancellation.is_set():
                raise KeyboardInterrupt
            if deadline is not None and time.monotonic() >= deadline:
                assert timeout is not None
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                process.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                continue
        return None, None
    # timeout は probe 一回の期限であり、回復待ち全体の期限ではない。
    if timeout is None and cancellation is None:
        return process.communicate(input_data)
    deadline = time.monotonic() + timeout if timeout is not None else None
    while True:
        if cancellation is not None and cancellation.is_set():
            raise KeyboardInterrupt
        remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
        interval = remaining
        if cancellation is not None:
            interval = min(remaining, 0.1) if remaining is not None else 0.1
        try:
            result = process.communicate(input_data, timeout=interval)
            # 終了済み child は reap 済みなので group signal を送らない。
            # 呼び出し側が結果を受理する前に、再度中断状態を確認する。
            return result
        except subprocess.TimeoutExpired:
            if deadline is not None and time.monotonic() >= deadline:
                raise
            input_data = None


def _is_missing_codex_executable(
    exc: FileNotFoundError, argv: list[str], kwargs: dict[str, Any]
) -> bool:
    """FileNotFoundError が Codex executable の不在を示すか判定する。"""
    if argv[:1] != ["codex"]:
        return False
    if exc.filename is None:
        # テスト double などが filename を設定しない FileNotFoundError を許容する。
        return True
    # {{work-root}}/spec/dev_rule/coding_rule.md
    # subprocess の cwd key は API 名として維持し、内部値には process の役割を付ける。
    codex_process_cwd = kwargs.get("cwd")
    if codex_process_cwd is not None and not isinstance(codex_process_cwd, int):
        try:
            if not Path(codex_process_cwd).is_dir():
                return False
        except OSError, TypeError:
            return False
    return os.fsdecode(exc.filename) == argv[0]


def set_run_process_tracking_path(path: Path | None) -> Path | None:
    """editing run 実行中だけ有効な process-local tracking path を差し替える。"""
    global _active_run_process_tracking_path
    old_path = _active_run_process_tracking_path
    _active_run_process_tracking_path = path
    return old_path


def run_tracked_codex_subprocess(
    argv: list[str],
    tracking_path: Path,
    *,
    process_started_callback: Callable[[], None] | None = None,
    cancellation: threading.Event | None = None,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """run abandon が止められるよう Codex subprocess group を記録する。"""
    timeout = kwargs.pop("timeout", None)
    input_data = kwargs.pop("input", None)
    capture_output = kwargs.pop("capture_output", False)
    check = kwargs.pop("check", False)
    stdout_line_callback = kwargs.pop("stdout_line_callback", None)
    stdout_destination = None
    if stdout_line_callback is not None:
        stdout_destination = kwargs["stdout"]
        kwargs["stdout"] = subprocess.PIPE
    if input_data is not None:
        if kwargs.get("stdin") is not None:
            raise ValueError("stdin and input arguments may not both be used.")
        kwargs["stdin"] = subprocess.PIPE
    if capture_output:
        kwargs.setdefault("stdout", subprocess.PIPE)
        kwargs.setdefault("stderr", subprocess.PIPE)
    process: subprocess.Popen[Any] | None = None
    cleanup_expected_leader: tuple[int, int] | None = None
    cleanup_expected_members: tuple[tuple[int, int], ...] | None = None
    tracked_start_time: int | None = None
    # {{work-root}}/spec/app_spec/sub_command/editing_run.md
    # Popen と child 行の登録だけを遅延させ、exec 後の child は通常の SIGTERM を受ける。
    previous_sigterm_handler = signal.getsignal(signal.SIGTERM)
    sigterm_pending = False

    def _defer_sigterm(_signum: int, _frame: FrameType | None) -> None:
        """tracking情報の登録が終わるまでSIGTERMを保留する。"""
        nonlocal sigterm_pending
        sigterm_pending = True

    def _restore_sigterm_handler() -> None:
        """保留した SIGTERM を setup 成否にかかわらず復元する。"""
        signal.signal(signal.SIGTERM, previous_sigterm_handler)
        if sigterm_pending and previous_sigterm_handler != signal.SIG_IGN:
            # {{work-root}}/spec/app_spec/sub_command/editing_run.md
            # Popen/child 行登録の途中だけ signal を遅延し、setup 失敗時も元の
            # handler へ再配送して run の中断を握りつぶさない。
            os.kill(os.getpid(), signal.SIGTERM)

    signal.signal(signal.SIGTERM, _defer_sigterm)
    try:
        try:
            with run_process_id_file_lock(tracking_path):
                _read_tracked_process_file(tracking_path)
                with _process_start_errors():
                    process = subprocess.Popen(argv, start_new_session=True, **kwargs)
                # {{work-root}}/spec/app_spec/sub_command/editing_run.md
                # tracking 更新に失敗しても、後から PGID を再探索して別 group を停止しない
                # よう、Popen 直後の identity snapshot を cleanup に引き継ぐ。
                cleanup_start_time = process_start_time(process.pid)
                if cleanup_start_time is not None:
                    cleanup_expected_leader = (process.pid, cleanup_start_time)
                cleanup_expected_members = process_group_members(process.pid)
                if (
                    cleanup_expected_members is not None
                    and cleanup_expected_leader is not None
                    and cleanup_expected_leader not in cleanup_expected_members
                ):
                    # process_group_members は zombie leader を snapshot から除く。
                    # leader 終了後も descendant が残る場合に、既知の leader identity
                    # を落とすと stop_process_group が安全な group 停止を拒否する。
                    cleanup_expected_members = (
                        *cleanup_expected_members,
                        cleanup_expected_leader,
                    )
                if process_started_callback is not None:
                    # {{work-root}}/spec/app_spec/windows_toast_notification.md
                    # Popen 成功直後に起動境界を通知し、tracking 更新中の中断も
                    # すでに起動した TUI の終了として区別する。cleanup 用 identity は
                    # callback 自体が失敗しても利用できるよう先に確保する。
                    process_started_callback()
                tracked_start_time = _record_tracked_child_process(
                    tracking_path, process.pid, process_group_id=process.pid
                )
        except BaseException as exc:
            if process is None:
                raise
            try:
                if cleanup_expected_members is None or cleanup_expected_leader is None:
                    # {{work-root}}/spec/app_spec/sub_command/editing_run.md
                    # leader の identity を取得できない snapshot を停止済みと
                    # 扱うと、live child の process.wait() だけを無期限に待つ。
                    # group 停止を証明できない場合は outer fallback の Popen child
                    # kill/reap へ渡し、未確認の group cleanup を成功扱いしない。
                    raise CmocError(
                        "実行中 Codex subprocess の process group を確認できません。",
                        ["Codex subprocess を手動で停止してから再実行してください。"],
                        f"pid: {process.pid}",
                    )
                stop_process_group(
                    process.pid,
                    expected_leader=cleanup_expected_leader,
                    expected_members=cleanup_expected_members,
                )
                process.wait()
            except BaseException as cleanup_exc:
                try:
                    # {{work-root}}/spec/app_spec/sub_command/editing_run.md
                    # process group cleanup が完了しない場合は PGID を推測して signal せず、
                    # Popen が直接保持する child だけを停止してから reap する。
                    if process.poll() is None:
                        process.kill()
                    process.wait()
                except BaseException as reap_exc:
                    raise CmocError(
                        "run process tracking を更新できません。",
                        [
                            "run process tracking file の権限と保存先を確認してください。",
                            "Codex subprocess の停止にも失敗しました。",
                        ],
                        f"path: {tracking_path}\nerror: {exc}\n"
                        f"cleanup: {cleanup_exc}\nreap: {reap_exc}",
                    ) from reap_exc
                raise CmocError(
                    "run process tracking を更新できません。",
                    [
                        "run process tracking file の権限と保存先を確認してください。",
                        "Codex subprocess の停止にも失敗しました。",
                    ],
                    f"path: {tracking_path}\nerror: {exc}\ncleanup: {cleanup_exc}",
                ) from cleanup_exc
            if isinstance(exc, OSError):
                raise CmocError(
                    "run process tracking を更新できません。",
                    ["run process tracking file の権限と保存先を確認してください。"],
                    f"path: {tracking_path}\nerror: {exc}",
                ) from exc
            raise
    finally:
        _restore_sigterm_handler()
    try:
        try:
            stdout, stderr = _communicate_codex_process(
                process,
                input_data,
                timeout,
                cancellation,
                stdout_line_callback=stdout_line_callback,
                stdout_destination=stdout_destination,
            )
        except BaseException as exc:
            if stdout_line_callback is None and (
                not isinstance(exc, (subprocess.TimeoutExpired, KeyboardInterrupt))
                or (timeout is None and cancellation is None)
            ):
                # 通常の tracked call の終了処理は workload の責務に保つ。
                raise
            _kill_codex_process_group(process)
            _collect_stopped_process(process, exc)
            raise
        result = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
        if check and result.returncode:
            raise subprocess.CalledProcessError(
                result.returncode,
                argv,
                output=stdout,
                stderr=stderr,
            )
        return result
    finally:
        # {{work-root}}/spec/app_spec/sub_command/editing_run.md
        # leader 終了後も descendant が group に残る間は tracking を保持する。
        if (
            process.poll() is not None
            and not process_group_has_running_member(process.pid)
            and tracked_start_time is not None
        ):
            try:
                _remove_tracked_child_process(
                    tracking_path,
                    process.pid,
                    tracked_start_time,
                    process.pid,
                )
            except OSError as exc:
                raise CmocError(
                    "run process tracking を更新できません。",
                    ["run process tracking file の権限と保存先を確認してください。"],
                    f"path: {tracking_path}\nerror: {exc}",
                ) from exc


def _record_tracked_child_process(
    path: Path, process_id: int, process_group_id: int | None = None
) -> int:
    """Codex child の identity を tracking file へ保存し、start time を返す。"""
    # 検証済みの行を更新にも使い、同じ tracking file の再読・再分割を省く。
    lines = _read_tracked_process_file(path)
    start_time = process_start_time(process_id)
    if start_time is None:
        raise OSError(f"process {process_id} start time is unavailable")
    group_id = process_id if process_group_id is None else process_group_id
    child_line = f"child {process_id} {start_time} {group_id}"
    lines = [line for line in lines if not line.startswith(f"child {process_id} ")]
    lines.append(child_line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return start_time


def _remove_tracked_child_process(
    path: Path,
    process_id: int,
    expected_start_time: int,
    expected_group_id: int | None = None,
) -> None:
    """同じ identity の終了済み Codex child を tracking file から除く。"""
    with run_process_id_file_lock(path):
        if not path.exists():
            return

        # {{work-root}}/spec/app_spec/sub_command/editing_run.md
        # PID は再利用されるため、古い child の cleanup で新しい tracking 行を消さない。
        def is_same_child(line: str) -> bool:
            """PID 再利用後に登録された新しい child 行を保持する。"""
            parts = line.split()
            if len(parts) not in {3, 4} or parts[0] != "child":
                return False
            try:
                if int(parts[1]) != process_id or int(parts[2]) != expected_start_time:
                    return False
                return (
                    expected_group_id is None
                    or len(parts) == 3
                    or int(parts[3]) == expected_group_id
                )
            except ValueError:
                return False

        lines = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if not is_same_child(line)
        ]
        path.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")


def prepare_schema(root: Path, schema_source_path: Path) -> tuple[Path, str]:
    """schema を内容 hash store へ配置し、保存先と検証用の本文を返す。"""
    # {{work-root}}/spec/app_spec/codex_exec_rule.md
    # hash path と保存本文を schema source の UTF-8 bytes に一致させるため、
    # Path.read_text() の改行変換を通さない。
    schema_text = schema_source_path.read_bytes().decode("utf-8")
    schema_path = write_hashed_file(schema_store_dir(root), "", ".json", schema_text)
    return schema_path, schema_text


_CAPACITY_ERROR_MARKER = "Selected model is at capacity"
_QUOTA_ERROR_MARKERS = (
    "Quota exceeded",
    "You've hit your usage limit",
    "out of credits",
    "You hit your spend cap",
)


def _failure_outcome(message: object) -> CodexOutcome:
    # top-level CLI error 診断だけを分類し、tool/command の本文には適用しない。
    if not isinstance(message, str):
        return "failed"
    quota = any(marker in message for marker in _QUOTA_ERROR_MARKERS)
    capacity = _CAPACITY_ERROR_MARKER in message
    if quota and not capacity:
        return "quota"
    if capacity and not quota:
        return "transient"
    return "failed"


@dataclass(frozen=True)
class CodexCallInspection:
    """単一の stdout から得た終端判定、実際の会話 ID 通知と診断。"""

    outcome: CodexOutcome
    session_id: str | None
    diagnostics: str


def inspect_codex_call(
    stdout_text: str, returncode: int, *, resume_session_id: str | None = None
) -> CodexCallInspection:
    """全行の整合性を確かめ、再開先を今回の ID 通知と区別して返す。"""
    # LF だけで区切り、JSON 文字列内の Unicode 改行や末尾の行終端を誤認しない。
    session_id = None
    messages: list[str] = []
    errors: list[CodexOutcome] = []
    terminal: str | None = None
    final_failure: CodexOutcome = "failed"
    invalid = False
    for number, raw in enumerate(StringIO(stdout_text), 1):
        line = raw.removesuffix("\n")
        try:
            item = json.loads(line, parse_constant=reject_non_json_constant)
        except ValueError, RecursionError:
            messages.append(
                f"line {number}: malformed JSONL event (invalid JSON): {line}"
            )
            invalid = True
            continue
        if not isinstance(item, dict):
            messages.append(
                f"line {number}: malformed JSONL event (expected object): {line}"
            )
            invalid = True
            continue

        # CLI の明示した診断は、成否にかかわらず後で調べられるようにする。
        message = item.get("message")
        if isinstance(message, str):
            messages.append(message)
        error = item.get("error")
        detail = error.get("message") if isinstance(error, dict) else None
        if isinstance(detail, str):
            messages.append(detail)

        # 同じ ID の再通知を許し、矛盾する ID から再開先を選ばない。
        event_type = item.get("type")
        if not isinstance(event_type, str):
            messages.append(f"line {number}: invalid event type")
            invalid = True
        elif event_type == "thread.started":
            value = item.get("thread_id")
            if not isinstance(value, str) or not value.strip():
                messages.append(f"line {number}: missing or invalid thread_id")
                invalid = True
            elif session_id is not None and value != session_id:
                messages.append(f"line {number}: conflicting thread_id")
                invalid = True
            elif resume_session_id is not None and value != resume_session_id:
                messages.append(f"line {number}: thread_id differs from resume target")
                invalid = True
            else:
                session_id = value
        elif event_type in {"turn.completed", "turn.failed"}:
            if terminal is not None:
                messages.append(f"line {number}: multiple terminal events")
                invalid = True
            terminal = event_type
            if event_type == "turn.failed":
                final_failure = _failure_outcome(detail)
        elif terminal is not None and event_type in {"error", "turn.started"}:
            messages.append(f"line {number}: {event_type} after terminal event")
            invalid = True
        elif event_type == "error":
            errors.append(_failure_outcome(message))

    # 正常終了と成功終端を両方要求する。壊れた記録の一部から回復を判断しない。
    # Codex 0.155.1 の JSONL 終端と終了コードの対応
    # https://github.com/openai/codex/blob/be2951ea34f0d295ed0becf97079f92fa5f6950e/codex-rs/exec/src/event_processor_with_jsonl_output.rs#L506-L556
    # https://github.com/openai/codex/blob/be2951ea34f0d295ed0becf97079f92fa5f6950e/codex-rs/exec/src/lib.rs#L1243-L1264
    outcome: CodexOutcome = "failed"
    if invalid:
        session_id = None
    elif terminal == "turn.completed":
        if returncode == 0:
            outcome = "succeeded"
    elif terminal == "turn.failed":
        outcome = final_failure
    elif errors and len(set(errors)) == 1:
        outcome = errors[-1]
    return CodexCallInspection(outcome, session_id, "\n".join(messages))


def classify_codex_call(stdout_text: str, returncode: int) -> CodexOutcome:
    """終了状態と JSONL の終端を照合し、成功または回復待ちの理由を返す。"""
    # 個別の呼び出しと同じ規則で検査する。
    return inspect_codex_call(stdout_text, returncode).outcome


def codex_error_text(stdout_text: str, stderr_text: str) -> str:
    """標準エラーに JSONL の診断と異常行の位置を添える。"""
    # 診断の抽出には終了コードを使わない。
    return "\n".join((stderr_text, inspect_codex_call(stdout_text, 0).diagnostics))


def extract_resume_token(stdout_text: str) -> str | None:
    """整合した JSONL で実際に通知された会話 ID だけを返す。"""
    # 終端が失敗でも、回復後に再開する会話を特定できる。
    return inspect_codex_call(stdout_text, 0).session_id
