"""`cmoc refactor` のファイル単位の調査・改善 prompt の構築定義。"""

# std
from pathlib import Path

from reference.other.path_model import AgentCallPathContext, resolve_real_path
from reference.other.struct_doc import SDHeader, render_sd_node_as_markdown
from reference.prompt_builder.complete_prompt import build_complete_prompt

# cmoc
from reference.request_builder.basic import (
    AgentCallParameter,
    FileAccessMode,
)


def build_refactor_request(
    target_path: Path,
    run_worktree: Path,
) -> AgentCallParameter:
    """一つのファイルから要求をたどり、仕様・実装・テストを改善する依頼を構築する。

    Args:
        target_path: run worktree 上のレビュー対象 path。
        run_worktree: AgentCallParameter.agent_call_cwd とする linked worktree。

    NOTE
        起点ごとの調査・修正は [SPC-000429]、確定前の検証は [SPC-000442]、
        仕様の見直しは [SPC-000270]、実装の適合性は [SPC-000272]、改善の判断は [SPC-000273] を参照。
    """
    path_context = AgentCallPathContext.for_worktree_root(run_worktree, kind="linked")
    try:
        target = resolve_real_path(target_path, path_context)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot resolve target_path {target_path!r}") from exc
    if path_context.work_root not in target.parents:
        raise ValueError(
            f"target_path must be inside {path_context.work_root!r}, got {target!r}"
        )

    prompt = build_complete_prompt(
        context="""
        このリポジトリの仕様（spec）と実装・テストなど（realization）の品質を継続的に改善している。
        仕様と実装が一致していても、両方が人間の要求から外れている場合がある。
        """,
        task="指定されたファイルを起点に、関連する要求に照らして仕様・実装・テストを見直し、必要な修正・改善と検証を行うこと。",
        goal="""
        - 人間の要求を仕様・実装・テストに正しく反映し、調査範囲で見つけた不適合や致命的な問題を解消する
        - 要求を満たしている箇所でも、具体的な根拠があれば、信頼性、回帰検出能力、理解・変更・検証のしやすさ、実行効率を改善する
        """,
        scope="""
        - 調査の起点は `{{target-path}}`。関連する decision・reference・spec・realization のうち、変更と検証を一体として扱える小さな範囲に絞る
        - 必要に応じて spec と realization の一方または両方を、関連する複数のファイルにわたって修正してよい
        - 新たな要求の採用、無関係な機能の再設計、将来使う可能性だけを根拠とする汎用化は行わないこと
        """,
        completion_criteria="""
        - 今回の範囲を調べ終えていること。修正すべき問題も根拠のある改善も見つからなければ、変更しなくてよい
        - 未解決事項が残る場合も、残す変更全体について、この呼び出し内で修正後の再調査を終え、関連する仕様・実装・テストが整合し、必要な検証にすべて合格していること
        """,
        non_goals="""
        - 一つの agent call で全 file の調査を完遂すること、改善余地の不存在を証明すること、または一定の短縮率を達成すること
        """,
        file_access_mode=FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        path_context=path_context,
        static_sections=[
            SDHeader(
                "要求から仕様・実装・テストをたどる手順",
                """
                1. 起点の区分にかかわらず、関連する decision と、そこから reference に明示的に委ねた箇所の原文を確認し、守るべき要求を特定する
                2. 要求と spec を照合し、反映漏れや誤解、仕様同士の矛盾、重複、古い条件、過剰な制約、曖昧で検証できない記述や参照の不整合を調べる
                3. 要求と仕様の両方に照らして、実装の挙動とテストの操作・期待結果を調べる。境界条件や失敗時の処理、責務の重複、変更の難しさ、テストの不安定さや検証漏れ、不要な待機・準備・呼び出しにも注意する
                4. 原因と影響範囲を確かめ、必要な箇所を修正する。仕様を変えた場合は、その仕様に合わせるために必要な実装とテストの修正も今回の作業に含める
                """,
            ),
            SDHeader(
                "改善の判断基準",
                """
                - 人間の要求を最優先し、その範囲で正しさ・信頼性・必要な回帰検出能力、理解・変更・検証のしやすさ、実行効率の順に優先する。下位の改善のために上位の品質を損なわない
                - 現状の問題、改善の根拠、期待する効果と不利益を具体的に説明できる変更に限る。好み、一般論、件数や行数の減少、別の設計も可能という理由だけで書き換えない
                - 人間の要求を満たし、変更理由と影響を説明できれば、外部の挙動が変わる場合も含め、エージェントが補った仕様を変更・廃止・再設計してよい。既存の実装やテストに合わせるために仕様を変えない
                - 要求同士が矛盾するなど、人間による採否の判断が必要な場合は、その判断に依存する変更を見送り、独立して進められる改善を続ける
                - 必要な検証に漏れがあれば、テスト時間が増えても補う。テストを削除・統合するときは、境界条件や失敗時の挙動を含め、従来検出していた回帰ごとに、残るどの検証で検出できるか、または人間の要求と見直し後の仕様に照らして検出が不要な理由を確かめる。テストの成功だけを削除の根拠にしない
                - テスト時間の短縮は改善の一つとし、他の改善の条件にしない。同等の検証範囲と条件で比較し、テストの除外や検出能力の低下を高速化の成果にしない
                - full test 1 回の時間短縮と、検査の実行回数を減らしたことによる作業全体の時間短縮を混同しない
                """,
            ),
            SDHeader(
                "変更後の検証",
                """
                - spec を変更したら、要求への適合と、関連する仕様・参照・実装・テストとの整合性を確認する。仕様だけを変更する場合も、実装やテストの修正が不要なことを確かめる
                - 対象 repository が定める品質検証を、残す差分全体の最後の変更後に、この agent call 内で実施する
                - full test を含む完了ゲートが要求される変更では、その全体を終える。focused test だけで済ませたり、後続の作業へ全体検証を先送りしたりしない
                - 検証の未実行・途中・失敗を成功として扱わない。中断を通知された場合は、新しい作業・検査を開始せず、実行中の作業を停止する
                - 追加検証の指示がなくても必要な通常検証を省かない。cmoc 自身の開発で Real Codex CLI を使う test は、その実行をユーザーが明示的に指示した場合に限る。この改善作業の依頼だけを実行指示として扱わない
                """,
            ),
            SDHeader(
                "Structured Output の決定論的事後条件",
                """
                - この呼び出しの開始時点と出力時点を比較し、差分が残る spec と realization のファイルのパスを schema の表記に従って確認する
                - 作業の完了状態にかかわらず、`changed_paths` の集合を両区分の実際の変更パスの和集合と過不足なく一致させる
                """,
            ),
            SDHeader(
                "作業上の注意点",
                """
                - commit 差分、変更 commit の列、変更要約は入力として与えられていない。最近の差分を推測して作業範囲を狭めてはいけない
                - git add と git commit は実行禁止
                """,
            ),
        ],
        additional_placeholders={
            "target-path": target,
        },
        include_cmoc_basic_instruction=True,
        include_document_reading_policy=True,
        include_reference_policy=True,
        include_document_reference_policy=True,
        include_reference_integrity_policy=True,
        include_spec_policy=True,
        include_realization_policy=True,
        include_routing_policy=True,
        include_realization_feedback_criteria=True,
        enable_feedback_reporting=True,
    )
    return AgentCallParameter(
        agent_call_kind="development_edit",
        file_access_mode=FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        prompt=render_sd_node_as_markdown(*prompt),
        structured_output_schema_path=Path(__file__).with_suffix(".json"),
        agent_call_cwd=path_context.agent_call_cwd,
    )
