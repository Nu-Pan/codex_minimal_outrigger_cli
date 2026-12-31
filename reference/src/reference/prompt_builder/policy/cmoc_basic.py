"""cmoc の文書やファイルの役割と分類方法を説明する文面の構築定義。"""

# cmoc
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDHeader
from reference.prompt_builder.basic import PlaceholderMap


def build_cmoc_basic_policy(
    path_context: AgentCallPathContext,
) -> tuple[PlaceholderMap, SDHeader]:
    """内容を調べる前に、パスとファイル種別から読み書きの対象を判別できるようにする。"""
    # 形式修正でも必要な分類方法を、要求の解釈から切り離す。
    root_definitions = path_context.root_placeholder_definitions()
    return (
        {"work-root": root_definitions["work-root"]},
        SDHeader(
            "cmoc basic instruction",
            SDHeader(
                "分類の対象",
                """
                `{{work-root}}` 以下の通常ファイルから次を除く。

                - `{{work-root}}` 直下の `memo`、`.git`、`.agents`、`.codex`、`.cmoc` 自身とその配下
                - 配置を問わず、Git の管理情報と、ファイル名が `AGENTS.md` のもの
                - そのファイルを含む最も内側の Git working tree で、未追跡かつ無視されるもの

                直下の 5 パスと同名の下位パスは名前だけで除外しない。入れ子の `.git` は Git 管理情報と確認できた場合だけ除く。
                無視の判定は `git -C <owning-repository-root> check-ignore --quiet -- <repository-relative-path>` と同じ基準を使う。追跡済みなら無視パターンに一致しても除外しない。
                """,
            ),
            SDHeader(
                "四区分",
                """
                残ったファイルを `{{work-root}}` からの相対パスで分ける。`**/` は直下も含む。

                - decision（人間の要求・判断）　`decision/**/*.md`
                - reference（資料・コード）　`reference/` 配下
                - spec（要求を具体化した仕様）　`spec/**/*.md`
                - realization（実装・テスト・補助ファイル）　上記以外

                分類は読み書きの許可を意味しない。今回の作業範囲と file access policy に従うこと。
                """,
            ),
        ),
    )


def build_document_reading_policy() -> tuple[PlaceholderMap, SDHeader]:
    """文書の内容を調べるときに、要求の根拠と参照先を読み分ける基準を伝える。"""
    # 引用の書式や編集手順を使わない調査でも、原文と参照を解釈できるようにする。
    return (
        {},
        SDHeader(
            "文書の読み方",
            """
            - 要求の採否は人間が決める。reference は decision が対象箇所と委ねる事項を特定した範囲だけを要求として扱うこと
            - エージェントが補った条件は spec に書かれただけでは人間の決定にならない。realization は要求と現行の spec に従う。realization から要求を逆算しないこと
            - decision と spec は GitHub Flavored Markdown の見出し一つが一項目。見出し先頭の ID は decision が `[DEC-XXXXXX]`、spec が `[SPC-XXXXXX]`（XXXXXX は ASCII 数字 6 桁）。コードブロックやインラインコード内の表記は見出し・参照に数えない
            - 読み取りを許されていない内容や特定できない参照先は推測で補わず、確認した事実と判断できない点を区別すること
            """,
        ),
    )
