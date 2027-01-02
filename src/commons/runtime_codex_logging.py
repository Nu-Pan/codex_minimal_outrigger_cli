"""Codex の prompt 保存と呼び出し失敗の記録を共通化する。"""

from pathlib import Path

from basic.acp import AgentCallParameter

from .runtime_errors import CmocError

TUI_RECORD_VERSION = 4
TUI_MCP_FIELDS = (
    "enable_editor_input_handoff_mcp",
    "enable_decision_validation_mcp",
    "enable_feedback_reporting",
    "enable_feedback_remediation_mcp",
)


def tui_mcp_settings(parameter: AgentCallParameter) -> dict[str, bool]:
    """初回 exec と対話の記録に、builder が選んだ MCP の提供条件を残す。"""
    # 接続情報やプロセスごとの検証記録先は引き継がない。
    return {key: getattr(parameter, key) for key in TUI_MCP_FIELDS}


def write_codex_prompt_log(path: Path, prompt: str) -> None:
    """call に渡す完全 prompt を、意味内容を変更せず保存する。"""
    # spec/app_spec/codex_exec_rule.md の「prompt の保存と stdin 入力」。
    path.write_text(prompt, encoding="utf-8")


def codex_process_start_failed(error: BaseException) -> bool:
    """起動処理で発生した OS 例外を、利用者向け例外への変換後も識別する。"""
    # 終了後のファイル読み込み失敗などをプロセス生成失敗として記録しない。
    cause = error.__cause__ if isinstance(error, CmocError) else error
    return getattr(cause, "cmoc_process_start_failed", False) is True


def format_codex_call_error(error: BaseException) -> str:
    """Codex 呼び出しの失敗を診断用の文字列へ変換する。

    根拠: {{work-root}}/spec/app_spec/console_and_file_log.md
    """
    # 起動失敗は元の OS の診断を残し、日本語の案内は端末に出す。
    if codex_process_start_failed(error):
        return f"Codex process start failed: {error.__cause__ or error}"
    # CmocError は利用者向けの概要と診断用の詳細を結合して記録する。
    if isinstance(error, CmocError):
        return f"{error.summary}: {error.detail}"
    # その他の例外は空の文字列表現でも例外型を失わないようにする。
    return str(error) or repr(error)
