"""個別の作業を依頼する汎用の対話を開始する。"""

from reference.request_builder.tui.build_request import build_tui_request

from commons.runtime_tui_input import run_editor_tui


def cmoc_tui_impl() -> None:
    """汎用 TUI の権限でエディタ入力を受け取り、同じ会話を開く。"""
    # 依頼範囲に応じて spec と realization を編集できる汎用の対話。
    run_editor_tui("tui", build_tui_request, purpose="tui codex")
