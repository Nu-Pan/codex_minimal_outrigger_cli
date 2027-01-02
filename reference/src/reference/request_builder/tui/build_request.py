"""四区分を横断して問題に対処する TUI の初回 exec・対話再開パラメータ。"""

# cmoc
from reference.mcp.decision_validation import (
    VALIDATION_MCP_SERVER,
    VALIDATION_TOOL_NAME,
)
from reference.other.path_model import AgentCallPathContext, resolve_repo_root
from reference.other.struct_doc import SDHeader, render_sd_node_as_markdown
from reference.prompt_builder.complete_prompt import build_complete_prompt
from reference.prompt_builder.editor_input import build_editor_input_block
from reference.request_builder.basic import (
    AgentCallParameter,
    FileAccessMode,
    TuiResumeTarget,
)


def build_tui_request(
    original_prompt: str | None = None,
    *,
    resume: TuiResumeTarget | None = None,
) -> AgentCallParameter:
    """初回 exec 用の新規入力か、検査済みの再開先の一方を受け取る。

    Args:
        original_prompt: ユーザーがエディタ入力した、AI Agent CLI/TUI に渡す
            オリジナルプロンプト。前後空白の strip は呼び出し側で完了している
            想定。handoff ガイドへ提示する完全プロンプトの skeleton を構築する場合は、
            `{{original-prompt-here}}` を渡す。再開時は指定しない。
        resume: 起動管理側が内部の自動移行または公開 `cmoc resume` の条件で
            検査した会話 ID と保存済み cwd。新規入力と同時には指定しない。

    Returns:
        同じ workload の制約を持つ、初回 exec または prompt 不在の対話再開の
        パラメータ。process の起動・移行制御は含まない。

    Raises:
        ValueError: 新規入力と再開先の両方、またはどちらも指定されていない。
    """
    # 新規起動と再開で作業先の決め方だけを切り替え、同じ権限を使う。
    if (original_prompt is None) == (resume is None):
        raise ValueError("specify exactly one of original_prompt and resume")
    path_context = (
        AgentCallPathContext.for_worktree_root(resolve_repo_root(), kind="main")
        if resume is None
        else AgentCallPathContext(agent_call_cwd=resume.agent_call_cwd)
    )
    file_access_mode = FileAccessMode.TUI_WRITE

    # 依頼本文と規定は初回だけ渡し、対話では同じ会話の続きを扱う。
    if original_prompt is not None:
        original_prompt_block = build_editor_input_block(
            block_id="original_prompt",
            title="オリジナルプロンプト",
            original_prompt=original_prompt,
        )
        validation_tool = f"{VALIDATION_MCP_SERVER}.{VALIDATION_TOOL_NAME}"
        complete_prompt = build_complete_prompt(
            context="通常の手順では解決しにくい問題を、決定・資料・仕様・実装を横断して調査し、同じ対話で修正できる。",
            task=f"""
            後半の「オリジナルプロンプト」{original_prompt_block.ref_tag} とその後の対話に沿って依頼に答えること。
            問題の解決を任されたら、区分やファイルの指定がなくても、必要な変更を自ら判断して修正・検証すること。
            """,
            goal="依頼した回答や修正が得られ、人間が対処の根拠、確認できた範囲と残る課題を把握できること。",
            scope="""
            - 共通の規定を理由に依頼の範囲を広げないこと。調査や提案だけの依頼、または編集を任されたと判断できない場合は変更しないこと
            - 変更対象を限定されたらその範囲を守ること。spec だけの変更なら spec だけを、実装だけの変更なら現行の spec に従って realization だけを編集すること
            - 関連するファイルの現在の保存内容を基に作業し、ステージ済み・未ステージ・未追跡の変更を保つこと。退避・巻き戻し・ステージ・commit は行わないこと
            """,
            completion_criteria="""
            - 調査結果と根拠を示し、提案、元からの変更、今回の編集を区別していること。委任に関わる変更では、委任元の decision、委任先の箇所、委ねた事項と変更の影響が分かること
            - 修正後は元の問題が解消したかを確かめ、検証結果と、見送った変更や未確認の点があればその理由を示すこと。spec だけの変更なら実装への影響と残る確認事項を示すこと
            """,
            file_access_mode=file_access_mode,
            path_context=path_context,
            static_sections=[
                SDHeader(
                    "要求の確認と区分をまたぐ修正",
                    """
                    - 修正を任され、人間が固定した要求の意図を保てるなら、必要に応じて decision や reference も修正すること。例えばコンパイルエラーの修正を任されたら、必要に応じて reference の定義と realization の呼び出し側を一緒に直し、再度コンパイルして確かめること
                    - 要求の変更を任された場合は、その範囲で必要な decision や委任先を更新し、依頼に含まれる仕様や実装にも反映すること。コンパイルやテストを通すためだけに要求を緩めてはいけない
                    - decision と委任先に食い違いがあれば、依頼と原文から人間の意図を特定でき、解消を任された範囲で両者を先に整合させること。どの要求を採るか人間の判断が必要なら、その点を確認し、判断に依存しない作業を進めること
                    - spec policy と realization policy は、こうして修正を反映した要求に適用すること。decision と委任先がなお両立しない場合は、その不整合に依存する仕様や実装の変更を見送り、理由を報告すること
                    """,
                ),
                SDHeader(
                    "決定の識別と検証",
                    f"""
                    - decision の見出しの先頭に decision 全体で一意な ID を付け、改題・移動では形式が正しい一意な既存 ID を保つこと
                    - decision を編集したら、最後の保存後に MCP tool `{validation_tool}` で decision 全体の形式を検証し、結果を示すこと。依頼外の違反は修正せず報告し、検証できなければ理由を示すこと
                    - 参照の意図や decision と spec の参照関係は、検証結果だけで判断せず原文で確認すること
                    """,
                ),
            ],
            dynamic_sections=[original_prompt_block],
            include_request_review_policy=True,
            include_cmoc_basic_instruction=True,
            include_document_reading_policy=True,
            include_reference_policy=True,
            include_document_reference_policy=True,
            include_reference_integrity_policy=True,
            include_spec_policy=True,
            include_realization_policy=True,
            include_routing_policy=True,
            include_editor_input_handoff_policy=True,
            include_realization_feedback_criteria=True,
            enable_feedback_reporting=True,
        )
        prompt = render_sd_node_as_markdown(*complete_prompt)
    else:
        prompt = None

    # 初回・対話・再開で、同じ作業先に対する検証と引き渡しを提供する。
    return AgentCallParameter(
        agent_call_kind=build_tui_request.__name__,
        file_access_mode=file_access_mode,
        prompt=prompt,
        structured_output_schema_path=None,
        agent_call_cwd=path_context.agent_call_cwd,
        enable_editor_input_handoff_mcp=True,
        enable_decision_validation_mcp=True,
        tui_resume_session_id=None if resume is None else resume.codex_session_id,
    )
