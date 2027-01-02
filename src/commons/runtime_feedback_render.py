"""公開した案件一覧と、今回の実行報告に載せる判定不能案件を描画する。"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .runtime_feedback_history import state_summary
from .runtime_feedback_store import mask_feedback_text
from .runtime_report_markdown import ReportSummary, fenced_text, inline_code


def feedback_report_summary(
    issues: dict[str, dict[str, Any]],
    outcome: str,
    *,
    scope: tuple[str, ...] = (),
    verification: tuple[str, ...] = (),
    publication_pending: bool = False,
    notices: tuple[str, ...] = (),
) -> ReportSummary:
    """案件の残件と invocation の成否を分け、必要な確認と操作を示す。"""
    # 未確認事項を解決済みへ読み替えず、generation に含まれる判定だけを数える。
    human = sum(
        issue["verification"]["status"] == "human_required" for issue in issues.values()
    )
    inconclusive = sum(
        issue["verification"]["status"] == "inconclusive" for issue in issues.values()
    )
    attention = list(notices)
    actions: list[str] = []
    if publication_pending:
        attention.append(
            "保存時点では publication・cleanup・終了処理は未完了です。invocation の終端結果は未確定です。"
        )
        actions.append(
            "保存後の publication・cleanup・最終 state と terminal result を、実行情報に示す元の実行ログで確認してください。"
        )
    if human:
        attention.append(f"人間対応が必要な案件（human_required）: {human} 件。")
        actions.append(
            "案件一覧の Human action に従って対応し、`cmoc feedback report` で再確認してください。"
        )
    if inconclusive:
        attention.append(
            f"判定不能の案件（inconclusive）: {inconclusive} 件。最新状態の要約は incomplete です。問題の解決は確認できていません。"
        )
        # 外部解決時の任意の操作は公開一覧で案内し、判定不能だけで対応を求めない。
        if publication_pending:
            actions.append(
                "外部解決を人間が確認した案件は `cmoc feedback close <案件ID> --reason <理由>` で終了できます。"
            )
    attention.append(
        "確認範囲はこの generation の入力境界までです。未取り込みの観測や確定後の変化は確認していません。"
    )
    return ReportSummary(
        outcome,
        (
            *scope,
            f"最新状態の要約: {state_summary(issues)} / human_required: {human} 件 / inconclusive: {inconclusive} 件",
        ),
        tuple(attention),
        tuple(actions),
        verification=verification,
    )


def _original(value: str, prefix: str) -> str:
    # 改行や Markdown の記号を含む判定も原文のまま区切る。
    text = mask_feedback_text(value)
    if "\n" in text or "\r" in text:
        # 「-」だけの行は直前のラベルを Markdown の見出しに変えてしまう。
        if prefix == "- ":
            return fenced_text(text)
        return prefix.rstrip() + "\n\n" + fenced_text(text)
    return prefix + inline_code(text)


def _evidence_line(item: dict[str, str]) -> str:
    # 一行にできない場合も各フィールドの境界と内容を維持する。
    path, location, finding = (
        mask_feedback_text(item[name]) for name in ("path", "location", "finding")
    )
    if any("\n" in value or "\r" in value for value in (path, location, finding)):
        return fenced_text(f"path: {path}\nlocation: {location}\nfinding: {finding}")
    return f"- {inline_code(path)} / {inline_code(location)}: {inline_code(finding)}"


def _summary_and_impact(issue: dict[str, Any]) -> tuple[str, str]:
    # 一覧の連続する二行を、両方にまたがる引用との照合にも使う。
    return (
        f"- Summary: {_text(issue['summary'])}",
        f"- Impact: {_text(issue['impact'])}",
    )


def _verdict_lines(verification: dict[str, Any]) -> list[str]:
    # 理由から根拠、対応までを一覧と同じ並びで引用と照合できるようにする。
    lines = [_original(verification["reason"], "- Reason: "), "- Current evidence:"]
    if verification["status"] == "inconclusive":
        # 一覧用に件数を絞った参照とは別に、採用した判定根拠に全件が残る。
        evidence = verification["decision_basis"]["current_evidence"]
        lines.extend(_evidence_line(item) for item in evidence)
        if not evidence:
            lines.append(
                "  - 確認できた current evidence はありません。判定不能の理由は Reason に記載しています。"
            )
    else:
        for item in verification["current_evidence"]:
            subject = (
                item.get("path")
                or item.get("probe_id")
                or item.get("observation_id", "unknown")
            )
            lines.append(
                f"  - {_text(subject)} / {_text(item.get('location', ''))}: {_text(item.get('finding', ''))}"
            )
        lines.append(f"- Human action: {_text(verification['human_action'])}")
    return lines


def case_review_sources(issue: dict[str, Any]) -> tuple[str, ...]:
    """案件 ID のない引用の照合先として、案件一覧の表示と検証記録を返す。"""
    # 確認用の回答では、値だけでなく Markdown の行全体が引用されることもある。
    verification = issue["verification"]
    basis = verification["decision_basis"]
    # 対応待ちの一覧で省略された根拠も、判定記録から引用される可能性がある。
    human_evidence = (
        basis["current_evidence"] if verification["status"] == "human_required" else ()
    )
    return (
        issue["summary"],
        issue["impact"],
        "\n".join(_summary_and_impact(issue)),
        "\n".join(_verdict_lines(verification)),
        *(_evidence_line(entry) for entry in human_evidence),
        *(
            check[key]
            for check in basis["verification"]
            for key in ("method", "summary")
        ),
    )


def render_current_cases(
    issues: dict[str, dict[str, Any]], *, diagnostic: bool = False
) -> str:
    """案件 ID 順に最新の判定と人間が読める根拠を示す。"""
    # 終了案件と旧判定は、この一覧に混在させない。
    lines = ["## 現在の案件一覧", ""]
    selected = sorted(
        (
            issue
            for issue in issues.values()
            if issue["verification"]["status"] in {"human_required", "inconclusive"}
        ),
        key=lambda issue: (
            issue["verification"]["status"] if diagnostic else "",
            issue["case_id"],
        ),
    )
    # 診断 report は判定別に分け、各区分内の案件 ID 順を保つ。
    previous_status = None
    for issue in selected:
        verification = issue["verification"]
        status = verification["status"]
        if diagnostic and status != previous_status:
            lines.extend([f"### {status} の案件", ""])
            previous_status = status
        session_count = str(issue["affected_session_count"])
        if issue["session_digest"]["saturated"]:
            session_count += "+"
        lines.extend(
            [
                f"{'####' if diagnostic else '###'} {issue['case_id']}",
                "",
                f"- Issue ID: {issue['issue_id']}",
                f"- Latest result: {status}",
                f"- Verified at: {verification['verified_at']}",
                f"- Category: {_text(issue['category'])}",
                *_summary_and_impact(issue),
                f"- Occurrences: {issue['occurrence_count']}",
                f"- Affected sessions: {session_count}",
                f"- First observed: {issue['first_observed_at']}",
                f"- Last observed: {issue['last_observed_at']}",
            ]
        )
        lines.extend(_verdict_lines(verification))
        if status == "inconclusive":
            lines.append(
                "- 外部解決を人間が確認した場合: "
                + f'`cmoc feedback close {issue["case_id"]} --reason "外部で修正し、人間が解決を確認した"`'
            )
        lines.append("- Representative evidence:")
        lines.extend(
            f"  - {_text(json.dumps(evidence, ensure_ascii=False, sort_keys=True))}"
            for evidence in issue["representative_evidence"]
        )
        if not issue["representative_evidence"]:
            lines.append("  - none")
        lines.append("")
    if not selected:
        lines.extend(["未終了の案件はありません。", ""])
    return "\n".join(lines)


@dataclass
class CaseReviewNote:
    """同じ指摘の根拠をまとめ、判定の説明と追加の確認事項を区別する。"""

    explains_verdict: bool
    references: list[str] = field(default_factory=list)


def inconclusive_case_lines(
    issue: dict[str, Any],
    primary: Path,
    detail: Path | None,
    publication: Path,
    notes: dict[str, CaseReviewNote],
    *,
    recovery: bool,
) -> list[str]:
    """公開した判定と今回の照合を分け、案件 ID の見出しへ直接案内する。"""
    # 申告時の representative evidence や古い判定は参照しない。
    case_id = issue["case_id"]
    verification = issue["verification"]
    basis = verification["decision_basis"]
    evidence = basis["current_evidence"]
    lines = [
        f"### {case_id}",
        _original(issue["summary"], "**問題の概要**　"),
        "",
        "**今回確認できたこと**",
    ]
    if recovery:
        lines.append(
            "今回は公開した案件一覧と確定済みの記録を照合しました。以下は元の判定時の所見です。"
        )
    if not evidence:
        lines.append("- 判定に使える根拠は得られませんでした。")
    lines.extend(_evidence_line(item) for item in evidence)
    for check in basis["verification"]:
        lines.append(
            _original(
                check["method"] + "　" + check["summary"],
                f"- 検証（{check['status']}） ",
            )
        )
    # 判定を要約した説明には判定理由の原文を添え、別の確認事項に数えない。
    reason = verification["reason"]
    explanation: list[str] = []
    other: list[str] = []
    for summary, note in notes.items():
        if summary == reason:
            continue
        target = explanation if note.explains_verdict else other
        target.append(_original(summary, "- "))
        if detail:
            target.extend(_original(ref, "  - 根拠　") for ref in note.references)
    label = "**判定できなかったことと理由**"
    if explanation:
        lines.extend(["", label, *explanation, ""])
        lines.append(_original(reason, "判定理由の原文　"))
    else:
        lines.extend(["", _original(reason, label + "　")])
    if detail and reason in notes:
        lines.extend(_original(ref, "- 根拠　") for ref in notes[reason].references)
    if basis["cycle_states"]:
        lines.append(
            "再確認・再修正で同じ判定入力への復帰を繰り返し、収束しませんでした。"
        )

    # 質問や判断に必要な値・文面・引用を他の章へ分散させない。
    if other:
        lines.extend(["", "**確認事項**", *other])

    # 診断 report は report cut で固定済みのパス、詳細記録は今回の保存先を使う。
    def link(label: str, path: Path) -> str:
        # 案件 ID は英小文字・数字・ハイフン・下線だけなので見出しの fragment と一致する。
        target = quote(path.relative_to(primary.parent, walk_up=True).as_posix())
        return f"[{label}]({target}#{case_id})"

    links = [link("公開した判定理由と根拠の原文", publication)]
    if detail:
        links.append(link("今回の詳細記録", detail))
    lines.extend(["", " ・ ".join(links)])
    return lines


def publication_notice(log_path: str) -> str:
    """保存時点の未完了処理と終了時の記録先を明示する。"""
    # Immutable report へ後続処理の成功を先取りしない。
    return (
        "保存時点では publication・cleanup・終了処理は未完了です。\n"
        f"それらの処理結果と最終 state は元の実行ログ {_text(log_path)} と terminal result に記録します。\n"
        "この一覧は対応する generation の確定範囲を示します。未取り込みの観測や確定後の変化は確認していません。\n"
    )


def _text(value: object) -> str:
    # マスク済みの本文を一行へ収め、HTML 文字参照へ変換せず表示する。
    text = mask_feedback_text(str(value)).replace("\r\n", " ")
    return inline_code(text.replace("\r", " ").replace("\n", " "))
