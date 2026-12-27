"""`cmoc decision plan` の調査・編集プランの提案と対話再開用のリクエスト。"""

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


def build_decision_plan_request(
    user_instruction: str | None = None,
    *,
    resume: TuiResumeTarget | None = None,
) -> AgentCallParameter:
    """調査・編集プランの提案・対話を読み取り専用で行うリクエストを構築する。

    新規起動時は、`build_decision_format_request` で構築した別の call で
    形式検証に合格してから、ユーザー指示を渡して初回 exec を行う。
    TUI では提案の会話を再開する。

    Args:
        user_instruction:
            ユーザーがエディタから入力した指示。
            ユーザーの「ああしたい、こうしたい」が渡される。
            前後空白の strip は呼び出し側で完了している想定。
            handoff ガイドへ提示する完全プロンプトの skeleton を構築する場合は、
            `{{original-prompt-here}}` を渡す。再開時は指定しない。
            `resume` とは排他。
        resume:
            起動管理側が内部の自動移行または公開 `cmoc resume` の条件で検査した会話 ID と保存済み cwd。
            `user_instruction` とは排他。

    Returns:
        同じ workload の制約を持つ、初回 exec または prompt 不在の対話再開の
        パラメータ。process の起動・移行制御は含まない。

    Raises:
        ValueError: 新規入力と再開先の両方、またはどちらも指定されていない。
    """
    # 必要なパラメータを初期化
    # NOTE
    #   「新規セッション」「既存セッション再開」で必要な処理が異なる
    if (user_instruction is None) == (resume is None):
        raise ValueError("specify exactly one of user_instruction and resume")
    elif user_instruction is not None:
        original_user_instruction = build_editor_input_block(
            block_id="original_user_instruction",
            title="ユーザー指示",
            original_prompt=user_instruction,
        )
        path_context = AgentCallPathContext.for_worktree_root(
            resolve_repo_root(), kind="main"
        )
        complete_prompt = build_complete_prompt(
            task=f"""
            - {original_user_instruction.ref_tag} の要求に関係する事項を調査し、その結果に基づいて編集の要否を判断し、必要なら decision, reference の編集プランを提案すること
            """,
            scope="""
            - 関連する decision, reference, spec の現在の原文を調査の根拠とすること。対話中の要望や提案を決定済みの要求として扱わないこと
            - 目的の補足や指摘を受けたら、関連箇所を確認して編集の要否や提案を見直すこと
            - この対話では調査と提案にとどめること。decision, reference の編集プランの実行は人間の担当である
            """,
            completion_criteria="""
            - 調査結果と編集プランの自然言語部分は原則として日本語で回答すること。識別子、パス、コマンド、ログ原文、引用は元の表記を保ってよい
            - 調査結果と編集の要否を説明し、その根拠とした記述を回答から特定できること
            - decision の要求として確定している事項（reference に明示的に委ねた事項を含む）と、spec 上で補われている事項を区別していること
            - すでに要求と仕様に目的が表れていれば、該当箇所と、実装について別途確認が必要な点を示すこと。仕様から実装の現状や不具合の有無を断定しないこと
            - エージェントが補った仕様の見直しだけで目的を達成できる場合は、人間の編集が不要な理由と見直しの影響を示すこと。人間がその条件を今後も固定したい場合は decision への追加を提案すること
            - 判断できなかった点は、調査した範囲とともに示すこと
            - decision, reference の編集が必要な場合に限り、何をどこで変更するかと、変更後に満たすべき条件を人間が判断できる簡潔な案を示すこと
            - 編集プランを提案するときは、spec に見込まれる変更を示すこと。影響がないと判断した場合はその旨を示すこと
            - 既存の委任に基づいて reference の変更を spec に反映する場合、または既存の委任自体を変更する場合は、reference policy に従って委任元の decision と委任先の reference の該当箇所を示すこと
            - reference への委任を新規に追加する場合、追加・改定する decision の案と、reference のどの箇所に何を委ねるかを示すこと
            - decision の追加・改定が必要な場合、人間が判断するべき内容が編集プランに含まれていること
            - 編集プランと両立しない既存の decision がある場合は、reference policy に従ってその decision を特定し、推奨する扱いとその根拠を編集プランに示すこと
            """,
            non_goals="""
            - すべての詳細を網羅することや、既存の記述をそのまま維持すること
            - 実装の調査や、現行の要求・仕様どおりの動作を求めるだけの決定の重複追加
            """,
            file_access_mode=FileAccessMode.DECISION_PLAN,
            path_context=path_context,
            enable_document_search_mcp=True,
            aux_dynamic_prompt=[original_user_instruction],
            cmoc_basic_instruction=True,
            reference_policy=True,
            routing_policy=True,
            editor_input_handoff_policy=True,
            enable_feedback_reporting=True,
        )
        prompt = render_sd_node_as_markdown(*complete_prompt)
    elif resume is not None:
        path_context = AgentCallPathContext(agent_call_cwd=resume.agent_call_cwd)
        prompt = None
    else:
        raise RuntimeError("Unexpected control path")
    # 正常終了
    return AgentCallParameter(
        agent_call_kind=build_decision_plan_request.__name__,
        file_access_mode=FileAccessMode.DECISION_PLAN,
        prompt=prompt,
        structured_output_schema_path=None,
        agent_call_cwd=path_context.agent_call_cwd,
        enable_editor_input_handoff_mcp=True,
        enable_document_search_mcp=True,
        tui_resume_session_id=None if resume is None else resume.codex_session_id,
    )
