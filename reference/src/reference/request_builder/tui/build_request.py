"""汎用 TUI の初回 exec・対話再開パラメータの構築定義。"""

# cmoc
from reference.other.path_model import AgentCallPathContext, resolve_repo_root
from reference.other.struct_doc import render_sd_node_as_markdown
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
    if (original_prompt is None) == (resume is None):
        raise ValueError("specify exactly one of original_prompt and resume")
    path_context = (
        AgentCallPathContext.for_worktree_root(resolve_repo_root(), kind="main")
        if resume is None
        else AgentCallPathContext(agent_call_cwd=resume.agent_call_cwd)
    )
    if original_prompt is not None:
        original_prompt_block = build_editor_input_block(
            block_id="original_prompt",
            title="オリジナルプロンプト",
            original_prompt=original_prompt,
        )
        complete_prompt = build_complete_prompt(
            context="この対話では、ユーザーが仕様（spec）や実装・テスト（realization）について個別に作業を依頼できる。",
            task=f"""
            後半の「オリジナルプロンプト」{original_prompt_block.ref_tag} とその後の対話でユーザーが依頼した作業を行うこと。
            """,
            goal="人間が定めた要求とこのセッションの規定を守り、ユーザーが求めた回答や成果物、変更が得られていること。",
            scope="""
            - 作業は入力と対話で依頼された範囲に限る。reference integrity policy、spec policy、realization policy などの規定を根拠に範囲を広げてはいけない
            - 依頼を decision の変更として扱わず、人間が固定した要求と両立しない部分は変更を見送ること
            - 実装だけを依頼された場合は現行の spec に従うこと。仕様の見直しを依頼された範囲でのみ、decision の要求を保って spec を編集してよい
            - spec だけの変更を依頼された場合は realization を変更しないこと
            """,
            completion_criteria="""
            - 依頼に関係のない未コミットの変更が保たれ、今回の作業で加えた変更と区別できること
            - 人間が固定した要求と両立しないために変更を見送った部分があれば、その理由が回答に示されていること
            - spec だけの変更を依頼された場合は、実装への影響や残る確認事項が報告されていること
            """,
            file_access_mode=FileAccessMode.SPEC_AND_REALIZATION_WRITE,
            path_context=path_context,
            dynamic_sections=[original_prompt_block],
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
            enable_document_search_mcp=True,
            enable_feedback_reporting=True,
        )
        prompt = render_sd_node_as_markdown(*complete_prompt)
    else:
        prompt = None
    return AgentCallParameter(
        agent_call_kind=build_tui_request.__name__,
        file_access_mode=FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        prompt=prompt,
        structured_output_schema_path=None,
        agent_call_cwd=path_context.agent_call_cwd,
        enable_editor_input_handoff_mcp=True,
        enable_document_search_mcp=True,
        tui_resume_session_id=None if resume is None else resume.codex_session_id,
    )
