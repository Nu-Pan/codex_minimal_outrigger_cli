"""参照規定の独立した選択と、各 call への注入を検証する。

対応する正本:
- {{work-root}}/reference/src/reference/prompt_builder/complete_prompt.py
- {{work-root}}/reference/src/reference/prompt_builder/policy/reference.py
"""

import pytest
import reference.other.path_model as path_model_module
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import render_sd_node_as_markdown
from reference.prompt_builder.complete_prompt import build_complete_prompt
from reference.request_builder.basic import FileAccessMode
from reference.request_builder.common.conflict_resolution import (
    build_merge_conflict_resolution_request,
)
from reference.request_builder.common.primary_report_review import (
    build_primary_report_review_request,
)
from reference.request_builder.common.quota_probe import (
    build_quota_availability_probe_request,
)
from reference.request_builder.decision.apply.launch_exec import (
    build_decision_apply_realization_request,
    build_decision_apply_spec_request,
)
from reference.request_builder.decision.format import build_decision_format_request
from reference.request_builder.decision.plan.launch_tui import (
    build_decision_plan_request,
)
from reference.request_builder.feedback.report.normalize_issue import (
    build_feedback_issue_normalization_request,
)
from reference.request_builder.feedback.report.remediate_issue import (
    build_feedback_issue_remediation_request,
)
from reference.request_builder.realization.refactor.file_review_and_fix import (
    build_realization_refactor_request,
)
from reference.request_builder.tui.launch_tui import build_tui_request


@pytest.fixture
def prompt_repository(tmp_path, monkeypatch):
    # Git root の探索だけを代替し、prompt の構築・描画は実物を使う。
    monkeypatch.chdir(tmp_path)
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setattr(
        path_model_module,
        "_resolve_git_worktree_roots",
        lambda start=None: (run if start == run else tmp_path, tmp_path),
    )
    return tmp_path


@pytest.mark.parametrize("cmoc_basic_instruction", [False, True])
@pytest.mark.parametrize("reference_policy", [None, False, True])
def test_reference_policy_is_selected_independently(
    prompt_repository, cmoc_basic_instruction, reference_policy
):
    """参照形式の注入は基本説明の有無に依存せず、未指定時には無効となる。"""
    flags = {} if reference_policy is None else {"reference_policy": reference_policy}
    prompt = build_complete_prompt(
        task="参照先を示すこと",
        file_access_mode=FileAccessMode.READONLY,
        path_context=AgentCallPathContext(agent_call_cwd=prompt_repository),
        cmoc_basic_instruction=cmoc_basic_instruction,
        **flags,
    )
    rendered = render_sd_node_as_markdown(*prompt)
    headings = [line for line in rendered.splitlines() if line.startswith("# ")]
    assert headings.count("# reference policy") == bool(reference_policy)
    assert headings.count("# cmoc basic instruction") == cmoc_basic_instruction
    assert not set(headings) & {
        "# spec policy",
        "# realization policy",
        "# routing policy",
        "# editor input handoff",
        "# feedback observation reporting",
    }
    assert "referenece format" not in rendered
    for requirement in (
        "decision への参照は「◯◯◯については [DEC-XXXXXX] を参照すること」",
        "spec への参照は「◯◯◯については [SPC-XXXXXX] を参照すること」",
        "その他の情報源への参照は「◯◯◯については `<major-location>` の `<minor-location>` を参照すること」",
        "「ファイルパス」「URL」などの、読むべきファイルのパス情報",
        "「見出し名」「参照先の記述の一部」",
        "詳細位置を特定出来る短いヒント",
        "ID の欠落・重複や読み取り制限",
        "問題の発生箇所を一意に示せない場合",
        "その箇所の報告に限り、確認できたパス・branch・競合状態",
        "記述を根拠として参照する場合には、この例外を適用しない",
    ):
        assert (requirement in rendered) == bool(reference_policy)


@pytest.mark.parametrize(
    ("build_request", "reference_enabled", "decision_validation_enabled"),
    [
        pytest.param(lambda root: build_tui_request("task"), True, False, id="tui"),
        pytest.param(
            lambda root: build_decision_plan_request("task"),
            True,
            False,
            id="decision-plan",
        ),
        pytest.param(
            lambda root: build_decision_format_request(root, command="plan"),
            False,
            True,
            id="decision-format",
        ),
        pytest.param(
            lambda root: build_decision_apply_spec_request(
                "before", "after", root / "run"
            ),
            True,
            False,
            id="decision-apply-spec",
        ),
        pytest.param(
            lambda root: build_decision_apply_realization_request(
                "before", "after", root / "run"
            ),
            True,
            False,
            id="decision-apply-realization",
        ),
        pytest.param(
            lambda root: build_realization_refactor_request(
                root / "run/src/example.py", root / "run"
            ),
            True,
            False,
            id="realization-refactor",
        ),
        pytest.param(
            lambda root: build_merge_conflict_resolution_request(
                source_commit="source",
                target_commit="target",
                merge_worktree=root,
                worktree_kind="any",
            ),
            True,
            False,
            id="merge-conflict",
        ),
        pytest.param(
            lambda root: build_primary_report_review_request(root / "report.md", root),
            True,
            False,
            id="primary-report-review",
        ),
        pytest.param(
            lambda root: build_feedback_issue_normalization_request(
                "{}", "[]", root / "run"
            ),
            True,
            False,
            id="feedback-normalize",
        ),
        pytest.param(
            lambda root: build_feedback_issue_remediation_request("{}", root / "run"),
            True,
            False,
            id="feedback-remediate",
        ),
        pytest.param(
            build_quota_availability_probe_request, False, False, id="quota-probe"
        ),
    ],
)
def test_request_builders_select_reference_policy_and_decision_validation(
    prompt_repository, build_request, reference_enabled, decision_validation_enabled
):
    """参照規定を重複なく選択し、decision 形式修正だけに検証 MCP を提供する。"""
    request = build_request(prompt_repository)
    assert request.prompt.count("# reference policy\n") == reference_enabled
    assert "referenece format" not in request.prompt
    assert request.enable_decision_validation_mcp is decision_validation_enabled
