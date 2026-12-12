"""feedback issue remediation 用 prompt 文面と起動パラメータの構築定義。"""

# std
from pathlib import Path

from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDCodeBlock, SDHeader, render_sd_node_as_markdown
from reference.prompt_builder.complete_prompt import build_complete_prompt
from reference.prompt_builder.policy.feedback_reporting import build_feedback_criteria

# cmoc
from reference.request_builder.basic import (
    AgentCallParameter,
    FileAccessMode,
)


def build_feedback_issue_remediation_request(
    issue_json: str,
    run_worktree: Path,
) -> AgentCallParameter:
    """正規化済み issue 1 件を確認し、安全な spec・realization 修正と検証を行う。"""
    # 入力 issue の処理結果は維持し、追加報告の MCP と prompt をともに無効にする。
    path_context = AgentCallPathContext(agent_call_cwd=run_worktree)
    prompt = build_complete_prompt(
        task="""
        - 入力された 1 件の feedback issue について、「観測時点で報告対象だったか」「現在の run tree にも問題が残っているか」を別々に確認すること
        - 観測時点で報告対象であり、現在も残っている問題だけを修正対象とすること
        - 修正対象の問題を許された範囲で安全に解決できる場合は、この agent call 内で修正し、必要な検証を完了すること
        - Structured Output schema に従って作業結果を報告すること
        """,
        scope="""
        - 入力 issue の解決に必要であれば、指摘箇所以外の spec, realization も修正してよい
        """,
        file_access_mode=FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        path_context=path_context,
        enable_document_search_mcp=True,
        enable_feedback_reporting=False,
        aux_static_prompt=[
            build_feedback_criteria(),
            SDHeader(
                "結果分類の規則",
                """
                - 観測時点で「問題の判定基準」を満たしていなかった場合は `not_actionable` とする
                - 観測時点で基準を満たしていたが、この call の開始時点ですでに解消していた場合は `already_resolved` とする
                - この call で追加 observation を報告できないことを、入力 issue の結果分類の理由にしない
                - `human_required` は、問題が現在も存在し、spec file・realization file の編集だけでは満たせない具体的な対応を確認できた場合だけ使用する
                - 許可された情報では判定できない場合、または再確認・再修正が同じ状態を往復して収束できないことが確認された場合は `inconclusive` とし、`human_required` へ変換しない
                - agent call、tool、validation、または作業の失敗だけを理由に `human_required` としてはならない
                - この規則は realization policy よりも優越する
                """,
            ),
            SDHeader(
                "Structured Output の決定論的事後条件",
                """
                - `result.issue_id` は入力 issue ID と完全一致させる
                - 論理 agent call の開始時点から正式な終了時点までに残る spec file・realization file の net 差分の path 集合を、実際の変更 path 集合とする
                - `result.changed_paths` に重複を含めず、実際の変更 path 集合と一致させる
                - path は正規化済みの `{{work-root}}` 相対 path とする。追加と変更は終了時点、削除は開始時点、rename は rename 前後の path で表す
                - `fixed` の verification は実際に成功した修正後の検証だけを表す
                - `already_resolved | not_actionable | inconclusive` では、実際の spec file・realization file の net 差分を残さない
                - `human_required` で差分を残す場合は、安全で独立して検証済みの部分修正だけとする
                """,
            ),
            SDHeader(
                "作業上の制約",
                """
                - 実行した command または inspection と、その成否を verification に記録する
                - `git add` と `git commit` を実行しない
                """,
            ),
        ],
        aux_dynamic_prompt=[
            SDHeader(
                "正規化済み feedback issue",
                SDCodeBlock("json", issue_json),
            ),
        ],
        cmoc_basic_instruction=True,
        reference_policy=True,
        spec_policy=True,
        realization_policy=True,
        routing_policy=True,
    )

    return AgentCallParameter(
        agent_call_kind="realization_edit",
        file_access_mode=FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        prompt=render_sd_node_as_markdown(*prompt),
        structured_output_schema_path=Path(__file__).with_suffix(".json"),
        agent_call_cwd=path_context.agent_call_cwd,
        enable_document_search_mcp=True,
        enable_feedback_reporting=False,
    )
