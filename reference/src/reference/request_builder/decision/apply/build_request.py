"""`cmoc decision apply` の spec 同期と realization 追従用のリクエスト。

`build_decision_format_request` で構築した別の call で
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
            context = """
            このリポジトリでは、人間が今後も守りたい要求を decision に記録し、エージェントがその要求を具体化した仕様を spec に記録する。
            今回は、指定された二つの Git commit の間で生じた要求の変更を、仕様に反映する段階である。
            """
            task = (
                "要求の変更が仕様に与える影響を調べ、必要に応じて spec を編集すること。"
            )
            goal = "今回の変更の影響を受ける spec がすべて、終点で有効な decision の要求（明示された委任を含む）を満たし、関連する仕様とも整合していること。"
            reference_scope = (
                "decision, reference, spec に限る。realization 内の参照は対象外とする"
            )
            verification = "realization を読み取らずに、decision の要求と同期後の spec との整合を確認していること"
            file_access_mode = FileAccessMode.SPEC_WRITE
            include_spec_policy = True
            include_realization_policy = False
            agent_call_kind = "spec_edit"
        case "to_realization":
            apply_from = "decision, reference, spec"
            apply_to = "realization"
            context = """
            このリポジトリでは、人間が decision に記録した要求を spec で具体化し、実装やテストなどを realization と呼ぶ。
            今回は、指定された二つの Git commit の間で生じた要求や仕様の変更を、実装やテストに反映する段階である。
            """
            task = "要求や仕様の変更が realization に与える影響を調べ、必要な修正と検証を行うこと。"
            goal = "今回の変更の影響を受ける realization がすべて、終点で有効な decision の要求と同期後の spec を満たし、関連箇所とも整合していること。"
            reference_scope = "realization に限る"
            verification = "追従対象の変更と今回の編集の両方から必要な検証・テストを特定し、最終状態で合格を確認していること。委任先のコードを直接使う場合など、realization の編集が不要でも同じ条件を満たすこと"
            file_access_mode = FileAccessMode.REALIZATION_WRITE
            include_spec_policy = False
            include_realization_policy = True
            agent_call_kind = "realization_edit"
        case _:
            raise ValueError(f"Invalid `step_name`(actual=`{step_name}`)")
    # パラメータを生成
    complete_prompt = build_complete_prompt(
        context=context,
        task=task,
        goal=goal,
        scope=f"""
        - 比較するのは {decision_apply_change.ref_tag} が示す始点と終点の commit における {apply_from}。{apply_to} の修正は反映に必要な範囲に限り、差分に直接現れない関連箇所も含めること
        - reference は始点・終点それぞれの decision が明示的に委ねた範囲だけを要求として扱うこと。委任先の本文に差分がなくても、委任の追加・変更・解除による影響を調べること
        - 変更の影響を確認する参照元は、{reference_scope}
        """,
        completion_criteria=f"""
        - 追従対象の変更は始点と終点の commit で、今回の編集は作業ツリーの編集前後で原文を照合していること
        - 両端の差分が空でも、指定区間の履歴で取り消された {apply_from} の変更の影響が {apply_to} に残っていないか確認し、必要な修正を終えていること
        - 確認対象の参照元について、差分に現れないファイルも含め、影響を受ける参照の整合性を確認していること
        - {verification}
        """,
        file_access_mode=file_access_mode,
        path_context=path_context,
        static_sections=[
            SDHeader(
                "Git での比較と読み取りの制限",
                f"""
                - 本文を取得する前に各 commit のパスとファイル種別で分類すること。commit 内の追跡済みファイルを現在の無視設定や検索結果で除外しないこと
                - 各時点の {apply_from} に属するファイルに絞り、始点と終点のパスと内容の差分を Git で確認すること
                - 追加・削除・移動も調べ、区分をまたぐ移動は比較対象側の削除または追加として扱うこと。読み取り禁止の側の本文は取得しないこと
                - 指定区間の履歴でも各時点の読み取り制限を守り、途中の変更は影響箇所を探す手掛かりに限ること
                - 差分の取得に失敗した場合は作業を止めること。取得失敗を空差分として扱わないこと
                """,
            ),
        ],
        dynamic_sections=[decision_apply_change],
        include_cmoc_basic_instruction=True,
        include_reference_policy=True,
        include_reference_integrity_policy=True,
        include_spec_policy=include_spec_policy,
        include_realization_policy=include_realization_policy,
        include_routing_policy=True,
        enable_document_search_mcp=True,
        enable_feedback_reporting=True,
    )
    return AgentCallParameter(
        agent_call_kind=agent_call_kind,
        file_access_mode=file_access_mode,
        prompt=render_sd_node_as_markdown(*complete_prompt),
        structured_output_schema_path=Path(__file__).with_suffix(".json"),
        agent_call_cwd=path_context.agent_call_cwd,
        enable_document_search_mcp=True,
    )
