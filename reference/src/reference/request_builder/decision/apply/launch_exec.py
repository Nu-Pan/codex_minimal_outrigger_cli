"""`cmoc decision apply` の spec 同期と realization 追従用のリクエスト。

plan と共通の `build_decision_format_request` で構築した別の call で
decision の形式検証に合格してから同期を開始する。
"""

from pathlib import Path
from typing import Literal

from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDHeader, SDTagBlock, render_sd_node_as_markdown
from reference.prompt_builder.complete_prompt import build_complete_prompt
from reference.request_builder.basic import AgentCallParameter, FileAccessMode


def build_decision_apply_spec_request(
    diff_begin_commit: str,
    diff_end_commit: str,
    agent_call_cwd: Path,
) -> AgentCallParameter:
    """`cmoc decision apply` の spec 同期ステップ用の agent call リクエストを構築する

    詳細は `_build_decision_apply_request_impl` を参照。
    """
    return _build_decision_apply_request_impl(
        diff_begin_commit,
        diff_end_commit,
        agent_call_cwd,
        "to_spec",
    )


def build_decision_apply_realization_request(
    diff_begin_commit: str,
    diff_end_commit: str,
    agent_call_cwd: Path,
) -> AgentCallParameter:
    """`cmoc decision apply` の realization 同期ステップ用の agent call リクエストを構築する

    詳細は `_build_decision_apply_request_impl` を参照。
    """
    return _build_decision_apply_request_impl(
        diff_begin_commit,
        diff_end_commit,
        agent_call_cwd,
        "to_realization",
    )


def _build_decision_apply_request_impl(
    diff_begin_commit: str,
    diff_end_commit: str,
    agent_call_cwd: Path,
    step_name: Literal["to_spec", "to_realization"],
) -> AgentCallParameter:
    """`cmoc decision apply` の各同期ステップ用の agent call リクエストを構築する

    Args:
        diff_begin_commit:
            追従対象差分の始点 commit のハッシュ値
        diff_end_commit:
            追従対象差分の終点 commit のハッシュ値
        agent_call_cwd:
            同期対象の run worktree の root
        step_name:
            to_spec: decision, reference --> spec の同期を行う
            to_realization: decision, reference, spec --> realization の同期を行う

    Returns:
        構築された agent call リクエスト
    """
    path_context = AgentCallPathContext.for_worktree_root(agent_call_cwd, kind="linked")
    # 追従対象の差分を示すタグブロックを生成する
    decision_apply_change = SDTagBlock(
        "decision_apply_change",
        SDHeader(
            "追従対象 git commit",
            f"""
            - 始点: `{diff_begin_commit}`
            - 終点: `{diff_end_commit}`
            """,
        ),
    )
    # 同期元の差分と、影響を確認する参照元の範囲を区別する。
    match step_name:
        case "to_spec":
            apply_from = "decision, reference"
            apply_to = "spec"
            reference_scope = (
                "decision の変更については spec、"
                "spec の編集については decision, reference, spec に限る。"
                "realization 内の参照は対象外とする"
            )
            file_access_mode = FileAccessMode.SPEC_WRITE
            spec_policy = True
            realization_policy = False
            agent_call_kind = "spec_edit"
        case "to_realization":
            apply_from = "decision, reference, spec"
            apply_to = "realization"
            reference_scope = (
                "decision と spec のどちらの変更についても realization に限る"
            )
            file_access_mode = FileAccessMode.REALIZATION_WRITE
            spec_policy = False
            realization_policy = True
            agent_call_kind = "realization_edit"
        case _:
            raise ValueError(f"Invalid `step_name`(actual=`{step_name}`)")
    # パラメータを生成
    complete_prompt = build_complete_prompt(
        task=f"""
        {apply_from} の変更を {apply_to} に反映し、矛盾がない状態にすること
        """,
        scope=f"""
        - {apply_to} すべてが修正対象である
        - 「{apply_from} の今回の変更箇所」と直接対応しない {apply_to} も、同期に必要であれば修正してよい
        - reference の差分のうち decision から委ねられていない箇所は {apply_to} に反映する対象ではない
        - 変更の影響を確認する参照元は、{reference_scope}
        """,
        completion_criteria=f"""
        - {decision_apply_change.ref_tag} が示す始点と終点の commit で、その時点の {apply_from} に属するファイルに範囲を絞り、両者のパスと内容の差分を Git で確認していること
        - 反映対象とした範囲内について、終点の {apply_from} と作業結果の {apply_to} との間に齟齬がないこと
        - 追従対象の変更は始点と終点の commit で、今回の編集は作業ツリーの編集前後で原文を照合していること
        - 確認対象の参照元について、差分に現れないファイルも含め、影響を受ける参照の整合性を確認していること
        - 変更への追従によって発生する周辺への影響についても整合性が取れていること
        - 差分を取得できない場合は失敗として報告し、正常に取得できた空差分とは区別すること
        - 最終応答で、{apply_to} への反映を完了できたかと、実際に行った確認・検証の結果を報告すること
        - {apply_to} を変更しなかった場合は、その理由を示すこと
        - 反映すべき変更や必要な確認・検証が残った場合は、未完了の範囲と理由を示すこと
        """,
        non_goals=None,
        file_access_mode=file_access_mode,
        path_context=path_context,
        enable_document_search_mcp=True,
        aux_dynamic_prompt=[decision_apply_change],
        cmoc_basic_instruction=True,
        reference_policy=True,
        reference_integrity_policy=True,
        spec_policy=spec_policy,
        realization_policy=realization_policy,
        routing_policy=True,
        enable_feedback_reporting=True,
    )
    return AgentCallParameter(
        agent_call_kind=agent_call_kind,
        file_access_mode=file_access_mode,
        prompt=render_sd_node_as_markdown(*complete_prompt),
        structured_output_schema_path=None,
        agent_call_cwd=path_context.agent_call_cwd,
        enable_document_search_mcp=True,
    )
