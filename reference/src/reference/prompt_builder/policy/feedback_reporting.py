"""feedback の報告と issue の処理に共通する判定基準、および報告手順。"""

# cmoc
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDHeader, SDPolicy
from reference.prompt_builder.basic import PlaceholderMap


def build_feedback_criteria(*, include_realization_criteria: bool) -> SDHeader:
    """観測時の作業に適用する判定基準を、報告手順と独立して構築する。

    Args:
        include_realization_criteria: 実装作業で仕様自体の問題を扱う条件も示すか。
            過去の観測を再確認する場合は、どの作業の報告にも対応できるよう含める。
    """
    # 観測元を問わず適用する条件。
    criteria = [
        """
        問題を発見した作業を「観測元」とする。
        観測時点で以下の条件をすべて満たす問題だけを報告対象とする。

        - 明確な問題であると断言できる具体的な根拠がある
        - 未解決であり、観測元に許された作業の範囲内では解決できない
        - 人間の要求どおりに働く制約への不満だけを根拠にしていない
        - 後続の自動修正または人間による対応で、以下のいずれかが可能である
            - 再発を防止する
            - 反復的な浪費を減らす
            - 外部挙動について人間の判断が欠かせない要求を明確にする
        """
    ]
    # 実装作業での報告と、その報告の再確認に同じ追加条件を使う。
    if include_realization_criteria:
        criteria.append(
            """
            realization の作業中に見つかった仕様自体の問題は、上の条件に加えて次のいずれかを満たす場合だけ報告対象とする。

            - decision の要求（委任された事項を含む）と現行の spec の間、またはそれぞれの内部に矛盾がある
            - decision の要求または現行の spec の条件を実現できない
            - 参照切れや委任先の欠落を原文で確認し、そのために従うべき条件を特定できない
            - 外部挙動について人間の判断が欠かせない具体的な理由がある
            """
        )
    # 裁量の範囲と人間の要求への違反は、すべての作業で区別する。
    return SDHeader(
        "問題の判定基準",
        *criteria,
        """
        外部から見える違いでも、要求の範囲で選べる仕様や実装、詳細の未指定、一般的な改善案だけでは報告対象にならない。
        現行の spec どおりに動いていても、spec 自体が人間の要求に反する問題は報告対象になり得る。
        """,
    )


def build_feedback_reporting_policy(
    path_context: AgentCallPathContext,
    *,
    include_realization_criteria: bool,
) -> tuple[PlaceholderMap, SDHeader]:
    """reporter を有効にする agent call の報告規定を構築する。

    Args:
        path_context: この呼び出しの作業先。
        include_realization_criteria: 観測元が実装作業を含み得るか。

    NOTE
        reporter の提供範囲は [SPC-000032]、報告対象となる問題は [DEC-000014] を参照。
        判定基準と報告手順の委任元は [DEC-000021]。
    """
    # 報告できる作業では判定基準と提出手順を一緒に伝える。
    return (
        {},
        SDHeader(
            "feedback observation reporting",
            build_feedback_criteria(
                include_realization_criteria=include_realization_criteria,
            ),
            SDHeader(
                "報告手順",
                SDPolicy(
                    what_is_this="このセッションの作業を観測元とする。",
                    require=(
                        "報告対象の問題を発見した時点で MCP tool `cmoc_feedback.submit_observation` を使って報告すること",
                        "参照切れや委任先の欠落を報告するときは、参照元、欠けた参照先、判断できない条件を示すこと。検索結果がないことや読み取り権限がないことだけで欠落と断定しないこと",
                        "報告後も可能な限り本来の作業を続けること",
                    ),
                    prohibit=(
                        "報告対象がなければ、feedback 用の出力や報告用の MCP tool の呼び出しを行ってはならない",
                        "報告の成否を根拠に本来の作業の中断・続行を判断してはならない",
                    ),
                    supplemental=(
                        "報告用の MCP tool を利用できない場合や報告を拒否された場合も、本来の作業の完了条件は変わらない",
                    ),
                ),
            ),
        ),
    )
