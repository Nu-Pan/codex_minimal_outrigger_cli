"""spec が満たすべき状態を定める agent 向け文面の構築定義。"""

from reference.other.struct_doc import SDHeader, SDPolicy
from reference.prompt_builder.basic import PlaceholderMap


def build_spec_policy() -> tuple[PlaceholderMap, SDHeader]:
    """spec が満たすべき規定を構築する

    NOTE
        cmoc basic instruction と重複しないように注意
    """
    return (
        {},
        SDHeader(
            "spec policy",
            SDPolicy(
                what_is_this="spec を編集するときは、次の基準で変更の要否を判断すること",
                require=(
                    "同じ項目の中でも、decision の要求とエージェントが spec で補った仕様を条件ごとに区別すること",
                    "既存の spec に書かれていることだけを維持の理由にせず、今回の目的に照らして変更の要否を判断すること",
                    "仕様を変更・廃止する理由とその影響を説明できるようにすること",
                    "整理や共通化の前後で原文を照合し、変更対象外の条件や例外を保つこと",
                    "decision の要求とその委任先が両立しない場合は、影響する変更を見送り、解決できない点を報告すること",
                ),
                allow=(
                    "decision の要求（reference に明示的に委ねた事項を含む）を満たす範囲で、エージェントが補った仕様を自分の判断で変更・廃止してよい。個別の変更指示は不要である",
                ),
                prohibit=(
                    "decision に同じ記述がないことや、参照元がないことだけを理由に仕様を削ってはいけない",
                    "今回の作業に関係のない仕様を変更してはいけない",
                ),
            ),
            SDPolicy(
                what_is_this="spec が満たすべき規定を以下に示す",
                require=(
                    # NOTE 参照システムを確実に機能させたい
                    r"spec の見出しの先頭には `\[SPC-\d{6}\]` の形式で ID を付与する事",
                    "ID は spec 全体で一意であること",
                    "見出しを改題するとき、見出し単位で項目を移動するときは、既存の一意な ID を引き継ぐこと",
                    # NOTE 実装差≒未定義を最大化して、spec の肥大化を抑制したい
                    "spec から、実装差を許容する・しないの境界が読み取れる事",
                    "実装差を許容する余地を最大限尊重する事",
                    # NOTE 参照を書かせて、関係情報の取りこぼしを予防したい
                    "併せて読む必要がある decision, reference, spec への参照を書く事",
                    # NOTE 用語を統一してキーワード検索の有効性を担保したい
                    "ある概念が複数個所で繰り返し登場する場合、リポジトリ全体で統一的な専用の用語を与える事",
                ),
                prohibit=(
                    # NOTE spec の肥大化を抑制したい
                    "仕様の隙間を埋めることだけを目的として spec を修正してはいけない",
                    "同じ意味の記述を複数箇所へ重複させてはいけない",
                    # NOTE 情報の逆流を防止したい
                    "realization を spec の根拠にしてはいけない",
                    "realization への参照を spec に書いてはいけない",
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
        ),
    )
