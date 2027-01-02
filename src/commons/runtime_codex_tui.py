"""TUI の初回 exec と、保存済み会話への対話移行を管理する。"""

import json
import os
import sys
import threading
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import UUID

from reference.mcp.editor_input_handoff.body import EditorInputHandoffSource

from basic.acp import AgentCallParameter, TuiResumeTarget
from basic.path_model import AgentCallPathContext
from config.cmoc_config import CmocConfig

from .runtime_cli import defer_update_notice, mark_current_tui_process_started
from .runtime_codex_exec import TUI_REQUEST_BUILDERS, run_codex_exec
from .runtime_codex_logging import (
    TUI_MCP_FIELDS,
    TUI_RECORD_VERSION,
    format_codex_call_error,
    tui_mcp_settings,
)
from .runtime_codex_profile import (
    McpConfigurationError,
    codex_subprocess_env,
    inspect_codex_call,
    matches_tui_mcp_args,
    prepare_codex_override_args,
    reserve_validation_record,
    resolve_codex_home,
    run_codex_subprocess,
    validate_codex_home,
)
from .runtime_codex_recovery import (
    check_recovery_interruption,
    current_recovery_cancellation,
    install_recovery_interruption,
)
from .runtime_codex_session import CodexSessionLease
from .runtime_config import load_config
from .runtime_doctor import run_doctor_preprocess
from .runtime_editor_input_handoff_protocol import editor_input_handoff_subprocess_env
from .runtime_errors import CmocError, TuiStartupCancelled
from .runtime_feedback import begin_feedback_call
from .runtime_ids import is_common_id, new_id
from .runtime_json_schema import reject_non_json_constant
from .runtime_logging import current_execution_id, current_subcommand_logger
from .runtime_paths import codex_log_dir, logs_dir, timestamp, work_root
from .runtime_results import CodexExecResult, CommandResult
from .runtime_windows_toast import (
    create_tui_notification_callback,
    notify_terminal_result,
)

_NEW_TUI_ACTION = "cmoc tui を新規に起動し、エディタに依頼を入力してください。"
_KIND_AND_MODE = ("agent_call_kind", "file_access_mode")
_ACCESS_FIELDS = (*_KIND_AND_MODE, *TUI_MCP_FIELDS)
_WORKLOAD_FIELDS = (
    "tui_record_version",
    "subcommand",
    *_ACCESS_FIELDS,
    "cwd",
    "work_root",
    "repo_root",
    "codex_home",
)


def _kind(parameter: AgentCallParameter) -> str:
    """正本 builder に対応する workload を識別する。"""
    # 起動管理に別の workload 分類や設定 entry を持ち込まない。
    for kind, builder in TUI_REQUEST_BUILDERS.items():
        if parameter.agent_call_kind == builder.__name__:
            return kind
    raise CmocError(
        "TUI workload の agent call 種別が不正です。",
        ["TUI workload の builder が返したパラメータを使用してください。"],
        f"agent_call_kind: {parameter.agent_call_kind}",
    )


def _parse_log_record(text: str) -> dict[str, Any]:
    # サブコマンドと個々の call の記録には JSON オブジェクトを要求する。
    try:
        record = json.loads(text, parse_constant=reject_non_json_constant)
    except RecursionError as exc:
        raise ValueError("log record is too deeply nested") from exc
    if not isinstance(record, dict):
        raise ValueError("expected a JSON object in the log")
    return record


def _read_resume_log(source: Path) -> list[dict[str, Any]]:
    # ID の確保前と確保後で同じ JSON Lines の境界を使い、文字列内の区切りを保つ。
    with source.open(encoding="utf-8", newline="\n") as stream:
        return [_parse_log_record(line) for line in stream]


def _initial_session_id(stdout_path: Path, returncode: int) -> str:
    """初回の成功と、一意に特定できる会話 UUID を同じ記録で確認する。"""
    # 初回 exec と同じ原文で検査し、JSON の空白である CR を LF に変換しない。
    stdout = stdout_path.read_text(encoding="utf-8", newline="")
    inspection = inspect_codex_call(stdout, returncode)
    if inspection.outcome != "succeeded":
        raise ValueError("initial exec did not succeed")
    value = inspection.session_id
    if value is None or str(UUID(value)) != value:
        raise ValueError("initial session ID is not a canonical UUID")
    return value


def _event(phase: str, record: dict[str, Any], **fields: Any) -> None:
    """今回の起動段階と、確定した事実を即時保存する。"""
    # この境界だけが、動的な call 記録を JSONL logger へ渡す。
    logger = current_subcommand_logger()
    if logger is not None:
        logger.event("tui_startup", phase=phase, **{**record, **fields})


def _context(
    parameter: AgentCallParameter, paths: AgentCallPathContext
) -> dict[str, Any]:
    """workload の cwd から導出済みの context を今回の実行記録に使う。"""
    # 起動準備と同じ root を記録し、ログのためだけの Git 探索を繰り返さない。
    logger = current_subcommand_logger()
    return {
        "tui_record_version": TUI_RECORD_VERSION,
        "execution_id": logger.execution_id if logger else None,
        "subcommand": logger.command if logger else None,
        "tui_kind": _kind(parameter),
        "agent_call_kind": parameter.agent_call_kind,
        "file_access_mode": parameter.file_access_mode.value,
        **tui_mcp_settings(parameter),
        "cwd": str(paths.agent_call_cwd.resolve()),
        "work_root": str(paths.work_root),
        "repo_root": str(paths.repo_root),
        "codex_home": str(resolve_codex_home(paths.agent_call_cwd).resolve()),
        "resumed_from_execution_id": None,
    }


def _initial_evidence(
    result: CodexExecResult, record: dict[str, Any], parameter: AgentCallParameter
) -> dict[str, Any]:
    """終了済み初回の成功と、会話・保存記録の対応を照合する。"""
    # exec の終了結果と、保存済みの終端情報を両方確認してから移行する。
    call = _parse_log_record(result.call_log_path.read_text(encoding="utf-8"))
    session_id = _initial_session_id(result.stdout_log_path, result.returncode)
    if not result.output_path.is_file():
        raise ValueError("initial output was not saved")
    _check_call_permissions(parameter, call, record, result.call_log_path.parent)
    return {
        "initial_status": "succeeded",
        "initial_process_state": "exited",
        "initial_returncode": result.returncode,
        "initial_session_id": session_id,
        "initial_execution_id": call["execution_id"],
        "initial_agent_call_id": call["agent_call_id"],
        "initial_codex_call_id": call["codex_call_id"],
        "initial_call_log_path": str(result.call_log_path.resolve()),
        "initial_prompt_log_path": str(result.prompt_log_path.resolve()),
        "initial_stdout_log_path": str(result.stdout_log_path.resolve()),
        "initial_stderr_log_path": str(result.stderr_log_path.resolve()),
        "initial_output_path": str(result.output_path.resolve()),
    }


def _access_error(record: dict[str, Any], condition: str) -> CmocError:
    # 旧権限で始めた会話を新しい権限に切り替えず、新規入力は人間に委ねる。
    actions = ["対象の実行 ID と診断ログを確認してください。"]
    if record["tui_kind"] == "tui":
        actions.append(_NEW_TUI_ACTION)
    detail = f"execution_id: {record['execution_id']}\nfailed condition: {condition}"
    if record["execution_id"] and isinstance(record.get("repo_root"), str):
        source = logs_dir(Path(record["repo_root"])) / f"{record['execution_id']}.jsonl"
        detail += f"\nsource_log: {source}"
    return CmocError(
        "TUI の再開条件を満たしません。呼び出し種別、編集範囲または MCP の利用条件が一致せず、元の権限を保持できません。",
        actions,
        detail,
    )


def _check_call_permissions(
    parameter: AgentCallParameter,
    call: dict[str, Any],
    record: dict[str, Any],
    directory: Path,
) -> None:
    # 同一 mode でも、提供する tool や検証先が異なる会話には移行しない。
    _check_record_fields(call, record, _ACCESS_FIELDS)
    if not matches_tui_mcp_args(
        parameter, call.get("argv"), directory, call["agent_call_id"]
    ):
        raise _access_error(
            record, f"inconsistent MCP settings: {call['codex_call_id']}"
        )


def _matches_resume(parameter: AgentCallParameter, record: dict[str, Any]) -> bool:
    """再開用 builder が元の権限を保つことを確認し、作業先と会話 ID を照合する。"""
    # 旧 assist の MCP は保存された call の引数で照合する。
    _check_record_fields(
        {
            "agent_call_kind": parameter.agent_call_kind,
            "file_access_mode": parameter.file_access_mode.value,
            **tui_mcp_settings(parameter),
        },
        record,
        _KIND_AND_MODE if record["tui_record_version"] == 3 else _ACCESS_FIELDS,
    )
    return (
        str(parameter.agent_call_cwd),
        parameter.tui_resume_session_id,
    ) == (
        record["cwd"],
        record.get("initial_session_id", record["fixed_session_id"]),
    )


def _run_codex_tui_process(
    parameter: AgentCallParameter,
    *,
    root: Path,
    config: CmocConfig,
    purpose: str,
    record: dict[str, Any],
    lease: CodexSessionLease,
) -> CommandResult:
    """固定した ID を prompt なしで開き、端末を継承して process 終了を待つ。"""
    # argv・設定・接続は今回の process に属し、過去の call から再使用しない。
    assert parameter.prompt is None
    assert parameter.tui_resume_session_id is not None
    paths = AgentCallPathContext(parameter.agent_call_cwd)
    codex_home = resolve_codex_home(paths.agent_call_cwd)
    # 初回と同じ制約であることを、自動移行でも process の準備前に確かめる。
    if (
        not _matches_resume(parameter, record)
        or str(paths.agent_call_cwd) != record["cwd"]
        or str(paths.work_root) != record["work_root"]
        or str(paths.repo_root) != record["repo_root"]
        or str(codex_home.resolve()) != record["codex_home"]
    ):
        raise CmocError(
            "TUI の再開条件が元の記録と一致しません。",
            ["作業先・権限と初回の起動記録を確認してください。"],
            f"execution_id: {record['execution_id']}",
        )
    validate_codex_home(codex_home)
    agent_call_id = new_id(root, "ac")
    codex_call_id = new_id(root, "cc")
    directory = codex_log_dir(root) / record["execution_id"]
    directory.mkdir(parents=True, exist_ok=True)
    call_path = directory / f"{codex_call_id}_call.json"
    logger = current_subcommand_logger()
    context = {
        **{
            key: value
            for key, value in record.items()
            if key not in {"tui_process_state", "tui_returncode"}
        },
        "agent_call_id": agent_call_id,
        "codex_call_id": codex_call_id,
        "call_log_path": str(call_path.resolve()),
        "prompt_log_path": None,
    }
    callback = None
    feedback_call = None
    call: dict[str, Any] = {}
    attempted = False
    try:
        validation_record = reserve_validation_record(
            parameter, directory, agent_call_id
        )
        overrides = None
        # 通知の準備・符号化失敗は通知だけを無効化し、TUI 起動を継続する。
        try:
            callback = create_tui_notification_callback(
                record["subcommand"] or purpose, root, parameter.tui_resume_session_id
            )
            if callback is not None:
                overrides = prepare_codex_override_args(
                    parameter,
                    config,
                    notification_command=callback.command,
                    validation_record_path=validation_record,
                )
        except Exception:
            pass
        # 通知付きの構築が成功した場合は、同じ設定を再構築しない。
        if overrides is None:
            overrides = prepare_codex_override_args(
                parameter,
                config,
                validation_record_path=validation_record,
            )
        # 0.180.0 は今回の override と指定 ID を使い、ID が見つからなければ終了する。
        # https://github.com/openai/codex/blob/cc8ab2ea5654c15673ca3095fee461c88429a0c3/codex-rs/cli/src/main.rs#L2727-L2755
        # https://github.com/openai/codex/blob/cc8ab2ea5654c15673ca3095fee461c88429a0c3/codex-rs/tui/src/lib.rs#L1801-L1829
        argv = [
            "codex",
            *overrides,
            "--cd",
            str(paths.agent_call_cwd),
            "resume",
            parameter.tui_resume_session_id,
        ]
        call_config = config.codex.agent_calls[parameter.agent_call_kind]
        call = {
            **context,
            "purpose": purpose,
            "timestamp": timestamp(),
            "argv": argv,
            "model_provider": call_config.model_provider,
            "model": call_config.model,
            "reasoning_effort": call_config.reasoning_effort,
            "process_state": "prepared",
            "returncode": None,
        }

        def save_state(state: str, returncode: int | None = None) -> None:
            # 生成前・生成後・終了後を同じ call と外側の実行へ対応付ける。
            record["tui_process_state"] = state
            record["tui_returncode"] = returncode
            call.update(process_state=state, returncode=returncode)
            call_path.write_text(
                json.dumps(call, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )

        save_state("prepared")
        if logger is not None:
            logger.event("tui_process_prepared", **context, process_state="prepared")
        feedback_call = begin_feedback_call(
            agent_call_cwd=paths.agent_call_cwd,
            agent_call_id=agent_call_id,
            agent_call_kind=parameter.agent_call_kind,
            codex_call_id=codex_call_id,
            codex_session_id=parameter.tui_resume_session_id,
            log_paths=[call_path],
            file_access_mode=parameter.file_access_mode.value,
            enable_feedback_reporting=parameter.enable_feedback_reporting,
        )
        environment = feedback_call.subprocess_env(codex_subprocess_env(codex_home))
        if parameter.enable_editor_input_handoff_mcp:
            source = None
            if logger is not None:
                source = EditorInputHandoffSource(
                    logger.command,
                    record["execution_id"],
                    codex_call_id,
                    logger.path.resolve(),
                )
                logger.event(
                    "editor_input_handoff_source",
                    subcommand=source.subcommand,
                    execution_id=source.execution_id,
                    codex_call_id=source.codex_call_id,
                    sub_command_log_path=str(source.sub_command_log_path),
                    call_log_path=str(call_path.resolve()),
                )
            environment = editor_input_handoff_subprocess_env(
                environment, paths.repo_root, source
            )

        def process_started() -> None:
            # Popen 成功だけを記録し、会話・入力可能状態は監視しない。
            lease.process_started()
            record["tui_process_state"] = "started"
            mark_current_tui_process_started()
            save_state("started")
            if logger is not None:
                logger.event("tui_process_started", **context, process_state="started")
            if (
                record.get("initial_status") == "succeeded"
                and record["resumed_from_execution_id"] is None
            ):
                try:
                    notify_terminal_result(
                        record["subcommand"] or purpose, root, "initial_completed"
                    )
                except BaseException:
                    pass

        try:
            attempted = True
            with defer_update_notice():
                result = run_codex_subprocess(
                    argv,
                    cwd=paths.agent_call_cwd,
                    env=environment,
                    process_started_callback=process_started,
                )
        except BaseException as exc:
            stopped_returncode = getattr(exc, "cmoc_process_returncode", None)
            if isinstance(stopped_returncode, int):
                lease.process_stopped()
                save_state("exited", stopped_returncode)
            elif record["tui_process_state"] == "started":
                save_state("unknown")
            else:
                call["error"] = format_codex_call_error(exc)
                save_state("spawn_failed")
            raise
        else:
            lease.process_stopped()
            save_state("exited", result.returncode)
        finally:
            if logger is not None:
                logger.event(
                    "tui_process_finished",
                    **context,
                    process_state=record["tui_process_state"],
                    returncode=record["tui_returncode"],
                    error=call.get("error"),
                )
        if result.returncode != 0:
            raise CmocError(
                "Codex TUI が異常終了しました。",
                ["対象の実行 ID と Codex call log を確認してください。"],
                f"session_id: {parameter.tui_resume_session_id}\ncall_log: {call_path}\nreturncode: {result.returncode}",
            )
        return CommandResult(result.returncode, "", "")
    finally:
        try:
            # 起動前の接続準備失敗も、生成失敗と区別して終了記録に残す。
            if call and not attempted:
                record["tui_process_state"] = "not_started"
                call.update(process_state="not_started")
                call_path.write_text(
                    json.dumps(call, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                if logger is not None:
                    logger.event(
                        "tui_process_finished",
                        **context,
                        process_state="not_started",
                        returncode=None,
                    )
        finally:
            try:
                if feedback_call is not None:
                    feedback_call.close()
            finally:
                if callback is not None:
                    try:
                        callback.close()
                    except BaseException:
                        pass


def _resume(
    parameter: AgentCallParameter,
    root: Path,
    config: CmocConfig,
    purpose: str,
    record: dict[str, Any],
    lease: CodexSessionLease,
) -> CommandResult:
    """固定した ID と由来を起動前に保存し、実際の process 結果を保持する。"""
    # 初回 exec の ID と指定値を対応付け、観測した実会話とは記録しない。
    if record["execution_id"] is None:
        record["execution_id"] = current_execution_id(root)
    record.update(
        fixed_session_id=parameter.tui_resume_session_id,
        session_id_source=(
            {"kind": "resume", "execution_id": record["resumed_from_execution_id"]}
            if record["resumed_from_execution_id"] is not None
            else {
                "kind": "initial_exec",
                "codex_call_id": record.get("initial_codex_call_id"),
            }
        ),
        tui_process_state="not_started",
        tui_returncode=None,
    )
    _event("resume_prepared", record)
    try:
        result = _run_codex_tui_process(
            parameter,
            root=root,
            config=config,
            purpose=purpose,
            record=record,
            lease=lease,
        )
    except BaseException as exc:
        _event("tui_failed", record)
        if isinstance(exc, McpConfigurationError) and record["tui_kind"] == "tui":
            exc.next_actions.append(_NEW_TUI_ACTION)
        raise
    _event("tui_finished", record)
    return result


def run_codex_tui(
    parameter: AgentCallParameter,
    *,
    root: Path | None = None,
    config: CmocConfig | None = None,
    purpose: str = "codex tui",
) -> CommandResult:
    """完全 prompt を初回 exec で実行し、検査済み UUID への対話再開を準備する。"""
    # 補完 probe では、初回作業も再開の資源準備も開始しない。
    if "_CMOC_COMPLETE" in os.environ:
        return CommandResult(0, "", "")
    paths = AgentCallPathContext(parameter.agent_call_cwd)
    root = root or paths.repo_root
    validate_codex_home(resolve_codex_home(paths.agent_call_cwd))
    config = deepcopy(config or load_config(paths.work_root))
    with closing(CodexSessionLease(resolve_codex_home(paths.agent_call_cwd))) as lease:
        record = _context(parameter, paths)
        if parameter.prompt is None:
            assert parameter.tui_resume_session_id is not None
            lease.acquire(parameter.tui_resume_session_id)
            return _resume(parameter, root, config, purpose, record, lease)
        restore = None
        if (
            current_recovery_cancellation() is None
            and threading.current_thread() is threading.main_thread()
        ):
            restore = install_recovery_interruption()
        try:
            check_recovery_interruption()
            _event("initial_running", record)
            print("初回応答を生成中", file=sys.stderr, flush=True)
            result = run_codex_exec(
                parameter,
                root=root,
                config=config,
                purpose=purpose,
                tui_session_lease=lease,
            )
            check_recovery_interruption()
            try:
                record.update(_initial_evidence(result, record, parameter))
                if record["execution_id"] is None:
                    record["execution_id"] = record["initial_execution_id"]
            except (OSError, ValueError, KeyError, TypeError) as exc:
                _event("initial_record_failed", record)
                raise CmocError(
                    "初回 exec の再開に必要な記録を確認できません。",
                    ["Codex call log と保存出力を確認してください。"],
                    str(exc),
                ) from exc
            if (
                str(resolve_codex_home(paths.agent_call_cwd).resolve())
                != record["codex_home"]
            ):
                raise CmocError(
                    "Codex home が初回 exec の環境と一致しません。",
                    ["初回に使用した Codex home を確認してください。"],
                    record["codex_home"],
                )
            lease.acquire(record["initial_session_id"])
            resume = TUI_REQUEST_BUILDERS[record["tui_kind"]](
                resume=TuiResumeTarget(
                    record["initial_session_id"], paths.agent_call_cwd
                )
            )
            check_recovery_interruption()
        except KeyboardInterrupt as exc:
            _event("initial_cancelled", record, initial_status="cancelled")
            raise TuiStartupCancelled from exc
        except BaseException:
            _event("initial_failed", record)
            raise
        finally:
            if restore is not None:
                restore()
        return _resume(resume, root, config, purpose, record, lease)


def _check_record_fields(
    row: dict[str, Any], record: dict[str, Any], fields: tuple[str, ...]
) -> None:
    # JSON の false や 0.0 を整数の終了コード 0 と取り違えない。
    for key in fields:
        if key in TUI_MCP_FIELDS and record["tui_record_version"] == 3:
            if key in row or key in record:
                raise _access_error(record, f"unexpected legacy TUI {key}")
            continue
        if (
            key not in row
            or key not in record
            or type(row[key]) is not type(record[key])
            or row[key] != record[key]
        ):
            if key in _ACCESS_FIELDS:
                raise _access_error(record, f"missing or inconsistent TUI {key}")
            raise ValueError(f"inconsistent TUI {key}")


def _validate_initial_process_records(
    rows: list[dict[str, Any]], record: dict[str, Any]
) -> None:
    """今回実行した初回 exec と、引き継いだ成功の根拠を区別する。"""
    # 公開 resume は初回を再実行せず、自身のログに保存した根拠を使う。
    if record["resumed_from_execution_id"] is not None:
        if rows:
            raise ValueError("public resume unexpectedly contains an initial exec")
        return

    # 初回の開始記録はまだ UUID や call ID を持たない。
    if (
        not rows
        or rows[0]["event"] != "tui_startup"
        or rows[0]["phase"] != "initial_running"
    ):
        raise ValueError("initial startup record is missing")
    running, *initial = rows
    _check_record_fields(
        running, record, (*_WORKLOAD_FIELDS, "tui_kind", "resumed_from_execution_id")
    )
    if any(
        key.startswith("initial_") or key in {"fixed_session_id", "session_id_source"}
        for key in running
    ):
        raise ValueError("premature initial exec evidence")

    # process 生成と最初の UUID 取得は別の started 記録になる。成功は終了後だけ。
    session_id = record["initial_session_id"]
    stages = [
        (row["event"], row.get("process_state"), row["codex_session_id"], row["status"])
        for row in initial
    ]
    if stages != [
        ("tui_initial_exec", "prepared", None, None),
        ("tui_initial_exec", "started", None, None),
        ("tui_initial_exec", "started", session_id, None),
        ("codex_call", None, session_id, "succeeded"),
        ("tui_initial_exec", "exited", session_id, "succeeded"),
    ]:
        raise ValueError("initial exec lifecycle is incomplete or inconsistent")

    # call 結果と process 記録が同じ呼び出し・保存物を指すことを確かめる。
    for row in initial:
        if row["status"] is None:
            if row["returncode"] is not None:
                raise ValueError("premature initial process result")
        elif type(row["returncode"]) is not int or row["returncode"] != 0:
            raise ValueError("initial process success or exit is unconfirmed")
        if row["event"] == "tui_initial_exec":
            if row["cancel_requested"] is not False:
                raise ValueError("initial process cancellation is inconsistent")
            _check_record_fields(row, record, _WORKLOAD_FIELDS)
        else:
            _check_record_fields(row, record, ("agent_call_kind",))
            if row["resume_session_id"] is not None:
                raise ValueError("initial call workload is inconsistent")
        for key in (
            "execution_id",
            "agent_call_id",
            "codex_call_id",
            "call_log_path",
            "prompt_log_path",
            "stdout_log_path",
            "stderr_log_path",
            "output_path",
        ):
            if row[key] != record[f"initial_{key}"]:
                raise ValueError(f"initial process {key} is inconsistent")


def _validate_tui_process_records(
    rows: list[dict[str, Any]], record: dict[str, Any], root: Path
) -> dict[str, Any] | None:
    """生成と終了の対応を検査し、会話の内部状態を再開条件にしない。"""
    # 対話準備の時点では process は未起動で、終了コードも未確定。
    transition, *processes = rows
    if (
        transition["tui_process_state"] != "not_started"
        or transition["tui_returncode"] is not None
    ):
        raise ValueError("invalid TUI state before launch")

    # 準備から終了まで、初回の根拠・workload・環境・固定 ID を保つ。
    fields = (
        *_WORKLOAD_FIELDS,
        "execution_id",
        "tui_kind",
        "resumed_from_execution_id",
        "fixed_session_id",
        "session_id_source",
        *(key for key in record if key.startswith("initial_")),
    )

    for row in rows:
        _check_record_fields(row, record, fields)
    if record["fixed_session_id"] != record["initial_session_id"]:
        raise ValueError("fixed session ID differs from initial exec")
    resumed_from = record["resumed_from_execution_id"]
    if resumed_from is None:
        expected_source = {
            "kind": "initial_exec",
            "codex_call_id": record["initial_codex_call_id"],
        }
    else:
        if not is_common_id(resumed_from, "exec") or record["execution_id"] in (
            resumed_from,
            record["initial_execution_id"],
        ):
            raise ValueError("resume execution ID is inconsistent")
        expected_source = {"kind": "resume", "execution_id": resumed_from}
    if record["session_id_source"] != expected_source:
        raise ValueError("resume session ID source is inconsistent")

    # 対話の異常終了や起動失敗も、生成・終了の結果が確定していれば再開できる。
    state = record["tui_process_state"]
    if record["phase"] == "tui_finished" and (
        state != "exited" or record["tui_returncode"] != 0
    ):
        raise ValueError("successful TUI startup lacks a normal exit")
    if not processes:
        if state != "not_started" or record["tui_returncode"] is not None:
            raise ValueError("TUI process exit is unconfirmed")
        return None
    names = [row["event"] for row in processes]
    expected = ["tui_process_prepared", "tui_process_finished"]
    if state == "exited":
        expected.insert(1, "tui_process_started")
    elif state not in {"not_started", "spawn_failed"}:
        raise ValueError("TUI process exit is unconfirmed")
    if names != expected:
        raise ValueError("TUI process lifecycle is incomplete or inconsistent")
    prepared, finished = processes[0], processes[-1]
    if prepared["process_state"] != "prepared" or (
        state == "exited" and processes[1]["process_state"] != "started"
    ):
        raise ValueError("TUI process generation is inconsistent")
    code = finished["returncode"]
    if (
        finished["process_state"] != state
        or type(code) is not type(record["tui_returncode"])
        or code != record["tui_returncode"]
        or (state == "exited" and type(code) is not int)
        or (state != "exited" and code is not None)
    ):
        raise ValueError("TUI process result is inconsistent")
    # 初回とは別の call に対話の全記録が対応することを確認する。
    for key, prefix in (("agent_call_id", "ac"), ("codex_call_id", "cc")):
        if (
            not is_common_id(prepared[key], prefix)
            or prepared[key] == record[f"initial_{key}"]
        ):
            raise ValueError(f"TUI {key} is inconsistent")
    path = (
        codex_log_dir(root)
        / record["execution_id"]
        / f"{prepared['codex_call_id']}_call.json"
    )
    if prepared["call_log_path"] != str(path.resolve()):
        raise ValueError("TUI call log path is inconsistent")
    call = _parse_log_record(path.read_text(encoding="utf-8"))
    _check_record_fields(call, record, fields)
    for key in ("agent_call_id", "codex_call_id", "call_log_path", "prompt_log_path"):
        if any(row[key] != call[key] for row in processes):
            raise ValueError(f"TUI process {key} is inconsistent")
    if (
        call["process_state"] != state
        or type(call["returncode"]) is not type(code)
        or call["returncode"] != code
        or call["prompt_log_path"] is not None
    ):
        raise ValueError("TUI call result or prompt absence is inconsistent")
    argv = call["argv"]
    if (
        not isinstance(argv, list)
        or not all(isinstance(arg, str) for arg in argv)
        or argv[-2:] != ["resume", record["fixed_session_id"]]
        or "--cd" not in argv
        or argv[argv.index("--cd") + 1] != record["cwd"]
    ):
        raise ValueError("TUI argv differs from the saved session ID or cwd")
    return call


def _validate_resume_history(
    rows: list[dict[str, Any]], execution_id: str, root: Path
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """一つの実行を順に検査し、対話の最終記録と準備済みなら call 記録を返す。"""
    # 最外側の開始と終了はそれぞれ一度だけ記録される。
    events = [row["event"] for row in rows]
    if (
        events.count("command_invoked") != 1
        or events.count("command_finished") != 1
        or events[0] != "command_invoked"
        or events[-1] != "command_finished"
    ):
        raise ValueError("outer invocation start or exit is unconfirmed")
    finished = rows[-1]
    if (
        type(finished.get("returncode")) is not int
        or finished.get("classification") not in {"natural_completion", "error"}
        or (finished["classification"] == "natural_completion")
        != (finished["returncode"] == 0)
    ):
        raise ValueError("outer invocation result is inconsistent")

    # 進捗や診断を除いた発生順で、初回 exec と対話の境界を一意に決める。
    lifecycle = [
        row
        for row in rows
        if row["event"]
        in {
            "tui_startup",
            "tui_initial_exec",
            "codex_call",
            "tui_process_prepared",
            "tui_process_started",
            "tui_process_finished",
        }
    ]
    transitions = [
        i
        for i, row in enumerate(lifecycle)
        if row["event"] == "tui_startup" and row["phase"] == "resume_prepared"
    ]
    if len(transitions) != 1 or lifecycle[-1]["event"] != "tui_startup":
        raise ValueError("TUI transition or final record is unconfirmed")
    transition = transitions[0]
    record = lifecycle[-1]
    if type(record.get("tui_record_version")) is not int or record[
        "tui_record_version"
    ] not in (3, TUI_RECORD_VERSION):
        raise ValueError("unsupported or inconsistent startup record")
    kind = record.get("tui_kind")
    if not isinstance(kind, str) or kind not in TUI_REQUEST_BUILDERS:
        raise ValueError("missing or invalid TUI kind")
    command = record.get("subcommand")
    expected_command = (
        "resume"
        if record["resumed_from_execution_id"] is not None
        else kind.replace("_", " ")
    )
    if command != expected_command:
        raise ValueError("subcommand and workload are inconsistent")
    if record.get("phase") not in {"tui_finished", "tui_failed"} or (
        record["phase"] == "tui_failed" and finished["classification"] != "error"
    ):
        raise ValueError("TUI completion and outer invocation are inconsistent")
    if (
        record.get("initial_status") != "succeeded"
        or record.get("initial_process_state") != "exited"
        or type(record.get("initial_returncode")) is not int
        or record.get("initial_returncode") != 0
    ):
        raise ValueError("initial success and process exit are unconfirmed")
    if any(
        row["execution_id"] != execution_id or row["command"] != command for row in rows
    ):
        raise ValueError("invocation identifiers or subcommand are inconsistent")
    # 旧 tui は編集範囲と検証 MCP の両方が変わっている。
    if record["tui_record_version"] == 3 and kind == "tui":
        raise _access_error(record, "legacy tui file access mode and MCP settings")
    _validate_initial_process_records(lifecycle[:transition], record)
    call = _validate_tui_process_records(lifecycle[transition:-1], record, root)
    return record, call


def _validated_resume_record(
    execution_id: str, root: Path
) -> tuple[AgentCallParameter, dict[str, Any]]:
    """終了済み初回成功の記録を照合し、prompt を送らず公開再開を準備する。"""
    # 指定 ID に対応する記録だけを読み、旧実行のログを連鎖して探索しない。
    source = logs_dir(root) / f"{execution_id}.jsonl"
    try:
        if not is_common_id(execution_id, "exec"):
            raise ValueError("invalid execution ID")
        rows = _read_resume_log(source)
        record, dialog = _validate_resume_history(rows, execution_id, root)
        kind = record["tui_kind"]
        builder = TUI_REQUEST_BUILDERS[kind]

        # 今回の実行に属する初回 exec だけ、保存した入出力とも照合する。
        initial_exec = record["initial_execution_id"]
        initial_call = record["initial_codex_call_id"]
        if (
            not is_common_id(initial_exec, "exec")
            or not is_common_id(initial_call, "cc")
            or not is_common_id(record["initial_agent_call_id"], "ac")
        ):
            raise ValueError("initial call identifiers are invalid")
        if str(UUID(record["initial_session_id"])) != record["initial_session_id"]:
            raise ValueError("initial session ID is invalid")
        directory = codex_log_dir(root) / initial_exec
        for field, suffix in [
            ("call_log", "call.json"),
            ("prompt_log", "prompt.md"),
            ("stdout_log", "stdout.jsonl"),
            ("stderr_log", "stderr.log"),
            ("output", "output.json"),
        ]:
            path = directory / f"{initial_call}_{suffix}"
            if record[f"initial_{field}_path"] != str(path.resolve()) or (
                record["resumed_from_execution_id"] is None and not path.is_file()
            ):
                raise ValueError(f"initial {field} is missing or inconsistent")
        calls = [dialog] if dialog is not None else []
        if record["resumed_from_execution_id"] is None:
            if initial_exec != execution_id:
                raise ValueError("initial exec belongs to a different invocation")
            initial = _parse_log_record(
                Path(record["initial_call_log_path"]).read_text(encoding="utf-8")
            )
            calls.append(initial)
            for field, initial_field in [
                ("execution_id", "initial_execution_id"),
                ("agent_call_id", "initial_agent_call_id"),
                ("codex_call_id", "initial_codex_call_id"),
                ("cwd", "cwd"),
                ("codex_home", "codex_home"),
                ("prompt_log_path", "initial_prompt_log_path"),
                ("stdout_log_path", "initial_stdout_log_path"),
                ("stderr_log_path", "initial_stderr_log_path"),
                ("output_path", "initial_output_path"),
            ]:
                if initial[field] != record[initial_field]:
                    raise ValueError(f"initial {field} is inconsistent")
            stdout_path = Path(record["initial_stdout_log_path"])
            if _initial_session_id(stdout_path, 0) != record["initial_session_id"]:
                raise ValueError("initial terminal information or UUID is inconsistent")
        paths = AgentCallPathContext(Path(record["cwd"]))
        if (
            not paths.agent_call_cwd.is_dir()
            or str(paths.agent_call_cwd.resolve()) != record["cwd"]
            or str(paths.work_root) != record["work_root"]
            or str(paths.repo_root) != record["repo_root"]
            or paths.repo_root != root.resolve()
            or paths.agent_call_cwd != paths.repo_root
        ):
            raise ValueError("saved cwd, worktree or repository does not match")
        if (
            str(resolve_codex_home(paths.agent_call_cwd).resolve())
            != record["codex_home"]
        ):
            raise ValueError("current CODEX_HOME does not match saved location")
        parameter = builder(
            resume=TuiResumeTarget(record["initial_session_id"], paths.agent_call_cwd)
        )
        if not _matches_resume(parameter, record):
            raise ValueError("workload constraints do not match")
        # この実行の起動引数だけで提供条件・検証先を確認し、以前のログをたどらない。
        if not calls and record["tui_record_version"] == 3:
            raise _access_error(record, "missing MCP settings")
        for call in calls:
            _check_call_permissions(
                parameter, call, record, codex_log_dir(root) / execution_id
            )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise CmocError(
            "指定された実行は TUI の再開条件を満たしません。",
            ["対象の実行 ID と診断ログを確認してください。"],
            f"execution_id: {execution_id}\nsource_log: {source}\nfailed condition: {exc}",
        ) from exc
    return parameter, record


def resume_codex_tui(execution_id: str, root: Path) -> CommandResult:
    """終了済み実行の固定 ID を確保・検査し、新しい invocation で再開する。"""
    # 先に lock key だけを解決し、適格性の検査から起動・終了まで確保を保持する。
    source = logs_dir(root) / f"{execution_id}.jsonl"
    try:
        if not is_common_id(execution_id, "exec"):
            raise ValueError("invalid execution ID")
        rows = _read_resume_log(source)
        startups = [row for row in rows if row.get("event") == "tui_startup"]
        candidate = startups[-1]
        session_id = candidate["fixed_session_id"]
        if str(UUID(session_id)) != session_id:
            raise ValueError("fixed session ID is invalid")
        codex_home = Path(candidate["codex_home"])
        if not codex_home.is_absolute():
            raise ValueError("saved CODEX_HOME is not absolute")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
    ) as exc:
        raise CmocError(
            "指定された実行は TUI の再開条件を満たしません。",
            ["対象の実行 ID と診断ログを確認してください。"],
            f"execution_id: {execution_id}\nsource_log: {source}\nfailed condition: {exc}",
        ) from exc
    with closing(CodexSessionLease(codex_home)) as lease:
        lease.acquire(session_id)
        parameter, record = _validated_resume_record(execution_id, root)
        if (
            record["fixed_session_id"] != session_id
            or Path(record["codex_home"]) != codex_home
        ):
            raise CmocError(
                "再開対象の記録が検査中に変わりました。",
                ["対象の実行ログを確認してください。"],
                str(source),
            )
        paths = AgentCallPathContext(parameter.agent_call_cwd)
        current = _context(parameter, paths)
        current.update(
            {key: value for key, value in record.items() if key.startswith("initial_")}
        )
        current["resumed_from_execution_id"] = execution_id
        if paths.work_root != work_root():
            run_doctor_preprocess(paths.work_root)
        return _resume(
            parameter,
            root,
            deepcopy(load_config(paths.work_root)),
            "resume",
            current,
            lease,
        )
