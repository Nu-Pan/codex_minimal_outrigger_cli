"""最外側 CLI サブコマンドの実行ライフサイクルと終端処理を統括する。"""

import traceback
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, TypedDict

import typer

from .runtime_codex_recovery import (
    defer_recovery_interruption,
    install_recovery_interruption,
)
from .runtime_codex_update import CodexUpdate
from .runtime_doctor import run_doctor_preprocess
from .runtime_errors import (
    DEFAULT_NEXT_ACTION,
    CmocError,
    TuiStartupCancelled,
    render_error,
    safe_text,
)
from .runtime_feedback import start_feedback_invocation, stop_feedback_invocation
from .runtime_feedback_store import feedback_completion_counts
from .runtime_logging import (
    SubcommandLogger,
    current_subcommand_logger,
    reset_current_subcommand_logger,
    set_current_subcommand_logger,
)
from .runtime_paths import (
    console_timestamp,
    format_duration,
    repo_root,
    reuse_root_queries,
    work_root,
)
from .runtime_primary_report import (
    PrimaryReportSaveError,
    current_primary_report_fields,
    ensure_primary_report,
    open_primary_report_in_editor,
    recover_primary_report_save_failure,
    reset_primary_report_context,
    should_open_primary_report,
    start_primary_report_context,
)
from .runtime_results import TerminalResult
from .runtime_windows_toast import ToastState, notify_terminal_result

TerminalClassification = Literal["natural_completion", "user_interruption", "error"]


class _TerminalDetailRecord(TypedDict):
    """ログと表示が共有する正規化済みの固有 field。"""

    name: str
    value: object


class _TerminalResultRecord(TypedDict):
    """パス解決と文字列整形を一度だけ行った終端結果。"""

    classification: TerminalClassification
    command: str
    primary_report_role: str | None
    primary_report_path: str | None
    result: str | None
    completion_reason: str | None
    details: list[_TerminalDetailRecord]
    next_actions: list[str]
    warnings: list[str]
    pending_feedback_observation_count: int | None
    elapsed_sec: float
    returncode: int
    diagnostic_log_path: str


_CURRENT_STEP_TOTAL: ContextVar[int | None] = ContextVar(
    "CURRENT_STEP_TOTAL", default=None
)
_CURRENT_USER_INTERRUPTION: ContextVar[bool | None] = ContextVar(
    "CURRENT_USER_INTERRUPTION", default=None
)
_CURRENT_TUI_PROCESS_STARTED: ContextVar[bool | None] = ContextVar(
    "CURRENT_TUI_PROCESS_STARTED", default=None
)
_CURRENT_UPDATE: ContextVar[CodexUpdate | None] = ContextVar(
    "CURRENT_UPDATE", default=None
)


def defer_update_notice() -> AbstractContextManager[None]:
    """端末を他の process へ渡す間、今回の実行の更新案内を保留する。"""
    # 最外側 CLI 以外からの呼び出しでは確認を始めない。
    update = _CURRENT_UPDATE.get()
    return update.defer() if update else nullcontext()


class _FinalizedSubcommandExit(RuntimeError):
    """terminal result 確定後に non-zero 終了だけを外側へ伝える。"""

    def __init__(self, returncode: int) -> None:
        """確定済みの終了コードを保持する。"""
        super().__init__(f"finalized subcommand exit: {returncode}")
        self.returncode = returncode


def run_cli_subcommand(
    impl: Callable[..., Any],
    *args: Any,
    pre_log_check: Callable[[Path], None] | None = None,
    command_name: str | None = None,
    command_argv: Sequence[str] | None = None,
    use_work_root_runtime: bool = False,
    doctor_preprocess: bool = True,
    tui_process: bool = False,
    interruptible: bool = False,
    total_steps: int = 1,
    **kwargs: Any,
) -> None:
    """最外側 CLI サブコマンドの実行、診断ログ、terminal result を管理する。

    根拠:
    - {{work-root}}/spec/app_spec/console_and_file_log.md
    - {{work-root}}/spec/app_spec/error_handling.md
    """
    logger: SubcommandLogger | None = None
    logger_token = None
    feedback_invocation = None
    feedback_token = None
    step_total_token = None
    tui_process_started_token = _CURRENT_TUI_PROCESS_STARTED.set(False)
    interruption_token = _CURRENT_USER_INTERRUPTION.set(False)
    name = command_name or impl.__name__
    notification_root = Path.cwd()
    terminal_state: ToastState | None = None
    impl_started = False
    error_returncode: int | None = None
    argv = tuple(command_argv or [name])
    primary_report_token = start_primary_report_context(name)
    update = CodexUpdate()
    update_token = _CURRENT_UPDATE.set(update)

    def stop_notifications() -> None:
        """更新案内と collector を閉じ、報告開始後の出力を防ぐ。"""
        # 起動中の失敗で collector がなくても更新案内を止める。
        nonlocal feedback_invocation, feedback_token
        update.stop()
        if feedback_token is None:
            return
        token = feedback_token
        invocation = feedback_invocation
        feedback_token = None
        feedback_invocation = None
        stop_feedback_invocation(invocation, token)

    restore_recovery_interruption = (
        install_recovery_interruption() if interruptible else None
    )
    try:
        # 開始時の両 root だけを共有し、doctor や本命処理へ探索結果を持ち越さない。
        with reuse_root_queries():
            current_root = work_root()
            notification_root = repo_root()
        runtime_root = current_root if use_work_root_runtime else notification_root
        logger = SubcommandLogger(notification_root, name)
        logger_token = set_current_subcommand_logger(logger)
        _emit_progress(f"実行 ID: {logger.execution_id}")
        update.start(current_root)
        step_total_token = _CURRENT_STEP_TOTAL.set(total_steps)
        logger.event("command_invoked", argv=list(argv))
        feedback_invocation, feedback_token = start_feedback_invocation(
            notification_root,
            current_root,
            name,
            logger,
        )
        _emit_progress(f"cmoc {name} を開始")
        require_current_directory_is_work_root(current_root)
        if doctor_preprocess:
            start_subcommand_step(1, "doctor preprocess", "doctor preprocess")
            run_doctor_preprocess(current_root)
        if pre_log_check is not None:
            pre_log_check(runtime_root)
        impl_started = True
        impl_result = impl(*args, **kwargs)
        if isinstance(impl_result, int):
            returncode = impl_result
            specific_result = TerminalResult()
        elif isinstance(impl_result, TerminalResult):
            returncode = 0
            specific_result = impl_result
        elif impl_result is None:
            returncode = 0
            specific_result = TerminalResult()
        else:
            raise TypeError(
                "subcommand implementation must return None, int, or TerminalResult"
            )
        if returncode:
            error_returncode = returncode
            raise CmocError(
                "サブコマンドがエラー終了しました。",
                ["診断用サブコマンドログを確認してから再実行してください。"],
                f"returncode: {returncode}",
                terminal_result=specific_result,
            )

        # refactor の停止後は、report・終端表示中の再中断も同じ正常な終了へ集約する。
        with (
            defer_recovery_interruption(check_pending=False, propagate=False)
            if name == "refactor" and _CURRENT_USER_INTERRUPTION.get()
            else nullcontext()
        ):
            stop_notifications()
            classification: TerminalClassification = (
                "user_interruption"
                if _CURRENT_USER_INTERRUPTION.get()
                else "natural_completion"
            )
            finalized_returncode = _finalize_subcommand(
                logger,
                name,
                argv,
                classification,
                specific_result,
                returncode=0,
                emit_console=not tui_process,
            )
            if finalized_returncode != 0:
                raise _FinalizedSubcommandExit(finalized_returncode)
            if not tui_process:
                terminal_state = (
                    "interrupted"
                    if classification == "user_interruption"
                    else "completed"
                )
    except _FinalizedSubcommandExit as exc:
        terminal_state = "failed"
        raise typer.Exit(exc.returncode) from exc
    except KeyboardInterrupt as exc:
        if tui_process and isinstance(exc, TuiStartupCancelled):
            stop_notifications()
            if logger is not None:
                _finalize_subcommand(
                    logger,
                    name,
                    argv,
                    "error",
                    TerminalResult(result="tui_startup_cancelled"),
                    returncode=130,
                    error=exc,
                    emit_console=False,
                )
            _emit_progress("TUI の起動を取り消しました。初回作業は未完了です。")
            terminal_state = "cancelled"
            raise typer.Exit(130) from exc
        if interruptible and not impl_started:
            mark_current_subcommand_interrupted()
            stop_notifications()
            if logger is not None:
                logger.event("user_interruption", result="interrupted")
                finalized_returncode = _finalize_subcommand(
                    logger,
                    name,
                    argv,
                    "user_interruption",
                    TerminalResult(),
                    returncode=0,
                    emit_console=not tui_process,
                )
                if finalized_returncode != 0:
                    terminal_state = "failed"
                    raise typer.Exit(finalized_returncode) from exc
            terminal_state = None if tui_process else "interrupted"
            return

        stop_notifications()
        if tui_process and _CURRENT_TUI_PROCESS_STARTED.get():
            # TUI process に制御を渡した後の signal は TUI に委ね、追加表示しない。
            if logger is not None:
                _finalize_subcommand(
                    logger,
                    name,
                    argv,
                    "error",
                    TerminalResult(),
                    returncode=130,
                    error=exc,
                    emit_console=False,
                )
            raise

        if logger is not None:
            finalized_returncode = _finalize_subcommand(
                logger,
                name,
                argv,
                "error",
                TerminalResult(
                    next_actions=("必要な状態を確認してから再実行してください。",)
                ),
                returncode=130,
                error=exc,
                # TUI 起動前の中断は起動エラーとして表示する。その他の
                # KeyboardInterrupt は外側へ委ね、cmoc の表示を追加しない。
                emit_console=tui_process,
            )
        elif tui_process:
            typer.echo(render_error(exc), err=True)
        terminal_state = "failed"
        raise
    except BaseException as exc:
        failed_returncode = error_returncode if error_returncode is not None else 1
        stop_notifications()
        if logger is not None:
            supplied_result = getattr(exc, "terminal_result", None)
            if not isinstance(supplied_result, TerminalResult):
                supplied_result = getattr(exc, "cmoc_terminal_result", None)
            if not isinstance(supplied_result, TerminalResult):
                supplied_result = TerminalResult()
            finalized_returncode = _finalize_subcommand(
                logger,
                name,
                argv,
                "error",
                supplied_result,
                returncode=failed_returncode,
                error=exc,
                emit_console=True,
            )
            failed_returncode = finalized_returncode
        else:
            typer.echo(render_error(exc), err=True)
        terminal_state = "failed"
        raise typer.Exit(failed_returncode) from exc
    finally:
        if restore_recovery_interruption is not None:
            restore_recovery_interruption()
        # terminal result へ到達する通常経路では既に drain 済みである。初期化途中の
        # 想定外 failure だけをここで回収し、collector を残さない。
        _CURRENT_UPDATE.reset(update_token)
        stop_notifications()
        if step_total_token is not None:
            _CURRENT_STEP_TOTAL.reset(step_total_token)
        if logger_token is not None:
            reset_current_subcommand_logger(logger_token)
        _CURRENT_TUI_PROCESS_STARTED.reset(tui_process_started_token)
        _CURRENT_USER_INTERRUPTION.reset(interruption_token)
        reset_primary_report_context(primary_report_token)
        if terminal_state is not None:
            _notify_terminal_result_safely(name, notification_root, terminal_state)


def mark_current_subcommand_interrupted() -> None:
    """現在の最外側サブコマンドを正常なユーザー中断完了として印付けする。"""
    # {{work-root}}/spec/app_spec/subcommand_interruption.md
    if _CURRENT_USER_INTERRUPTION.get() is not None:
        _CURRENT_USER_INTERRUPTION.set(True)


def mark_current_tui_process_started() -> None:
    """現在の TUI invocation が Codex process の起動境界へ到達したと印付けする。"""
    # {{work-root}}/spec/app_spec/windows_toast_notification.md
    if _CURRENT_TUI_PROCESS_STARTED.get() is not None:
        _CURRENT_TUI_PROCESS_STARTED.set(True)


def _notify_terminal_result_safely(
    command_name: str,
    repository_root: Path,
    state: ToastState,
) -> None:
    """確定済み result を、通知失敗から完全に分離して送る。"""
    # {{work-root}}/spec/app_spec/windows_toast_notification.md
    try:
        notify_terminal_result(command_name, repository_root, state)
    except BaseException:
        pass


def start_subcommand_step(
    index: int | str,
    description: str,
    log_description: str | None = None,
) -> None:
    """全 step をログへ記録し、トップレベル step だけを stderr へ通知する。"""
    # {{work-root}}/spec/app_spec/console_and_file_log.md
    logger = current_subcommand_logger()
    if logger is None:
        return
    if isinstance(index, int):
        total = _CURRENT_STEP_TOTAL.get()
        step_index = f"{index}/{total}" if total is not None else str(index)
    else:
        step_index = index
    logger.start_step(step_index, description, log_description)
    if isinstance(index, int):
        _emit_progress(f"cmoc {logger.command}: {description}")


def require_current_directory_is_work_root(root: Path) -> None:
    """cmoc が work root で実行されている前提を検査する。

    根拠: {{work-root}}/spec/app_spec/codex_common_rule.md の
    「cmoc process の cwd との関係」
    """
    if Path.cwd().resolve() == root.resolve():
        return
    raise CmocError(
        "cmoc は work root で実行してください。",
        ["git repository の root directory へ移動してから再実行してください。"],
        f"cwd: {Path.cwd().resolve()}\nwork_root: {root.resolve()}",
    )


def _emit_progress(message: str) -> None:
    """短い進行通知を stderr へ一行で表示する。"""
    typer.echo(f"# {console_timestamp()} {message}", err=True)


def _finalize_subcommand(
    logger: SubcommandLogger,
    command_name: str,
    command_argv: tuple[str, ...],
    classification: TerminalClassification,
    specific_result: TerminalResult,
    *,
    returncode: int,
    error: BaseException | None = None,
    emit_console: bool,
) -> int:
    """終了状態をログへ flush した後、terminal result を一度だけ表示する。"""
    try:
        logger.finish_current_step()
    except BaseException:
        pass

    pending: int | None
    feedback_warnings: list[str]
    try:
        pending, feedback_warnings = feedback_completion_counts(logger.root)
    except BaseException:
        pending = None
        feedback_warnings = ["feedback observation 件数を計算できませんでした。"]

    for warning in (*specific_result.warnings, *feedback_warnings):
        try:
            logger.record_warning(warning, emit=False)
        except BaseException:
            pass

    terminal_result = _error_terminal_result(specific_result, error)
    recovery_actions = current_primary_report_fields().get("recovery_next_actions")
    if error is not None and isinstance(recovery_actions, (tuple, list)):
        terminal_result = replace(
            terminal_result,
            next_actions=tuple(str(action) for action in recovery_actions),
        )
    try:
        terminal_result = ensure_primary_report(
            logger.root,
            command_name,
            command_argv,
            classification,
            returncode,
            terminal_result,
            logger,
        )
    except PrimaryReportSaveError as report_error:
        # {{work-root}}/spec/app_spec/error_handling.md
        # report 保存失敗は元の終端結果に代わる internal failure とする。未保存の
        # role/path を持たない新しい result を使い、console へ候補 path を出さない。
        recovered_result = (
            report_error.recovered or recover_primary_report_save_failure()
        )
        classification = "error"
        returncode = 1
        error = report_error
        terminal_result = _error_terminal_result(recovered_result, report_error)
        if recovered_result.next_actions:
            terminal_result = replace(
                terminal_result, next_actions=recovered_result.next_actions
            )
    if terminal_result.primary_report is not None and should_open_primary_report():
        try:
            open_primary_report_in_editor(terminal_result.primary_report)
        except Exception as exc:
            # 表示失敗は保存済み report と元の終了結果を変更しない。
            logger.record_warning(
                f"primary report editor launch failed: {type(exc).__name__}: {exc}",
                emit=False,
            )
    # run 成立前や自動 join・保存の失敗時も、本命の確定実績だけを表示する。
    refactor_counts: dict[str, object] = {}
    if command_name == "refactor":
        fields = current_primary_report_fields()
        refactor_counts = {
            "changed_unit_count": fields["changed_unit_count"],
            "unresolved_target_count": fields["unresolved_target_count"],
        }
        terminal_result = replace(
            terminal_result,
            completion_reason=classification,
            details=(
                *terminal_result.details,
                ("changed units", refactor_counts["changed_unit_count"]),
                ("unresolved targets", refactor_counts["unresolved_target_count"]),
            ),
        )
    elif command_name == "feedback close" and classification == "error":
        # 一覧の公開後にも保存・後処理で失敗し得る。排他内で確認した残件だけを示す。
        fields = current_primary_report_fields()
        details = dict(terminal_result.details)
        for name in (
            "publication_status",
            "latest_state_summary",
            "remaining_cases",
            "cleanup",
        ):
            value = fields.get(name)
            details[name] = value if value is not None else "未確認"
        terminal_result = replace(
            terminal_result, result="error", details=tuple(details.items())
        )
    elapsed = logger.elapsed()
    terminal_record = _terminal_result_record(
        terminal_result,
        classification,
        command_name,
        logger.warning_messages,
        pending,
        elapsed,
        returncode,
        logger.path,
    )
    event_payload: dict[str, Any] = {
        "classification": classification,
        "returncode": returncode,
        "elapsed_sec": elapsed,
        "quota_wait_sec": logger.quota_wait_sec,
        "transient_wait_sec": logger.transient_wait_sec,
        "pending_feedback_observation_count": pending,
        "warnings": list(logger.warning_messages),
        "terminal_result": terminal_record,
        **refactor_counts,
    }
    if terminal_result.primary_report is not None:
        event_payload["primary_report_path"] = str(
            terminal_result.primary_report.resolve(strict=False)
        )
    if terminal_result.result is not None:
        event_payload["result"] = terminal_result.result
    if terminal_result.completion_reason is not None:
        event_payload["completion_reason"] = terminal_result.completion_reason
    if error is not None:
        event_payload["failure"] = _failure_record(error)
    try:
        logger.event("command_finished", **event_payload)
    except BaseException:
        # 元の結果を隠さず、terminal event 自体は低レベル追記で回復する。
        # 再試行も失敗した場合だけ、console の terminal result を優先して進める。
        try:
            logger.write_terminal_event(**event_payload)
        except BaseException:
            pass

    if emit_console:
        typer.echo(
            _render_terminal_result(terminal_record),
            err=classification == "error",
        )
    return returncode


def _error_terminal_result(
    result: TerminalResult,
    error: BaseException | None,
) -> TerminalResult:
    """error 分類に理由と実際の次の操作を補い、固有結果と統合する。"""
    if error is None:
        return result
    if isinstance(error, CmocError):
        reason = safe_text(error.summary)
        detail = _without_primary_report_path(
            safe_text(error.detail), result.primary_report
        )
        actions = tuple(safe_text(action) for action in error.next_actions) or (
            DEFAULT_NEXT_ACTION,
        )
    elif isinstance(error, KeyboardInterrupt):
        reason = "サブコマンドが中断されました。"
        detail = "KeyboardInterrupt"
        actions = tuple(safe_text(action) for action in result.next_actions)
    else:
        reason = safe_text(str(error) or error.__class__.__name__)
        detail = safe_text(repr(error))
        actions = ("診断用サブコマンドログを確認してください。",)
    error_details: tuple[tuple[str, object], ...] = (("理由", reason),)
    if detail:
        error_details += (("詳細", detail),)
    return TerminalResult(
        primary_report=result.primary_report,
        primary_report_role=result.primary_report_role,
        result=result.result,
        completion_reason=result.completion_reason,
        details=(*result.details, *error_details),
        next_actions=_deduplicate((*result.next_actions, *actions)),
        warnings=result.warnings,
    )


def _without_primary_report_path(detail: str, report_path: Path | None) -> str:
    """primary report path を error detail に重複表示しない。"""
    if report_path is None:
        return detail
    candidates = {
        str(report_path),
        str(report_path.resolve(strict=False)),
    }
    return "\n".join(
        line
        for line in detail.splitlines()
        if not any(path in line for path in candidates)
    )


def _failure_record(error: BaseException) -> dict[str, object]:
    """handled/internal の分類と診断詳細を subcommand log へ保存する。"""
    if isinstance(error, CmocError):
        return {
            "classification": "handled_failure",
            "type": error.__class__.__name__,
            "summary": error.summary,
            "detail": error.detail,
            "next_actions": list(error.next_actions),
        }
    if isinstance(error, PrimaryReportSaveError):
        record: dict[str, object] = {
            "classification": "internal_failure",
            "type": error.__class__.__name__,
            "message": str(error),
            "traceback": "".join(traceback.format_exception(error)),
        }
        if error.target_path is not None:
            # {{work-root}}/spec/app_spec/error_handling.md
            # 未保存 path は terminal result へ出さないが、失敗対象の特定に必要な
            # 診断情報として subcommand log には絶対 path を残す。
            record["target_path"] = str(error.target_path.absolute())
        return record
    if isinstance(error, KeyboardInterrupt):
        return {
            "classification": "handled_failure",
            "type": error.__class__.__name__,
            "summary": "keyboard interruption",
        }
    return {
        "classification": "internal_failure",
        "type": error.__class__.__name__,
        "message": str(error),
        "traceback": "".join(traceback.format_exception(error)),
    }


def _terminal_result_record(
    result: TerminalResult,
    classification: TerminalClassification,
    command_name: str,
    warnings: list[str],
    pending: int | None,
    elapsed: float,
    returncode: int,
    log_path: Path,
) -> _TerminalResultRecord:
    """終端結果を一度正規化し、JSON event と console の両方へ渡す。"""
    return {
        "classification": classification,
        "command": safe_text(command_name),
        "primary_report_role": (
            safe_text(result.primary_report_role)
            if result.primary_report_role is not None
            else None
        ),
        "primary_report_path": (
            safe_text(result.primary_report.resolve(strict=False))
            if result.primary_report is not None
            else None
        ),
        "result": safe_text(result.result) if result.result is not None else None,
        "completion_reason": (
            safe_text(result.completion_reason)
            if result.completion_reason is not None
            else None
        ),
        "details": [
            {"name": safe_text(name), "value": _record_value(value)}
            for name, value in result.details
        ],
        "next_actions": [safe_text(action) for action in result.next_actions],
        "warnings": [safe_text(warning) for warning in warnings],
        "pending_feedback_observation_count": pending,
        "elapsed_sec": elapsed,
        "returncode": returncode,
        "diagnostic_log_path": safe_text(log_path.resolve(strict=False)),
    }


def _render_terminal_result(record: _TerminalResultRecord) -> str:
    """仕様の優先順序で、一つの Markdown terminal result を描画する。"""
    # ログへ渡した値を使い、表示のために再びパス探索や文字列整形をしない。
    heading = {
        "natural_completion": "完了",
        "user_interruption": "中断完了",
        "error": "失敗",
    }[record["classification"]]
    lines = [f"# {heading}: cmoc {record['command']}"]
    if record["primary_report_path"] is not None:
        lines.append(
            f"- primary report ({record['primary_report_role']}): "
            f"`{record['primary_report_path']}`"
        )
    if record["result"] is not None:
        lines.append(f"- result: `{record['result']}`")
    if record["completion_reason"] is not None:
        lines.append(f"- completion_reason: `{record['completion_reason']}`")
    lines.extend(
        f"- {detail['name']}: `{_display_value(detail['value'])}`"
        for detail in record["details"]
    )
    if record["primary_report_path"] and not record["next_actions"]:
        lines.append("- 次の操作: 操作不要")
    lines.extend(f"- 次の操作: {action}" for action in record["next_actions"])
    lines.extend(f"- warning: {warning}" for warning in record["warnings"])
    pending = record["pending_feedback_observation_count"]
    pending_text = "unavailable" if pending is None else str(pending)
    lines.extend(
        [
            f"- pending feedback observation: `{pending_text}`",
            f"- 経過時間: `{format_duration(record['elapsed_sec'])}`",
            f"- 終了コード: `{record['returncode']}`",
            f"- 診断用サブコマンドログ: `{record['diagnostic_log_path']}`",
        ]
    )
    return "\n".join(lines)


def _display_value(value: object) -> str:
    """terminal result の scalar を一つの Markdown field に収める。"""
    return safe_text(value).replace("`", "'").replace("\n", " | ")


def _record_value(value: object) -> object:
    """Path だけを JSON 化可能なフルパスへ変換する。"""
    if isinstance(value, Path):
        return safe_text(value.resolve(strict=False))
    if value is None or isinstance(value, (str, int, float, bool)):
        return safe_text(value) if isinstance(value, str) else value
    return safe_text(value)


def _deduplicate(values: Sequence[str]) -> tuple[str, ...]:
    """表示順を保ったまま重複する案内を除く。"""
    return tuple(dict.fromkeys(safe_text(value) for value in values if value))
