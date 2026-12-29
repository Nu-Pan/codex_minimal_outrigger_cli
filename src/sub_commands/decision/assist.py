"""決定の相談・編集を main worktree で開始する。"""

from reference.request_builder.decision.assist.build_request import (
    build_decision_assist_request,
)

from commons.runtime_tui_input import run_editor_tui


def cmoc_decision_assist_impl() -> None:
    """依頼を初回 exec に渡し、形式検証の合否を問わず同じ会話へ移行する。"""
    # 決定の相談・編集の開始手順 [SPC-000325]。
    run_editor_tui(
        "decision assist", build_decision_assist_request, purpose="decision assist"
    )
