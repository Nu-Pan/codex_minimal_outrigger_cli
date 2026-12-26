"""realization が満たすべき状態とその確認方法を定める agent 向け文面の構築定義。"""

from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDHeader, SDPolicy
from reference.prompt_builder.basic import PlaceholderMap


def build_realization_policy(
    path_context: AgentCallPathContext,
) -> tuple[PlaceholderMap, SDHeader]:
    """realization の状態、問題の判定、変更後の検証に関する規定を構築する。"""
    return (
        path_context.root_placeholder_definitions(),
        SDHeader(
            "realization policy",
            SDPolicy(
                what_is_this="realization が満たすべき状態を以下に示す",
                require=(
                    "realization が decision の要求と spec に整合していること。現行の spec でエージェントが補った条件も、変更・廃止されるまでは守ること",
                    "decision の要求が使用すべき実装を指定している場合は、その実装が使用されていること",
                    "decision が reference に委ねた定義や文言を realization で使用する場合は、委任先が唯一の変更元になっていること",
                    "委任先のコードは直接利用し、形式変換が必要な場合も委任先の定義から生成していること",
                    "realization に実行不能の原因となる不具合や明白な致命的バグがないこと",
                    "類似・重複する realization が複数存在する場合は、全体としてシンプルに整理されていること",
                    "対象リポジトリが realization に求める検証・テストに合格する状態であること",
                ),
                prohibit=(
                    "現在の decision の要求と spec に照らして不要な realization が存在してはいけない",
                    "将来必要になる可能性だけを根拠とした realization が存在してはいけない",
                    "decision が reference に委ねた定義や文言を、realization 側で独立して保守する形で複製してはいけない",
                ),
                allow=(
                    "decision の要求と spec のいずれにも明示されていない事項は、それらに反しない範囲で実装者の裁量により realization 上で補われていてよい",
                ),
            ),
            SDPolicy(
                what_is_this="仕様不適合と致命的な問題の判定基準を以下に示す",
                require=(
                    "decision と委任先が両立しない場合や、要求と spec の食い違いを作業範囲内で解消できない場合は、影響する変更を見送り、該当箇所と未完了の理由を報告すること",
                    "要求と現行の spec を満たす方法が複数あるときは、今回の目的に合う方法を選んで進めること。細部の指定がないことだけで、人間の判断待ちにしないこと",
                    "仕様不適合と判断する場合は、decision の具体的な要求または spec の規定と、それに明確に矛盾する realization の実際の挙動を特定すること",
                    "明示要求がなくても、realization 自体から実行不能や明白な致命的バグを確認できる場合は、原因箇所を特定し、致命的な問題として扱うこと",
                ),
                prohibit=(
                    "明示要求がないこと、妥当な実装方法が複数あること、好み、推測、一般的なベストプラクティスだけを根拠に、仕様不適合や致命的な問題と判断してはいけない",
                    "realization policy を根拠に調査・修正の範囲を広げてはいけない",
                ),
            ),
            SDPolicy(
                what_is_this="realization の変更後の検証と報告に関する規定を以下に示す",
                require=(
                    "realization を変更した場合は、対象リポジトリが定める手順を配置場所にかかわらず確認し、それに従って、変更に必要な検証・テストを実行し、合格を確認すること",
                    "検証手順を確認するときも、委任外の reference の記述だけを根拠に検証を追加・省略しないこと",
                    "realization の最終変更後に合格を確認できなかった検証・テストがあれば、その理由を報告すること",
                    "報告形式の指定がある場合はそれに従うこと",
                ),
            ),
        ),
    )
