"""今回の確定結果と根拠付きの要約を、人間が判断する順に並べる。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .runtime_errors import safe_text
from .runtime_feedback_render import (
    CaseReviewNote,
    case_review_sources,
    inconclusive_case_lines,
)
from .runtime_primary_report_review import PrimaryReportReviewState
from .runtime_primary_report_specs import TerminalClassification
from .runtime_report_markdown import (
    apply_progress,
    inline_code,
    markdown_sections,
    recorded_checks,
    report_purpose,
    report_target,
)
from .runtime_results import TerminalResult


@dataclass(frozen=True)
class InvocationSummary:
    """終了時の記録から判断できる範囲と、表示省略の判定を保持する。"""

    content: str
    actions: tuple[str, ...]
    omit_editor: bool


def _join(fields: dict[str, object], *, session: bool) -> str:
    # no-op と、成立後の後処理だけを進めた場合を明示する。
    status = fields.get("merge_status")
    target = "home" if session else "session"
    if status in ("completed", "no_op", "merged"):
        no_op = status == "no_op" or (session and fields.get("merge_commit") is None)
        result = "成立（no-op）" if no_op else "成立"
    elif status in ("not_confirmed", "started"):
        result = "成否不明"
    else:
        result = "未成立"
    recovery = (
        fields.get("session_recovery_preconditions") == "completed"
        if session
        else (
            fields.get("join_recovery") == "post_join"
            or fields.get("join_preconditions") == "previously_completed"
        )
    )
    prefix = "以前の実行で" if recovery else ""
    cleanup = fields.get("session_branch_cleanup_status" if session else "cleanup")
    state = fields.get("session_state_after" if session else "state_after")
    return f"{prefix}{target} への取り込みは{result}。今回の終了時の状態 {state or '未確認'}、資源回収 {cleanup or '未確認'}。"


def _conclusion(command: str, fields: dict[str, object], result: TerminalResult) -> str:
    # 終了コードやエージェントの要約から、取り込み・公開の成立を推測しない。
    if command == "doctor":
        if all(
            fields.get(key) == "成功"
            for key in (
                "common_environment",
                "management_validation",
                "config_validation",
            )
        ):
            return "共通実行環境で作業を開始できます。作業固有の開始条件は対象外です。"
        return "共通実行環境で作業を開始できるか確認できませんでした。"
    if command == "session fork":
        if fields.get("session_state_after") == "active" and not fields.get(
            "rollback_status"
        ):
            return f"{fields.get('home_branch')} から session を開始。作業先は {fields.get('session_branch')} です。"
        return f"session の開始は未確認です。作業先 {fields.get('current_branch') or fields.get('home_branch') or '未確認'}。"
    if command == "session abandon":
        if fields.get("session_state_after") == "abandoned":
            return f"session branch と未統合の変更を破棄し、{fields.get('home_branch')} に戻りました。home の成果と保存記録は保持しています。"
        return f"session の破棄は未完了です。作業先 {fields.get('current_branch') or '未確認'}。"
    if command == "run abandon":
        if fields.get("branch_removed") and fields.get("worktree_removed"):
            return f"run の成果・branch・worktree を破棄しました。session {fields.get('session_branch')} と保存記録は保持しています。"
        return f"run の破棄は未完了です。branch 削除 {fields.get('branch_removed', '未確認')}、worktree 削除 {fields.get('worktree_removed', '未確認')}。session {fields.get('session_branch') or '未確認'} の成果は破棄対象外です。"
    if command == "feedback close":
        if result.result == "already_closed" or fields.get(
            "close_previously_published"
        ):
            outcome = "すでに終了済みです。今回の理由で更新していません"
        elif fields.get("publication_status") == "completed":
            outcome = "今回終了し、更新後の一覧を公開しました"
        else:
            outcome = "今回の終了を確認できませんでした"
        return f"{fields.get('case_id') or '案件未確定'} は{outcome}。今回の後処理 {fields.get('cleanup') or '未確認'}。"
    join = _join(fields, session=command == "session join")
    if command == "feedback report":
        published = fields.get("publication_established")
        if published is True:
            publication = (
                "以前に公開済みの一覧を確認"
                if fields.get("current_pointer_update_status") == "previously_completed"
                else "案件一覧を公開"
            )
        elif result.result == "recheck_pending":
            publication = "判定入力が変わったため公開保留"
        else:
            publication = "公開未成立" if published is False else "公開の成立は未確認"
        if (
            fields.get("publication_result") == "incomplete"
            or result.result == "incomplete"
        ):
            publication += "（判定不能の案件あり、incomplete）"
        return f"{join} {publication}。"
    if command == "decision apply":
        stages = fields.get("apply_stages")
        progress, _ = apply_progress(stages)
        return (" / ".join(progress) if progress else "各段階は未実行") + "。" + join
    if command == "refactor":
        return f"今回の巡で変更を残した作業単位 {fields.get('changed_unit_count', 0)} 件、未解決の起点 {fields.get('unresolved_target_count', 0)} 件。{join}"
    return join


def _case_summaries(command: str, fields: dict[str, object]) -> list[str]:
    # 案件の判断には公開済みの一覧だけを使い、処理中の候補は含めない。
    cases = fields.get("current_cases")
    if not isinstance(cases, dict):
        return ["残件は未確認です。"]
    if not cases:
        return ["残件はありません。"]
    lines = []
    for status, label in (
        ("human_required", "人間の対応待ち"),
        ("inconclusive", "判定不能"),
    ):
        if command == "feedback report" and status == "inconclusive":
            # 今回の判定不能案件は次の操作の直後にまとめる。
            continue
        for issue in cases.values():
            verification = issue["verification"]
            if verification["status"] != status:
                continue
            detail = (
                verification["human_action"]
                if status == "human_required"
                else verification["reason"]
            )
            lines.append(
                f"{label}（{status}） {issue['case_id']}　{issue['summary']}。{detail}"
            )
    return lines


def _review_case(
    item: dict[str, Any],
    cases: dict[str, dict[str, Any]],
    excerpts: dict[str, tuple[str, ...]],
) -> dict[str, Any] | None:
    # 確認結果の本文・根拠位置・引用のどこに ID があっても同じ案件にまとめる。
    if not cases:
        return None
    evidence = item["evidence"]
    text = "\n".join(
        [item["summary"], *(f"{e['location']}\n{e['quote']}" for e in evidence)]
    )
    matches = [
        case
        for case in cases.values()
        if case["case_id"] in text or case["issue_id"] in text
    ]
    if not matches:
        # ID がない場合だけ、同じ実行報告の各引用で使う照合先を一度作る。
        if not excerpts:
            excerpts.update(
                (key, case_review_sources(case)) for key, case in cases.items()
            )
        # 共有の引用だけで決めず、照合できた引用すべてに共通する案件を探す。
        candidates: set[str] | None = None
        for source in evidence:
            found = {
                key
                for key, values in excerpts.items()
                if any(source["quote"] in value for value in values)
            }
            if found:
                candidates = found if candidates is None else candidates & found
        matches = [cases[key] for key in candidates or ()]
    if len(matches) == 1 and matches[0]["verification"]["status"] == "inconclusive":
        return matches[0]
    return None


def _case_note(item: dict[str, Any], case: dict[str, Any]) -> tuple[str, bool]:
    # 判定理由を引用した指摘でも、質問や別の未確認事項を含むことがある。
    summary = str(item["summary"])
    if item.get("kind") in ("decision", "caution") or "？" in summary or "?" in summary:
        return summary, False
    reason = str(case["verification"]["reason"])
    if summary == reason:
        return reason, True

    # 冒頭が案件自体の判定だけなら省く。「取消処理は判定不能」などは残す。
    verdict, _, detail = summary.partition("。")
    verdict = verdict.strip()
    for identifier in (case["case_id"], case["issue_id"]):
        if verdict.startswith(identifier):
            suffix = verdict.removeprefix(identifier).lstrip()
            verdict = suffix.removeprefix("は").lstrip()
            break
    explains_verdict = verdict in (
        "判定不能",
        "inconclusive",
        "判定不能（inconclusive）",
    )
    if explains_verdict:
        summary = detail.strip()

    # 確定理由をそのまま繰り返した文に続く情報も落とさない。
    if reason.endswith("。") and summary.startswith(reason):
        return summary.removeprefix(reason).lstrip() or reason, True
    return summary or reason, explains_verdict


def _facts(command: str, fields: dict[str, object]) -> list[str]:
    # 該当するものだけを短く示す。詳細記録の実行情報には省略前の値がある。
    lines: list[str] = []
    if command == "doctor":
        repairs = fields.get("doctor_repairs")
        if isinstance(repairs, list):
            lines.extend(
                repairs
                or (
                    ["修復不要でした。"]
                    if fields.get("management_validation") == "成功"
                    else []
                )
            )
    if command.startswith("session ") and "rollback_status" in fields:
        lines.append(
            f"巻き戻し {fields['rollback_status']}、session branch の残存 {fields.get('session_branch_exists', '未確認')}、state ファイルの残存 {fields.get('state_file_exists', '未確認')}。"
        )
    if command in ("decision apply", "refactor"):
        paths = fields.get("net_paths")
        if isinstance(paths, list):
            if paths:
                lines.append(
                    f"今回の run の確定差分 {len(paths)} 件　"
                    + "、".join(paths[:4])
                    + (" ほか" if len(paths) > 4 else "")
                )
            else:
                lines.append(
                    "今回の run の確定差分がないため、成果物の変更はありません。"
                )
        elif fields.get("run_branch"):
            lines.append("今回の run の確定差分は未確認です。")
        if command == "decision apply":
            stages = fields.get("apply_stages")
            if isinstance(stages, dict):
                for role, label in (
                    ("spec", "仕様への反映"),
                    ("realization", "実装・テストの追従"),
                ):
                    stage = stages.get(role)
                    if not isinstance(stage, dict) or not stage.get("confirmed"):
                        continue
                    count = len(stage.get("changed_paths") or [])
                    lines.append(
                        f"{label}　{count} パスを変更。"
                        if count
                        else f"{label}　比較の結果、変更不要と確認しました。"
                    )
        if command == "decision apply" and fields.get("diff_base_commit"):
            if (
                fields.get("post_join_hook")
                == "session.last_joined_apply_fork_commit updated"
            ):
                lines.append(
                    f"次回の比較始点は今回の run 分岐点 {fields['run_fork_commit']} です。"
                )
            else:
                lines.append(
                    f"今回の未反映分は次回も比較始点 {fields['diff_base_commit']} から確認します。"
                )
        if command == "refactor" and "remaining_unresolved" in fields:
            lines.append(
                f"全巡を通じて未解決の起点 {fields['remaining_unresolved']} 件、終了時の巡で未調査 {fields['uninvestigated_targets']} 件。テスト時間の短縮は未計測です。"
            )
    if command.startswith("feedback "):
        recovery = fields.get("feedback_recovery")
        if isinstance(recovery, dict):
            lines.append(
                f"以前の実行 {recovery.get('report_execution_id') or '未確認'} から引き継いだ処理　{recovery.get('publication_status') or '未確認'}。"
            )
        if fields.get("close_recovery"):
            lines.append(
                f"元の実行 {fields['publication_execution_id']} で固定した終了理由と一覧を引き継ぎました。"
            )
        issue = fields.get("closed_issue")
        if isinstance(issue, dict):
            lines.append(
                f"対象案件　{issue['summary']}。元の判定 {fields.get('previous_agent_result')}。"
            )
        fixes = fields.get("confirmed_fixes")
        if isinstance(fixes, list):
            lines.extend(fixes)
        published = (
            fields.get("publication_established")
            or fields.get("publication_status") == "completed"
        )
        if published and fields.get("publication_report"):
            lines.append(f"確定した案件一覧　{fields['publication_report']}")
        if command == "feedback close" or published:
            lines.extend(_case_summaries(command, fields))
    resolution = fields.get("conflict_resolution")
    if (
        isinstance(resolution, dict)
        and resolution.get("resolution_status") == "unresolved"
    ):
        lines.append(f"競合未解消　{resolution.get('agent_report', '理由未確認')}")
        if resolution.get("proposal_status") == "saved":
            lines.append(f"未取り込みの差分案　{resolution.get('proposal_path')}")
    resources = fields.get("remaining_resources")
    if isinstance(resources, dict):
        resources = {key: value for key, value in resources.items() if value}
    if resources:
        lines.append(f"残る資源　{resources}")
    if fields.get("unconfirmed_work_rolled_back"):
        lines.append("未確定の作業を取り消しました。")
    if fields.get("rollback"):
        lines.append(f"取り消した処理　{fields['rollback']}")
    if fields.get("failure_stage"):
        lines.append(f"停止した段階　{fields['failure_stage']}")
    return lines


def _unchanged(command: str, fields: dict[str, object]) -> bool:
    # 他の操作は作業先の切替・破棄や取り込み、公開などを伴う。
    if (
        fields.get("doctor_repairs")
        or fields.get("failure_stage")
        or fields.get("remaining_changes")
    ):
        return False
    if command == "doctor":
        return (
            fields.get("doctor_repairs") == []
            and fields.get("management_commit") == "差分なし"
            and all(
                fields.get(key) == "成功"
                for key in (
                    "common_environment",
                    "config_validation",
                    "management_validation",
                )
            )
        )
    if command == "feedback close":
        return (
            fields.get("result") == "already_closed"
            and not fields.get("close_recovery")
            and fields.get("remaining_cases") == 0
            and fields.get("cleanup") == "completed"
        )
    if command == "decision apply":
        return (
            fields.get("net_paths") == []
            and fields.get("merge_status") == "no_op"
            and fields.get("cleanup") == "completed"
            and fields.get("state_after") == "ready"
            and fields.get("refactor_state_sync_commit") is None
        )
    return False


def _check_excerpts(checks: list[str]) -> dict[str, str]:
    # 詳細記録の箇条書きから、結果の本文だけ、または装飾ごと引用できる。
    # 本文から本文までの複数行引用では、両端の行に片方の区切りだけが残る。
    excerpts = {}
    for check in checks:
        code = inline_code(check)
        for text in (check, code, code.removeprefix("`"), code.removesuffix("`")):
            excerpts[text] = check
    return excerpts


def render_invocation_summary(
    command: str,
    fields: dict[str, object],
    classification: TerminalClassification,
    result: TerminalResult,
    review: PrimaryReportReviewState,
    detail: Path | None,
    notices: tuple[str, ...],
    verification: tuple[str, ...],
    *,
    primary: Path,
    finalization_error: str | None = None,
) -> InvocationSummary:
    """処理の確定範囲に、受理した説明と対応する根拠を一度だけ組み込む。"""
    # 操作は実行記録から決める。判断の内容は要約を使い、操作の追加・置換を任せない。
    accepted = review.accepted or {}
    actions = result.next_actions
    requires_decision = any(
        f["kind"] == "decision" for f in accepted.get("findings", ())
    )
    if not actions and requires_decision:
        actions = (
            "人間の判断が必要なため、今回の報告で選択肢や質問を確認してください。",
        )
    if classification == "error" and not actions:
        actions = ("失敗した処理と状態を確認してください。",)
    outcome = {
        "natural_completion": "完了",
        "user_interruption": "中断完了",
        "error": "失敗",
    }[classification]
    conclusion = _conclusion(command, fields, result)
    target = " ".join(safe_text(report_target(command, fields)).split())
    evidence = (
        "（詳細記録「実行情報」・「終了処理の判定」）"
        if finalization_error
        else "（詳細記録「実行情報」）"
    )
    if not detail:
        evidence = ""
    lines = [
        f"# cmoc {command}　{inline_code(target)}",
        f"**{outcome}**　{inline_code(safe_text(conclusion))}{evidence}",
    ]
    reason = dict(result.details).get("理由")
    if reason:
        source = "（詳細記録「要注意事項」）" if detail else ""
        lines.append(f"- {inline_code(safe_text(reason))}{source}")
    if finalization_error:
        lines.append(f"- {inline_code(finalization_error)}{evidence}")
    lines.append("## 次の操作")
    if actions:
        lines.extend(f"- {inline_code(action)}" for action in actions)
        if detail:
            if finalization_error:
                source = "「終了処理の判定」"
            elif requires_decision and not result.next_actions:
                source = "「重要事項確認の実行記録」"
            else:
                source = "冒頭の「次の操作」・「実行結果」"
            lines.append(f"根拠　詳細記録{source}")
    else:
        lines.append("操作不要です。追加の手続きはありません。" + evidence)
    if (
        command == "feedback close"
        and not str(fields.get("human_reason") or "").strip()
    ):
        lines.append("入力未確定" + evidence)

    # 同じ説明をまとめ、複数の呼び出しから得た根拠をすべて対応付ける。
    current = fields.get("current_cases")
    cases = (
        current
        if command == "feedback report"
        and fields.get("publication_established") is True
        and isinstance(current, dict)
        else {}
    )
    groups: dict[str, list[str]] = {}
    sources: dict[str, list[str]] = {}
    case_notes: dict[str, dict[str, CaseReviewNote]] = {}
    case_excerpts: dict[str, tuple[str, ...]] = {}
    _, checks = apply_progress(fields.get("apply_stages"))
    recorded = [
        " ".join(safe_text(check).split())
        for check in (*verification, *checks, *recorded_checks(fields))
    ]
    check_excerpts = (
        _check_excerpts(recorded) if command == "feedback report" and detail else {}
    )
    quoted_checks: set[str] = set()

    def add(group: str, summary: str, source: str) -> None:
        # 優先順位の高い判断事項から登録する。
        key = " ".join(safe_text(summary).split())
        if key not in sources:
            groups.setdefault(group, []).append(key)
            sources[key] = []
        if source and source not in sources[key]:
            sources[key].append(source)

    def add_review(group: str, item: dict[str, Any]) -> None:
        # 同じ説明に複数の引用があるときも、対応先は一つに固定する。
        case = _review_case(item, cases, case_excerpts)
        if case:
            note, explains_verdict = _case_note(item, case)
            notes = case_notes.setdefault(case["case_id"], {})
            refs = notes.setdefault(note, CaseReviewNote(explains_verdict)).references
            reason = case["verification"]["reason"]
            for e in item["evidence"]:
                # 判定理由の再掲は位置で示す。質問に添えた短い値などはその場に残す。
                location, quote = e["location"], e["quote"]
                source = f"{location}「{quote}」"
                if quote in reason and (
                    note == reason or quote == reason or "。" in quote
                ):
                    start = reason.index(quote)
                    span = (
                        "全文"
                        if quote == reason
                        else f"の{start + 1}～{start + len(quote)}文字目"
                    )
                    source = f"{location}（判定理由{span}）"
                if source not in refs:
                    refs.append(source)
            return

        # 成果の根拠に検証結果を引用する場合もある。
        for e in item["evidence"]:
            location, quote = e["location"], e["quote"]
            if check_excerpts and "検証範囲" in location:
                # 結果まで一致した行だけ装飾を外し、同じ根拠位置にまとめる。
                excerpts = []
                for line in quote.splitlines():
                    text = " ".join(line.split()).removeprefix("- ")
                    if text in check_excerpts:
                        check = check_excerpts[text]
                        quoted_checks.add(check)
                        excerpts.append(check)
                    else:
                        excerpts.append(line)
                quote = "」「".join(excerpts)
            add(group, item["summary"], f"{location}「{quote}」")

    findings = accepted.get("findings", [])
    for kind, group in (
        ("decision", "人間の判断"),
        ("unfinished", "成果と残る課題"),
        ("verification_gap", "検証範囲"),
        ("caution", "成果と残る課題"),
    ):
        for finding in findings:
            if finding["kind"] == kind:
                add_review(group, finding)
    add("成果と残る課題", "目的　" + report_purpose(command), "元の指示")
    for fact in _facts(command, fields):
        add(
            "成果と残る課題",
            fact,
            "実行情報・終了処理の判定" if finalization_error else "実行情報",
        )
    for notice in notices:
        add("成果と残る課題", notice, "要注意事項")
    for field, label in (("outcomes", "成果と残る課題"), ("verification", "検証範囲")):
        for item in accepted.get(field, []):
            add_review(label, item)
    # 実行環境の制限で確認用 call も失敗し得る。受理済みの未完了報告が
    # 要約や引用にない場合は、理由を推測せず原文を短く示す。
    incomplete = " ".join(safe_text(fields.get("incomplete_work", "")).split())
    if incomplete and not any(
        incomplete in text
        for summary, refs in sources.items()
        for text in (summary, *refs)
    ):
        excerpt = incomplete[:240] + ("…" if len(incomplete) > 240 else "")
        add("成果と残る課題", f"未完了の申告　{excerpt}", "実行情報 incomplete_work")
    for check in recorded:
        # 結果まで含む一行が既に根拠として読めるときだけ、個別の再掲を省く。
        if check in quoted_checks:
            continue
        add("検証範囲", check, "検証範囲")
    if not recorded and not groups.get("検証範囲"):
        add("検証範囲", "本命作業の検証範囲を特定できません。", "検証範囲")

    # 確認未完了でも、公開が成立した generation の判定不能案件をすべて掲載する。
    inconclusive = sorted(
        (
            case
            for case in cases.values()
            if case["verification"]["status"] == "inconclusive"
        ),
        key=lambda case: case["case_id"],
    )
    if inconclusive:
        lines.append("## 判定不能の案件")
        publication = Path(str(fields["publication_report"]))
        for case in inconclusive:
            lines.extend(
                inconclusive_case_lines(
                    case,
                    primary,
                    detail,
                    publication,
                    case_notes.get(case["case_id"], {}),
                    recovery=bool(fields.get("feedback_recovery")),
                )
            )
    for label in ("人間の判断", "成果と残る課題", "検証範囲"):
        if not groups.get(label):
            continue
        lines.append("## " + label)
        for summary in groups[label]:
            refs = "、".join(inline_code(source) for source in sources[summary])
            lines.append(
                f"- {inline_code(summary)}" + (f"（根拠 {refs}）" if detail else "")
            )
    lines.extend(
        ["## 重要事項の確認結果", inline_code(" ".join(review.description.split()))]
    )
    if review.status == "incomplete" and any(
        accepted.get(k) for k in ("findings", "outcomes", "verification")
    ):
        lines.append("上記の要約・確認は読めた範囲の部分結果です。")
    if detail:
        lines.append(f"詳細記録　{inline_code(str(detail))}")
        if finalization_error:
            lines.append("終了時の変更と対処は「終了処理の判定」を参照してください。")
        else:
            lines.append(
                "確認の根拠は「重要事項の確認結果」・「重要事項確認の実行記録」にあります。"
            )
    omit = (
        classification == "natural_completion"
        and not actions
        and not notices
        and not reason
        and review.status == "no_findings"
        and _unchanged(command, fields)
    )
    return InvocationSummary(markdown_sections(lines), actions, omit)
