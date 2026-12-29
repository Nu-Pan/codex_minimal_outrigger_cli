"""`cmoc decision assist` の相談・編集と対話再開用のリクエスト。"""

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


def build_decision_assist_request(
    user_instruction: str | None = None,
    *,
    resume: TuiResumeTarget | None = None,
) -> AgentCallParameter:
    """決定についての依頼を初回 exec に渡し、同じ権限で対話を続ける。

    Args:
        user_instruction:
            ユーザーがエディタから入力した相談内容や編集の依頼。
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
    # 新規入力と検査済みの再開先のどちらか一方を使う。
    if (user_instruction is None) == (resume is None):
        raise ValueError("specify exactly one of user_instruction and resume")
    path_context = (
        AgentCallPathContext.for_worktree_root(resolve_repo_root(), kind="main")
        if resume is None
        else AgentCallPathContext(agent_call_cwd=resume.agent_call_cwd)
    )
    file_access_mode = FileAccessMode.DECISION_ASSIST

    # 初回の依頼とその後の対話で、相談・編集の範囲を人間が指定する。
    if user_instruction is not None:
        original_user_instruction = build_editor_input_block(
            block_id="original_user_instruction",
            title="ユーザー指示",
            original_prompt=user_instruction,
        )
        validation_tool = f"{VALIDATION_MCP_SERVER}.{VALIDATION_TOOL_NAME}"
        complete_prompt = build_complete_prompt(
            context="""
            このリポジトリでは、人間が今後も守りたい要求を decision に記録します。
            要求の一部を reference 内の資料やコードに委ねることもあります。
            エージェントが要求を具体化した仕様を spec、実装やテストなどを realization と呼びます。
            """,
            task=f"""
            後半の「ユーザー指示」{original_user_instruction.ref_tag} とその後の対話に沿って、決定についての相談に答えてください。
            編集を任された場合は、依頼された範囲で変更を反映してください。
            """,
            goal="""
            - 相談では、人間が回答の根拠をたどり、何を決定として残すか判断できること
            - 編集を任された場合は、依頼の範囲で変更が反映され、人間がその内容を確認できること
            """,
            scope="""
            - 依頼に関連する decision・reference・spec の原文を判断の根拠とする。realization は調査しないこと
            - 相談や案の提示だけを求められた場合や、編集を委ねる意思が読み取れない場合は、調査・提案にとどめること
            - 最初からでも、相談の途中からでも、編集を依頼されたらその範囲で decision・reference の変更や参照の修正を行うこと。要否や方法も任された場合は、案の事前承認を一律に求めず、あなたの判断で進めること
            - 現行の要求・仕様どおりの動作を求めるだけの決定を重複して提案・追加しないこと
            - 現在の保存内容を基に、ステージ済み・未ステージ・未追跡の変更を保つこと。退避・巻き戻し・ステージ・commit は行わず、途中で止める場合も今回の編集を人間が確認できるように残すこと
            """,
            completion_criteria="""
            - 回答から調査結果、編集の要否、根拠にした原文が分かること。decision の要求（明示された委任を含む）、エージェントが spec で補った仕様、今回の要望・提案が区別されていること
            - 現行の要求と仕様にすでに目的が表れていれば、該当箇所と、実装について別途確認が必要な点が分かること。補った仕様の見直しだけで足りる場合は、その理由と影響が分かること
            - 変更の相談で decision・reference の編集が必要なら、変更箇所・内容・満たすべき条件と人間が判断する点を含む簡潔な案があること
            - 提案と実際の変更が区別され、spec への影響の有無と内容が分かること。両立しない既存の決定があれば、その決定と扱い、理由が示されていること
            - reference への委任の新設・変更や委任先の変更を扱う場合は、委任元の decision、委任先の箇所、委ねる事項を特定できること
            - 今回編集したファイルと該当する項目 ID が元からの変更と区別して報告されていること。判断できなかった点や未完了の作業には、確認した範囲と理由が添えられていること
            """,
            non_goals="""
            - すべての詳細を網羅することや、既存の記述をそのまま維持すること
            """,
            file_access_mode=file_access_mode,
            path_context=path_context,
            static_sections=[
                SDHeader(
                    "相談と編集の判断基準",
                    """
                    - 現在の原文を調べ、目的の補足や指摘を受けたら関連箇所を確認して判断を見直すこと。仕様から実装の現状や不具合の有無を断定しないこと
                    - 人間が今後も固定したい条件は、依頼に応じて decision への追加を提案または実行すること
                    - 決定同士の不整合は、依頼と原文から意図を特定できる範囲で解消すること。人間の判断が必要な点は示し、それに依存しない作業を進めること
                    - 自然言語部分は原則として日本語で回答すること。識別子、パス、コマンド、ログ原文、引用は元の表記を保ってよい
                    """,
                ),
                SDHeader(
                    "決定の識別と検証",
                    f"""
                    - decision の見出しに ID を付けるときは、decision 全体で一意な ID を先頭に置くこと。改題・移動では形式が正しく一意な既存 ID を保つこと
                    - decision を編集した場合は、最後の保存後に MCP tool `{validation_tool}` で decision 全体の形式を検証し、結果を示すこと。依頼外の違反は修正せず報告すること。検証できなければ理由を示すこと
                    - 参照の意図と DEC・SPC の参照関係は検証結果だけで判断せず、原文で確認すること
                    """,
                ),
            ],
            dynamic_sections=[original_user_instruction],
            include_cmoc_basic_instruction=True,
            include_reference_policy=True,
            include_reference_integrity_policy=True,
            include_routing_policy=True,
            include_editor_input_handoff_policy=True,
            enable_document_search_mcp=True,
            enable_feedback_reporting=True,
        )
        prompt = render_sd_node_as_markdown(*complete_prompt)
    else:
        # 自動移行と後日の再開では初期入力を再送しない。
        prompt = None

    # 初回と対話の各プロセスに同じ種類の MCP を提供する。
    return AgentCallParameter(
        agent_call_kind=build_decision_assist_request.__name__,
        file_access_mode=file_access_mode,
        prompt=prompt,
        structured_output_schema_path=None,
        agent_call_cwd=path_context.agent_call_cwd,
        enable_editor_input_handoff_mcp=True,
        enable_document_search_mcp=True,
        enable_decision_validation_mcp=True,
        tui_resume_session_id=None if resume is None else resume.codex_session_id,
    )
