"""検索と原文の確認についての指示文を構築する。"""

from reference.other.struct_doc import SDHeader, SDPolicy
from reference.prompt_builder.basic import PlaceholderMap


def build_routing_policy() -> tuple[PlaceholderMap, SDHeader]:
    """関連する原文の探し方と検索結果の扱いを伝える。

    NOTE
        検索と原文の確認は [DEC-000012]、作業ごとに読み取れる範囲は [DEC-000006] を参照。
    """
    return (
        {},
        SDHeader(
            "routing policy",
            SDPolicy(
                what_is_this="必要な原文へ到達し、判断するための規定を以下に示す",
                require=(
                    "decision・reference・spec から関連箇所を探すときは、読み取りを許された範囲でキーワード検索などを使うこと",
                    "検索の失敗と、検索に成功して候補が 0 件だった場合を区別すること",
                    "検索で候補が得られたら、読み取りを許された範囲で現在の原文を確認すること",
                    "commit 間の比較を求められた場合は、現在の検索では見つからない削除箇所も含め、各時点で読むことを許された原文を Git で確認すること",
                ),
                prohibit=(
                    "検索結果が 0 件だったことだけで、該当する要求が存在しない、または調査が完了したと判断してはいけない",
                    "候補の位置や検索結果の抜粋だけを判断の根拠にしてはいけない",
                ),
                exception=(
                    "何らかの理由で検索に失敗した場合は、任意の許可された手段で調査を続けて良い",
                ),
            ),
        ),
    )
