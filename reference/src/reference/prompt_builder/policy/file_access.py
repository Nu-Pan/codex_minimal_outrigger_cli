"""FileAccessMode に応じたファイルアクセス制限規定文面の構築定義。"""

# cmoc
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDHeader, SDPolicy
from reference.prompt_builder.basic import PlaceholderMap
from reference.request_builder.basic import FileAccessMode


def build_file_access_policy(
    mode: FileAccessMode,
    path_context: AgentCallPathContext,
) -> tuple[PlaceholderMap, SDHeader]:
    """エージェントに伝えるファイルアクセス制限規定の文面を構築する。

    Returns:
        共通制限と作業別の制限を含む文面と、その placeholder 定義。

    NOTE
        保護対象は [DEC-000010]、作業ごとの読み書きの上限は [DEC-000006]、
        例外の範囲は [SPC-000021]、MCP tool の読み書きは [DEC-000007] を参照。
        sandbox の設定は non-goal である。
    """
    # 共通制限のもとで、作業別の禁止事項と許容範囲を伝える。
    mode_allow: tuple[str, ...] = ()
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
        case FileAccessMode.DECISION_ASSIST:
            # 対話を通して同じ上限を保ち、実際の編集はその時点の依頼に限る。
            mode_prohibit = [
                "編集を依頼されたと判断できない場合は、形式修正を含め decision, reference, spec を変更してはいけない",
                "decision, reference は依頼された範囲を越えて編集してはいけない",
                "spec への書き込みは、参照関係の修正を依頼された範囲で decision・spec への参照先 ID と付随する短い説明を直す場合に限る。見出し先頭の項目 ID や仕様の内容を変更してはいけない",
                "realization は読み書き禁止",
            ]
        case FileAccessMode.TUI_WRITE:
            mode_prohibit = []
            mode_allow = (
                "上記の禁止事項を守り、依頼の範囲で decision・reference・spec・realization の四区分すべてを読み書きしてよい",
            )
        case FileAccessMode.DECISION_WRITE:
            # apply の形式検証・修正ステップだけで使う。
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
            #   refactor、feedback issue に基づく自動修正で使用する
            mode_prohibit = [
                "decision, reference は書き込み禁止",
                # spec, realization は読み書き許可
            ]
        case FileAccessMode.JOIN_CONFLICT_RESOLUTION:
            mode_prohibit = [
                "decision, reference は各 branch で確定済みの変更を統合するために必要な範囲を越えて編集してはいけない",
            ]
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
                    #   別の worktree や履歴でも該当時点の区分を使う。
                    "`{{work-root}}` と対応するリポジトリのファイルは、取得経路を問わず、「参照先のツリー上での区分」に従って読み取り可否を判定すること",
                    "削除も書き込みとして扱い、移動では移動元と移動先の両方で書き込みが許されていることを確認すること",
                ),
                prohibit=(
                    # NOTE
                    #   一時領域を保護対象や区分別の禁止より優先させない。
                    "`{{work-root}}`, `/tmp`, `$TMPDIR` いずれのツリー内でもない領域は書き込み禁止",
                    "`{{work-root}}/.git` ツリー内は書き込み禁止",
                    "Git metadata は配置先によらず変更禁止",
                    "`{{work-root}}/.agents` ツリー内は書き込み禁止",
                    "`{{work-root}}/.codex` ツリー内は書き込み禁止",
                    "`{{work-root}}/.cmoc` ツリー内は書き込み禁止",
                    "`AGENTS.md` は書き込み禁止",
                    # NOTE
                    #   memo は agent 不可視のユーザーワークスペースとするので読み書き禁止で固定
                    "`{{work-root}}/memo` は読み書き禁止（パス自身とその配下すべて）",
                    "一時作業領域を禁止・制限事項の迂回に使ってはいけない",
                    # NOTE
                    #   モードごとのアクセス規則
                    *mode_prohibit,
                ),
                allow=mode_allow,
                exception=(
                    # NOTE
                    #   cmoc が提供する MCP tool の読み書きは tool 側の権限で制御する。
                    #   第三者の tool による制限の迂回は cmoc の責任範囲外とする。
                    "MCP tool によるファイルの読み書きには、この policy を適用しない",
                    "Structured Output を受け取った外部ツールによるファイル書き込みは、この policy の書き込み制限の対象外とする",
                ),
                supplemental=(
                    "この policy で禁止されていない読み書きも、今回の作業の目的・範囲と各 tool の利用条件に従うこと",
                    "`/tmp` と `$TMPDIR` は一時作業に使えるが、その中でも保護対象や区分別の制限は変わらない",
                ),
            ),
        ),
    )
