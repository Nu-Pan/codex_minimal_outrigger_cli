"""参照規定の独立した選択と、各 call への注入を検証する。

対応する正本:
- {{work-root}}/reference/src/reference/prompt_builder/complete_prompt.py
- {{work-root}}/reference/src/reference/prompt_builder/policy/reference.py
- {{work-root}}/reference/src/reference/prompt_builder/policy/spec.py
"""

import pytest
import reference.other.path_model as path_model_module
from _request_builder_support import objective_sections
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
from reference.request_builder.decision.apply.build_request import (
    build_decision_apply_realization_request,
    build_decision_apply_spec_request,
)
from reference.request_builder.decision.assist.build_request import (
    build_decision_assist_request,
)
from reference.request_builder.decision.format import build_decision_format_request
from reference.request_builder.feedback.report.normalize_issue import (
    build_feedback_issue_normalization_request,
)
from reference.request_builder.feedback.report.remediate_issue import (
    build_feedback_issue_remediation_request,
)
from reference.request_builder.realization.refactor.file_review_and_fix import (
    build_realization_refactor_request,
)
from reference.request_builder.tui.build_request import build_tui_request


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
    # 未指定時の既定値と明示的な選択を分ける。
    flags = {}
    if reference_policy is not None:
        flags["include_reference_policy"] = reference_policy
    prompt = build_complete_prompt(
        context="参照元を調査している。",
        task="参照先を示すこと",
        goal="参照先を一意に特定できること",
        file_access_mode=FileAccessMode.READONLY,
        path_context=AgentCallPathContext(agent_call_cwd=prompt_repository),
        include_cmoc_basic_instruction=cmoc_basic_instruction,
        **flags,
    )
    rendered = render_sd_node_as_markdown(*prompt)
    headings = [line for line in rendered.splitlines() if line.startswith("# ")]
    assert headings.count("# reference policy") == bool(reference_policy)
    assert headings.count("# cmoc basic instruction") == cmoc_basic_instruction
    assert not set(headings) & {
        "# reference integrity policy",
        "# spec policy",
        "# realization policy",
        "# routing policy",
        "# editor input handoff",
        "# feedback observation reporting",
    }
    assert "referenece format" not in rendered
    for requirement in (
        "何を指すかを短く説明し、その項目を一意に指す ID",
        "decision では `[DEC-XXXXXX]`、spec では `[SPC-XXXXXX]`",
        "ASCII 数字（0〜9）6 桁",
        "ファイルパスや URL に加えて、見出し名や関数名",
        "インラインコードやコードブロックの外",
    ):
        assert (requirement in rendered) == bool(reference_policy)


@pytest.mark.parametrize("builder", [build_decision_assist_request, build_tui_request])
def test_reference_policy_distinguishes_evidence_from_location_reports(
    prompt_repository, builder
):
    """対話中に追加された未採番の記述も、確認できた範囲で回答の根拠にできる。"""
    prompt = builder(
        "保存期間を 90 日にする案と追記した削除期限を照合してください。"
    ).prompt
    assert prompt is not None
    policy = prompt.split("# reference policy\n", 1)[1].split("</cmoc_block>", 1)[0]
    required, rest = policy.split("**禁止**\n", 1)
    prohibited, rest = rest.split("**例外**\n", 1)
    exceptions, limits = rest.split("**補足情報**\n", 1)

    assert "原文や参照先を一意に特定できない場合" in required
    assert "確認できた事実と判断できない点を区別" in required
    assert "読み取りを許されていない内容や、特定できない参照先を推測" in prohibited
    assert "ID が未付与・形式不正・重複" in exceptions
    assert "調査結果・提案・問題の報告に限り" in exceptions
    assert "実際に確認した原文をパスと見出しや該当記述などで一意に特定" in exceptions
    assert "ID を使えない理由を添えて根拠として示してよい" in exceptions
    assert "読み取り制限などで、上記の形式では問題の発生箇所" in exceptions
    assert "その箇所の報告に限り、確認できたパス・branch・競合状態" in exceptions
    assert "decision・spec 内に残す参照には、いずれの例外も適用しない" in limits
    assert "記述を根拠として参照する場合には、この例外を適用しない" not in prompt


@pytest.mark.parametrize("reference_integrity_policy", [False, True])
def test_reference_integrity_is_independent_of_editing_policies(
    prompt_repository, reference_integrity_policy
):
    """参照の確認基準と、形式・編集の規定は互いを自動で有効化しない。"""
    # 参照整合性と編集の規定を逆の設定で構築する。
    prompt = build_complete_prompt(
        context="見出しが変更された。",
        task="参照の整合性を確認すること",
        goal="影響を受ける参照が分かること",
        file_access_mode=FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        path_context=AgentCallPathContext(agent_call_cwd=prompt_repository),
        include_reference_integrity_policy=reference_integrity_policy,
        include_spec_policy=not reference_integrity_policy,
        include_realization_policy=not reference_integrity_policy,
    )
    rendered = render_sd_node_as_markdown(*prompt)
    assert (
        rendered.count("# reference integrity policy\n") == reference_integrity_policy
    )
    assert "# reference policy\n" not in rendered
    for heading in ("# spec policy", "# realization policy"):
        assert rendered.count(heading) == (not reference_integrity_policy)


def test_reference_integrity_preserves_intent_within_scope(prompt_repository):
    """見出しの編集に伴い、変更しない参照の意味も変わり得ることを扱う。"""
    prompt = build_tui_request("spec の見出しを整理すること").prompt
    assert prompt is not None
    state = prompt.split("# spec policy\n", 1)[1].split("\n# ", 1)[0]
    assert "見出しを改題するとき、見出し単位で項目を移動するとき" in state
    assert "既存の一意な ID を引き継ぐ" in state
    assert "realization を spec の根拠にしてはいけない" in state
    references = prompt.split("# reference integrity policy\n", 1)[1]
    references = references.split("\n# ", 1)[0]
    required, prohibited = references.split("**禁止**", 1)
    # 調査できるが編集できない参照元と、確認対象外の参照元を区別する。
    assert "調査範囲内で読み取りを許された参照元に限る" in required
    assert "編集できない参照元では、元の記述のまま意図した項目を指せる" in required
    assert (
        "対象外の参照元を確認済みと扱ったり、その確認を作業の完了条件にしたり"
        in prohibited
    )
    # 統合・分割・削除時に参照元を取り残さず、新規採番で参照切れの意味を変えない。
    assert "新設・変更・削除" in required
    assert "見出しと新旧の ID に関係するすべての参照を一体" in required
    assert "別ファイルの参照や表記を変えない参照" in required
    assert "何を指すようになるかを編集前に確認" in required
    assert "ID の重複や参照切れがあっても、参照先を推測で決めてはいけない" in prohibited
    assert "変更前の原文から既存の参照の意図を特定" in required
    assert "編集後もその意図を保つ" in required
    assert "参照先の変更や参照の削除" in required
    assert "その根拠と、必要な編集がすべて許されていることを確認" in required
    assert "新たに書いた参照も含め、編集後に残す各参照" in required
    assert "意図した項目を一意に指す" in required
    assert "参照の意図や整合性を確認できない場合" in required
    assert "必要な編集が許されていない場合" in required
    assert "その確認や編集に依存する変更を残さず、理由を報告" in required
    assert "ID の形式や一意性、参照先の存在だけで" in prohibited
    assert "調査・編集範囲を広げてはいけない" in prohibited


@pytest.mark.parametrize(
    ("build_request", "reference_policies", "decision_validation_enabled"),
    [
        pytest.param(
            lambda root: build_tui_request("task"),
            ("reference", "reference integrity"),
            False,
            id="tui",
        ),
        pytest.param(
            lambda root: build_decision_assist_request("task"),
            ("reference", "reference integrity"),
            True,
            id="decision-assist",
        ),
        pytest.param(
            lambda root: build_decision_format_request(root / "run"),
            (),
            True,
            id="decision-format",
        ),
        pytest.param(
            lambda root: build_decision_apply_spec_request(
                "before", "after", root / "run"
            ),
            ("reference", "reference integrity"),
            False,
            id="decision-apply-spec",
        ),
        pytest.param(
            lambda root: build_decision_apply_realization_request(
                "before", "after", root / "run"
            ),
            ("reference", "reference integrity"),
            False,
            id="decision-apply-realization",
        ),
        pytest.param(
            lambda root: build_realization_refactor_request(
                root / "run/src/example.py", root / "run"
            ),
            ("reference",),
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
            ("reference", "reference integrity"),
            False,
            id="merge-conflict",
        ),
        pytest.param(
            lambda root: build_primary_report_review_request(root / "report.md", root),
            ("reference",),
            False,
            id="primary-report-review",
        ),
        pytest.param(
            lambda root: build_feedback_issue_normalization_request(
                "{}", "[]", root / "run"
            ),
            ("reference",),
            False,
            id="feedback-normalize",
        ),
        pytest.param(
            lambda root: build_feedback_issue_remediation_request(root / "run"),
            ("reference", "reference integrity"),
            False,
            id="feedback-remediate",
        ),
        pytest.param(
            build_quota_availability_probe_request, (), False, id="quota-probe"
        ),
    ],
)
def test_request_builders_select_reference_policy_and_decision_validation(
    prompt_repository, build_request, reference_policies, decision_validation_enabled
):
    """作業ごとの依頼と規定を組み立て、選択した MCP と指示を一致させる。"""
    # 入力と作業先を渡した最終文面で、共通の構成と呼び出しごとの選択を確かめる。
    request = build_request(prompt_repository)
    objective_sections(request.prompt)
    _, rest = request.prompt.split('<cmoc_block id="fundamental_policy">')
    fundamental, after = rest.split("</cmoc_block>", 1)
    mode = request.file_access_mode.value
    assert fundamental.count(f"# file access policy ({mode})\n") == 1
    assert fundamental.count("# fundamental policy\n") == 1
    for heading, enabled in (
        ("reference policy", "reference" in reference_policies),
        ("editor input handoff", request.enable_editor_input_handoff_mcp),
        ("feedback observation reporting", request.enable_feedback_reporting),
    ):
        marker = f"# {heading}\n"
        assert request.prompt.count(marker) == fundamental.count(marker) == enabled
    uses_search = "cmoc_document_search.search" in fundamental
    assert uses_search == request.enable_document_search_mcp

    # 基礎規定の後に、作業で使う規定だけを決まった順で置く。
    edits_spec = request.file_access_mode in {
        FileAccessMode.SPEC_WRITE,
        FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        FileAccessMode.JOIN_CONFLICT_RESOLUTION,
    }
    edits_realization = request.file_access_mode in {
        FileAccessMode.REALIZATION_WRITE,
        FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        FileAccessMode.JOIN_CONFLICT_RESOLUTION,
    }
    policies = {
        "# reference integrity policy": "reference integrity" in reference_policies,
        "# spec policy": edits_spec,
        "# realization policy": edits_realization,
    }
    for heading, enabled in policies.items():
        assert request.prompt.count(f"{heading}\n") == enabled
    assert [line for line in after.splitlines() if line in policies] == [
        heading for heading, enabled in policies.items() if enabled
    ]
    assert "referenece format" not in request.prompt
    assert request.enable_decision_validation_mcp is decision_validation_enabled
