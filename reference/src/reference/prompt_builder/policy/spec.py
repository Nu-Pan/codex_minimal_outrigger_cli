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
                    "人間の要求と spec に食い違いがあれば、依頼と権限の範囲内で spec を要求に合わせること",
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
                    r"spec の見出しの先頭には `\[SPC-[0-9]{6}\]` の形式で ID を付けること",
                    "ID は spec 全体で一意であること",
                    "見出しを改題するとき、見出し単位で項目を移動するときは、形式が正しければ既存の一意な ID を引き継ぐこと",
                    "満たすべき条件と実装者の裁量に委ねる部分を区別し、実装を読まなくても条件が分かるように書くこと",
                    "必要な配置や操作を示すパス、コマンドと引数、保存形式、検証手順と合否の条件を明記し、表やコード例だけにある条件も確認すること",
                    "併せて読む必要がある decision, reference, spec への参照を書き、同じ概念には同じ用語を使うこと",
                ),
                prohibit=(
                    # NOTE spec の肥大化を抑制したい
                    "仕様の隙間を埋めることだけを目的として spec を修正してはいけない",
                    "同じ条件を複数箇所で独立に定義してはいけない",
                    "realization を spec の根拠にしてはいけない。既存の実装やテストの挙動から要求を逆算しないこと",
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
