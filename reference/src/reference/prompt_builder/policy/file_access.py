"""FileAccessMode に応じたファイルアクセス制限規定文面の構築定義。"""

# cmoc
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDHeader, SDPolicy
from reference.prompt_builder.basic import PlaceholderMap
from reference.request_builder.basic import FileAccessMode


def build_file_access_policy(
    mode: FileAccessMode,
    path_context: AgentCallPathContext,
) -> tuple[PlaceholderMap, SDHeader] | None:
    """エージェントに伝えるファイルアクセス制限規定の文面を構築する。

    Returns:
        共通 file access policy の placeholder 定義と文面。
        `None` は、有効な mode に共通 file access policy が存在しないことだけを表す。

    NOTE
        意味仕様は `{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の
        「ファイルアクセス制限」を参照。
        sandbox の設定は non-goal である。
    """
    # mode 別の禁止事項
    match mode:
        case FileAccessMode.READONLY:
            # NOTE
            #   リポジトリ全体の **cmoc 上の論理的な意味での** 読み取り専用
            #   `cmoc_basic_instruction` で定義されている各編集対象を読み取り専用にする
            #   一時作業領域は共通規定に従って利用できる
            #   調査系タスク、cmoc が書き込みを代行するケースで使われる想定
            mode_prohibit = [
                "decision, reference, spec, realization は書き込み禁止",
            ]
        case FileAccessMode.REPO_WRITE:
            # NOTE
            #   リポジトリ書き込み可能
            #   git merge の衝突解決時に使われる想定
            mode_prohibit = [
                # decision, reference, spec, realization (つまり全部) が読み書き許可
            ]
        case FileAccessMode.DECISION_PLAN:
            # NOTE
            #   `cmoc decision plan` 専用
            mode_prohibit = [
                "decision, reference, spec は書き込み禁止",
                "realization は読み書き禁止",
            ]
        case FileAccessMode.DECISION_WRITE:
            # decision の形式検証・修正ステップだけで使う。
            mode_prohibit = [
                # decision は読み書き許可
                "reference, spec, realization は読み書き禁止",
            ]
        case FileAccessMode.SPEC_WRITE:
            # NOTE
            #   spec に対する編集操作用
            #   `cmoc decision apply` (to spec) で使う想定
            mode_prohibit = [
                "decision, reference は書き込み禁止",
                # spec は読み書き許可
                "realization は読み書き禁止",
            ]
        case FileAccessMode.REALIZATION_WRITE:
            # NOTE
            #   realization に対する編集操作用
            #   `cmoc decision apply` (to realization) で使う想定
            mode_prohibit = [
                "decision, reference, spec は書き込み禁止",
                # realization は読み書き許可
            ]
        case FileAccessMode.SPEC_AND_REALIZATION_WRITE:
            # NOTE
            #   spec, realization に対する編集操作用
            #   feedback issue に基づく自動修正で使う想定
            mode_prohibit = [
                "decision, reference, は書き込み禁止",
                # spec, realization は読み書き許可
            ]

        case FileAccessMode.NO_POLICY:
            # NOTE
            #   NO_POLICY は有効な mode であり、
            #   共通 file access policy が空であることが正しい。
            return None
        case _:
            raise ValueError(f"Invalid mode (mode={mode})")
    # 規定全体を構築して返す
    return (
        path_context.root_placeholder_definitions(),
        SDHeader(
            f"file access policy ({mode.value})",
            SDPolicy(
                what_is_this="このセッションでのファイルの読み書きに、以下の規定を適用する",
                require=(
                    "ツールや他のエージェントに作業を依頼する場合も、この policy に従うこと",
                    # NOTE
                    #   読み取り禁止区分 (e.g. `SPEC_WRITE`` なら realization は読み取り禁止) が明示しているのは `{{work-root}}` の中だけなので、
                    #   `{{work-root}}` 外の経路を使えば読み取り禁止を迂回できてしまう。
                    #   迂回を防ぐために、`{{work-root}}` 外の経路も読み取り禁止にする。
                    "`{{work-root}}` と対応するリポジトリのファイルは、取得経路を問わず、「参照先のツリー上での区分」に従って読み取り可否を判定すること",
                ),
                prohibit=(
                    # NOTE
                    #   Codex の repo-write サンドボックスのアクセス制限をここで明言
                    #   一時ディレクトリ系の規則を exception に書くのは、制限の迂回に使えてしまうのでダメ
                    "`{{work-root}}`, `/tmp`, `$TMPDIR` いずれのツリー内でもない領域は書き込み禁止",
                    "`{{work-root}}/.git` ツリー内は書き込み禁止",
                    "Git metadata は配置先によらず変更禁止",
                    "`{{work-root}}/.agents` ツリー内は書き込み禁止",
                    "`{{work-root}}/.codex` ツリー内は書き込み禁止",
                    "`{{work-root}}/.cmoc` ツリー内は書き込み禁止",
                    "`AGENTS.md` は書き込み禁止",
                    # NOTE
                    #   memo は agent 不可視のユーザーワークスペースとするので読み書き禁止で固定
                    "`{{work-root}}/memo` は読み書き禁止",
                    "一時作業領域を禁止・制限事項の迂回に使ってはいけない",
                    # NOTE
                    #   モードごとのアクセス規則
                    *mode_prohibit,
                ),
                exception=(
                    # NOTE
                    #   cmoc が提供する MCP tool の読み書きは tool 側の権限で制御する。
                    #   第三者の tool による制限の迂回は cmoc の責任範囲外とする。
                    "MCP tool によるファイルの読み書きには、この policy を適用しない",
                    "Structured Output を受け取った外部ツールによるファイル書き込みは、この policy の書き込み制限の対象外とする",
                ),
                supplemental=(
                    "この policy は deny list で記述しており、禁止されていない読み書きは暗黙に許容される",
                ),
            ),
        ),
    )
