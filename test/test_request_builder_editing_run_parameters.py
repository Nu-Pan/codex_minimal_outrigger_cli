"""editing run workload の正本 builder と残る adapter を検証する。

対応する reference file:
- `{{work-root}}/reference/src/reference/request_builder/decision/format.py`
- `{{work-root}}/reference/src/reference/request_builder/decision/apply/launch_exec.py`
- `{{work-root}}/reference/src/reference/request_builder/realization/refactor/file_review_and_fix.py`
- `{{work-root}}/reference/src/reference/request_builder/realization/refactor/file_review_and_fix.json`
"""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import reference.other.path_model as path_model_module
from _request_builder_support import oracle_schema_path
from reference.mcp.decision_validation import (
    VALIDATION_MCP_SERVER,
    VALIDATION_TOOL_NAME,
)
from reference.request_builder.decision.apply.launch_exec import (
    build_decision_apply_realization_request,
    build_decision_apply_spec_request,
)
from reference.request_builder.decision.format import build_decision_format_request
from reference.request_builder.realization.refactor.file_review_and_fix import (
    build_realization_refactor_request as build_canonical_review_parameter,
)

from acp.builder.realization.refactor.fork.file_review_and_fix import (
    build_realization_refactor_request,
)
from basic.acp import AgentCallParameter, FileAccessMode


def _objective_section(prompt: str) -> str:
    """完全 prompt から caller 固有 objective block の本文を取り出す。"""
    return prompt.split('<cmoc_block id="objective">', 1)[1].split("</cmoc_block>", 1)[
        0
    ]


@pytest.fixture
def editing_run_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    """builder の cwd と root の受け渡しを、Git 探索結果だけ置換して検証する。"""
    # Git metadata の解決は test_basic_runtime.py と fork 統合 test に残す。
    root = tmp_path / "repo"
    run_worktree = tmp_path / "run"
    root.mkdir()
    run_worktree.mkdir()

    def _resolve_worktree_roots(agent_call_cwd: Path) -> tuple[Path, Path]:
        # process cwd ではなく、builder が指定した run cwd の探索を検査する。
        assert agent_call_cwd == run_worktree.resolve()
        return run_worktree.resolve(), root.resolve()

    monkeypatch.setattr(
        path_model_module, "_resolve_git_worktree_roots", _resolve_worktree_roots
    )
    monkeypatch.chdir(root)
    return root, run_worktree


def test_refactor_compatibility_builder_reexports_canonical_function() -> None:
    """互換 import 経路が prompt を加工せず正本 builder を再公開する。"""
    assert build_realization_refactor_request is build_canonical_review_parameter


def test_decision_format_builder_limits_access_and_preserves_decisions(
    editing_run_paths: tuple[Path, Path],
) -> None:
    """検証 MCP を提供し、完全 prompt に再検証と意味を保つ修正の条件がそろう。"""
    root, run_worktree = editing_run_paths
    parameter = build_decision_format_request(run_worktree)

    assert parameter.agent_call_kind == "build_decision_format_request"
    assert parameter.file_access_mode == FileAccessMode.DECISION_WRITE
    assert parameter.agent_call_cwd == run_worktree.resolve()
    assert parameter.structured_output_schema_path is None
    assert parameter.enable_document_search_mcp is False
    assert parameter.enable_editor_input_handoff_mcp is False
    assert parameter.enable_decision_validation_mcp is True
    assert parameter.enable_feedback_reporting is True
    assert parameter.tui_resume_session_id is None
    prompt = parameter.prompt
    assert prompt is not None
    assert f"- {{{{repo-root}}}} = {root.resolve()}" in prompt
    assert f"- {{{{work-root}}}} = {run_worktree.resolve()}" in prompt
    assert "# file access policy (decision_write)" in prompt
    assert "reference, spec, realization は読み書き禁止" in prompt
    assert "Git metadata は配置先によらず変更禁止" in prompt
    assert "`{{work-root}}/decision/**/*.md`" in prompt
    assert "# decision policy" in prompt
    assert "参照用 ID は decision 全体で一意" in prompt
    # 検証 MCP の引数と応答の形式は test_decision_validation_contract.py で検査する。
    objective = _objective_section(prompt)
    assert "decision file すべて" in objective
    assert f"`{VALIDATION_MCP_SERVER}.{VALIDATION_TOOL_NAME}`" in objective
    assert (
        "検証 MCP が指摘した形式違反と、それに関連する decision 内の参照に限定"
        in objective
    )
    assert "最後の修正後に検証 MCP を実行" in objective
    assert "`status` が `ok` かつ `problems` が空配列" in objective
    assert "変更が不要な場合も検証 MCP を実行" in objective
    assert "決定内容と意味" in objective
    assert "一意で形式が正しい既存 ID を保持" in objective
    assert "修正したファイルと ID" in objective
    assert (
        "決定内容や参照先を推測しなければ修正できない箇所は、そのまま残し" in objective
    )
    assert "場所と理由を未解消として報告" in objective
    assert "合格を確認できなかった場合は、作業が未完了" in objective
    assert "決定事項の追加・削除" in objective.split("# non-goals", 1)[1]
    assert "コマンドまたはスクリプトで機械的に検証" not in prompt
    for heading in (
        "# reference policy",
        "# spec policy",
        "# realization policy",
        "# routing policy",
        "# editor input handoff",
    ):
        assert heading not in prompt


@pytest.mark.parametrize(
    ("builder", "mode", "source", "target"),
    [
        (
            build_decision_apply_spec_request,
            FileAccessMode.SPEC_WRITE,
            "decision, reference",
            "spec",
        ),
        (
            build_decision_apply_realization_request,
            FileAccessMode.REALIZATION_WRITE,
            "decision, reference, spec",
            "realization",
        ),
    ],
)
def test_decision_apply_builder_passes_commit_references(
    editing_run_paths: tuple[Path, Path],
    builder: Callable[[str, str, Path], AgentCallParameter],
    mode: FileAccessMode,
    source: str,
    target: str,
) -> None:
    """形式修正後の各同期では decision を読み取り専用とし、差分の対象を示す。"""
    root, run_worktree = editing_run_paths
    parameter = builder("base-commit", "fork-commit", run_worktree)

    assert parameter.file_access_mode == mode
    assert parameter.enable_decision_validation_mcp is False
    assert f"{source} は書き込み禁止" in parameter.prompt
    assert ("realization は読み書き禁止" in parameter.prompt) == (target == "spec")
    assert "# decision policy" not in parameter.prompt
    assert parameter.structured_output_schema_path is None
    assert parameter.enable_document_search_mcp is True
    assert parameter.agent_call_cwd == run_worktree.resolve()
    assert f"- {{{{repo-root}}}} = {root.resolve()}" in parameter.prompt
    assert f"- {{{{work-root}}}} = {run_worktree.resolve()}" in parameter.prompt
    assert "base-commit" in parameter.prompt
    assert "fork-commit" in parameter.prompt
    assert "diff --git" not in parameter.prompt
    assert f"始点と終点の commit で、その時点の {source} に属する" in parameter.prompt
    assert "差分を取得できない場合は失敗として報告" in parameter.prompt
    objective = _objective_section(parameter.prompt)
    assert "# task" in objective
    assert f"{source} の変更を {target} に反映" in objective
    assert "# scope" in objective
    assert f"{target} すべてが修正対象" in objective
    assert "# completion criteria" in objective
    assert f"終点の {source} と作業結果の {target} との間に齟齬がない" in objective
    assert f"# {target} policy" in parameter.prompt
    assert "# oracle policy" not in parameter.prompt
    assert "# conflict resolution policy" not in parameter.prompt
    assert "# realization oracle reference policy" not in parameter.prompt
    assert "# routing policy" in parameter.prompt


def test_refactor_builders_use_canonical_structured_output_schemas(
    editing_run_paths: tuple[Path, Path],
) -> None:
    """refactor builder が canonical schema と要求された実行設定を使うことを確認する。"""
    root, run_worktree = editing_run_paths
    target_path = run_worktree / "README.md"
    review = build_realization_refactor_request(target_path, run_worktree)

    assert review.file_access_mode == FileAccessMode.REALIZATION_WRITE
    assert review.structured_output_schema_path is not None
    review_schema_path = oracle_schema_path(
        "realization", "refactor", "file_review_and_fix.json"
    )
    assert (
        review.structured_output_schema_path.resolve() == review_schema_path.resolve()
    )
    assert review.enable_document_search_mcp is True
    assert review.agent_call_cwd == run_worktree.resolve()
    assert f"- {{{{repo-root}}}} = {root.resolve()}" in review.prompt
    assert f"- {{{{work-root}}}} = {run_worktree.resolve()}" in review.prompt
    assert str(target_path.resolve()) in review.prompt
    assert "調査開始時点ですでに解消されている問題" in review.prompt
    assert "# Structured Output の決定論的事後条件" in review.prompt
    assert "全所見の `changed_paths` の和集合" in review.prompt
    assert (
        "`evidences[].path` は変更 path の申告または照合に使用しない" in review.prompt
    )
    review_objective = _objective_section(review.prompt)
    assert "# task" in review_objective
    assert "# scope" in review_objective
    assert "# completion criteria" in review_objective
    assert "この agent call 内で修正後の再調査と所定の検証を終えている" in (
        review_objective
    )
    assert "# realization oracle reference policy" not in review.prompt
    for heading in (
        "# oracle and realization basic",
        "# realization policy",
        "# realization findings policy",
        "# routing policy",
    ):
        assert heading in review.prompt
    assert "# oracle policy" not in review.prompt
    review_schema = json.loads(review.structured_output_schema_path.read_text())
    finding_schema = review_schema["properties"]["findings"]["items"]
    assert "changed_paths" in finding_schema["required"]
    assert finding_schema["properties"]["changed_paths"]["type"] == "array"
    assert "verification" in review_schema["required"]
    assert review_schema["properties"]["verification"]["properties"]["status"][
        "enum"
    ] == [
        "passed",
        "not_required",
        "failed",
        "incomplete",
    ]
    assert "テストと実装のムダ" in review_objective
    assert "必要な回帰検出能力" in review_objective
    assert "focused test だけで済ませたり" in review.prompt
    assert "Real Codex CLI を使う test" in review.prompt
