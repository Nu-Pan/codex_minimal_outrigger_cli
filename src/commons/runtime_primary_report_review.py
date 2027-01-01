"""固定した詳細記録を要約・確認し、対象外の追記を作る。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reference.request_builder.common.primary_report_review import (
    build_primary_report_review_request,
)

from .runtime_codex_exec import run_codex_exec
from .runtime_codex_recovery import (
    check_recovery_interruption,
    isolated_recovery_interruption,
)
from .runtime_errors import CmocError, CodexProcessStopError, safe_text
from .runtime_logging import SubcommandLogger
from .runtime_primary_report_render import execution_record_markdown
from .runtime_report_markdown import fenced_text, inline_code


@dataclass
class PrimaryReportReviewState:
    """同じ実行の取消と、受理した要約・確認結果だけを保持する。"""

    cancelled: bool = False
    stop_error: CodexProcessStopError | None = None
    accepted: dict[str, Any] | None = None
    description: str = "エージェントによる重要事項の確認は完了していません。"

    @property
    def status(self) -> str:
        """確認できなかった場合も正式な部分結果と同じ表示区分にする。"""
        # 受理の有無は accepted で区別する。
        return str(self.accepted["status"]) if self.accepted else "incomplete"


def add_primary_report_review(
    repository: Path,
    input_path: Path,
    logger: SubcommandLogger,
    state: PrimaryReportReviewState,
) -> str:
    """固定済みの詳細記録だけを確認し、終了後の追記を返す。"""
    # 取消後の再保存で別の入力へ結果を引き継がない。
    state.accepted = None
    first_event = logger.event_count()
    accepted: dict[str, Any] | None = None
    status = "not_started"
    reason = "同じ invocation で確認が取り消されたため開始していません。"
    if not state.cancelled:
        try:
            with isolated_recovery_interruption():
                logger.event(
                    "primary_report_review",
                    status="input_frozen",
                    input_path=str(input_path),
                )
                # builder は reference の定義を直接使用し、MCP の選択も引き継ぐ。
                try:
                    parameter = build_primary_report_review_request(
                        mechanical_report_path=input_path,
                        agent_call_cwd=repository,
                    )
                except ValueError as exc:
                    reason = f"確認の起動条件を満たせませんでした: {safe_text(exc)}"
                else:
                    # 0.163.0 の exec は初回・resume とも schema を turn/start へ渡す。
                    # https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/exec/src/lib.rs#L893-L923
                    # https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/exec/src/lib.rs#L956-L974
                    result = run_codex_exec(
                        parameter,
                        root=repository,
                        purpose="primary report review",
                        subcommand_logger=logger,
                    )
                    check_recovery_interruption()
                    # schema 検証を終えた正式な結果だけを掲載する。
                    accepted = result.output_json["result"]
                    status = "accepted"
                    reason = ""
        except KeyboardInterrupt:
            state.cancelled = True
            accepted = None
            status = "cancelled"
            reason = "重要事項の確認が取り消されました。"
        except CodexProcessStopError as exc:
            # 取得済みの記録を先に残し、呼び出し元で終了失敗にする。
            state.stop_error = exc
            status = "stop_unconfirmed"
            reason = f"プロセスの停止を確認できません。{safe_text(exc.summary)}"
        except CmocError as exc:
            status = "failed"
            reason = f"{safe_text(exc.summary)}\n{safe_text(exc.detail)}"

    # 必要な記録の保存失敗は呼び出し元のエラー処理へ返す。
    logger.event(
        "primary_report_review",
        status=status,
        input_path=str(input_path),
        accepted_status=accepted["status"] if accepted is not None else None,
        reason=reason,
    )
    events = logger.event_records(start=first_event)
    state.accepted = accepted
    calls = [event for event in events if event["event"] == "codex_call"]
    diagnostic = ""
    if state.status == "incomplete":
        # 未起動と、開始後に確認範囲を取得できなかった場合を分ける。
        scope = (
            "受理した応答がないため、確認できた範囲は不明です。"
            if calls
            else "未開始のため全文が未確認です。"
        )
        if status == "failed":
            reason, _, diagnostic = reason.partition("\n")
        if state.stop_error:
            scope = "停止未確認のため確認範囲は不明です。"
        if accepted is not None:
            reason, scope = accepted["reason"], accepted["reviewed_scope"]
        state.description = (
            "エージェントによる重要事項の確認は完了していません。"
            f" 理由 {reason} 確認範囲 {scope}"
        )
    elif state.status == "no_findings":
        state.description = "詳細記録の全文を確認した範囲では該当なし。実作業の正しさや記録外の問題の不存在を保証するものではありません。"
    else:
        state.description = "詳細記録の全文を確認し、重要事項を抽出しました。"
    record = _review_record(logger, input_path, status, accepted, events)
    return (
        "\n\n## 重要事項の確認結果\n\n"
        + fenced_text(state.description + ("\n" + diagnostic if diagnostic else ""))
        + "\n\n"
        + record
        + "\n"
    )


def _review_record(
    logger: SubcommandLogger,
    input_path: Path,
    status: str,
    accepted: dict[str, Any] | None,
    events: tuple[dict[str, Any], ...],
) -> str:
    # 回復 probe・補正・不受理出力も含め、確認自身の取得済み本文を省略しない。
    lines = [
        "## 重要事項確認の実行記録",
        "",
        "この確認自身の実行記録と確認結果は、固定した確認入力の対象外です。",
        f"- 確認入力: {inline_code(str(input_path))}",
        f"- 終了状況: {status}",
        f"- 出力の受理: {accepted['status'] if accepted is not None else '未受理'}",
    ]
    frozen = next(
        (event for event in events if event.get("status") == "input_frozen"), None
    )
    lines.append(f"- 確認入力の固定時刻: {frozen['timestamp'] if frozen else '未固定'}")
    calls = [event for event in events if event["event"] == "codex_call"]
    if not calls:
        lines.append(
            "- Codex call: 停止未確認"
            if status == "stop_unconfirmed"
            else "- Codex call: 未開始"
        )
        return "\n".join(lines)
    record = execution_record_markdown(
        None,
        saved_events=events,
        execution_id=logger.execution_id,
        subcommand_log_path=logger.path,
        fields={"review_status": status},
    )
    # 元の実行記録と区別し、Markdown の階層もこの章内に収める。
    record = record.removeprefix("## 実行記録\n\n")
    return "\n".join(lines) + "\n\n" + record.rstrip("\n")
