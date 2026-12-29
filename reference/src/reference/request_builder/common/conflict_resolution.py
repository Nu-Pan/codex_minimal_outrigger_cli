"""join の競合解消に共通する prompt と起動パラメータの構築定義。"""

from pathlib import Path
from typing import Literal

from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import (
    SDHeader,
    SDPolicy,
    SDTagBlock,
    render_sd_node_as_markdown,
)
from reference.prompt_builder.complete_prompt import build_complete_prompt
from reference.request_builder.basic import AgentCallParameter, FileAccessMode


def build_merge_conflict_resolution_request(
    *,
    source_commit: str,
    target_commit: str,
    merge_worktree: Path,
    worktree_kind: Literal["linked", "any"],
) -> AgentCallParameter:
    """merge conflict を解決する agent call リクエストを作成する

    Args:
        source_commit: 解決対象の merge conflict の合流元コミット
        target_commit: 解決対象の merge conflict の合流先コミット
        merge_worktree: merge conflict が発生している worktree の root
        worktree_kind: run join では linked、session join では any

    NOTE
        branch の決定、Git 操作、結果の受理と復旧は呼び出し元が担当する。
    """
    # process cwd に依存せず、merge の作業場所から入力とアクセス境界をそろえる。
    path_context = AgentCallPathContext.for_worktree_root(
        merge_worktree, kind=worktree_kind
    )

    # 各項目を 1 行の文字列にし、行ごとに削除・コメントアウトできるようにする。
    # NOTE
    #   マージに関する規定はここでしか使わないので、
    #   あえて `build_complete_prompt` の引数に含めずに、
    #   ここで直書きしている。
    static_sections: list[SDHeader | SDTagBlock] = [
        SDHeader(
            "conflict resolution policy",
            SDPolicy(
                what_is_this="競合ごとに、次の手順で読み書きできる範囲を判定すること",
                require=(
                    "内容を読む前に、共通祖先と両 branch のパス・ファイル種別を進行中の競合状態と照合すること",
                    "rename・削除・Git による一時退避をたどり、競合を構成する各ファイルが存在したツリーごとに元のパスと区分を特定すること",
                    "現在のパスに対する制限に加え、元の区分による読み書きの制限も維持すること",
                    "競合を構成するすべてのファイルが、元の各ツリーでも編集先でも書き込みを許された spec または realization と確認できる場合に限り、その競合を編集対象とすること",
                    "decision, reference など編集できない対象を含む場合、または元のファイルとの対応や区分を確定できない場合は、競合全体を変更せず未解決のまま残すこと",
                    "ただし `{{work-root}}/.cmoc/gt/realization/refactor/state.json` だけの競合は別途処理されるため、編集せず、今回解決すべき競合から除くこと",
                    "付随編集と検証・テストで生じる読み書きにも同じ判定を適用すること",
                ),
                prohibit=(
                    "読み取りが許されていると確認できない内容を、作業ツリーや Git の履歴・index から取得してはいけない",
                ),
            ),
            SDPolicy(
                what_is_this="競合の解決と検証に関する規定を以下に示す",
                require=(
                    "両 branch の両立可能な変更を保持しながら、編集対象の競合を可能な限り多く解決すること",
                    "spec の編集で影響を受ける参照のうち、調査範囲内で読み取りを許されたものがマージ前の各 branch で何を指していたかを確認すること",
                    "確認対象のうち編集できない参照元も含め、両 branch の参照の意図を保てる解決方法だけを妥当とすること",
                    "編集対象の競合に妥当な解決方法が複数ある場合、両 branch の変更を踏まえ、あなたの裁量でそのうち 1 つを選択・反映すること",
                    "未解決のまま残す競合がある場合も、その解決方法に依存しない作業だけを可能な限り進め、部分成果を残すこと",
                    "可能な限り、検証・テストに合格する状態にすること",
                    "Git 操作は状態の参照に限り、index を更新せずに作業結果を未コミット差分として残すこと",
                ),
                prohibit=(
                    "統合で生じる ID の重複や参照切れに対して、ID の振り直し、片側の項目の一方的な破棄、推測による参照先の変更をしてはいけない",
                    "競合を解決する際の経緯を、マージ後のファイルに書き足してはいけない",
                    "各規定に違反する結果を解決済みとして扱ってはいけない",
                ),
                allow=(
                    "編集対象の範囲内なら、初期の競合一覧にないファイルも必要に応じて編集して良い",
                    "競合の解消に必要なら、両 branch の内容を踏まえて編集対象を書き直しても良い",
                    "許された操作と適用される規定の範囲内で解決不能な場合、未解消のままで良い",
                ),
                supplemental=(
                    "マージ結果に求める状態が realization policy と競合する場合も、独立した部分成果は残すこと。完了できなかった検証は範囲と理由を報告し、要求や仕様を緩めて解決済みと扱ってはいけない",
                ),
            ),
            SDPolicy(
                what_is_this="競合の解決状況の判定と報告に関する規定を以下に示す",
                require=(
                    "編集対象の競合は、内容と配置（削除を含む）を決めて作業ツリーに反映した時点で解決済みとし、staging 待ちは未解決に含めないこと",
                    "一方が変更し他方が削除したファイルは、編集せず残す場合も、両側の変更を確かめて残すか削除するかを明示的に判断すること",
                    "memo など読み取りの許可を確認できない対象については、確認できたパス・競合状態と未解決の理由だけを報告すること",
                ),
                prohibit=(
                    "競合マーカーの有無や Git の index の状態だけで解決の成否を判断してはいけない",
                    "確認できない内容を推測で補ってはいけない",
                ),
            ),
        )
    ]
    # 指示文、設定 key、編集範囲、MCP の有効化を両 join で共用する。
    file_access_mode = FileAccessMode.SPEC_AND_REALIZATION_WRITE
    prompt = build_complete_prompt(
        context="""
        この作業ツリーでは、`{{source_commit}}` を `{{target_commit}}` にマージする途中で競合が発生しています。
        仕様を記したファイルを spec、実装やテストなどを realization と呼びます。
        """,
        task="両 branch の変更を調べ、編集が許された競合を作業ツリー上で解消してください。未解決の競合があれば理由を報告してください。",
        goal="両 branch の両立可能な変更が保たれ、編集できる競合が可能な限り多く解決されていること。",
        scope="""
        - 競合解消とそれに伴う編集の対象は spec と realization に限る
        - 読み取りを許された範囲で、両 commit の共通祖先以降の変更と進行中の競合状態を基本的な根拠とすること
        - 競合の解決に必要な他の変更・ファイルも、同じ範囲で追加の根拠としてよい
        """,
        file_access_mode=file_access_mode,
        path_context=path_context,
        static_sections=static_sections,
        additional_placeholders={
            "source_commit": source_commit,
            "target_commit": target_commit,
        },
        include_cmoc_basic_instruction=True,
        include_reference_policy=True,
        include_reference_integrity_policy=True,
        include_spec_policy=True,
        include_realization_policy=True,
        include_routing_policy=True,
        enable_document_search_mcp=True,
        enable_feedback_reporting=True,
    )
    return AgentCallParameter(
        agent_call_kind=build_merge_conflict_resolution_request.__name__,
        file_access_mode=file_access_mode,
        prompt=render_sd_node_as_markdown(*prompt),
        structured_output_schema_path=Path(__file__).with_suffix(".json"),
        agent_call_cwd=path_context.agent_call_cwd,
        enable_document_search_mcp=True,
    )
