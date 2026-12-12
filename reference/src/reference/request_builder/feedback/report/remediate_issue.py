"""feedback issue remediation 用 prompt 文面と起動パラメータの構築定義。"""

# std
from pathlib import Path

from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import (
    SDCodeBlock,
    SDHeader,
    SDRawText,
    render_sd_node_as_markdown,
)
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
        - 入力 issue の解消手段は、spec file と realization file の編集に限る。解消に必要であれば、指摘箇所以外も編集してよい
        - 人間が判断すべき事項を代わりに決定したり、外部状態、sandbox、権限境界を変更したりして、issue を解消してはいけない
        """,
        file_access_mode=FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        path_context=path_context,
        enable_document_search_mcp=True,
        enable_feedback_reporting=False,
        aux_static_prompt=[
            build_feedback_criteria(),
            SDHeader(
                "作業結果の報告",
                """
                - この call で追加 observation を報告できないことを、入力 issue の結果分類の理由にしない
                """,
                SDHeader(
                    "作業失敗の報告",
                    """
                    - issue の確認・修正・検証のいずれかに失敗して作業を続行できない場合は、`result.error` で作業失敗を報告する。作業失敗を issue の判定結果に変換してはいけない
                    - `result.verification` には、続行できなくなった原因を示す確認・検証の結果を記録する。必要な確認・検証を実行できなかった場合は `not_run` とし、その理由を記す
                    """,
                ),
                SDHeader(
                    "必要な作業を完了した場合の結果分類",
                    """
                    - 観測時点で「問題の判定基準」を満たしていなかった場合は `not_actionable` とする
                    - 観測時点で基準を満たしていたが、この call の開始時点ですでに解消していた場合は `already_resolved` とする
                    - 修正範囲内の変更で問題を解消し、必要な検証にすべて合格した場合は `fixed` とする
                    - 問題が現在も存在し、解消には修正範囲外の具体的な対応が必要だと確認できた場合は `human_required` とする
                    - 必要な確認を行っても許可された情報だけでは判定できない場合、または再確認・再修正が同じ状態を往復して収束できないことを確認した場合は `inconclusive` とし、`human_required` へ変換しない
                    """,
                ),
                SDHeader(
                    "判定結果に添える検証記録",
                    """
                    - 差分全体に必要な検証を最後の修正後に実行し、すべてに合格した場合だけ差分を残す
                    - 差分を残す場合は、`result.verification` にその検証だけを記録する
                    - 差分を残さない場合は、`result.verification` に判定の根拠となった command または inspection とその成否を記録する
                    - `human_required` では、人間の対応が必要だと判断した根拠を `result.current_evidence` と `result.reason` に記録する
                    """,
                ),
            ),
            SDHeader(
                "Structured Output の決定論的事後条件",
                """
                - どちらの報告でも `result.issue_id` は入力 issue ID と完全一致させる
                """,
                SDHeader(
                    "issue の判定結果にだけ適用する差分の条件",
                    """
                    - 論理 agent call の開始時点から正式な終了時点までに残る spec file・realization file の net 差分の path 集合を、実際の変更 path 集合とする
                    - `result.changed_paths` に重複を含めず、実際の変更 path 集合と一致させる
                    - path は正規化済みの `{{work-root}}` 相対 path とする。追加と変更は終了時点、削除は開始時点、rename は rename 前後の path で表す
                    - `already_resolved | not_actionable | inconclusive` では、実際の spec file・realization file の net 差分を残さない
                    - `human_required` で差分を残す場合は、人間の対応を待たずに独立して安全に確定できる部分修正だけとする
                    """,
                ),
            ),
            SDHeader(
                "作業上の制約",
                """
                - `git add` と `git commit` を実行しない
                """,
            ),
        ],
        aux_dynamic_prompt=[
            SDHeader(
                "正規化済み feedback issue",
                SDCodeBlock("json", SDRawText(issue_json)),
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
