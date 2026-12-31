"""検索と現在原文の確認による routing 規定文面の構築定義。"""

from reference.mcp.document_search import (
    SEARCH_MCP_SERVER,
    SEARCH_TOOL_NAME,
)
from reference.other.struct_doc import SDHeader, SDPolicy
from reference.prompt_builder.basic import PlaceholderMap


def build_routing_policy(
    enable_document_search_mcp: bool,
) -> tuple[PlaceholderMap, SDHeader]:
    """文章ルーティングについての規定を構築する。

    Args:
        enable_document_search_mcp: そのセッションでベクトル検索 MCP tool が利用可能であるなら True

    Returns:
        文章ルーティングについての構造化された規定

    NOTE
        検索と原文の確認は [DEC-000012]、検索対象は [SPC-000149]、
        作業ごとに読み取れる範囲は [DEC-000006] を参照。
    """
    # 検索・原文確認・判断の規則を伝え、tool の機能概要と入出力の詳細は公開定義に委ねる。
    return (
        {},
        SDHeader(
            "routing policy",
            SDPolicy(
                what_is_this="必要な原文へ到達し、判断するための規定を以下に示す",
                require=(
                    (
                        f"decision, reference, spec に対する検索は、標準的なキーワード検索に加えて、MCP tool `{SEARCH_MCP_SERVER}.{SEARCH_TOOL_NAME}` によるベクトル検索も併用すること"
                        if enable_document_search_mcp
                        else "任意の方法で関係文章を検索すること"
                    ),
                    "検索の失敗と、検索に成功して候補が 0 件だった場合を区別すること",
                    "検索で候補が得られたら、読み取りを許された範囲で現在の原文を確認すること",
                    "commit 間の比較を求められた場合は、現在の検索では見つからない削除箇所も含め、各時点で読むことを許された原文を Git で確認すること",
                ),
                prohibit=(
                    "検索結果が 0 件だったことだけで、該当する要求が存在しない、または調査が完了したと判断してはいけない",
                    "候補の位置や類似度、検索結果の抜粋だけを判断の根拠にしてはいけない",
                ),
                exception=(
                    "何らかの理由で検索に失敗した場合は、任意の許可された手段で調査を続けて良い",
                ),
            ),
        ),
    )
