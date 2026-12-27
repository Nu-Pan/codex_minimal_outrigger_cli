"""editing run workload の正本 builder と残る adapter を検証する。

対応する reference file:
- `{{work-root}}/reference/src/reference/prompt_builder/complete_prompt.py`
- `{{work-root}}/reference/src/reference/prompt_builder/policy/realization.py`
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
from _request_builder_support import reference_schema_path
from reference.mcp.decision_validation import (
    VALIDATION_MCP_SERVER,
    VALIDATION_TOOL_NAME,
)
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDHeader, SDPolicy, render_sd_node_as_markdown
from reference.prompt_builder.complete_prompt import build_complete_prompt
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


def test_realization_policy_includes_checks_without_selecting_repairs(
    editing_run_paths: tuple[Path, Path],
) -> None:
    """realization policy 直下に状態・判定・検証の三つの SDPolicy を並べる。"""
    _, run_worktree = editing_run_paths
    prompt = build_complete_prompt(
        task="realization の確認",
        file_access_mode=FileAccessMode.REALIZATION_WRITE,
        path_context=AgentCallPathContext(agent_call_cwd=run_worktree),
        realization_policy=True,
    )
    (header,) = [
        node
        for node in prompt
        if isinstance(node, SDHeader) and node.title == "realization policy"
    ]
    assert len(header.children) == 3
    assert all(isinstance(child, SDPolicy) for child in header.children)

    rendered = render_sd_node_as_markdown(*prompt)
    assert rendered.count("# realization policy\n") == 1
    assert "# realization checks policy" not in rendered
    policy = rendered.split("# realization policy\n", 1)[1].split("\n# ", 1)[0]
    assert "修正対象" not in policy
    state, checks = policy.split("仕様不適合と致命的な問題の判定", 1)
    checks, verification = checks.split("realization の変更後の検証と報告", 1)
    state_required, state_prohibited = state.split("**禁止**", 1)
    state_prohibited = state_prohibited.split("**許容**", 1)[0]
    assert "realization が満たすべき状態" in state
    assert "decision の要求と spec に整合していること" in state_required
    assert "実装を指定している場合は、その実装が使用されている" in state_required
    assert "decision が reference に委ねた定義や文言" in state_required
    assert "委任先が唯一の変更元" in state_required
    assert "委任先のコードは直接利用" in state_required
    assert "形式変換が必要な場合も委任先の定義から生成" in state_required
    assert "実行不能の原因となる不具合や明白な致命的バグがないこと" in state_required
    assert "検証・テストに合格する状態であること" in state_required
    assert "decision が reference に委ねた定義や文言" in state_prohibited
    assert "独立して保守する形で複製してはいけない" in state_prohibited
    for action in ("特定する", "判断する", "テストを実行", "報告する"):
        assert action not in state
    required, prohibited = checks.split("**禁止**", 1)
    assert "decision の具体的な要求または spec の規定" in required
    assert "明確に矛盾する realization の実際の挙動を特定" in required
    assert (
        "明示要求がなくても、realization 自体から実行不能や明白な致命的バグ" in required
    )
    assert "原因箇所を特定" in required
    assert "だけを根拠に、仕様不適合や致命的な問題と判断してはいけない" in prohibited
    assert "調査・修正の範囲を広げてはいけない" in prohibited
    assert "**必須**" in verification
    assert "realization を変更した場合は、対象リポジトリが定める手順" in verification
    assert "変更に必要な検証・テストを実行し、合格を確認すること" in verification
    assert "合格を確認できなかった検証・テストがあれば、その理由を報告" in verification
    assert "報告形式の指定がある場合はそれに従う" in verification


def test_decision_format_builder_limits_access_and_preserves_decisions(
    editing_run_paths: tuple[Path, Path],
) -> None:
    """検証 MCP を提供し、完全 prompt に再検証と意味を保つ修正の条件がそろう。"""
    root, run_worktree = editing_run_paths
    parameter = build_decision_format_request(run_worktree, command="apply")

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
    policy = prompt.split("# decision policy\n", 1)[1].split(
        '<cmoc_block id="objective">', 1
    )[0]
    assert "参照用 ID は decision 全体で一意" in policy
    assert "最初に検証 MCP で decision 全体を検証" in policy
    assert "形式違反が報告された場合に限り修正" in policy
    assert "作業開始時点の decision 全体を基準" in policy
    # 重複 ID の片方を振り直すだけで、本文を変えずに参照先を選べてしまう。
    assert "新旧の ID に関係する decision 内のすべての参照を一体" in policy
    assert "別ファイルの参照や表記を変更しない参照" in policy
    assert "何を指すようになるかを修正前に確認" in policy
    assert "修正後も同じ決定事項を指す" in policy
    # 新規採番でも、参照切れの ID を無関係な見出しに割り当ててはいけない。
    assert "ID の新規付与" in policy
    assert "重複や参照切れ" in policy
    assert (
        "修正前の decision だけで意図された参照先を一意に特定できる場合に限り" in policy
    )
    assert "決定内容や参照先の推測が必要" in policy
    assert "その判断に依存する変更をすべて見送り、独立して行える修正" in policy
    assert "検証 MCP の合格を、参照先を選ぶ根拠にしてはいけない" in policy
    # 検証 MCP の引数と応答の形式は test_decision_validation_contract.py で検査する。
    objective = _objective_section(prompt)
    assert "decision file すべて" in objective
    assert "ステージ済み・未ステージ・未追跡の変更を保つ" not in objective
    assert "決定内容と参照先を保ち" in objective.split("# scope", 1)[0]
    assert f"`{VALIDATION_MCP_SERVER}.{VALIDATION_TOOL_NAME}`" in objective
    assert (
        "検証 MCP が指摘した形式違反と、それに関連する decision 内の参照に限定"
        in objective
    )
    assert "最後の修正後に検証 MCP を実行" in objective
    assert "`status` が `ok` かつ `problems` が空配列" in objective
    assert "一部だけを修正した場合も" in objective
    assert "決定内容と意味" in objective
    assert "一意で形式が正しい既存 ID を保持" in objective
    assert "修正したファイルと ID" in objective
    assert "問題ごとに該当箇所（関係する見出しや参照を含む）" in objective
    assert "未解消の理由" in objective
    assert "検証結果を取得できない" in objective
    assert "合格を確認できなかった場合は、作業が未完了" in objective
    assert "決定事項の追加・削除" in objective.split("# non-goals", 1)[1]
    assert "コマンドまたはスクリプトで機械的に検証" not in prompt
    for heading in (
        "# reference policy",
        "# reference integrity policy",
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
    assert parameter.structured_output_schema_path == reference_schema_path(
        "decision", "apply", "launch_exec.json"
    )
    assert parameter.enable_document_search_mcp is True
    assert parameter.agent_call_cwd == run_worktree.resolve()
    assert f"- {{{{repo-root}}}} = {root.resolve()}" in parameter.prompt
    assert f"- {{{{work-root}}}} = {run_worktree.resolve()}" in parameter.prompt
    assert "base-commit" in parameter.prompt
    assert "fork-commit" in parameter.prompt
    assert "diff --git" not in parameter.prompt
    assert f"各時点の {source} に属する" in parameter.prompt
    assert "差分の取得に失敗した場合は作業を止める" in parameter.prompt
    objective = _objective_section(parameter.prompt)
    assert "# task" in objective
    assert f"{source} の変更を {target} に反映" in objective
    scope, criteria = objective.split("# scope", 1)[1].split("# completion criteria", 1)
    assert f"{target} すべてが修正対象" in scope
    # Git 差分を取る同期元と、影響を確認する参照元の範囲は異なる。
    assert parameter.prompt.count("# reference integrity policy\n") == 1
    for instruction in (
        "変更の影響を確認する参照元は、decision, reference, spec に限る",
        "realization 内の参照は対象外",
    ):
        assert (instruction in scope) == (target == "spec")
    assert ("変更の影響を確認する参照元は、realization に限る" in scope) == (
        target == "realization"
    )
    assert (
        f"終点の {source} のうち従うべき条件と作業結果の {target} との間に齟齬がない"
        in criteria
    )
    assert "追従対象の変更は始点と終点の commit で" in criteria
    assert "今回の編集は作業ツリーの編集前後で原文を照合" in criteria
    assert "差分に現れないファイルも含め、影響を受ける参照の整合性" in criteria
    assert "周辺への影響についても整合性が取れている" in criteria
    assert "指定区間の履歴" in criteria
    assert "委任先の本文に差分がなくても、委任の追加・変更・解除" in objective
    assert "現在の無視設定や検索結果で除外しない" in objective
    assert "区分をまたぐ移動は比較対象側の削除または追加" in objective
    assert "読み取り禁止の側の本文は取得しない" in objective
    assert (
        "未完了の場合は残った範囲と理由"
        in parameter.structured_output_schema_path.read_text()
    )
    assert f"# {target} policy" in parameter.prompt
    assert parameter.prompt.count("# realization policy\n") == (target == "realization")
    assert ("変更後の検証と報告" in parameter.prompt) == (target == "realization")
    assert "# 所見の判断基準" not in parameter.prompt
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
    review_schema_path = reference_schema_path(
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
    assert review.prompt.count("# realization policy\n") == 1
    criteria = review.prompt.split("# 所見の判断基準\n", 1)[1].split("\n# ", 1)[0]
    assert "調査開始時点ですでに解消されている問題は所見に含めない" in criteria
    assert "この agent call 内で修正して解消した問題は所見に含める" in criteria
    assert "# Structured Output の決定論的事後条件" in review.prompt
    assert "全所見の `changed_paths` の和集合" in review.prompt
    assert (
        "`evidences[].path` は変更 path の申告または照合に使用しない" in review.prompt
    )
    review_objective = _objective_section(review.prompt)
    assert "# task" in review_objective
    assert "仕様不適合と致命的な問題を調査・修正" in review_objective
    assert "これらの修正にはテスト実行時間の短縮を求めない" in review_objective
    assert "# scope" in review_objective
    assert "# completion criteria" in review_objective
    assert "修正対象となる問題も、根拠のある改善も見つからない場合" in review_objective
    assert "この agent call 内で修正後の再調査と所定の検証を終えている" in (
        review_objective
    )
    assert "# realization oracle reference policy" not in review.prompt
    assert "# realization findings policy" not in review.prompt
    assert "# cmoc basic instruction" in review.prompt
    assert "# routing policy" in review.prompt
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
