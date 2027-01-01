"""案件一覧の順序と判定ごとの情報を Git・publication の準備なしで検証する。"""

import pytest
from _report_support import report_section, report_text

from commons.runtime_feedback_render import (
    feedback_report_summary,
    inconclusive_case_lines,
    publication_notice,
    render_current_cases,
)
from commons.runtime_report_markdown import render_report_document


def _case(number, status):
    evidence = (
        [{"path": "README.md", "location": "line 2", "finding": "<finding>"}]
        if status == "human_required"
        else []
    )
    return {
        "case_id": f"fbc_{number:06d}_2026-10-08_00-00",
        "issue_id": f"issue-{10 - number}",
        "category": "tooling",
        "summary": "<summary>\n次の行",
        "impact": "<impact>",
        "occurrence_count": 5,
        "affected_session_count": 4,
        "session_digest": {"saturated": number == 0},
        "first_observed_at": "2026-10-07T00:00:00Z",
        "last_observed_at": "2026-10-08T00:00:00Z",
        "representative_evidence": [],
        "verification": {
            "status": status,
            "verified_at": "2026-10-08T01:00:00Z",
            "reason": "<reason>",
            "decision_basis": {
                "current_evidence": evidence.copy(),
                "verification": [],
                "cycle_states": [],
            },
            "human_action": "設定を確認する" if status == "human_required" else None,
            "current_evidence": evidence,
        },
    }


def test_current_cases_follow_case_id_order_and_keep_verdict_details():
    first = _case(0, "human_required")
    second = _case(1, "inconclusive")
    third = _case(2, "human_required")
    secret = "ghp_123456789012345678901234"
    first["representative_evidence"] = [{"path": "README.md", "text": secret}]
    first["summary"] = "`cmoc` <summary> & value\n次の行"
    first["verification"]["reason"] = "literal &#96; &amp; `value`"
    first["verification"]["current_evidence"].extend(
        [
            {"probe_id": "probe-1", "finding": "probe result"},
            {"observation_id": "observation-1", "finding": "observed result"},
        ]
    )
    # 入力順・issue ID・判定のどれも、案件 ID の順序を上書きしない。
    rendered = render_current_cases(
        {case["issue_id"]: case for case in (third, second, first)}
    )
    visible = report_text(rendered)
    headings = [
        line.split(maxsplit=1)[1]
        for line in rendered.splitlines()
        if line.startswith("#") and " fbc_" in line
    ]
    assert headings == [case["case_id"] for case in (first, second, third)]
    for case in (first, second, third):
        assert f"- Issue ID: {case['issue_id']}" in rendered
    assert rendered.count("- Latest result: human_required") == 2
    assert rendered.count("- Latest result: inconclusive") == 1
    assert visible.count("Human action: 設定を確認する") == 2
    assert f"cmoc feedback close {second['case_id']} --reason" in rendered
    assert "確認できた current evidence はありません" in rendered
    assert "Category: tooling" in visible
    assert "Summary: <summary> 次の行" in visible
    assert "Impact: <impact>" in visible
    assert "Reason: <reason>" in visible
    assert "README.md / line 2: <finding>" in visible
    assert "probe-1 / : probe result" in visible
    assert "observation-1 / : observed result" in visible
    for text in ("`cmoc` <summary> & value 次の行", "literal &#96; &amp; `value`"):
        assert text in rendered
        assert text in visible
    assert "- Verified at: 2026-10-08T01:00:00Z" in rendered
    assert "- Occurrences: 5" in rendered
    assert "- Affected sessions: 4+" in rendered
    assert "- Affected sessions: 4\n" in rendered
    assert "- First observed: 2026-10-07T00:00:00Z" in rendered
    assert "- Last observed: 2026-10-08T00:00:00Z" in rendered
    assert secret not in rendered
    assert "[REDACTED:credential]" in rendered
    assert "- Representative evidence:\n  - none" in rendered


def test_inconclusive_explanation_identifies_repeated_decision_inputs(tmp_path):
    # 回数だけで収束しないと決めず、採用判定に付随する循環の記録に基づく。
    issue = _case(1, "inconclusive")
    basis = issue["verification"]["decision_basis"]
    for repeated in (False, True):
        basis["cycle_states"] = ["a" * 64, "b" * 64] if repeated else []
        lines = inconclusive_case_lines(
            issue,
            tmp_path / "primary.md",
            tmp_path / "detail.md",
            tmp_path / "published.md",
            {},
            recovery=False,
        )
        assert ("同じ判定入力への復帰" in "\n".join(lines)) == repeated


def test_publication_notice_preserves_log_path_symbols():
    path = "/repo/<target>&value/log`name.jsonl"
    rendered = publication_notice(path)
    assert path in rendered
    assert path in report_text(rendered)


def test_empty_current_cases_explains_absence():
    rendered = render_current_cases({})
    assert "未終了の案件はありません。" in rendered
    assert "- Latest result:" not in rendered


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([], "ok"),
        (["human_required"], "attention"),
        (["inconclusive"], "incomplete"),
        (["human_required", "inconclusive"], "incomplete"),
    ],
)
def test_publication_summary_separates_issue_state_and_unfinished_invocation(
    statuses, expected
):
    # 判定の組合せは要約で検査し、文書への組込みは下の結合 test で確認する。
    issues = {
        str(index): {"verification": {"status": status}}
        for index, status in enumerate(statuses)
    }
    summary = feedback_report_summary(
        issues,
        "report 保存時点の記録です。",
        publication_pending=True,
    )
    result = "\n".join(summary.scope)
    attention = "\n".join(summary.attention)
    actions = "\n".join(summary.next_actions)
    assert f"最新状態の要約: {expected}" in result
    assert f"human_required: {statuses.count('human_required')} 件" in result
    assert f"inconclusive: {statuses.count('inconclusive')} 件" in result
    assert summary.outcome == "report 保存時点の記録です。"
    assert "未完了" in attention and "未確定" in attention
    assert "元の実行ログ" in actions
    assert "未取り込みの観測や確定後の変化は確認していません" in attention
    assert ("人間対応が必要" in attention) == ("human_required" in statuses)
    assert ("Human action" in actions) == ("human_required" in statuses)
    assert ("問題の解決は確認できていません" in attention) == (
        "inconclusive" in statuses
    )
    assert ("cmoc feedback close" in actions) == ("inconclusive" in statuses)


def test_publication_document_keeps_summary_actions_and_report_cut():
    issues = {
        str(index): _case(index, status)
        for index, status in enumerate(("human_required", "inconclusive"))
    }
    rendered = render_report_document(
        "cmoc feedback report",
        {
            "command": "cmoc feedback report",
            "report_cut_id": "fixed-cut",
            "final_high_watermark": 7,
            "execution_id": "original-execution",
        },
        feedback_report_summary(
            issues,
            "report 保存時点の記録です。",
            publication_pending=True,
        ),
        render_current_cases(issues),
    )
    result = report_section(rendered, "実行結果")
    attention = report_section(rendered, "要注意事項")
    actions = report_section(rendered, "次の操作")
    assert "最新状態の要約: incomplete" in result
    assert "保存時点" in result
    assert "未完了" in attention and "未確定" in attention
    assert "元の実行ログ" in actions
    assert "未取り込みの観測や確定後の変化は確認していません" in attention
    assert "人間対応が必要" in attention
    assert "Human action" in actions
    assert "問題の解決は確認できていません" in attention
    assert "cmoc feedback close" in actions
    assert "fixed-cut" in report_section(rendered, "元の指示")
