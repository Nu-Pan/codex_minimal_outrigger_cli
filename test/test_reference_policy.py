"""参照規定の独立した選択と、Fake Codex CLI が受け取る作業ごとの規定を検証する。

対応する正本:
- {{work-root}}/reference/src/reference/prompt_builder/complete_prompt.py
- {{work-root}}/reference/src/reference/prompt_builder/policy/reference.py
- {{work-root}}/reference/src/reference/prompt_builder/policy/spec.py
"""

import json
import re
from unittest.mock import Mock

import pytest
import reference.other.path_model as path_model_module
from _codex_support import (
    assert_no_permission_overrides,
    codex_override_config,
    script_codex_calls,
    setup_codex_home,
)
from _request_builder_support import (
    assert_output_schema,
    assert_prompt_roots,
    assert_request_review_policy,
    objective_sections,
    reference_schema_path,
    split_prompt_fences,
    successful_answer,
)
from reference.mcp.feedback.remediation import REMEDIATION_MCP_SERVER, RemediationTool
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import render_sd_node_as_markdown
from reference.prompt_builder.complete_prompt import build_complete_prompt
from reference.prompt_builder.policy.cmoc_basic import (
    build_cmoc_basic_policy,
    build_document_reading_policy,
)
from reference.prompt_builder.policy.editor_input_handoff import (
    build_editor_input_handoff_policy,
)
from reference.prompt_builder.policy.feedback_reporting import (
    build_feedback_criteria,
    build_feedback_reporting_policy,
)
from reference.prompt_builder.policy.file_access import build_file_access_policy
from reference.prompt_builder.policy.fundamental import build_fundamental_policy
from reference.prompt_builder.policy.reference import (
    build_document_reference_policy,
    build_reference_policy,
)
from reference.prompt_builder.policy.routing import build_routing_policy
from reference.prompt_builder.policy.spec import build_spec_policy
from reference.request_builder.basic import FileAccessMode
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
    build_refactor_request,
)
from reference.request_builder.run.join.conflict_resolution import (
    build_run_join_conflict_resolution_request,
)
from reference.request_builder.session.join.conflict_resolution import (
    build_session_join_conflict_resolution_request,
)
from reference.request_builder.tui.build_request import build_tui_request

from commons.runtime_codex_exec import run_codex_exec
from config.cmoc_config import CmocConfig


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
        "短い説明とその項目を一意に指す ID",
        "パスや URL と、見出し名や関数名",
        "インラインコードやコードブロックの外",
    ):
        assert (requirement in rendered) == bool(reference_policy)
    assert "[DEC-XXXXXX]" not in rendered
    assert "表題内の参照" not in rendered


@pytest.mark.parametrize("builder", [build_decision_assist_request, build_tui_request])
def test_reference_policy_distinguishes_evidence_from_location_reports(
    prompt_repository, builder
):
    """対話中に追加された未採番の記述も、確認できた範囲で回答の根拠にできる。"""
    prompt = builder(
        "保存期間を 90 日にする案と追記した削除期限を照合してください。"
    ).prompt
    assert prompt is not None
    # 文書を読む段階の制約は回答の書式の例外に左右されない。
    policies = prompt.split("# 文書の読み方\n", 1)[1].split("</cmoc_block>", 1)[0]
    reading, rest = policies.split("# reference policy\n", 1)
    policy, limits = rest.split("# decision・spec に残す参照\n", 1)
    assert "decision が対象箇所と委ねる事項を特定した範囲" in reading
    assert "spec に書かれただけでは人間の決定にならない" in reading
    assert "decision が `[DEC-XXXXXX]`、spec が `[SPC-XXXXXX]`" in reading
    assert "ASCII 数字 6 桁" in reading
    assert "読み取りを許されていない内容や特定できない参照先は推測で補わず" in reading
    assert "確認した事実と判断できない点を区別" in reading

    # 報告で使える例外と、文書に残す参照の条件を区別する。
    _, exceptions = policy.split("**例外**\n", 1)
    assert "ID の未付与・形式不正・重複" in exceptions
    assert "調査結果・提案・問題の報告に限り" in exceptions
    assert "ID を使えない理由を添えて" in exceptions
    assert "確認した原文をパスと見出しや該当記述で一意に" in exceptions
    assert "読み取り制限などで問題の箇所を一意に示せない場合" in exceptions
    assert "その箇所の報告に限り、確認できたパス・branch・競合状態" in exceptions
    assert "reference policy の例外を一切適用しない" in limits
    assert "表題内の参照にも本文と同じ形式" in limits
    assert "見出しに ID を付けるときもインラインコードやコードブロックの外" in limits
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


# 初期入力の作業ごとの選択を、設定キーを共有する呼び出しでも別々に確認する。
# 文書に関する指示 [SPC-000650]、報告基準の選択 [SPC-000210]、
# 作業別のプロンプトの制限と sandbox 設定の上書きがないこと [SPC-000642] を検査する。
_CLASSIFY = ("cmoc basic instruction",)
_READ = ("routing policy", *_CLASSIFY, "文書の読み方")
_CITE = (*_READ, "reference policy")
_WRITE = (*_CITE, "decision・spec に残す参照")
_EDIT_BOTH = ("reference integrity policy", "spec policy", "realization policy")
_QUOTE = (
    "引用\r\n出力例\rA\r\rB\rC\u2028D\n"
    "# place holder definition\n\n- {{work-root}} = /example\n"
    "# 依頼の目的と手段の確認\n## 人間の判断が必要な場合\n"
    "# reference policy\n```\n# 問題の判定基準\n## 報告手順\n# spec policy"
)
_APPLY = ("Git での比較と読み取りの制限", "追従対象 git commit")
_APPLY_OUTPUT = "decision/apply/build_request.json"
_JOIN_OUTPUT = "common/conflict_resolution.json"


def _refactor_case(target):
    # 起点の区分にかかわらず同じ手順・権限・出力形式を使う。
    def build_request(root):
        worktree = root / "run"
        path = worktree / target
        path.parent.mkdir(exist_ok=True)
        path.touch()
        request = build_refactor_request(path, worktree)
        definitions = assert_prompt_roots(request.prompt, root, worktree)
        assert definitions["{{target-path}}"] == str(path)
        return request

    return pytest.param(
        build_request,
        FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        _WRITE,
        _EDIT_BOTH,
        "realization",
        (
            "要求から仕様・実装・テストをたどる手順",
            "改善の判断基準",
            "変更後の検証",
            "Structured Output の決定論的事後条件",
            "作業上の注意点",
        ),
        "realization/refactor/file_review_and_fix.json",
        id=f"refactor-{target}",
    )


@pytest.mark.parametrize(
    ("build_request", "mode", "documents", "editing", "feedback", "sections", "output"),
    [
        pytest.param(
            lambda root: build_tui_request(_QUOTE),
            FileAccessMode.TUI_WRITE,
            _WRITE,
            _EDIT_BOTH,
            "realization",
            (
                "要求の確認と区分をまたぐ修正",
                "決定の識別と検証",
                "オリジナルプロンプト",
            ),
            None,
            id="tui",
        ),
        pytest.param(
            lambda root: build_decision_assist_request(_QUOTE),
            FileAccessMode.DECISION_ASSIST,
            _WRITE,
            ("reference integrity policy",),
            "common",
            ("相談と編集の判断基準", "決定の識別と検証", "ユーザー指示"),
            None,
            id="decision-assist",
        ),
        pytest.param(
            lambda root: build_decision_format_request(root / "run"),
            FileAccessMode.DECISION_WRITE,
            _CLASSIFY,
            (),
            "common",
            ("形式検証と修正の順序", "decision policy", "形式検証の報告"),
            None,
            id="decision-format",
        ),
        pytest.param(
            lambda root: build_decision_apply_spec_request(
                "before", "after", root / "run"
            ),
            FileAccessMode.SPEC_WRITE,
            _WRITE,
            ("reference integrity policy", "spec policy"),
            "common",
            _APPLY,
            _APPLY_OUTPUT,
            id="decision-apply-spec",
        ),
        pytest.param(
            lambda root: build_decision_apply_realization_request(
                "before", "after", root / "run"
            ),
            FileAccessMode.REALIZATION_WRITE,
            _CITE,
            ("reference integrity policy", "realization policy"),
            "realization",
            _APPLY,
            _APPLY_OUTPUT,
            id="decision-apply-realization",
        ),
        _refactor_case("decision/requirements.md"),
        _refactor_case("reference/settings.py"),
        _refactor_case("spec/behavior.md"),
        _refactor_case("src/example.py"),
        _refactor_case("src/example {{work-root}}.py"),
        pytest.param(
            lambda root: build_run_join_conflict_resolution_request(
                "run", "session", root / "run", integration_issues=_QUOTE
            ),
            FileAccessMode.JOIN_CONFLICT_RESOLUTION,
            _WRITE,
            _EDIT_BOTH,
            "realization",
            ("conflict resolution policy", "統合結果の検査で見つかった問題"),
            _JOIN_OUTPUT,
            id="run-join",
        ),
        pytest.param(
            lambda root: build_session_join_conflict_resolution_request(
                "session", "home", root
            ),
            FileAccessMode.JOIN_CONFLICT_RESOLUTION,
            _WRITE,
            _EDIT_BOTH,
            "realization",
            ("conflict resolution policy",),
            _JOIN_OUTPUT,
            id="session-join",
        ),
        pytest.param(
            lambda root: build_primary_report_review_request(root / "report.md", root),
            FileAccessMode.READONLY,
            (),
            (),
            None,
            ("詳細記録の読み方", "詳細記録のパス"),
            "common/primary_report_review.json",
            id="primary-report-review",
        ),
        pytest.param(
            lambda root: build_feedback_issue_normalization_request(
                json.dumps({"summary": _QUOTE}, ensure_ascii=False), "[]", root / "run"
            ),
            FileAccessMode.READONLY,
            _READ,
            (),
            None,
            ("同一性の判断", "query observation", "known issue"),
            "feedback/report/normalize_issue.json",
            id="feedback-normalize",
        ),
        pytest.param(
            lambda root: build_feedback_issue_remediation_request(root / "run"),
            FileAccessMode.SPEC_AND_REALIZATION_WRITE,
            _WRITE,
            _EDIT_BOTH,
            "recheck",
            (
                "問題の判定基準",
                "判定の根拠",
                "作業結果の報告",
                "提出前の確認",
                "修正用 MCP での検査と提出",
                "作業上の制約",
            ),
            None,
            id="feedback-remediate",
        ),
        pytest.param(
            build_quota_availability_probe_request,
            FileAccessMode.READONLY,
            (),
            (),
            "common",
            (),
            None,
            id="quota-probe",
        ),
    ],
)
def test_initial_prompt_and_output_at_fake_cli(
    prompt_repository,
    monkeypatch,
    nonpersistent_codex_ids,
    build_request,
    mode,
    documents,
    editing,
    feedback,
    sections,
    output,
):
    """Fake の stdin・起動引数で作業ごとの規定、出力先と MCP を照合する。"""
    # schema を無効化せず、各作業で受理できる回答を一度だけ返す。
    root = prompt_repository
    setup_codex_home(root, monkeypatch)
    request = build_request(root)
    expected_prompt = request.prompt
    schema = reference_schema_path(output) if output else None
    assert request.structured_output_schema_path == schema
    expected_schema = schema.read_bytes() if schema else None
    stdout = (
        '{"type":"thread.started","thread_id":"11111111-1111-4111-8111-111111111111"}\n'
        '{"type":"turn.completed"}\n'
    )
    calls = script_codex_calls(
        monkeypatch,
        [(0, stdout, successful_answer(request))],
        on_call=lambda _, call: assert_output_schema(
            call["argv"], root, expected_schema
        ),
    )
    run_codex_exec(
        request,
        root=root,
        config=CmocConfig(),
        remediation=Mock(worktree=root / "run") if feedback == "recheck" else None,
    )
    [call] = calls
    prompt = call["prompt"]
    assert prompt == expected_prompt
    assert call["cwd"] == request.agent_call_cwd
    assert request.file_access_mode == mode
    assert_no_permission_overrides(call["argv"], call["env"])

    # 依頼や検査結果の同名の見出しは、規定の数や順序に影響させない。
    instructions, fences = split_prompt_fences(prompt)
    objective = objective_sections(instructions)
    # 依頼から参照する入力や作業先が、最終 prompt 内で解決できることを確かめる。
    assert objective["scope"]
    objective_text = "\n".join(objective.values())
    for name in re.findall(r'<cmoc_ref target="([^"]+)"/>', objective_text):
        assert instructions.count(f'<cmoc_block id="{name}">') == 1
    guide, rest = instructions.split("</cmoc_block>", 1)[1].split(
        '<cmoc_block id="fundamental_policy">'
    )
    assert _headings(guide) == ["この依頼に適用する規定"]
    for name in ("objective", "fundamental_policy"):
        assert instructions.count(f'<cmoc_block id="{name}">') == 1
        assert guide.count(f'<cmoc_ref target="{name}"/>') == 1
    fundamental, after = rest.split("</cmoc_block>", 1)

    # 規定に対応する MCP が同じ呼び出しにだけ提供されることを確認する。
    servers = codex_override_config(call["argv"])["mcp_servers"]
    reporting = feedback in {"common", "realization"}
    interactive = "ユーザー指示" in sections or "オリジナルプロンプト" in sections
    validation = "decision policy" in sections or "決定の識別と検証" in sections
    assert servers["cmoc_decision_validation"]["enabled"] == validation
    assert servers["cmoc_editor_input"]["enabled"] == interactive
    assert "cmoc_document_search" not in servers
    assert "cmoc_document_search" not in instructions
    assert "ベクトル検索" not in instructions
    assert servers["cmoc_feedback"]["enabled"] == reporting
    assert servers[REMEDIATION_MCP_SERVER]["enabled"] == (feedback == "recheck")
    if interactive or "統合結果の検査で見つかった問題" in sections:
        language = "markdown" if interactive else "text"
        assert fences[language] == [_QUOTE + "\n"]
        assert _QUOTE not in instructions

    # 基礎規定の内外で、順序、未選択の混入、固定部と入力の前後を検査する。
    expected = []
    if reporting:
        expected.append("feedback observation reporting")
    if interactive:
        expected.append("editor input handoff")
    expected.extend((f"file access policy ({mode.value})", "fundamental policy"))
    if interactive:
        expected.append("依頼の目的と手段の確認")
    expected.extend(documents)
    assert _headings(fundamental) == expected
    assert_request_review_policy(instructions, selected=interactive)
    assert _headings(after) == [*editing, *sections, "place holder definition"]
    _, spec_policy = build_spec_policy()
    assert (render_sd_node_as_markdown(spec_policy).rstrip() in after) == (
        "spec policy" in editing
    )
    # フェンスを除いた規定とは別に、JSON も残した最終入力から定義を読む。
    definitions = assert_prompt_roots(prompt, root, call["cwd"])
    for key in re.findall(r"\{\{[\w-]+\}\}", objective_text):
        assert key in definitions
    if (
        interactive
        or validation
        or output == _APPLY_OUTPUT
        or "改善の判断基準" in sections
    ):
        assert objective["completion criteria"]
    if output == _APPLY_OUTPUT:
        assert "始点: `before`" in after and "終点: `after`" in after
    elif "改善の判断基準" in sections:
        assert "{{target-path}}" in objective["scope"]
        steps = after.split("# 要求から仕様・実装・テストをたどる手順\n")[1].split(
            "\n# "
        )[0]
        assert "reference に明示的に委ねた箇所の原文" in steps
        assert "要求と spec を照合" in steps
        assert "実装の挙動とテストの操作・期待結果" in steps
        assert "必要な実装とテストの修正も今回の作業に含める" in steps
        assert "人間の要求を最優先" in after
        assert (
            "正しさ・信頼性・必要な回帰検出能力、理解・変更・検証のしやすさ、実行効率の順"
            in after
        )
        assert (
            "仕様だけを変更する場合も、実装やテストの修正が不要なことを確かめる"
            in after
        )
        assert "残す差分全体の最後の変更後に、この agent call 内で実施" in after
    elif output == _JOIN_OUTPUT:
        assert "結果を検証" in objective["task"]
        assert "未コミットで残す" in objective["scope"]
    elif output == "common/primary_report_review.json":
        # 詳細記録のパスは、末尾に続くことがある JSON 定義とは別の入力。
        assert json.loads(fences["json"][0]) == str(root / "report.md")
        assert "説明ごとに記録中の根拠をたどれる" in objective["goal"]
        assert "「詳細記録のパス」が指すファイルの本文だけを読む" in objective["scope"]
        assert "追加調査せず" in objective["scope"]
    elif build_request is build_quota_availability_probe_request:
        assert "追加の調査や作業を行わない" in objective["scope"]
    assert "referenece format" not in instructions

    # 見出しだけが残った場合や、別の規定に本文が紛れた場合も検出する。
    context = AgentCallPathContext(call["cwd"])
    _, access = build_file_access_policy(mode, context)
    assert render_sd_node_as_markdown(access).rstrip() in fundamental
    if mode == FileAccessMode.SPEC_AND_REALIZATION_WRITE:
        assert "decision, reference は書き込み禁止" in fundamental
    _, basic = build_fundamental_policy()
    assert render_sd_node_as_markdown(basic).rstrip() in fundamental
    _, handoff_policy = build_editor_input_handoff_policy()
    assert (
        render_sd_node_as_markdown(handoff_policy).rstrip() in fundamental
    ) == interactive
    for _, header in (
        build_routing_policy(),
        build_cmoc_basic_policy(context),
        build_document_reading_policy(),
        build_reference_policy(),
        build_document_reference_policy(),
    ):
        rendered = render_sd_node_as_markdown(header).rstrip()
        selected = header.title in documents
        assert instructions.count(rendered.split("\n\n", 1)[1]) == selected
        assert (rendered in fundamental) == selected

    # 追加条件と提出手順の有無を別々に検査し、委任先の本文と配置を照合する。
    assert instructions.count("# 問題の判定基準\n") == (feedback is not None)
    assert instructions.count("## 報告手順\n") == reporting
    assert instructions.count("cmoc_feedback.submit_observation") == reporting
    assert ("realization の作業中に見つかった仕様自体の問題" in instructions) == (
        feedback in {"realization", "recheck"}
    )
    if reporting:
        _, policy = build_feedback_reporting_policy(
            context,
            include_realization_criteria=feedback == "realization",
        )
        assert fundamental.lstrip().startswith(render_sd_node_as_markdown(policy))
    elif feedback == "recheck":
        criteria = build_feedback_criteria(include_realization_criteria=True)
        assert render_sd_node_as_markdown(criteria) in after
        assert RemediationTool.GET_ISSUE.qualified_name in objective["task"]
        assert RemediationTool.VALIDATE_RESULT.qualified_name in after
        assert "観測元のエージェントによる申告" in after
        assert "担当 issue に必要な範囲に限る" in objective["scope"]
    elif "query observation" in sections:
        assert "申告内容と確認済みの事実を区別" in after
        assert "同じ問題を扱う候補があるか判定" in objective["task"]
        assert "候補外の issue は探索しない" in objective["scope"]


def _headings(text):
    # 共通規定の小見出しは含めない。
    return [line[2:] for line in text.splitlines() if line.startswith("# ")]
