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
    scope = (
        "- 対象は `{{work-root}}` ツリー内の decision file すべて\n"
        "- 修正は、検証 MCP が指摘した形式違反と、それに関連する decision 内の参照に限定すること"
    )
    # plan は人間の作業中のファイルを直接扱う。
    if command == "plan":
        scope += (
            "\n- 現在の保存内容を基準に、ステージ済み・未ステージ・未追跡の変更を保つこと。"
            "変更の退避や巻き戻し、ステージ、commit は行わず、途中で止める場合も行った形式修正を残すこと"
        )
    complete_prompt = build_complete_prompt(
        task=f"""
        決定内容と参照先を保ち、MCP tool `{validation_tool}`（検証 MCP）による形式検証に合格するよう decision を修正すること
        """,
        scope=scope,
        completion_criteria="""
        - 一部だけを修正した場合も、変更を保存し、最後の修正後に検証 MCP を実行すること。検証後に対象が変わったら decision 全体を再検証すること
        - 最後の検証で `status` が `ok` かつ `problems` が空配列の場合だけ、形式検証に合格したと判断すること
        - decision の決定内容と意味、および一意で形式が正しい既存 ID を保持していること
        - 最終応答には、検証 MCP の結果と、今回自分が修正したファイルと ID を記載すること。元からあった変更を今回の形式修正に含めないこと
        - 問題が残る場合は、問題ごとに該当箇所（関係する見出しや参照を含む）と未解消の理由を報告すること
        - 検証結果を取得できないなど、合格を確認できなかった場合は、作業が未完了であることとその理由を報告すること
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
                        r"decision の見出しの先頭には `\[DEC-[0-9]{6}\]` の形式で参照用 ID を付けること",
                        "参照用 ID は decision 全体で一意であること",
                        "見出しの ID と決定への参照は、インラインコードやコードブロックの外に書くこと",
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
                SDPolicy(
                    what_is_this="形式修正の可否を判断するための規定を以下に示す",
                    require=(
                        "最初に検証 MCP で decision 全体を検証し、検証が正常に終了して形式違反が報告された場合に限り修正すること",
                        "修正の可否は、作業開始時点の decision 全体を基準に判断すること",
                        "ID の新規付与や変更では、対象の見出しと、新旧の ID に関係する decision 内のすべての参照を一体として扱うこと",
                        "見出しの表題内の参照に加え、別ファイルの参照や表記を変更しない参照も含め、各参照が何を指すようになるかを修正前に確認すること",
                        "修正前に参照先が確定していた参照は、修正後も同じ決定事項を指すようにすること",
                        "ID の重複や参照切れなどで未確定だった参照先は、修正前の decision だけで意図された参照先を一意に特定できる場合に限り確定すること",
                        "決定内容や参照先の推測が必要なら、その判断に依存する変更をすべて見送り、独立して行える修正だけを進めること",
                    ),
                    prohibit=(
                        "全角数字などを半角に置き換えるだけで参照先を決めてはいけない",
                        "検証 MCP の合格を、参照先を選ぶ根拠にしてはいけない",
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
