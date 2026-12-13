"""decision plan と decision apply に共通する形式検証・修正用のリクエスト。"""

from pathlib import Path
from typing import Literal

from reference.mcp.decision_validation import (
    VALIDATION_MCP_SERVER,
    VALIDATION_TOOL_NAME,
)
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDHeader, SDPolicy, render_sd_node_as_markdown
from reference.prompt_builder.complete_prompt import build_complete_prompt
from reference.request_builder.basic import AgentCallParameter, FileAccessMode


def build_decision_format_request(
    agent_call_cwd: Path, command: Literal["plan", "apply"]
) -> AgentCallParameter:
    """decision の決定内容を保ち、形式だけを検証・修正する非対話 call を構築する。

    plan ではユーザー指示の確定後、apply では spec 同期前にそれぞれ実行する。
    検証は MCP tool が行い、エージェントが必要な修正と再検証を行う。

    Args:
        agent_call_cwd: plan では main worktree、apply では run worktree の root。
        command: 形式検証・修正を実行する decision サブコマンド。
    """
    if command not in ("plan", "apply"):
        raise ValueError(f"Unknown decision command: {command!r}")
    path_context = AgentCallPathContext.for_worktree_root(
        agent_call_cwd, kind="main" if command == "plan" else "linked"
    )

    # decision 全体の検査が必要なので、差分や文書検索による対象の絞り込みはしない。
    file_access_mode = FileAccessMode.DECISION_WRITE
    validation_tool = f"{VALIDATION_MCP_SERVER}.{VALIDATION_TOOL_NAME}"
    complete_prompt = build_complete_prompt(
        task=f"""
        MCP tool `{validation_tool}` による検証が正常終了し、問題を報告しない状態になるよう decision を修正すること
        """,
        scope="""
        - 対象は `{{work-root}}` ツリー内の decision file すべて
        - 修正は、検証 MCP が指摘した形式違反と、それに関連する decision 内の参照に限定すること
        """,
        completion_criteria="""
        - 最後の修正後に検証 MCP を実行し、`status` が `ok` かつ `problems` が空配列であることを確認していること
        - 変更が不要な場合も検証 MCP を実行していること
        - decision の決定内容と意味、および一意で形式が正しい既存 ID を保持していること
        - 最終応答には、検証 MCP の結果と、修正したファイルと ID を記載すること
        - 決定内容や参照先を推測しなければ修正できない箇所は、そのまま残し、場所と理由を未解消として報告すること
        - 合格を確認できなかった場合は、作業が未完了であることを報告すること
        """,
        non_goals="""
        - 決定事項の追加・削除、内容の補完、矛盾の解消、文章の推敲
        - decision 以外の調査・同期・編集
        """,
        file_access_mode=file_access_mode,
        path_context=path_context,
        aux_static_prompt=[
            SDHeader(
                "decision policy",
                SDPolicy(
                    what_is_this="decision が満たすべき規定を以下に示す",
                    require=(
                        # NOTE 参照システムを確実に機能させたい
                        r"decision の見出しの先頭には `\[DEC-\d{6}\]` の形式で参照用 ID を付与する事",
                        "参照用 ID は decision 全体で一意であること",
                    ),
                    allow=(
                        # NOTE 参照システムを確実に機能させたい
                        "参照用 ID に欠番は存在してよい",
                    ),
                    exception=(
                        # NOTE 参照システムを確実に機能させたい
                        "コードブロック内の見出しは、参照用 ID 付与の対象ではない",
                    ),
                ),
            )
        ],
        cmoc_basic_instruction=True,
        enable_feedback_reporting=True,
    )
    return AgentCallParameter(
        agent_call_kind=build_decision_format_request.__name__,
        file_access_mode=file_access_mode,
        prompt=render_sd_node_as_markdown(*complete_prompt),
        structured_output_schema_path=None,
        agent_call_cwd=path_context.agent_call_cwd,
        enable_decision_validation_mcp=True,
    )
