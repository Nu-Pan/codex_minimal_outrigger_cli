"""非対話サブコマンドの詳細記録を固定し、確認後に primary report を保存する。

個別 writer の確定情報を引き継ぎ、最外側で終端結果と実行記録を合わせて保存する。
feedback report は最外側の invocation 結果を掲載し、immutable な publication と
区別する。個別 report がない早期終了は確定済みの runtime 情報から要約する。

根拠:
- {{work-root}}/spec/app_spec/console_and_file_log.md
- {{work-root}}/spec/app_spec/error_handling.md
"""

import os
import shutil
import stat
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field, replace
from pathlib import Path

from .runtime_editor import select_editor
from .runtime_errors import safe_text
from .runtime_feedback_store import mask_feedback_text
from .runtime_logging import SubcommandLogger, current_subcommand_logger
from .runtime_paths import reports_dir, timestamp
from .runtime_primary_report_render import (
    execution_notices,
    execution_record_markdown,
    feedback_statuses,
    render_detail,
)
from .runtime_primary_report_review import (
    PrimaryReportReviewState,
    add_primary_report_review,
)
from .runtime_primary_report_specs import (
    PrimaryReportSpec,
    TerminalClassification,
    primary_report_spec,
)
from .runtime_report_markdown import (
    ReportSummary,
    fenced_text,
    markdown_sections,
    render_report_document,
    terminal_outcome,
)
from .runtime_report_summary import render_invocation_summary
from .runtime_results import TerminalResult


class PrimaryReportSaveError(RuntimeError):
    """primary report の保存確認に失敗した internal failure。"""

    def __init__(
        self,
        target_path: Path | None = None,
        message: str = "primary report の保存を確認できませんでした。",
    ) -> None:
        """console へ未保存 path を漏らさず、診断用に対象だけを保持する。"""
        super().__init__(message)
        self.target_path = target_path
        self.recovered: TerminalResult | None = None


@dataclass(frozen=True)
class _PreparedReport:
    """個別 writer の確定情報を、最外側の終了結果と合わせて描画する。"""

    path: Path
    title: str
    fields: dict[str, object]
    summary: ReportSummary
    details: str


@dataclass
class PrimaryReportContext:
    """invocation 中に確定した report 項目を保持する。"""

    spec: PrimaryReportSpec
    fields: dict[str, object]
    original_input: str | None = None
    prepared_report: _PreparedReport | None = None
    save_failure_handler: Callable[[], None] | None = None
    completion_handler: Callable[[], None] | None = None
    finalization: ExitStack = field(default_factory=ExitStack)
    review: PrimaryReportReviewState = field(default_factory=PrimaryReportReviewState)
    omit_editor: bool = False


_PRIMARY_REPORT_CONTEXT: ContextVar[PrimaryReportContext | None] = ContextVar(
    "PRIMARY_REPORT_CONTEXT",
    default=None,
)

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "home_branch": ("session_home_branch", "joined_to", "switched_to"),
    "session_state_after": ("session_state",),
    "merge_commit": ("run_join_commit",),
    "state_after": ("session_state",),
}


def start_primary_report_context(
    command_name: str,
) -> Token[PrimaryReportContext | None]:
    """既知の非対話サブコマンド用 report context を開始する。"""
    spec = primary_report_spec(command_name)
    fields: dict[str, object] = {}
    if command_name == "decision apply":
        # {{work-root}}/spec/app_spec/sub_command/decision_apply.md
        # fallback は reporter の agent call より前にも発生するため、0 件の
        # invocation では正本が要求する空の observation 集合を確定値にする。
        fields = {
            "feedback_observation_count": 0,
            "feedback_observations": [],
        }
    elif command_name == "refactor":
        fields = {"changed_unit_count": 0, "unresolved_target_count": 0}
    elif command_name == "doctor":
        fields = {"cmoc_root": "未確定", "work_root": "未確定"}
    context = PrimaryReportContext(spec, fields) if spec is not None else None
    return _PRIMARY_REPORT_CONTEXT.set(context)


def reset_primary_report_context(token: Token[PrimaryReportContext | None]) -> None:
    """invocation-local な report context を元へ戻す。"""
    context = _PRIMARY_REPORT_CONTEXT.get()
    try:
        if context is not None:
            context.finalization.close()
    finally:
        _PRIMARY_REPORT_CONTEXT.reset(token)


@contextmanager
def primary_report_finalization_lock(repo: Path, session_id: str) -> Iterator[None]:
    """ready 初期化後も、最外側の終了記録が終わるまで lifecycle 排他を保つ。"""
    # 同じ thread の後処理は再入可能な run lock を共有する。
    from .runtime_run import run_lifecycle_lock

    context = _PRIMARY_REPORT_CONTEXT.get()
    if context is None:
        with run_lifecycle_lock(repo, session_id):
            yield
    else:
        context.finalization.enter_context(run_lifecycle_lock(repo, session_id))
        yield


def update_primary_report_fields(**fields: object) -> None:
    """現在の invocation で確定した report 項目だけを更新する。"""
    context = _PRIMARY_REPORT_CONTEXT.get()
    if context is not None:
        context.fields.update(fields)


def update_primary_report_input(original_input: str) -> None:
    """実行で使うと確定した自由記述入力を、保存記録の再読なしで引き継ぐ。"""
    # 入力の正本は呼び出し元が確定した文字列であり、report 用に file を作らない。
    context = _PRIMARY_REPORT_CONTEXT.get()
    if context is not None:
        context.original_input = original_input


def current_primary_report_fields() -> dict[str, object]:
    """同じ invocation の先行 preprocess が確定した項目を参照する。"""
    context = _PRIMARY_REPORT_CONTEXT.get()
    return dict(context.fields) if context is not None else {}


def set_primary_report_save_failure_handler(handler: Callable[[], None]) -> None:
    """終了時の保存失敗で、取り込み済み run の復旧情報を保持する。"""
    # 最外側での最後の保存にも、join と同じ失敗境界を適用する。
    context = _PRIMARY_REPORT_CONTEXT.get()
    if context is not None:
        context.save_failure_handler = handler


def set_primary_report_completion_handler(handler: Callable[[], None]) -> bool:
    """最後の report 保存を確認してから、残る終了記録を回収する。"""
    # publication recovery の journal を、終了時の再保存より先に失わない。
    context = _PRIMARY_REPORT_CONTEXT.get()
    if context is None:
        return False
    context.completion_handler = handler
    return True


def recover_primary_report_save_failure() -> TerminalResult:
    """保存失敗の診断を保ち、登録済み run の error 遷移を試みる。"""
    # state 保存自体の失敗も、元の report 保存失敗を隠さずログへ残す。
    context = _PRIMARY_REPORT_CONTEXT.get()
    if context is not None and context.save_failure_handler is not None:
        try:
            context.save_failure_handler()
        except BaseException as exc:
            logger = current_subcommand_logger()
            if logger is not None:
                logger.event("report_failure_recovery_failed", error=repr(exc))
    fields = context.fields if context is not None else {}
    actions = fields.get("recovery_next_actions")
    return TerminalResult(
        completion_reason=(
            "error"
            if context is not None and context.spec.template == "refactor_fork"
            else None
        ),
        details=tuple(
            (name, fields[name])
            for name in (
                "state_after",
                "run_branch",
                "run_worktree",
                "run_join_commit",
                "cleanup",
                "remaining_resources",
            )
            if name in fields
        ),
        next_actions=(
            tuple(str(action) for action in actions)
            if isinstance(actions, (tuple, list))
            else ()
        ),
    )


def save_prepared_detail(
    path: Path, classification: TerminalClassification, result: TerminalResult
) -> Path:
    """資源回収後も、保存済みの詳細と最新の終了情報を合わせて更新する。"""
    # 削除した run worktree を再読せず、取り込み前に確定した詳細を使う。
    context = _PRIMARY_REPORT_CONTEXT.get()
    logger = current_subcommand_logger()
    if context is None or context.prepared_report is None or logger is None:
        raise PrimaryReportSaveError(path)
    rewrite_primary_report(
        path,
        _finish_prepared_report(
            context.prepared_report,
            context.fields,
            classification,
            1 if classification == "error" else 0,
            result,
            logger,
        ),
    )
    return path


def prepare_detail(
    path: Path,
    title: str,
    fields: dict[str, object],
    summary: ReportSummary,
    details: str,
) -> str:
    """state 初期化前の詳細を保存し、最外側での確定・確認に備える。"""
    # 保存が失敗しても既存 report を保ったまま、最外側で最新の確定情報を再保存できる。
    notices = execution_notices(current_subcommand_logger())
    summary = replace(
        summary, attention=tuple(dict.fromkeys((*summary.attention, *notices)))
    )
    context = _PRIMARY_REPORT_CONTEXT.get()
    if context is not None:
        context.prepared_report = _PreparedReport(path, title, fields, summary, details)
    return render_report_document(title, fields, summary, details)


def prepared_detail_path() -> Path | None:
    """同じ invocation が中間保存した詳細記録だけを更新対象にする。"""
    # 過去の実行のファイルは再利用しない。
    context = _PRIMARY_REPORT_CONTEXT.get()
    return context.prepared_report.path if context and context.prepared_report else None


def should_open_primary_report() -> bool:
    """すべての省略条件が成立した場合だけ今回の表示を省く。"""
    # 判定できない場合も開く。
    context = _PRIMARY_REPORT_CONTEXT.get()
    return not (context and context.omit_editor)


def _save_new(path: Path, content: str) -> None:
    # 同じ実行 ID のファイルがすでにある場合は上書きしない。
    path.parent.mkdir(parents=True, exist_ok=True)
    path.open("x").close()
    write_reserved_primary_report(path, content)


def _feedback_fields(fields: dict[str, object], logger: SubcommandLogger) -> None:
    # 以前の実行の修正を今回の成果に数えず、今回確定した修正だけをまとめる。
    fixes = []
    for event in logger.event_records():
        if event.get("event") == "feedback_recovery_started":
            fields["feedback_recovery"] = {
                "report_cut_id": event.get("report_cut_id"),
                "report_execution_id": event.get("report_execution_id"),
                "publication_status": event.get("publication_status"),
                # 再開時の保存先候補ではなく、照合済みの公開先だけを参照する。
                "report_path": fields.get("publication_report"),
            }
        outcome = event.get("result")
        if event.get("event") == "feedback_issue_failed" and isinstance(outcome, dict):
            # 最終回答ではなく修正用 MCP が受理した失敗と検証の申告を使う。
            checks = "、".join(
                f"{check['method']}（{check['status']}）{check['summary']}"
                for check in outcome["verification"]
            )
            fields["incomplete_work"] = mask_feedback_text(
                f"{outcome['issue_id']}　{outcome['error']}　{checks}"
            )
        if (
            event.get("event") == "feedback_issue_committed"
            and isinstance(outcome, dict)
            and outcome.get("changed_paths")
        ):
            fixes.append(
                f"修正確定 {event['issue_id']}　{mask_feedback_text(outcome['reason'])}"
            )
    if fixes:
        fields["confirmed_fixes"] = fixes


@dataclass
class _InvocationReports:
    """今回の保存先、各ファイルの保存実績と、要約に使う確定情報。"""

    command: str
    context: PrimaryReportContext
    fields: dict[str, object]
    detail: Path
    primary: Path
    notices: tuple[str, ...]
    verification: tuple[str, ...]
    saved_detail: bool = False
    saved_primary: bool = False

    def save_summary(
        self,
        classification: TerminalClassification,
        result: TerminalResult,
        *,
        error: str | None = None,
    ) -> TerminalResult:
        # 完了記録だけが失敗した場合も、同じ入力の確認結果を使い案内を更新する。
        summary = render_invocation_summary(
            self.command,
            self.fields,
            classification,
            result,
            self.context.review,
            self.detail if self.saved_detail else None,
            self.notices,
            self.verification,
            primary=self.primary,
            finalization_error=error,
        )
        writer = rewrite_primary_report if self.saved_primary else _save_new
        writer(self.primary, summary.content)
        self.saved_primary = True
        self.context.omit_editor = summary.omit_editor
        return replace(
            result,
            primary_report=self.primary,
            primary_report_role=self.context.spec.role,
            next_actions=summary.actions,
        )


def ensure_primary_report(
    repository: Path,
    command_name: str,
    command_argv: tuple[str, ...],
    classification: TerminalClassification,
    exit_code: int,
    result: TerminalResult,
    logger: SubcommandLogger,
) -> TerminalResult:
    """詳細記録の固定、確認、追記、今回の報告と完了記録の保存を順に行う。"""
    # 個別処理が中間保存したファイルは詳細記録として使う。
    spec = primary_report_spec(command_name)
    if spec is None:
        return result
    context = _PRIMARY_REPORT_CONTEXT.get() or PrimaryReportContext(spec, {})
    prepared = context.prepared_report
    if result.primary_report is not None:
        _require_saved_report(result.primary_report)
        if not prepared or prepared.path != result.primary_report:
            raise PrimaryReportSaveError(result.primary_report)
    detail = reports_dir(repository, "detail") / f"{logger.execution_id}.md"
    primary = reports_dir(repository, spec.directory) / detail.name
    if prepared:
        fields = {
            **prepared.fields,
            **context.fields,
            "terminal_classification": classification,
            "exit_code": exit_code,
        }
    else:
        fields = dict(
            _report_fields(
                repository,
                command_name,
                command_argv,
                classification,
                exit_code,
                result,
                logger,
                timestamp(),
                spec,
                context,
            )
        )
    if result.result is not None:
        fields["result"] = result.result
    if command_name.startswith("feedback "):
        _feedback_fields(fields, logger)
    actions = result.next_actions
    if not actions and classification != "error":
        if prepared:
            actions = prepared.summary.next_actions
        elif command_name == "feedback close" and fields.get("current_cases"):
            from .runtime_feedback_render import feedback_report_summary

            cases = fields["current_cases"]
            if isinstance(cases, dict):
                actions = feedback_report_summary(cases, "").next_actions
    result = replace(
        result, next_actions=actions, primary_report=None, primary_report_role=None
    )
    verification = prepared.summary.verification if prepared else ()
    notices = execution_notices(logger)
    if prepared and command_name == "decision apply" and classification != "error":
        notices = tuple(dict.fromkeys((*prepared.summary.attention, *notices)))
    review = context.review
    reports = _InvocationReports(
        command_name, context, fields, detail, primary, notices, verification
    )
    phase = "詳細記録の保存"
    try:
        # 失敗時も本命処理の結果とログは保持し、確認の回答で上書きしない。
        if prepared:
            content = _finish_prepared_report(
                prepared, fields, classification, exit_code, result, logger
            )
            if prepared.path != detail:
                raise PrimaryReportSaveError(prepared.path)
            _require_saved_report(detail)
            rewrite_primary_report(detail, content)
        else:
            content = render_detail(
                spec,
                list(fields.items()),
                classification,
                result,
                logger,
                original_input=context.original_input,
            )
            _save_new(detail, content)
        reports.saved_detail = True
        logger.event(
            "detail_saved",
            detail_path=str(detail),
            publication_execution_id=fields.get("publication_execution_id"),
            publication_report=fields.get("publication_report"),
        )
        phase = "確認の終了処理"
        appendix = add_primary_report_review(repository, detail, logger, review)
        phase = "詳細記録への追記"
        # 固定した本文は byte 単位で保ち、確認自身の記録をその後ろだけに置く。
        if detail.read_bytes() != content.encode():
            raise OSError("frozen detail was modified")
        appendix = (
            f"\n\n確認対象の終端（先頭から {len(content.encode())} bytes）" + appendix
        )
        rewrite_primary_report(detail, content + appendix)
        if review.stop_error:
            phase = "確認の終了処理"
            raise review.stop_error
        phase = "primary report の保存"
        result = reports.save_summary(classification, result)
        phase = "完了記録の保存"
        if classification != "error" and context.completion_handler:
            context.completion_handler()
            context.completion_handler = None
        if logger.warning_messages:
            context.omit_editor = False
        return result
    except BaseException as exc:
        # 保存・必須後処理の失敗だけは本来の結果と区別して記録し、復旧方法を更新する。
        context.omit_editor = False
        raise _record_finalization_error(
            reports, exc, phase, classification, result
        ) from exc


def _record_finalization_error(
    reports: _InvocationReports,
    error: BaseException,
    phase: str,
    classification: TerminalClassification,
    result: TerminalResult,
) -> PrimaryReportSaveError:
    context = reports.context
    # 成功を先取りした案内を残さず、保存できる側に元の結果と終了失敗を分けて示す。
    cause = error.__cause__ or error
    reason = type(cause).__name__
    if isinstance(cause, OSError) and cause.strerror:
        reason += f" {cause.strerror}"
    message = f"{phase}に失敗しました（{reason}）。"
    recovered = recover_primary_report_save_failure()
    actions = recovered.next_actions or (
        ("確認用プロセスの停止状況を確認してください。",)
        if context.review.stop_error
        else ("保存先の空き容量と権限、処理の状態を確認してください。",)
    )
    recovered = replace(recovered, next_actions=actions)
    reports.fields.update(context.fields, terminal_classification="error", exit_code=1)
    review = context.review
    if not reports.saved_detail:
        review.description += " 詳細記録を固定できなかったため、全文が未確認です。"
    elif phase == "確認の終了処理" and not review.stop_error:
        review.description += f" {message} 確認できた範囲は不明です。"
    original = f"本命処理の結果 {classification}。"
    if result.result or result.completion_reason:
        original += f" {result.result or result.completion_reason}。"
    if dict(result.details).get("理由"):
        original += safe_text(dict(result.details)["理由"])
    if reports.saved_detail:
        try:
            with reports.detail.open("a", encoding="utf-8") as stream:
                stream.write(
                    "\n\n## 終了処理の判定\n\n"
                    + fenced_text(
                        f"{message}\n{original} 終了結果 error / 終了コード 1\n{recovered.details}\n"
                        + "\n".join(actions)
                    )
                    + "\n"
                )
        except OSError:
            reports.saved_detail = False
    primary_failed = phase == "primary report の保存"
    if not primary_failed:
        try:
            recovered = reports.save_summary(
                "error", recovered, error=original + message
            )
        except BaseException as fallback_error:
            message += f" primary report の保存も失敗しました（{type(fallback_error).__name__}）。"
            if reports.saved_primary:
                recovered = replace(
                    recovered,
                    primary_report=reports.primary,
                    primary_report_role=context.spec.role,
                )
    failure = PrimaryReportSaveError(
        reports.primary if primary_failed else reports.detail, message
    )
    failure.recovered = recovered
    return failure


def _finish_prepared_report(
    prepared: _PreparedReport,
    context_fields: dict[str, object],
    classification: TerminalClassification,
    exit_code: int,
    result: TerminalResult,
    logger: SubcommandLogger,
) -> str:
    # 個別保存の後で確定した warning・エラー・次操作も、原文を再解析せず反映する。
    fields = {**prepared.fields, **context_fields}
    fields.update(terminal_classification=classification, exit_code=exit_code)
    notices = execution_notices(logger)
    if classification in {"error", "user_interruption"}:
        notices += tuple(f"{name}: {value}" for name, value in result.details)
    actions = result.next_actions or prepared.summary.next_actions
    if not actions and classification == "error":
        actions = ("診断ログと失敗した処理を確認してから再実行してください。",)
    summary = replace(
        prepared.summary,
        outcome=terminal_outcome(classification),
        attention=tuple(dict.fromkeys((*prepared.summary.attention, *notices))),
        next_actions=actions,
    )
    details = prepared.details
    if "join_status" in fields:
        from .runtime_primary_report_render import join_result_lines

        details += "\n\n" + markdown_sections(join_result_lines(fields))
        summary = replace(
            summary,
            scope=(
                *summary.scope,
                f"run state: {fields.get('state_after')}",
                f"join: {fields.get('join_status')} / cleanup: {fields.get('cleanup')}",
            ),
        )
    if notices:
        details += "\n\n## 終了時の確認事項\n\n" + fenced_text("\n".join(notices))
    return render_report_document(
        prepared.title,
        fields,
        summary,
        details,
        execution_record=execution_record_markdown(logger, fields=fields),
    )


def open_primary_report_in_editor(path: Path) -> None:
    """保存済み report を独立した editor process で表示し、終了は待たない。"""
    # {{work-root}}/spec/app_spec/console_and_file_log.md
    # code は単独でファイルを開ける。端末用 editor は別の端末を用意し、cmoc の
    # stdio と process session から分離して終了後も閲覧できるようにする。
    command, executable = select_editor()
    if command == "code":
        argv = [executable, str(path.resolve())]
    else:
        argv = _terminal_editor_argv(executable, path.resolve())

    process = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    # 親の CLI は editor を待たない。存続中の Python process では wait 専用の
    # daemon thread が終了済み子 process を回収する。
    threading.Thread(target=process.wait, daemon=True).start()


def _terminal_editor_argv(executable: str, path: Path) -> list[str]:
    """端末用 editor を独立した terminal window で実行する argv を選ぶ。"""
    for terminal, separator in (
        ("x-terminal-emulator", "-e"),
        ("xterm", "-e"),
        ("gnome-terminal", "--"),
        ("konsole", "-e"),
    ):
        launcher = shutil.which(terminal)
        if launcher is not None:
            return [launcher, separator, executable, str(path)]
    raise OSError("terminal emulator is unavailable for the selected editor")


def write_reserved_primary_report(path: Path, content: str) -> None:
    """予約済み path へ保存し、失敗時は未確定の部分 file を除く。"""
    try:
        path.write_text(content, encoding="utf-8")
        _require_saved_report(path)
    except BaseException as exc:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(exc, PrimaryReportSaveError):
            raise
        raise PrimaryReportSaveError(path) from exc


def rewrite_primary_report(path: Path, content: str) -> None:
    """今回の報告または詳細記録を更新し、失敗時も保存済み内容を保持する。"""
    temporary_path: Path | None = None
    try:
        # close による flush 後に置換し、途中失敗では既存 report を保持する。
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
        os.replace(temporary_path, path)
        _require_saved_report(path)
    except BaseException as exc:
        if isinstance(exc, PrimaryReportSaveError):
            raise
        raise PrimaryReportSaveError(path) from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _require_saved_report(path: Path) -> None:
    """表示前に report が空でない通常 file として存在することを確認する。"""
    try:
        # link をたどらず、file 種別とサイズを同じ metadata で確認する。
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size == 0:
            raise PrimaryReportSaveError(path)
    except OSError as exc:
        raise PrimaryReportSaveError(path) from exc


def _report_fields(
    repository: Path,
    command_name: str,
    command_argv: tuple[str, ...],
    classification: TerminalClassification,
    exit_code: int,
    result: TerminalResult,
    logger: SubcommandLogger,
    generated_at: str,
    spec: PrimaryReportSpec,
    context: PrimaryReportContext | None,
) -> list[tuple[str, object]]:
    """共通項目と、確定できた個別項目を実行情報の順に並べる。"""
    context_values = dict(context.fields) if context is not None else {}
    detail_values = {name: value for name, value in result.details}
    known = dict(context_values)
    known.update(detail_values)
    if result.result is not None:
        known.setdefault("result", result.result)
    if result.completion_reason is not None:
        known.setdefault("completion_reason", result.completion_reason)
    if command_name == "refactor" and classification in {
        "user_interruption",
        "error",
    }:
        # {{work-root}}/spec/app_spec/sub_command/realization_refactor.md
        # report fallback 自体が作られる終了経路でも、共通分類と reason を一致させる。
        known["completion_reason"] = classification
    if command_name == "decision apply" and classification == "error":
        # {{work-root}}/spec/app_spec/sub_command/decision_apply.md
        # apply の共通 fork report は error 終了理由を必須項目として持つ。
        # run 開始前の fallback では個別 report が reason を渡せないため補う。
        known["completion_reason"] = "error"
    if command_name == "feedback report":
        known.update(feedback_statuses(logger))
        if (
            known.get("publication_established")
            and known["current_pointer_update_status"] != "completed"
        ):
            known["current_pointer_update_status"] = "previously_completed"
            key = (
                "incomplete_diagnostic_status"
                if known.get("publication_result") == "incomplete"
                else "normal_publication_status"
            )
            known[key] = "previously_completed"
    if command_name == "feedback close" and result.next_actions:
        # doctor や未終了 run で開始できないときも、端末と同じ復旧手順を示す。
        known["next_operation"] = " ".join(result.next_actions)

    fields: list[tuple[str, object]] = [
        ("command", " ".join(command_argv)),
        ("execution_id", logger.execution_id),
        ("subcommand_log_path", str(logger.path.resolve())),
        ("generated_at", generated_at),
        ("repo_root", repository.resolve()),
        ("terminal_classification", classification),
        ("exit_code", exit_code),
    ]
    used = {name for name, _value in fields}
    for name in spec.fields:
        value = _known_field(name, known)
        fields.append((name, value))
        used.add(name)
    # 処理途中で確定した conflict や rollback 結果も失わず、必須項目の後へ置く。
    fields.extend(
        (name, value) for name, value in context_values.items() if name not in used
    )
    return fields


def _known_field(name: str, known: dict[str, object]) -> object:
    """正本の field 名に一致する確定値または既知 alias を返す。"""
    if name in known:
        return known[name]
    for alias in _FIELD_ALIASES.get(name, ()):
        if alias in known:
            return known[alias]
    return None
