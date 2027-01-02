"""通常の手段では解決しにくい問題を調査・修正する対話を開始する。"""

from reference.request_builder.tui.build_request import build_tui_request

from commons.runtime_tui_input import run_editor_tui


def cmoc_tui_impl() -> None:
    """エディタで依頼を受け取り、四区分を横断して作業できる対話を開く。"""
    # 初回処理と対話には同じ builder の権限を使う。
    run_editor_tui("tui", build_tui_request, purpose="tui codex")
