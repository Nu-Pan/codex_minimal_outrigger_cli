"""両 join の統合対象と共通の競合解消 call の契約を検証する。

対応する正本:
- {{work-root}}/reference/src/reference/request_builder/common/conflict_resolution.py
- {{work-root}}/spec/app_spec/codex_common_rule.md
- {{work-root}}/spec/app_spec/merge_conflict_resolution.md
"""

from dataclasses import replace
from pathlib import Path

import pytest
import reference.other.path_model as path_model_module
from _codex_support import codex_arg_value, codex_override_config
from _request_builder_support import objective_sections, reference_schema_path
from reference.request_builder.basic import AgentCallParameter, FileAccessMode
from reference.request_builder.run.join.conflict_resolution import (
    build_run_join_conflict_resolution_request,
)
from reference.request_builder.session.join.conflict_resolution import (
    build_session_join_conflict_resolution_request,
)

from commons.runtime_codex_profile import build_codex_override_args
from config.cmoc_config import CmocConfig

SOURCE = "c" * 40
TARGET = "d" * 40


@pytest.fixture
def merge_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """process cwd と異なる merge worktree から context を構築させる。"""
    # 実 Git の root 解決は test_basic_runtime.py と session join 結合 test に残す。
    worktree = tmp_path / "merge"
    worktree.mkdir()

    def _resolve_worktree_roots(agent_call_cwd: Path) -> tuple[Path, Path]:
        assert agent_call_cwd == worktree.resolve()
        return worktree.resolve(), tmp_path.resolve()

    monkeypatch.setattr(
        path_model_module, "_resolve_git_worktree_roots", _resolve_worktree_roots
    )
    monkeypatch.chdir(tmp_path)
    return worktree


@pytest.fixture(params=["run", "session"])
def join_request(
    request: pytest.FixtureRequest, merge_worktree: Path
) -> AgentCallParameter:
    """各 join の公開 builder を通した完成プロンプトを検査する。"""
    build_request = (
        build_run_join_conflict_resolution_request
        if request.param == "run"
        else build_session_join_conflict_resolution_request
    )
    return build_request(TARGET, SOURCE, merge_worktree)


def _policy(prompt: str, title: str) -> str:
    heading = f"# {title} policy\n"
    assert prompt.count(heading) == 1
    return prompt.split(heading, 1)[1].split("\n# ", 1)[0]


def test_join_conflict_resolution_passes_inputs_and_shared_launch_parameters(
    merge_worktree: Path,
    join_request: AgentCallParameter,
) -> None:
    """コマンド別の引数を対応付け、共通の規定・編集範囲・設定を渡す。"""

    parameter = join_request
    assert parameter.prompt is not None
    assert parameter.agent_call_kind == "build_merge_conflict_resolution_request"
    assert parameter.file_access_mode == FileAccessMode.SPEC_AND_REALIZATION_WRITE
    assert parameter.structured_output_schema_path == reference_schema_path(
        "common", "conflict_resolution.json"
    )
    assert parameter.agent_call_cwd == merge_worktree.resolve()
    assert (
        f"- {{{{repo-root}}}} = {merge_worktree.parent.resolve()}" in parameter.prompt
    )
    assert f"- {{{{work-root}}}} = {merge_worktree.resolve()}" in parameter.prompt
    # commit は依頼から参照し、実際の値は末尾の定義にまとめる。
    fixed, definitions = parameter.prompt.split("# place holder definition\n")
    assert SOURCE not in fixed and TARGET not in fixed
    assert f"- {{{{source_commit}}}} = {SOURCE}" in definitions
    assert f"- {{{{target_commit}}}} = {TARGET}" in definitions
    objective = objective_sections(parameter.prompt)
    assert "`{{source_commit}}` を `{{target_commit}}` にマージ" in objective["context"]
    assert "編集が許された競合を作業ツリー上で解消" in objective["task"]
    assert "両 branch の両立可能な変更が保たれ" in objective["goal"]
    scope = objective["scope"]
    assert "競合解消とそれに伴う編集の対象は spec と realization に限る" in scope
    assert "共通祖先以降の変更" in scope
    assert "進行中の競合状態" in scope
    assert parameter.enable_document_search_mcp is True
    policy = _policy(parameter.prompt, "conflict resolution")
    assert "両 branch の両立可能な変更" in policy
    assert "初期の競合一覧にないファイル" in policy
    assert "解決不能な場合、未解消のままで良い" in policy
    assert "マージ結果に求める状態が realization policy と競合する場合" in policy
    assert "merge_resolution:" not in parameter.prompt
    assert "# routing policy" in parameter.prompt
    for heading in ("# spec policy", "# realization policy"):
        assert parameter.prompt.count(heading) == 1
    assert parameter.prompt.count("変更に必要な検証・テストを実行") == 1
    assert "# realization findings policy" not in parameter.prompt
    assert 'target="sealed_feedback_result"' not in parameter.prompt
    # source/target の対応は上で検査済み。argv の prompt 非依存性には
    # prompt の参照入力だけを変え、完全 prompt を再構築しない。
    changed_input_parameter = replace(
        parameter,
        prompt=parameter.prompt.replace(SOURCE, "e" * 40).replace(TARGET, "f" * 40),
    )
    config = CmocConfig()
    args = build_codex_override_args(parameter, config)
    changed_input_args = build_codex_override_args(changed_input_parameter, config)

    assert args == changed_input_args
    assert codex_arg_value(args, "--sandbox") == "workspace-write"
    assert all(SOURCE not in arg and TARGET not in arg for arg in args)
    parsed = codex_override_config(args)
    assert "permissions" not in parsed
    assert "default_permissions" not in parsed


def test_join_conflict_resolution_preserves_original_access_limits(
    join_request: AgentCallParameter,
) -> None:
    """退避先だけが編集可能に見える競合も、元の対象を含めて判断させる。"""
    prompt = join_request.prompt
    assert prompt is not None
    assert "decision, reference は書き込み禁止" in prompt
    assert "`{{work-root}}/memo` は読み書き禁止" in prompt
    assert "読み取りを許された範囲で現在の原文を確認" in _policy(prompt, "routing")
    policy = _policy(prompt, "conflict resolution")
    assert "内容を読む前に、共通祖先と両 branch" in policy
    assert "進行中の競合状態と照合" in policy
    assert "rename・削除・Git による一時退避" in policy
    assert "存在したツリーごとに元のパスと区分を特定" in policy
    assert "元の区分による読み書きの制限" in policy
    assert "すべてのファイルが、元の各ツリーでも編集先でも" in policy
    assert "書き込みを許された spec または realization と確認できる場合に限り" in policy
    assert "編集できない対象を含む場合" in policy
    assert "対応や区分を確定できない場合" in policy
    assert "競合全体を変更せず未解決のまま残す" in policy
    assert "付随編集と検証・テストで生じる読み書きにも同じ判定を適用" in policy
    assert "作業ツリーや Git の履歴・index から取得してはいけない" in policy


def test_join_preserves_reference_intent_from_both_branches(
    join_request: AgentCallParameter,
) -> None:
    """同じ ID が別の項目を指す場合も、編集できない参照元を考慮して選択させる。"""
    prompt = join_request.prompt
    assert prompt is not None
    assert "調査範囲内で読み取りを許された参照元に限る" in _policy(
        prompt, "reference integrity"
    )
    policy = _policy(prompt, "conflict resolution")
    assert "調査範囲内で読み取りを許されたものがマージ前の各 branch" in policy
    assert "マージ前の各 branch で何を指していたかを確認" in policy
    assert "編集できない参照元も含め、両 branch の参照の意図を保てる" in policy
    assert "解決方法だけを妥当とする" in policy
    assert "妥当な解決方法が複数ある場合" in policy
    assert "各規定に違反する結果を解決済みとして扱ってはいけない" in policy


def test_join_reports_unresolved_conflicts_within_read_limits(
    join_request: AgentCallParameter,
) -> None:
    """混在時の部分成果と、内容の未解決・staging 待ちの区別を確認する。"""
    prompt = join_request.prompt
    assert prompt is not None
    policy = _policy(prompt, "conflict resolution")
    assert "解決方法に依存しない作業だけを可能な限り進め、部分成果を残す" in policy
    assert "Git 操作は状態の参照に限り、index を更新せず" in policy
    assert "作業結果を未コミット差分として残す" in policy
    assert "内容と配置（削除を含む）を決めて作業ツリーに反映" in policy
    assert "staging 待ちは未解決に含めない" in policy
    assert "競合マーカーの有無や Git の index の状態だけで" in policy
    schema = join_request.structured_output_schema_path.read_text()
    assert "未解決の競合ごとに箇所と理由" in schema
    assert "読み取りを許され、実際に確認できた範囲で両案の違いと決めるべき点" in schema
    assert "memo など読み取りの許可を確認できない対象" in policy
    assert "確認できたパス・競合状態と未解決の理由だけ" in policy
    assert "確認できない内容を推測で補ってはいけない" in policy
    assert "問題の発生箇所" in _policy(prompt, "reference")


def test_join_builders_produce_the_same_request_for_the_same_merge(
    merge_worktree: Path,
) -> None:
    """コマンドの違いだけで、文面・起動設定・編集範囲を変えない。"""
    run = build_run_join_conflict_resolution_request("target", "source", merge_worktree)
    session = build_session_join_conflict_resolution_request(
        "target", "source", merge_worktree
    )

    assert run == session
    assert run.prompt is not None
    assert "sealed_feedback_result" not in run.prompt
    assert "封印済み結果を維持する統合" not in run.prompt
