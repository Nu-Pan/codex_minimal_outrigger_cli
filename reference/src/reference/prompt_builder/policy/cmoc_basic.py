"""cmoc の文書やファイルの役割と分類方法を説明する文面の構築定義。"""

# cmoc
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDHeader
from reference.prompt_builder.basic import PlaceholderMap


def build_cmoc_basic_policy(
    path_context: AgentCallPathContext,
) -> tuple[PlaceholderMap, SDHeader]:
    """対象の worktree で四区分を判別するための共通文面を構築する。"""
    root_definitions = path_context.root_placeholder_definitions()
    return (
        {"work-root": root_definitions["work-root"]},
        SDHeader(
            "cmoc basic instruction",
            SDHeader(
                "分類の対象",
                """
                `{{work-root}}` 以下の通常ファイルから、次のものを除く。

                - `{{work-root}}/memo`（人間専用）、`{{work-root}}/.git`、`{{work-root}}/.agents`、`{{work-root}}/.codex`、`{{work-root}}/.cmoc` の各パス自身とその配下
                - 配置を問わず、Git の管理情報と、ファイル名が `AGENTS.md` のもの
                - そのファイルを含む最も内側の Git working tree で、未追跡かつ無視されるもの

                直下の 5 パスと同じ名前が下位に現れても、その名前だけでは除外しない。入れ子の `.git` は実際に Git の管理情報と確認できた場合だけ除く。
                無視の判定は `git -C <owning-repository-root> check-ignore --quiet -- <repository-relative-path>` と同じ基準を使う。追跡済みなら無視パターンに一致しても除外しない。
                """,
            ),
            SDHeader(
                "四区分と役割",
                """
                分類の対象に残ったファイルを次のように分ける。`**/` は途中にディレクトリがない場合も含む。

                - decision file（`{{work-root}}/decision/**/*.md`）には、人間が今後も守りたい要求や判断を書く。
                - reference file（`{{work-root}}/reference` 配下）は自由形式の資料やコードである。decision が対象箇所と委ねる事項を特定した範囲だけを要求として扱う。
                - spec file（`{{work-root}}/spec/**/*.md`）には、エージェントが要求を具体化した仕様を書く。エージェントが補った条件は、spec に書かれただけでは人間の決定にならない。
                - realization file（残りすべて）は、要求と現行の spec を満たす実装・テスト・補助ファイルである。実装の現状から人間の要求を逆算しない。

                decision・reference の編集をエージェントが担当する場合も、何を要求として採用するかは人間が決める。
                decision と spec は GitHub Flavored Markdown で記述し、見出し一つを一項目とする。
                各区分の説明は読み書きの許可を意味しない。今回の作業範囲と file access policy に従うこと。
                """,
            ),
        ),
    )
