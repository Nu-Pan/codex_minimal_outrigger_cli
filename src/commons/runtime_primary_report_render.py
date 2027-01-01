"""確定済みの実行情報から今回の詳細記録を描画する。

根拠:
- {{work-root}}/spec/app_spec/console_and_file_log.md
- {{work-root}}/spec/app_spec/sub_command/feedback_report.md
"""

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

from .runtime_errors import safe_text
from .runtime_feedback_render import render_current_cases
from .runtime_feedback_store import mask_feedback_text
from .runtime_logging import SubcommandLogger, current_subcommand_logger
from .runtime_primary_report_specs import PrimaryReportSpec, TerminalClassification
from .runtime_report_markdown import (
    ReportSummary,
    fenced_text,
    inline_code,
    markdown_sections,
    render_report_document,
    terminal_outcome,
)
from .runtime_results import TerminalResult

# 各キー・文字列の行・scalar で共通の設定を使い、encoder の再生成を省く。
_DISPLAY_JSON_ENCODER = json.JSONEncoder(ensure_ascii=False)


class _JsonObjectPairs(NamedTuple):
    """同名キーも含め、JSON object の出現順を表示用に保持する。"""

    entries: list[tuple[str, Any]]


def render_detail(
    spec: PrimaryReportSpec,
    fields: list[tuple[str, object]],
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    *,
    original_input: str | None = None,
) -> str:
    """個別 template を使い、確定済み情報だけから report を構築する。"""
    # 表示順と入力原文は全 writer と共通にし、固有結果だけを template で描画する。
    field_values = dict(fields)
    if spec.template == "feedback_invocation":
        body = feedback_invocation_lines(
            classification,
            result,
            logger,
            field_values,
        )
    elif spec.template == "doctor":
        body = _doctor_body(classification, result, logger, field_values)
    elif spec.template == "session_fork":
        body = _session_fork_body(classification, result, logger, field_values)
    elif spec.template == "refactor_fork":
        body = _refactor_fork_body(classification, result, logger, field_values)
    elif spec.template == "session_join":
        body = _session_join_body(classification, result, logger, field_values)
    elif spec.template == "session_abandon":
        body = _session_abandon_body(classification, result, logger, field_values)
    elif spec.template == "apply_fork":
        body = _apply_fork_body(classification, result, logger, field_values)
    elif spec.template == "run_join":
        body = _run_join_body(classification, result, logger, field_values)
    elif spec.template == "run_abandon":
        body = _run_abandon_body(classification, result, logger, field_values)
    else:
        body = _summary_body(classification, result, logger)
    if "join_status" in field_values:
        body.extend(join_result_lines(field_values))
    return render_report_document(
        spec.title,
        field_values,
        _report_summary(spec, classification, result, logger, field_values),
        markdown_sections(body),
        original_input=original_input,
        execution_record=execution_record_markdown(logger, fields=field_values),
    )


def _report_summary(
    spec: PrimaryReportSpec,
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> ReportSummary:
    # 詳細本文を再解析せず、runtime が確定した結果と処理段階から要点を作る。
    scope: list[str] = []
    attention = list(execution_notices(logger))
    if classification in {"error", "user_interruption"}:
        attention.extend(
            f"{name}: {_inline_text(value)}" for name, value in result.details
        )
    if logger.step_timings:
        scope.append(
            "終了時の処理段階: "
            + _step_lines(logger, classification)[-1].removeprefix("- ")
        )
    else:
        scope.append("サブコマンド固有の処理段階は未開始です。")
    if spec.template == "doctor":
        scope.append(f"doctor preprocess: {_stage_status(logger, classification)}")
        for name, label in (
            ("common_environment", "共通実行環境の検査"),
            ("config_validation", "設定の検証"),
            ("management_validation", "管理領域の検査"),
        ):
            status = _field_status(fields.get(name))
            if fields.get(name) is None or status in {
                "not_started",
                "not_completed",
                "未実行",
                "未完了",
                "失敗",
            }:
                attention.append(f"{label}は成功を確認できていません。")
    elif spec.template == "feedback_invocation":
        scope.extend(
            f"{label}: {_field_status(fields.get(name))}"
            for name, label in (
                ("wave_count", "完了 wave 数"),
                ("current_pointer_update_status", "current pointer 更新"),
                ("last_confirmed_generation", "最後に確定した generation"),
            )
        )
        if fields.get("publication_established") is not True:
            attention.append(
                "今回の invocation では最新状態を publication していません。"
            )
    elif spec.template in {"apply_fork", "refactor_fork", "run_join", "run_abandon"}:
        scope.append(
            f"run state: {_field_status(fields.get('state_before'))} → {_field_status(fields.get('state_after'))}"
        )
        if spec.template == "apply_fork":
            scope.append(
                f"Codex 終了結果: {_field_status(fields.get('codex_returncode'))}"
            )
            count = fields.get("feedback_observation_count")
            if isinstance(count, int) and count > 0:
                attention.append(observation_count_notice(count))
    elif spec.template.startswith("session_"):
        scope.append(
            f"session state: {_field_status(fields.get('session_state_before'))} → {_field_status(fields.get('session_state_after'))}"
        )
    elif "case_id" in fields:
        scope.append(
            f"close publication: {_field_status(fields.get('publication_status'))}"
        )
        scope.append(f"cleanup: {_field_status(fields.get('cleanup'))}")
        latest_summary = fields.get("latest_state_summary")
        if latest_summary is not None:
            attention.append(
                f"現在の案件の要約: {latest_summary}。close 自体の成否とは別です。"
            )
    actions = result.next_actions
    if not actions and classification == "error":
        actions = ("診断ログと失敗した処理を確認してから再実行してください。",)
    return ReportSummary(
        terminal_outcome(classification),
        tuple(scope),
        tuple(dict.fromkeys(attention)),
        actions,
    )


def observation_count_notice(count: int) -> str:
    """受理した observation を、未判定の問題内容として要約する。"""
    # 件数を workload の成否や解決判定へ読み替えない。
    return (
        f"新規 feedback observation: {count} 件。問題内容は実行記録を確認してください。"
    )


def join_result_lines(fields: dict[str, object]) -> list[str]:
    """最外側の report に、実際の join 段階と回収結果を掲載する。"""
    # null の commit と未実行を混同せず、処理の status を併記する。
    names = (
        "join_status",
        "join_preconditions",
        "join_diff_validation",
        "unexpected_reasons",
        "merge_status",
        "run_join_commit",
        "post_join_hook",
        "refactor_state_sync_status",
        "refactor_state_sync_commit",
        "workload_post_join",
        "state_reset",
        "state_after",
        "cleanup",
        "process_stop",
        "merge_rollback",
        "failure_stage",
        "remaining_resources",
        "remaining_changes",
        "recovery_error",
    )
    return [
        "## Join と終了処理",
        *(f"- {name}: {inline_code(_inline_text(fields.get(name)))}" for name in names),
        # 明示 join の個別 report には既に同じ詳細がある。
        *(
            []
            if fields.get("operation") == "join"
            else resolution_lines(fields.get("conflict_resolution"))
        ),
    ]


def resolution_lines(resolution: object) -> list[str]:
    """各回の検査と回答を原文のまま追えるように、両 join の記録を共通表示する。"""
    # 改行やコードフェンスを含む診断も Markdown の別セクションとして解釈させない。
    if not resolution:
        return []
    proposal = (
        resolution.get("proposal_status") if isinstance(resolution, dict) else None
    )
    notices = {
        "saved": "独立した変更の差分案を保存しました。未取り込みです。利用前に各回の回答と検査結果を確認してください。",
        "none": "再利用できる独立した差分はありません。",
        "pending": "差分案の保存が未確認のため、作業ツリーの変更を保持しています。",
        "failed": "差分案の保存を確認できず、作業ツリーの復旧が未完了です。",
    }
    return [
        "## Conflict resolution",
        *([notices[proposal]] if proposal in notices else []),
        *fenced_text(_render_structured_value(resolution)).split("\n"),
    ]


def execution_notices(
    logger: SubcommandLogger | None,
    *,
    saved_events: tuple[dict[str, Any], ...] = (),
) -> tuple[str, ...]:
    """掲載対象の実行で確認した warning と新規 observation を要約する。"""
    # 復旧時は元の実行の event を渡し、現在の実行へ付け替えない。
    events = (*saved_events, *(logger.event_records() if logger else ()))
    notices = list(logger.warning_messages) if logger else []
    notices.extend(
        str(event["message"])
        for event in events
        if event.get("event") == "warning" and isinstance(event.get("message"), str)
    )
    count = len(
        {
            event.get("observation_id")
            for event in events
            if event.get("event") == "feedback_observation_accepted"
        }
    )
    if count:
        notices.append(observation_count_notice(count))
    return tuple(dict.fromkeys(notices))


def saved_execution_notices(log_path: Path, execution_id: str) -> tuple[str, ...]:
    """固定済み report の所有実行から注意事項を取得し、再開実行と区別する。"""
    # 現在の実行と一致しない場合も、指示原文ではなく元の診断 event だけを読む。
    logger = current_subcommand_logger()
    if (
        logger is not None
        and logger.execution_id == execution_id
        and logger.path == log_path
    ):
        return execution_notices(logger)
    try:
        events = tuple(
            json.loads(line)
            for line in log_path.read_text(encoding="utf-8").splitlines()
        )
        if not all(isinstance(event, dict) for event in events):
            raise ValueError("invalid execution log")
    except OSError, ValueError:
        return ("元の実行ログを取得できないため、実行上の warning は未確認です。",)
    return execution_notices(None, saved_events=events)


def _call_outcome(
    call: dict[str, Any], fields: dict[str, object], confirmed: set[str]
) -> str:
    # 出力の受理と、個別処理での変更・判定の確定は別に扱う。
    if call.get("status") != "succeeded":
        return "不受理。この回答を成果に採用していません。"
    path = call.get("call_log_path")
    if path in confirmed or call.get("agent_call_id") in confirmed:
        return "受理。処理単位を確定しました。"
    if fields.get("unconfirmed_work_rolled_back") and str(
        call.get("purpose", "")
    ).startswith(("refactor: ", "decision apply ")):
        return "受理。未確定の作業は取り消しました。"
    if fields.get("review_status"):
        return (
            "受理（確認結果）"
            if fields["review_status"] == "accepted"
            else "確認結果は未受理"
        )
    return "受理。成果の確定・取消は詳細結果を参照してください。"


def execution_record_markdown(
    logger: SubcommandLogger | None,
    *,
    saved_events: tuple[dict[str, Any], ...] = (),
    execution_id: str | None = None,
    subcommand_log_path: Path | None = None,
    fields: dict[str, object] | None = None,
) -> str:
    """各 Codex call の最終出力と新規 observation を実行記録として掲載する。"""
    owner_id = execution_id or (logger.execution_id if logger is not None else None)
    owner_log = subcommand_log_path or (logger.path if logger is not None else None)
    lines = [
        "## 実行記録",
        "",
        f"実行 ID: {owner_id or 'unavailable'}",
        f"診断ログ: {_path_code_span(owner_log) if owner_log else 'unavailable'}",
        "",
        "### Codex 最終出力",
        "",
    ]
    events = (*saved_events, *(logger.event_records() if logger else ()))
    fields = fields or {}
    units = fields.get("confirmed_unit_calls")
    confirmed = set(units) if isinstance(units, list) else set()
    stages = fields.get("apply_stages")
    if isinstance(stages, dict):
        confirmed.update(
            stage["call_log"]
            for stage in stages.values()
            if stage.get("confirmed") and stage.get("call_log")
        )
    for event in events:
        if event.get("event") == "feedback_issue_committed" and event.get("audit"):
            confirmed.add(event["audit"]["agent_call_id"])
    calls = (event for event in events if event.get("event") == "codex_call")
    seen: set[str] = set()
    rendered_output = False
    for call in calls:
        # 起動不能・取消・出力なしでも、試行ごとの指示と終了状況を残す。
        identifier = call.get("codex_call_id", "未取得")
        status = call.get("status", "不明")
        lines.extend(
            [
                f"#### 呼び出し {identifier}（{_inline_text(call.get('purpose', '用途未取得'))}）",
                "",
                f"- agent call ID: {call.get('agent_call_id') or '未取得'}",
                f"- 実行状態: {status} / 終了コード: {call.get('returncode')}",
                f"- 呼び出しログ: {inline_code(str(call.get('call_log_path') or '未取得'))}",
            ]
        )
        prompt = call.get("prompt_log_path")
        if isinstance(prompt, str) and Path(prompt).is_file():
            lines.extend(
                [
                    "",
                    "指示全文",
                    "",
                    fenced_text(Path(prompt).read_text(encoding="utf-8", newline="")),
                    "",
                ]
            )
        value = call.get("output_path")
        if not isinstance(value, str) or not Path(value).is_file():
            lines.extend(["最終回答なし（未受理）", ""])
            continue
        if value in seen:
            lines.extend([f"出力は既出: {inline_code(value)}", ""])
            continue
        seen.add(value)
        path = Path(value)
        lines.append("出力の受理: " + _call_outcome(call, fields, confirmed))
        is_structured = isinstance(call.get("schema_path"), str)
        try:
            content = path.read_text(encoding="utf-8", newline="")
        except UnicodeDecodeError:
            content = path.read_text(
                encoding="utf-8",
                errors="backslashreplace" if is_structured else "replace",
            )
            invalid_utf8 = True
        else:
            invalid_utf8 = False
        display = content
        notes: list[str] = []
        if is_structured:
            # 受理判定には触れず、call ごとの保存済み原文を report 用にだけ整える。
            if call.get("status") in {
                "output_correction_requested",
                "structured_output_validation_failed",
            }:
                notes.append("検証不合格（正式な結果ではありません）。")
            elif call.get("status") != "succeeded":
                notes.append("正式な結果ではありません。")
            if invalid_utf8:
                notes.append("JSON として解析できません。取得できた原文を示します。")
            else:
                try:
                    parsed = json.loads(
                        content,
                        object_pairs_hook=_JsonObjectPairs,
                        parse_float=Decimal,
                        parse_constant=_reject_json_constant,
                    )
                except ValueError, RecursionError:
                    notes.append(
                        "JSON として解析できません。取得できた原文を示します。"
                    )
                else:
                    display = _render_structured_value(parsed)
        fence = _code_fence(display)
        rendered_output = True
        lines.extend(
            [
                f"出力: {_path_code_span(path)}",
                *notes,
                "",
                fence + "text",
                display,
                fence,
                "",
            ]
        )
    if not rendered_output:
        lines.extend(["取得済みの最終出力はありません。", ""])
    lines.extend(["### 新規 feedback observation", ""])
    observations = [
        event
        for event in events
        if event.get("event") == "feedback_observation_accepted"
    ]
    for observation in observations:
        content = mask_feedback_text(
            json.dumps(observation["payload"], ensure_ascii=False, indent=2)
        )
        fence = _code_fence(content)
        lines.extend(
            [str(observation["observation_id"]), "", fence + "json", content, fence, ""]
        )
    if not observations:
        lines.extend(["新規に受理された observation はありません。", ""])
    return "\n".join(lines)


def _reject_json_constant(value: str) -> None:
    """JSON 仕様外の非有限数を表示上も有効な JSON と誤認しない。"""
    # Python の json.loads は標準外の NaN/Infinity を既定で受け取る。
    raise ValueError(f"non-standard JSON constant: {value}")


def _render_structured_value(value: Any) -> str:
    """JSON の階層と型を保ち、文字列内の改行だけを実際の改行にする。"""
    # parse 済みの値だけをたどり、深い JSON でも再帰上限で report を失わない。
    fragments: list[str] = []
    pending: list[tuple[str, Any, int]] = [("value", value, 0)]
    while pending:
        kind, current, depth = pending.pop()
        if kind == "text":
            fragments.append(current)
        elif isinstance(current, (_JsonObjectPairs, dict, list)):
            entries: list[Any]
            if isinstance(current, (_JsonObjectPairs, dict)):
                is_object = True
                entries = (
                    list(current.items())
                    if isinstance(current, dict)
                    else current.entries
                )
                opening, closing = "{", "}"
            else:
                is_object = False
                entries = current
                opening, closing = "[", "]"
            if not entries:
                fragments.append("{}" if is_object else "[]")
                continue
            fragments.append(opening + "\n")
            pending.append(("text", "\n" + "  " * depth + closing, 0))
            # 配列を複製せず参照し、兄弟要素のインデントは一度だけ作る。
            indent = "  " * (depth + 1)
            last_index = len(entries) - 1
            for index in range(last_index, -1, -1):
                prefix = indent
                if is_object:
                    key, item = entries[index]
                    prefix += _display_json_string(str(key)) + ": "
                else:
                    item = entries[index]
                if index < last_index:
                    pending.append(("text", ",\n", 0))
                pending.append(("value", item, depth + 1))
                pending.append(("text", prefix, 0))
        elif isinstance(current, str):
            fragments.append(_display_json_string(current))
        elif isinstance(current, Decimal):
            fragments.append(str(current))
        else:
            fragments.append(_DISPLAY_JSON_ENCODER.encode(current))
    # surrogate の可視化は描画全体で一度だけ行い、キー・文字列の各行で反復しない。
    return "".join(fragments).encode("utf-8", errors="backslashreplace").decode("utf-8")


def _display_json_string(value: str) -> str:
    """引用符とバックスラッシュを区切りと区別して一度だけ表示する。"""
    # 改行のないキー・文字列は、行分割と引用符の組み直しを省く。
    if "\n" not in value:
        return _DISPLAY_JSON_ENCODER.encode(value)
    # 改行で先に分割し、元のリテラル \\n を再解釈しない。
    segments = [
        _DISPLAY_JSON_ENCODER.encode(segment)[1:-1] for segment in value.split("\n")
    ]
    return '"' + "\n".join(segments) + '"'


def _code_fence(value: str) -> str:
    """本文中の backtick run より長い Markdown fence を選ぶ。"""
    # 文字列の内容を escape せず掲載できる区切りを選ぶ。
    return "`" * max(
        3, 1 + max((len(run) for run in re.findall(r"`+", value)), default=0)
    )


def _path_code_span(path: Path) -> str:
    """元の出力 path の backtick も保持して参照として示す。"""
    # report 内の他の一行表示と同じ区切りを使う。
    return inline_code(safe_text(path.resolve(strict=False)))


def feedback_statuses(logger: SubcommandLogger) -> dict[str, object]:
    """publication point の log event だけから feedback の実行状況を返す。"""
    events = logger.event_records()
    published = any(
        event.get("event") == "feedback_report_published"
        or (
            event.get("event") == "feedback_state_retained"
            and event.get("publication_established") is True
        )
        for event in events
    )
    incomplete = any(
        event.get("event") in {"feedback_report_published", "feedback_state_retained"}
        and (
            event.get("event") != "feedback_state_retained"
            or event.get("publication_established") is True
        )
        and event.get("result") == "incomplete"
        for event in events
    )
    return {
        "normal_publication_status": (
            "completed" if published and not incomplete else "not_completed"
        ),
        "incomplete_diagnostic_status": "completed" if incomplete else "not_completed",
        "current_pointer_update_status": "completed" if published else "not_completed",
    }


def execution_step_lines(
    logger: SubcommandLogger,
    classification: TerminalClassification,
) -> list[str]:
    """別の primary report writer へ実行済み step の要約を渡す。"""
    return _step_lines(logger, classification)


def related_log_lines(logger: SubcommandLogger) -> list[str]:
    """別の primary report writer へ診断用・Codex call log 一覧を渡す。"""
    return _log_lines(logger)


def _summary_body(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
) -> list[str]:
    """通常の機械的 invocation summary を要点先行で描画する。"""
    return [
        "## 実行段階",
        *_step_lines(logger, classification),
        *_standard_tail(classification, result, logger),
    ]


def _standard_tail(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
) -> list[str]:
    """全 fallback report に共通する終端、警告、次操作、ログを描画する。"""
    return [
        "## 終端結果",
        *_terminal_lines(classification, result),
        "## warning とエラー",
        *_warning_error_lines(classification, result, logger),
        "## 次の操作",
        *([f"- {action}" for action in result.next_actions] or ["- なし"]),
        "## 関連ログ",
        *_log_lines(logger),
    ]


def _doctor_body(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> list[str]:
    """doctor preprocess の実行有無と結果を fallback report に残す。"""
    # 設定の値や認証情報を載せず、確認した条件と各段階の結果を示す。
    return [
        "## doctor preprocess",
        f"- 検査と修復: `{_stage_status(logger, classification)}`",
        f"- 共通実行環境: `{_field_status(fields.get('common_environment'))}`",
        f"- 管理領域: `{_field_status(fields.get('management_validation'))}`",
        f"- 管理ファイルの修復 commit: `{_field_status(fields.get('management_commit'))}`",
        "## 設定ファイル",
        f"- 対象ファイル: `{_field_status(fields.get('config_path'))}`",
        f"- ファイル: `{_field_status(fields.get('config_generation'))}`",
        f"- 検証: `{_field_status(fields.get('config_validation'))}`",
        f"- 保存: `{_field_status(fields.get('config_saved'))}`",
        "- 検査条件: 設定の構造と型、呼び出し種別ごとの設定、provider 定義と参照の整合性。",
        f"- 確認済みの呼び出し種別数: `{_field_status(fields.get('config_call_count'))}`",
        f"- 確認済みの provider 数: `{_field_status(fields.get('config_provider_count'))}`",
        "## 保証範囲",
        f"- 対象 work-root: `{_field_status(fields.get('work_root'))}`",
        "- 成功時は検査時点の共通実行環境・保存設定・管理状態と作業用ディレクトリの利用可能性を保証します。",
        "- 個別コマンドの実行条件、provider の稼働・認証は確認対象外です。",
        *_standard_tail(classification, result, logger),
    ]


def _session_fork_body(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> list[str]:
    """session fork の branch、state、rollback の確定値を描画する。"""
    session_branch = fields.get("session_branch")
    state_after = fields.get("session_state_after")
    branch_status = (
        "completed"
        if state_after == "active"
        else "未確認"
        if session_branch is not None
        else "未実行"
    )
    state_status = "completed" if state_after is not None else "未実行"
    return [
        "## branch の作成と checkout",
        f"- home branch: `{_field_status(fields.get('home_branch'))}`",
        f"- session branch: `{_field_status(session_branch)}`",
        f"- fork commit: `{_field_status(fields.get('session_fork_commit'))}`",
        f"- branch 作成と checkout: `{branch_status}`",
        "## session state file と状態遷移",
        f"- session state file 作成と保存: `{state_status}`",
        "- session state file path: `not_fixed`",
        "- session state: "
        f"`{_field_status(fields.get('session_state_before'))}` -> "
        f"`{_field_status(state_after)}`",
        "## rollback と残存資源",
        f"- rollback: `{_operation_status(fields.get('rollback_status'), classification)}`",
        "- 残存 branch・state file: `未確認`",
        *_standard_tail(classification, result, logger),
    ]


def _submission_lines(logger: SubcommandLogger) -> list[str]:
    # 実行記録の最終回答とは別に、各 call の受付・確定と二種類の失敗を表示する。
    lines = []
    for event in logger.event_records():
        match event.get("event"):
            case "feedback_issue_submission":
                receipt = event.get("submission")
                status = (
                    f"{receipt['kind']} ({receipt['validation_id']})"
                    if receipt
                    else "未提出"
                )
                operation = "再確認" if event["recheck"] else "修正"
                confirmed = "確定" if event["confirmed"] else "未確定"
                lines.append(
                    f"- {operation} `{event['issue_id']}`　提出状況 {status}、判定 {confirmed}"
                )
                if event.get("submitted_result") is not None:
                    lines.append(
                        fenced_text(
                            mask_feedback_text(
                                json.dumps(
                                    event["submitted_result"],
                                    ensure_ascii=False,
                                    indent=2,
                                )
                            ),
                            "json",
                        )
                    )
            case "feedback_issue_committed":
                lines.append(f"- 確定した判定と検査 {inline_code(event['issue_id'])}")
                lines.append(
                    fenced_text(
                        mask_feedback_text(
                            json.dumps(
                                {
                                    "result": event["result"],
                                    "audit": event.get("audit"),
                                },
                                ensure_ascii=False,
                                indent=2,
                            )
                        ),
                        "json",
                    )
                )
            case "feedback_issue_failed":
                failure = event["result"]
                detail = mask_feedback_text(json.dumps(failure, ensure_ascii=False))
                lines.append(f"- 報告された作業失敗 {inline_code(detail)}")
            case "feedback_issue_processing_failed":
                reason = mask_feedback_text(str(event["error"]))
                lines.append(
                    f"- 処理の失敗 `{event['issue_id']}` ({event['stage']}) {inline_code(reason)}"
                )
    return ["## 修正用 MCP の提出と判定", *lines] if lines else []


def feedback_invocation_lines(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> list[str]:
    """feedback publication と混同しない invocation summary を描画する。"""
    # 実行情報と同じ確定済み publication 状態を本文にも使う。
    cases = fields.get("current_cases")
    publication = []
    if fields.get("publication_established") and isinstance(cases, dict):
        publication = [
            "## Publication",
            f"- publication report: {inline_code(str(fields['publication_report']))}",
            (
                "- 復旧にあたり、元の判定時点の案件一覧と公開済み generation を照合しました。案件の再判定は行っていません。"
                if fields.get("publication_execution_id")
                and fields["publication_execution_id"] != fields["execution_id"]
                else "- この一覧は publication が確定した generation の時点を示します。"
            ),
            "",
            render_current_cases(cases),
        ]
    return [
        "この report は feedback publication または active state ではありません。",
        "## 実行段階",
        *_step_lines(logger, classification),
        "## 確定済みの部分結果",
        f"- 正常 publication: `{_field_status(fields.get('normal_publication_status'))}`",
        f"- incomplete 診断: `{_field_status(fields.get('incomplete_diagnostic_status'))}`",
        f"- current pointer 更新: `{_field_status(fields.get('current_pointer_update_status'))}`",
        "## checkpoint と部分結果",
        f"- report cut: `{_field_status(fields.get('report_cut_id'))}`",
        "- normalization checkpoint: "
        f"`{_field_status(fields.get('normalization_checkpoint_count'))}`",
        "- remediation checkpoint: "
        f"`{_field_status(fields.get('remediation_checkpoint_count'))}`",
        f"- 確定済み部分結果: `{_field_status(fields.get('partial_result_count'))}`",
        *(
            [
                "## 再確認待ち",
                "- 判定入力が変わったため、今回の結果は公開していません。修正の取り込みは保持しています。",
                f"- 対象 issue: `{_field_status(fields['recheck_pending_issues'])}`",
                "- 観測と直前の active record を保持し、次回 report で全候補を再確認します。",
            ]
            if fields.get("recheck_pending_issues")
            else []
        ),
        *_submission_lines(logger),
        *publication,
        "## 維持した state と未実行処理",
        f"- 最後に確定した generation/report: `{_field_status(fields.get('last_confirmed_generation'))}`",
        f"- この run の publication 成立: `{_field_status(fields.get('publication_established'))}`",
        f"- processing status: `{_field_status(fields.get('processing_status'))}`",
        f"- cleanup: `{_feedback_cleanup_status(logger, fields)}`",
        "- 再開可能な report cut と checkpoint の詳細は診断用ログを参照してください。",
        "## warning とエラー",
        *_warning_error_lines(classification, result, logger),
        "## 次の操作",
        *(
            [f"- {action}" for action in result.next_actions]
            or ["- 共通の冒頭に確定した操作を示します。"]
        ),
        "## 関連ログ",
        *_log_lines(logger),
    ]


def _refactor_fork_body(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> list[str]:
    """refactor 固有 report の未確定項目を fallback でも明示する。"""
    not_fixed = "not_fixed"
    return [
        "## Current fork",
        f"- stage: {_field_status(fields.get('refactor_stage'))}",
        f"- completed cycles / current cycle / cycle counts: {not_fixed}",
        f"- processed targets: {not_fixed}",
        f"- uninvestigated targets: {not_fixed}",
        "## Processing units",
        f"- {not_fixed}",
        "## Unresolved targets",
        f"- count: {not_fixed}",
        "- paths:",
        f"  - {not_fixed}",
        "## Latest unresolved reports",
        f"- {not_fixed}",
        "## Change summary",
        f"- {not_fixed}",
        "## Test timing",
        "- baseline / full test duration / reduction: not measured",
        "## Startup and rollback",
        f"- {_field_status(fields.get('rollback_status'))}",
        "## 終端結果",
        *_terminal_lines(classification, result),
        "## warning とエラー",
        *_warning_error_lines(classification, result, logger),
        "## 次の操作",
        *([f"- {action}" for action in result.next_actions] or ["- なし"]),
        "## 関連ログ",
        *_log_lines(logger),
    ]


def _session_join_body(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> list[str]:
    """session join 固有の実行要約を、確定済み情報だけから描画する。"""
    merge_status = _operation_status(fields.get("merge_status"), classification)
    conflict_paths = fields.get("conflict_paths")
    if isinstance(conflict_paths, list):
        conflict_lines = [f"- `{_inline_text(path)}`" for path in conflict_paths] or [
            "- なし"
        ]
    else:
        conflict_lines = [
            (
                "- 未実行"
                if fields.get("merge_status") is None
                else "- conflict は発生していません。"
            )
        ]
    conflict_call_status = fields.get("conflict_resolution_status")
    if conflict_call_status == "not_needed":
        conflict_call = "未実行（内容競合なし）"
    elif conflict_call_status is None:
        conflict_call = (
            "未実行（conflict なし）"
            if fields.get("merge_status") == "completed"
            else "未実行"
        )
    else:
        conflict_call = _operation_status(conflict_call_status, classification)
    conflict_result = _operation_status(
        fields.get("conflict_resolution_result"), classification
    )
    agent_report = fields.get("conflict_agent_report")
    if isinstance(agent_report, str) and agent_report.strip():
        fence = "`" * max(
            3, 1 + max((len(run) for run in re.findall(r"`+", agent_report)), default=0)
        )
        agent_lines = [fence + "text", agent_report.rstrip("\n"), fence]
    else:
        agent_lines = ["- 未実行または出力なし"]
    incidental = fields.get("conflict_incidental_paths")
    incidental_lines = (
        [f"- `{_inline_text(path)}`" for path in incidental]
        if isinstance(incidental, list) and incidental
        else ["- なし"]
    )
    state_before = _field_status(fields.get("session_state_before"))
    state_after = _field_status(fields.get("session_state_after"))
    return [
        "## 事前検証",
        *_step_lines(logger, classification),
        "## branch 切替と merge",
        f"- session branch: `{_field_status(fields.get('session_branch'))}`",
        f"- home branch: `{_field_status(fields.get('home_branch'))}`",
        "- branch 切替: "
        f"`{_operation_status(fields.get('branch_switch_status'), classification)}`",
        "- 準備前の session branch HEAD: "
        f"`{_field_status(fields.get('session_branch_head_before_merge'))}`",
        "- 基準 home branch HEAD: "
        f"`{_field_status(fields.get('home_branch_head_before_merge'))}`",
        "- 準備完了 session HEAD: "
        f"`{_field_status(fields.get('prepared_session_head'))}`",
        f"- merge 結果: `{merge_status}`",
        f"- 作成した merge commit: `{_field_status(fields.get('merge_commit'))}`",
        "- 取り込み成立の home commit: "
        f"`{_field_status(fields.get('imported_home_commit'))}`",
        f"- 取り込み成立の tree: `{_field_status(fields.get('imported_home_tree'))}`",
        "- session 側の準備: "
        f"`{_operation_status(fields.get('session_preparation'), classification)}`",
        "- 準備の取消: "
        f"`{_operation_status(fields.get('merge_rollback'), classification)}`",
        "## conflict 解消",
        "- conflict path:",
        *conflict_lines,
        f"- conflict 解消用 agent call: `{conflict_call}`",
        f"- 機械検査後の merge 確定: `{conflict_result}`",
        "### agent の回答",
        *agent_lines,
        "### 付随編集",
        *incidental_lines,
        *resolution_lines(fields.get("conflict_resolution")),
        "## state 遷移",
        f"- session state: `{state_before}` -> `{state_after}`",
        "- state 更新: "
        f"`{_operation_status(fields.get('state_update_status'), classification)}`",
        "## session branch の cleanup",
        "- cleanup: "
        f"`{_operation_status(fields.get('session_branch_cleanup_status'), classification)}`",
        "## 終端結果",
        *_terminal_lines(classification, result),
        "## warning とエラー",
        *_warning_error_lines(classification, result, logger),
        "## 次の操作",
        *([f"- {action}" for action in result.next_actions] or ["- なし"]),
        "## 関連ログ",
        *_log_lines(logger),
    ]


def _session_abandon_body(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> list[str]:
    """session abandon の対象、state、cleanup、rollback を描画する。"""
    state_after = fields.get("session_state_after")
    cleanup = _detail_or_field(fields, result, "cleanup")
    cleanup_status = _operation_status(cleanup, classification)
    if cleanup is None and state_after == "abandoned":
        cleanup_status = "completed"
    return [
        "## 破棄対象",
        f"- session branch: `{_field_status(fields.get('session_branch'))}`",
        f"- home branch: `{_field_status(fields.get('home_branch'))}`",
        "- branch 上の commit: "
        f"`{_field_status(fields.get('abandoned_branch_start_commit'))}`",
        "## branch 切替と state 遷移",
        f"- home branch への切替: `{_branch_switch_status(fields, classification)}`",
        "- session state: "
        f"`{_field_status(fields.get('session_state_before'))}` -> "
        f"`{_field_status(state_after)}`",
        f"- state 更新: `{_state_update_status(state_after)}`",
        "## branch 削除と cleanup",
        f"- branch 削除と cleanup: `{cleanup_status}`",
        f"- cleanup detail: `{_field_status(cleanup)}`",
        "## rollback と残存資源",
        f"- rollback: `{_operation_status(fields.get('rollback_status'), classification)}`",
        "- 残存 branch・state file: `未確認`",
        *_standard_tail(classification, result, logger),
    ]


def _apply_fork_body(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> list[str]:
    """decision apply の run、差分、Codex、feedback を描画する。"""
    return [
        "## run",
        f"- run kind: `{_field_status(fields.get('run_kind'))}`",
        f"- session branch: `{_field_status(fields.get('session_branch'))}`",
        f"- session fork commit: `{_field_status(fields.get('session_fork_commit'))}`",
        f"- run branch: `{_field_status(fields.get('run_branch'))}`",
        f"- run fork commit: `{_field_status(fields.get('run_fork_commit'))}`",
        f"- run worktree: `{_field_status(fields.get('run_worktree'))}`",
        "- state: "
        f"`{_field_status(fields.get('state_before'))}` -> "
        f"`{_field_status(fields.get('state_after'))}`",
        f"- completion reason: `{_field_status(fields.get('completion_reason'))}`",
        "## 追従差分と Codex result",
        f"- diff base commit: `{_field_status(fields.get('diff_base_commit'))}`",
        f"- Codex returncode: `{_field_status(fields.get('codex_returncode'))}`",
        f"- changed paths: `{_field_status(fields.get('changed_paths'))}`",
        "## feedback observation",
        "- accepted observation count: "
        f"`{_field_status(fields.get('feedback_observation_count'))}`",
        f"- accepted observations: `{_field_status(fields.get('feedback_observations'))}`",
        *_standard_tail(classification, result, logger),
    ]


def _run_join_body(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> list[str]:
    """run join の差分検査、取り込み、hook、state、cleanup を描画する。"""
    run_join_commit = _detail_or_field(fields, result, "run_join_commit")
    return [
        "## run join",
        f"- run kind: `{_field_status(fields.get('run_kind'))}`",
        f"- session branch: `{_field_status(fields.get('session_branch'))}`",
        f"- run branch: `{_field_status(fields.get('run_branch'))}`",
        f"- run worktree: `{_field_status(fields.get('run_worktree'))}`",
        "- state: "
        f"`{_field_status(fields.get('state_before'))}` -> "
        f"`{_field_status(fields.get('state_after'))}`",
        "## 差分検査と merge / no-op join",
        f"- run fork commit: `{_field_status(fields.get('run_fork_commit'))}`",
        f"- run join commit: `{_field_status(run_join_commit)}`",
        f"- 差分検査: `{_field_status(fields.get('join_diff_validation'))}`",
        f"- 想定外差分: {inline_code(_inline_text(fields.get('unexpected_reasons')))}",
        "- merge または no-op join: "
        f"`{_operation_status(run_join_commit, classification)}`",
        "## post-join と cleanup",
        f"- post-join hook: `{_field_status(fields.get('post_join_hook'))}`",
        f"- refactor state 同期: `{_field_status(fields.get('refactor_state_sync_commit'))}`",
        f"- cleanup: `{_field_status(fields.get('cleanup'))}`",
        f"- 残存資源: {inline_code(_field_status(fields.get('remaining_resources')))}",
        *_standard_tail(classification, result, logger),
    ]


def _run_abandon_body(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
    fields: dict[str, object],
) -> list[str]:
    """run abandon の process、対象、state、cleanup を描画する。"""
    return [
        "## process と cleanup",
        f"- process stop: `{_field_status(fields.get('process_stop'))}`",
        f"- worktree: `{_field_status(fields.get('run_worktree'))}`",
        f"- branch: `{_field_status(fields.get('run_branch'))}`",
        f"- worktree removed: `{_field_status(fields.get('worktree_removed'))}`",
        f"- branch removed: `{_field_status(fields.get('branch_removed'))}`",
        f"- cleanup: `{_field_status(fields.get('cleanup'))}`",
        "- 残存資源: `未確認`",
        "## state 遷移",
        "- state: "
        f"`{_field_status(fields.get('state_before'))}` -> "
        f"`{_field_status(fields.get('state_after'))}`",
        *_standard_tail(classification, result, logger),
    ]


def _detail_or_field(
    fields: dict[str, object], result: TerminalResult, name: str
) -> object:
    """report context を優先し、terminal result の detail を補う。"""
    if name in fields:
        return fields[name]
    return next(
        (value for detail_name, value in result.details if detail_name == name), None
    )


def _operation_status(value: object, classification: TerminalClassification) -> str:
    """operation の未実行・失敗・完了を report 用の短い値へ変換する。"""
    if value is None:
        return "未実行"
    if value == "started":
        return "失敗または未完了" if classification == "error" else "実行中"
    if value == "not_confirmed":
        return "未確認"
    return _inline_text(value)


def _branch_switch_status(
    fields: dict[str, object], classification: TerminalClassification
) -> str:
    """branch 名から switch の実行を推測せず、確定可能な状態だけを示す。"""
    if fields.get("session_state_after") == "abandoned":
        return "completed"
    if fields.get("home_branch") is None:
        return "未実行"
    return _operation_status("not_confirmed", classification)


def _state_update_status(value: object) -> str:
    """state の値を、更新操作の status として安全に表示する。"""
    return "completed" if value is not None else "未実行"


def _stage_status(
    logger: SubcommandLogger, classification: TerminalClassification
) -> str:
    """step 記録から doctor preprocess の実行状態を要約する。"""
    doctor_steps = [
        step for step in logger.step_timings if "doctor preprocess" in step.description
    ]
    if not doctor_steps:
        return "未実行"
    step = doctor_steps[-1]
    if classification == "error" and logger.step_timings[-1] is step:
        return "error"
    if classification == "user_interruption" and logger.step_timings[-1] is step:
        return "user_interruption"
    return "completed" if step.elapsed_sec is not None else "started"


def _step_lines(
    logger: SubcommandLogger, classification: TerminalClassification
) -> list[str]:
    """開始済み step だけを、最終 step の終端状態とともに列挙する。"""
    if not logger.step_timings:
        return ["- サブコマンド固有の処理段階は未開始"]
    lines: list[str] = []
    last_index = len(logger.step_timings) - 1
    for index, step in enumerate(logger.step_timings):
        if index == last_index and classification == "error":
            status = "error"
        elif index == last_index and classification == "user_interruption":
            status = "user_interruption"
        elif step.elapsed_sec is None:
            status = "started"
        else:
            status = "completed"
        lines.append(f"- `{step.index}` {step.description}: `{status}`")
    return lines


def _terminal_lines(
    classification: TerminalClassification, result: TerminalResult
) -> list[str]:
    """共通分類とサブコマンド固有結果を簡潔に描画する。"""
    lines = [f"- terminal classification: `{classification}`"]
    if result.result is not None:
        lines.append(f"- result: `{_inline_text(result.result)}`")
    if result.completion_reason is not None:
        lines.append(f"- completion_reason: `{_inline_text(result.completion_reason)}`")
    lines.extend(f"- {name}: `{_inline_text(value)}`" for name, value in result.details)
    return lines


def _warning_error_lines(
    classification: TerminalClassification,
    result: TerminalResult,
    logger: SubcommandLogger,
) -> list[str]:
    """確定した warning と error/interruption detail を描画する。"""
    lines = [f"- warning: {_inline_text(value)}" for value in logger.warning_messages]
    if classification in {"error", "user_interruption"}:
        lines.extend(
            f"- {name}: `{_inline_text(value)}`" for name, value in result.details
        )
    return lines or ["- なし"]


def _feedback_cleanup_status(
    logger: SubcommandLogger, fields: dict[str, object]
) -> str:
    """publication 後の cleanup が未完了かを invocation summary に示す。

    根拠: {{work-root}}/spec/app_spec/sub_command/feedback_report.md
    """
    # 復旧時には今回の実行に公開イベントがなくても、後処理の実績は確定する。
    if fields.get("publication_established") and fields.get("cleanup"):
        return _field_status(fields["cleanup"])
    events = logger.event_records()
    published = any(
        event.get("event") == "feedback_report_published" for event in events
    )
    if not published:
        return "not_started"
    if (
        any(
            event.get("event")
            in {"feedback_report_cleanup_failed", "feedback_report_interrupted"}
            for event in events
        )
        or fields.get("processing_status") == "publication_ready"
    ):
        return "not_completed"
    return "completed"


def _log_lines(logger: SubcommandLogger) -> list[str]:
    """診断用 subcommand log と実行済み Codex call log を列挙する。"""
    lines = [f"- 診断用サブコマンドログ: `{_inline_text(logger.path)}`"]
    for event in logger.codex_call_records():
        call_path = event.get("call_log_path")
        if not isinstance(call_path, str):
            continue
        purpose = _inline_text(event.get("purpose", "Codex call"))
        status = _inline_text(event.get("status", "unknown"))
        lines.append(
            f"- Codex call ({purpose}, {status}): `{_inline_text(Path(call_path))}`"
        )
    return lines


def _inline_text(value: object) -> str:
    """任意の確定値を Markdown の一行へ安全に収める。"""
    if isinstance(value, Path):
        text = safe_text(value.resolve(strict=False))
    else:
        text = safe_text(value)
    return text.replace("`", "'").replace("\r", " ").replace("\n", " | ")


def _field_status(value: object) -> str:
    """未確定値を完了済みの 0 件と混同せず一行表示する。"""
    return "not_fixed" if value is None else _inline_text(value)
