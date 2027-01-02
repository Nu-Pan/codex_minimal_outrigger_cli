"""案件一覧の順序と判定ごとの情報を Git・publication の準備なしで検証する。"""

import pytest
from _report_support import report_section, report_text

from commons.runtime_feedback_render import (
    feedback_report_summary,
    inconclusive_case_lines,
    publication_notice,
    render_current_cases,
)
from commons.runtime_primary_report_review import PrimaryReportReviewState
from commons.runtime_report_markdown import render_report_document
from commons.runtime_report_summary import render_invocation_summary
from commons.runtime_results import TerminalResult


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


def _invocation(tmp_path, fields, *, findings=(), outcomes=(), verification=()):
    # 実行の確定記録と、確認用 call の受理結果を別々に渡す。
    review = PrimaryReportReviewState(
        accepted={
            "status": "findings" if findings else "no_findings",
            "findings": list(findings),
            "outcomes": list(outcomes),
            "verification": list(verification),
        }
    )
    return render_invocation_summary(
        "feedback report",
        fields,
        "natural_completion",
        TerminalResult(result="incomplete" if fields.get("current_cases") else "ok"),
        review,
        tmp_path / "detail.md",
        (),
        (),
        primary=tmp_path / "primary.md",
    ).content


@pytest.mark.parametrize("excerpt", [False, True])
def test_invocation_combines_verdict_and_review_evidence(tmp_path, excerpt):
    # 判定理由の言い換えと、同じ案件の質問・別の未確認事項を区別する。
    issue = _case(1, "inconclusive")
    case_id = issue["case_id"]
    reason = "前回は送信済み。接続先が未設定のため、受付結果を確認できない。"
    issue["verification"]["reason"] = reason
    restatement = f"{case_id} は判定不能。接続先がなく受付の成否は不明。"
    question = "どの接続先を指定しますか？"
    gap = "判定不能の案件で、再送の影響も未確認です。"
    location = f"現在の案件一覧・{case_id}（42行）"
    quote = reason.partition("。")[2] if excerpt else reason
    content = _invocation(
        tmp_path,
        {
            "publication_established": True,
            "publication_report": tmp_path / "published.md",
            "current_cases": {issue["issue_id"]: issue},
        },
        findings=[
            {
                "kind": "verification_gap",
                "summary": restatement,
                "evidence": [
                    {"location": location, "quote": quote},
                    {"location": "同案件・Impact", "quote": "受付状況が不明"},
                ],
            },
            {
                "kind": "decision",
                "summary": question,
                "evidence": [{"location": case_id, "quote": "接続先が未設定"}],
            },
            {
                "kind": "verification_gap",
                "summary": gap,
                "evidence": [{"location": case_id, "quote": "前回は送信済み。"}],
            },
        ],
    )
    section = report_section(content, case_id)
    assert restatement not in content
    assert content.count(quote) == 1
    # 言い換えは原文を根拠とする一つの説明にし、別の確認事項に数えない。
    verdict, questions = section.split("**確認事項**")
    for value in (reason, location, "同案件・Impact「受付状況が不明」"):
        assert value in verdict
    assert restatement.partition("。")[2] not in questions
    for value in (question, f"{case_id}「接続先が未設定」", gap):
        assert value in questions


def test_invocation_keeps_distinct_gaps_citing_the_same_reason(tmp_path):
    # 判定の繰り返しに続く別の未確認事項と、判定対象自体が異なる指摘を残す。
    issue = _case(1, "inconclusive")
    case_id = issue["case_id"]
    reason = "受付ログがなく、初回の成否は不明。"
    issue["verification"]["reason"] = reason
    retry = "再送時の二重登録も未検証。"
    cancellation = "取消処理の成否は判定不能。"
    audit = "監査記録への反映も未確認。"
    location = f"現在の案件一覧・{case_id} の判定理由"
    content = _invocation(
        tmp_path,
        {
            "publication_established": True,
            "publication_report": tmp_path / "published.md",
            "current_cases": {issue["issue_id"]: issue},
        },
        findings=[
            {
                "kind": "verification_gap",
                "summary": summary,
                "evidence": [{"location": location, "quote": reason}],
            }
            for summary in (
                f"{case_id} は判定不能。{reason}",
                f"{case_id} は判定不能。{retry}",
                f"{issue['issue_id']} はinconclusive。{reason}{audit}",
                cancellation,
            )
        ],
    )
    section = report_section(content, case_id)
    for text in (reason, retry, audit, cancellation):
        assert content.count(text) == 1 and text in section
    assert section.count(location) == 4


def test_invocation_matches_questions_to_quoted_case_lines_without_ids(tmp_path):
    # 詳細記録の行を Markdown ごと引用する。共有のファイル名だけでは案件を決めない。
    first, second = (_case(n, "inconclusive") for n in (1, 2))
    human = _case(3, "human_required")
    human["verification"]["human_action"] = "期限を 10 秒に設定してください。"
    cases = {case["issue_id"]: case for case in (first, second, human)}
    for case, value in zip((first, second), ("10 秒", "30 秒"), strict=True):
        case["verification"]["reason"] = f"期限を {value} にするかは不明。"
        case["verification"]["decision_basis"]["current_evidence"] = [
            {"path": "設定例.md", "location": "期限", "finding": f"既定値は {value}"}
        ]
    detail = render_current_cases(cases)

    def citation(text):
        # 案件 ID は行番号にも引用にも含めない。
        line, quote = next(
            (i, s) for i, s in enumerate(detail.splitlines(), 1) if text in s
        )
        return {"location": f"現在の案件一覧の {line} 行目", "quote": quote}

    def question(summary, *sources):
        # 同じ質問に付いた根拠を一緒に渡す。
        return {"kind": "decision", "summary": summary, "evidence": list(sources)}

    reason = citation("期限を 10 秒")
    evidence = citation("既定値は 30 秒")
    shared = {"location": "現在の案件一覧", "quote": "設定例.md"}
    first_question = question("この期限を採用しますか？", reason)
    second_question = question("この既定値を使いますか？", shared, evidence)
    ambiguous = question("例は必要ですか？", shared)
    # 対応待ちの案件からの引用が、判定不能の案件の理由にも含まれている。
    action = question(
        "期限を設定する担当者は誰ですか？",
        {"location": "現在の案件一覧・Human action", "quote": "期限を 10 秒"},
    )
    content = _invocation(
        tmp_path,
        {
            "publication_established": True,
            "publication_report": tmp_path / "published.md",
            "current_cases": cases,
        },
        findings=[first_question, second_question, ambiguous, action],
    )
    for case, finding in ((first, first_question), (second, second_question)):
        section = report_section(content, case["case_id"])
        assert content.count(finding["summary"]) == 1 and finding["summary"] in section
        for source in finding["evidence"]:
            assert source["location"] in section and source["quote"] in section
    decisions = report_section(content, "人間の判断")
    for finding in (ambiguous, action):
        assert content.count(finding["summary"]) == 1
        assert finding["summary"] in decisions
    assert "Human action「期限を 10 秒」" in decisions


def _ask_about_case_quotes(tmp_path, cases, questions):
    # 案件 ID や行番号を示さず、質問ごとに案件一覧の原文だけを引用する。
    return _invocation(
        tmp_path,
        {
            "publication_established": True,
            "publication_report": tmp_path / "published.md",
            "current_cases": cases,
        },
        findings=[
            {
                "kind": "decision",
                "summary": question,
                "evidence": [{"location": "現在の案件一覧", "quote": quote}],
            }
            for question, quote in questions.items()
        ],
    )


def test_invocation_matches_impact_quotes_without_guessing_between_cases(tmp_path):
    # 影響欄と別案件の理由に同じ値がある。欄が分かる引用だけを案件に結び付ける。
    first, second = (_case(n, "inconclusive") for n in (1, 2))
    value = "再送時に二重登録のおそれ"
    first["impact"] = value
    second["verification"]["reason"] = value
    cases = {case["issue_id"]: case for case in (first, second)}
    lines = render_current_cases(cases).splitlines()
    index = next(i for i, line in enumerate(lines) if value in line)
    impact = lines[index]
    both = "\n".join(lines[index - 1 : index + 1])
    questions = {
        "再送を保留しますか？": impact,
        "この問題と影響の理解で合っていますか？": both,
        "追加確認が必要ですか？": value,
    }
    content = _ask_about_case_quotes(tmp_path, cases, questions)
    for question, quote in questions.items():
        heading = "人間の判断" if quote == value else first["case_id"]
        section = report_section(content, heading)
        assert content.count(question) == 1 and question in section
        assert quote in section


def test_invocation_matches_contiguous_verdict_quotes_without_case_ids(tmp_path):
    # 各行は両案件に登場する。判定理由から続く根拠の並びで案件を特定できる。
    first, second = (_case(n, "inconclusive") for n in (1, 2))
    cases = {case["issue_id"]: case for case in (first, second)}
    evidence = [
        {"path": "設定例.md", "location": key, "finding": value}
        for key, value in (("接続", "10 秒"), ("再送", "30 秒"))
    ]
    for case, entries in ((first, evidence), (second, evidence[::-1])):
        case["verification"]["reason"] = "どちらの期限が優先か不明。"
        case["verification"]["decision_basis"]["current_evidence"] = entries
    detail = render_current_cases(cases)
    section = report_section(detail, second["case_id"])
    quote = section[section.index("- Reason:") : section.index("- 外部解決")].rstrip()
    assert quote not in report_section(detail, first["case_id"])
    question = "この順序で期限を適用しますか？"
    content = _ask_about_case_quotes(tmp_path, cases, {question: quote})
    explanation = report_section(content, second["case_id"])
    assert content.count(question) == 1 and question in explanation
    assert quote in explanation


def test_invocation_only_combines_checks_quoted_in_full(tmp_path):
    # 成果と検証にまたがる根拠、複数行の引用、一部だけ引用された検査を照合する。
    count = "feedback の案件判定の確定記録: 7 件"
    doctor = "doctor の検査 共通実行環境: 成功 / 設定: 成功 / 管理領域: 成功"
    diff = "取り込み対象の差分検査: 完了"
    match = "取り込み先と準備済みの成果の一致を確認しました。"
    summary = "doctor の各検査に成功。案件判定7件の確定記録、差分と成果の一致を確認。"
    content = _invocation(
        tmp_path,
        {
            "common_environment": "成功",
            "config_validation": "成功",
            "management_validation": "成功",
            "remediation_checkpoint_count": 7,
            "join_preconditions": "completed",
            "join_diff_validation": "completed",
            "merge_status": "no_op",
        },
        outcomes=[
            {
                "summary": "7件を判定しました。",
                "evidence": [{"location": "検証範囲（20行）", "quote": count}],
            }
        ],
        verification=[
            {
                "summary": summary,
                "evidence": [
                    {"location": "検証範囲（19行）", "quote": doctor},
                    {"location": "検証範囲（23行）", "quote": "取り込みの事前条件"},
                    {
                        "location": "検証範囲（24–25行）",
                        "quote": f"- `{diff}`\n- `{match}`",
                    },
                ],
            }
        ],
    )
    for check in (count, doctor, diff, match):
        assert content.count(check) == 1
    checks = report_section(content, "検証範囲")
    assert summary in checks and "取り込みの事前条件: 完了" in checks
    assert "検証範囲（19行）" in checks and "検証範囲（24–25行）" in checks
    assert "検証範囲（20行）" in report_section(content, "成果と残る課題")


def test_invocation_combines_checks_quoted_from_first_to_last_result(tmp_path):
    # 詳細記録の最初の検査本文から最後の検査本文までを続けて引用する。
    first = "取り込みの事前条件: 完了"
    middle = "取り込み対象の差分検査: 完了"
    last = "取り込み先と準備済みの成果の一致を確認しました。"
    location = "検証範囲・23～25行"
    quote = f"{first}`\n- `{middle}`\n- `{last}"
    summary = "取り込みの事前条件と差分を検査し、成果の一致を確認しました。"
    content = _invocation(
        tmp_path,
        {
            "run_start_preconditions": "completed",
            "join_preconditions": "completed",
            "join_diff_validation": "completed",
            "merge_status": "completed",
        },
        verification=[
            {
                "summary": summary,
                "evidence": [{"location": location, "quote": quote}],
            }
        ],
    )
    # 引用した全結果は要約の根拠として一度ずつ、引用していない検査は別項目に残す。
    checks = report_text(report_section(content, "検証範囲"))
    for value in (first, middle, last):
        assert checks.count(value) == 1
    explanation, other = checks.splitlines()
    for value in (summary, location, first, middle, last):
        assert value in explanation
    assert "編集 run の開始条件: 完了" in other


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
