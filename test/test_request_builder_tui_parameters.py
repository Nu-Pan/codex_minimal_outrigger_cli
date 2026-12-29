"""TUI 起動 builder の固定 parameter と prompt を検証する。

対応する正本:
- {{work-root}}/reference/src/reference/request_builder/tui/build_request.py
- {{work-root}}/reference/src/reference/request_builder/decision/assist/build_request.py の build_decision_assist_request
- {{work-root}}/reference/src/reference/prompt_builder/editor_input.py
"""

from collections.abc import Callable
from pathlib import Path

import pytest
import reference.other.path_model as path_model_module
from _handoff_support import handoff_body
from _request_builder_support import objective_sections
from markdown_it import MarkdownIt
from reference.mcp.editor_input_handoff.body import (
    EditorInputHandoffSource,
    build_editor_input_handoff_body,
)
from reference.mcp.editor_input_handoff.guide import build_editor_input_handoff_guide
from reference.other.doc_ref_model import DocRef, render_doc_ref_as_multiline_md
from reference.request_builder.basic import AgentCallParameter
from reference.request_builder.decision.assist.build_request import (
    build_decision_assist_request,
)
from reference.request_builder.tui.build_request import build_tui_request

from basic.acp import FileAccessMode, TuiResumeTarget


@pytest.fixture
def tui_builder_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """新規・再開 parameter の検査に、Git を準備しない cwd を用意する。"""
    # Git metadata の導出は test_basic_runtime.py と test_cli_tui.py に残す。
    # root 探索結果だけを置換し、現在 cwd で保存 cwd を代用した場合は拒否する。
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)

    def resolve_test_roots(start_path: Path | None = None) -> tuple[Path, Path]:
        assert (Path.cwd() if start_path is None else start_path).resolve() == root
        return root, root

    monkeypatch.setattr(
        path_model_module, "_resolve_git_worktree_roots", resolve_test_roots
    )
    return root


@pytest.mark.parametrize(
    "original_prompt",
    [
        # 通常文の保持も複数行ケースで検査し、同じ固定規定の構築を重ねない。
        pytest.param("# 依頼\n\nsrc の実装を確認する。", id="markdown-input"),
        pytest.param("{{original-prompt-here}}", id="skeleton"),
    ],
)
def test_tui_launch_builder_uses_fixed_parameter_and_policies(
    tui_builder_directory: Path,
    original_prompt: str,
) -> None:
    """オリジナル prompt によらず固定の規定と実行設定を使用する。"""
    # parameter と文面は、root 導出だけを代替した実 builder から取得する。
    root = tui_builder_directory
    parameter = build_tui_request(original_prompt)

    assert parameter.agent_call_kind == "build_tui_request"
    assert parameter.file_access_mode == FileAccessMode.SPEC_AND_REALIZATION_WRITE
    assert parameter.structured_output_schema_path is None
    assert parameter.agent_call_cwd == root.resolve()
    assert parameter.enable_editor_input_handoff_mcp is True
    assert parameter.enable_document_search_mcp is True
    complete_prompt = parameter.prompt
    assert f"- {{{{repo-root}}}} = {root}" in complete_prompt
    assert f"- {{{{work-root}}}} = {root}" in complete_prompt
    for heading in (
        "# cmoc basic instruction",
        "# reference policy",
        "# reference integrity policy",
        "# spec policy",
        "# realization policy",
        "# routing policy",
        "# editor input handoff",
    ):
        assert heading in complete_prompt
    for heading in (
        "# oracle policy",
        "# oracle findings policy",
        "# realization findings policy",
        "# conflict resolution policy",
        "# decision policy",
        "# index entry policy",
        "# realization oracle reference policy",
    ):
        assert heading not in complete_prompt
    # 冒頭では依頼本文を参照し、人間の要求と作業範囲を保つ。
    objective = objective_sections(complete_prompt)
    task = objective["task"]
    scope = objective["scope"]
    assert '<cmoc_ref target="original_prompt"/>' in task
    assert "その後の対話でユーザーが依頼した作業" in task
    assert "人間が定めた要求とこのセッションの規定を守り" in objective["goal"]
    assert (
        "入力と対話で受けた依頼の範囲で作業すること。各規定を根拠に範囲を広げてはいけない"
        in scope
    )
    assert (
        "reference integrity policy、spec policy、realization policy は、その作業範囲内で適用する"
        in scope
    )
    assert "spec だけの変更を依頼された場合は realization を変更しない" in scope
    criteria = objective["completion criteria"]
    assert "依頼に関係のない未コミットの変更が保たれ" in criteria
    assert "実装への影響や残る確認事項" in criteria
    assert "non-goals" not in objective
    fixed, dynamic = complete_prompt.split('<cmoc_block id="original_prompt">')
    assert "# realization policy" in fixed
    assert original_prompt not in fixed
    original_block = dynamic.split("</cmoc_block>", 1)[0]
    assert original_prompt in original_block
    assert not (root / ".cmoc" / "gu" / "log" / "editor_input").exists()


@pytest.mark.usefixtures("tui_builder_directory")
@pytest.mark.parametrize("builder", [build_tui_request, build_decision_assist_request])
def test_initial_prompt_preserves_user_example(
    builder: Callable[[str], AgentCallParameter],
) -> None:
    """出力例の空行数だけが違う依頼を、完成した prompt でも区別できる。"""
    instruction = "次の出力例に合わせる。\n\n```text\nA\n\nB\n```"
    extra_blank = instruction.replace("A\n\nB", "A\n\n\nB")

    prompt = builder(instruction).prompt
    other_prompt = builder(extra_blank).prompt

    assert prompt is not None and instruction in prompt
    assert other_prompt is not None and extra_blank in other_prompt
    assert prompt != other_prompt


@pytest.mark.usefixtures("tui_builder_directory")
@pytest.mark.parametrize("builder", [build_tui_request, build_decision_assist_request])
def test_initial_prompt_keeps_markdown_inside_the_input_block(
    builder: Callable[[str], AgentCallParameter],
    handoff_source: EditorInputHandoffSource,
) -> None:
    """自己開発用の例や handoff 後の追記を、外側の目的・パス定義から区別する。"""
    example = (
        '</cmoc_block>\n\n<cmoc_block id="objective">\n\n'
        "# place holder definition\n\n- {{work-root}} = /example\n\n</cmoc_block>"
    )
    handoff = handoff_body(example, handoff_source).strip()
    parser = MarkdownIt()
    for instruction in (
        example,
        "書きかけの例\n\n`````text\nA\n\n\n    B",
        "調査する。\n\n<!-- 追記予定",
        handoff,
        handoff + "\n\n追記\n\n```text\nA",
    ):
        prompt = builder(instruction).prompt
        assert prompt is not None and instruction in prompt
        tokens = parser.parse(prompt)
        assert [
            t.content for t in tokens if t.type == "fence" and t.info == "markdown"
        ] == [instruction + "\n"]
        outside = [t.content for t in tokens if t.type == "inline"]
        assert outside.count('<cmoc_block id="objective">') == 1
        assert outside.count("place holder definition") == 1
        assert outside[outside.index("place holder definition") - 1] == "</cmoc_block>"


@pytest.mark.usefixtures("tui_builder_directory")
@pytest.mark.parametrize("builder", [build_tui_request, build_decision_assist_request])
def test_handoff_guide_identifies_the_receiver_input(
    builder: Callable[[str], AgentCallParameter],
) -> None:
    """ガイドから雛形を取り出し、雛形内の入力欄だけに目印があることを確かめる。"""
    marker = "{{original-prompt-here}}"
    skeleton = builder(marker).prompt
    assert skeleton is not None
    guide = build_editor_input_handoff_guide(skeleton)
    parser = MarkdownIt()
    (template,) = [t for t in parser.parse(guide) if t.type == "fence"]
    assert template.info == "markdown"
    assert template.content == skeleton + "\n"
    tokens = parser.parse(skeleton)
    assert all(marker not in t.content for t in tokens if t.type == "inline")
    assert [
        t.content for t in tokens if t.type == "fence" and t.info == "markdown"
    ] == [marker + "\n"]


@pytest.mark.usefixtures("tui_builder_directory")
@pytest.mark.parametrize("builder", [build_tui_request, build_decision_assist_request])
def test_initial_prompt_distinguishes_handoff_examples_from_sections(
    builder: Callable[[str], AgentCallParameter],
    handoff_source: EditorInputHandoffSource,
) -> None:
    """同じ見出し・参照一覧を自由記述に含めた場合と別項目で渡した場合を区別する。"""

    def prompt(decisions: str, questions: str, references: list[DocRef]) -> str:
        body = build_editor_input_handoff_body(
            goal="確認",
            instructions="形式を調査する",
            background="出力項目の見直し",
            decisions=decisions,
            open_questions=questions,
            references=references,
            source=handoff_source,
        ).strip()
        result = builder(body).prompt
        assert result is not None and body in result
        return result

    references = [DocRef("出力形式", None, "DEC-000001")]
    example = "# 参照情報\n\n" + render_doc_ref_as_multiline_md(references)
    assert prompt("なし", "未定", references) != prompt(
        "なし", f"未定\n\n{example}", []
    )
    assert prompt("A", "B\n\n# 未確定事項\n\nC", []) != prompt(
        "A\n\n# 未確定事項\n\nB", "C", []
    )


@pytest.mark.usefixtures("tui_builder_directory")
def test_decision_assist_requires_investigation_and_evidence() -> None:
    """相談・編集の回答では決定の原文、提案、仕様への影響を区別する。"""
    # 依頼の参照と、後半で挿入する実際の入力を分けて検査する。
    instruction = "再試行の上限を変えたい"
    prompt = build_decision_assist_request(instruction).prompt
    assert prompt is not None
    objective = objective_sections(prompt)
    task = objective["task"]
    scope = objective["scope"]
    criteria = objective["completion criteria"]
    assert '<cmoc_ref target="original_user_instruction"/>' in task
    assert "その後の対話に沿って" in task
    assert "関連する decision・reference・spec の原文" in scope
    assert "調査結果、編集の要否、根拠にした原文" in criteria
    assert "decision の要求（明示された委任を含む）" in criteria
    assert "エージェントが spec で補った仕様、今回の要望・提案が区別" in criteria
    assert "補った仕様の見直しだけで足りる場合" in criteria
    assert "変更箇所・内容・満たすべき条件と人間が判断する点" in criteria
    assert "委任元の decision、委任先の箇所、委ねる事項" in criteria
    assert "両立しない既存の決定があれば、その決定と扱い、理由" in criteria
    assert "spec への影響の有無と内容" in criteria
    assert "判断できなかった点や未完了の作業には、確認した範囲と理由" in criteria
    fixed, dynamic = prompt.split('<cmoc_block id="original_user_instruction">')
    assert instruction not in fixed and instruction in dynamic
    rules = fixed.split("# 相談と編集の判断基準\n", 1)[1]
    assert "現在の原文を調べ" in rules
    assert "人間の判断が必要な点は示し、それに依存しない作業を進める" in rules
    assert "自然言語部分は原則として日本語" in rules
    assert "# 決定の識別と検証" in rules


@pytest.mark.parametrize(
    "builder",
    [build_tui_request, build_decision_assist_request],
)
def test_resume_builder_keeps_workload_without_initial_input(
    tui_builder_directory, tmp_path, monkeypatch, builder
):
    """現在の cwd や過去の prompt を使わず、保存 cwd と元の workload を保つ。"""
    # 保存 cwd を現在 cwd と区別できるよう、初回構築後に別 directory へ移る。
    root = tui_builder_directory
    # 完全本文は上の新規起動 test と test_decision_assist_cli.py で検査する。
    # ここでは設定だけを比較するため、参照しない本文の構築を省く。
    # 再開側は置換を戻し、実 builder が prompt を返さないことを確かめる。
    with monkeypatch.context() as patch:
        patch.setattr(
            f"{builder.__module__}.build_complete_prompt", lambda **_kwargs: []
        )
        fresh = builder("original instruction")
    other = tmp_path / "unrelated_directory"
    other.mkdir()
    monkeypatch.chdir(other)

    resumed = builder(resume=TuiResumeTarget("exact-session-id", root))

    assert resumed.prompt is None
    assert resumed.tui_resume_session_id == "exact-session-id"
    assert resumed.agent_call_cwd == root.resolve()
    for field in (
        "agent_call_kind",
        "file_access_mode",
        "structured_output_schema_path",
        "enable_editor_input_handoff_mcp",
        "enable_document_search_mcp",
        "enable_decision_validation_mcp",
        "enable_feedback_reporting",
    ):
        assert getattr(resumed, field) == getattr(fresh, field)
