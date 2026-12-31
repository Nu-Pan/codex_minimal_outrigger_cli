"""Codex exec の出力検証・補正と、回復待ち後の同一 call 再開を制御する。"""

import json
import subprocess
import time
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

from jsonschema import SchemaError
from jsonschema.protocols import Validator
from reference.mcp.editor_input_handoff.body import EditorInputHandoffSource
from reference.request_builder.decision.assist.build_request import (
    build_decision_assist_request,
)
from reference.request_builder.tui.build_request import build_tui_request

from basic.acp import AgentCallParameter
from basic.path_model import AgentCallPathContext
from config.cmoc_config import CmocConfig

from .runtime_codex_logging import (
    codex_process_start_failed,
    format_codex_call_error,
    write_codex_prompt_log,
)
from .runtime_codex_profile import (
    CodexCallInspection,
    codex_subprocess_env,
    document_search_mcp_override_args,
    inspect_codex_call,
    prepare_codex_override_args,
    prepare_schema,
    reserve_validation_record,
    resolve_codex_home,
    run_codex_subprocess,
    validate_codex_home,
)
from .runtime_codex_recovery import (
    CodexOutcome,
    RecoveryReason,
    check_recovery_interruption,
    current_recovery_cancellation,
    wait_for_recovery,
)
from .runtime_codex_session import CodexSessionLease
from .runtime_config import load_config
from .runtime_editor_input_handoff_protocol import editor_input_handoff_subprocess_env
from .runtime_errors import CmocError, TuiStartupCancelled
from .runtime_feedback import begin_feedback_call
from .runtime_feedback_remediation_mcp import (
    RemediationEndpoint,
    remediation_connection,
)
from .runtime_feedback_store import rfc3339_now, sha256_bytes, uuid7_prefixed
from .runtime_git import (
    WorktreeSnapshot,
    capture_worktree_snapshot,
    restore_worktree_snapshot,
)
from .runtime_ids import new_id
from .runtime_json_schema import checked_schema_validator, reject_non_json_constant
from .runtime_logging import (
    SubcommandLogger,
    current_execution_id,
    current_subcommand_logger,
)
from .runtime_paths import (
    codex_log_dir,
    timestamp,
)
from .runtime_results import (
    CodexExecResult,
    StructuredOutputPostcondition,
    StructuredOutputValidationIssue,
)

_MAX_OUTPUT_CORRECTIONS = 2
# 初回 exec の再試行禁止と、対話移行・公開再開の builder 選択で共用する。
TUI_REQUEST_BUILDERS = {
    "tui": build_tui_request,
    "decision_assist": build_decision_assist_request,
}


def _save_process_log(path: Path, content: bytes | str) -> None:
    # 標準出力・標準エラーの改行と不正バイトを含む原文をそのまま保存する。
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


def _save_interrupted_process_logs(
    error: BaseException, stdout_path: Path, stderr_path: Path
) -> None:
    # 停止時に回収できた診断を、通常の call と同じ保存先へ残す。
    for name, path in (("stdout", stdout_path), ("stderr", stderr_path)):
        content = getattr(error, f"cmoc_process_{name}", None)
        if content is None and isinstance(error, subprocess.TimeoutExpired):
            content = getattr(error, name)
        if isinstance(content, (bytes, str)):
            _save_process_log(path, content)


def _read_optional_output(path: Path) -> tuple[str, Any]:
    """schema なしの出力から本文と JSON を取得し、不正 JSON は None とする。"""
    # {{work-root}}/spec/app_spec/codex_exec_rule.md
    try:
        output_bytes = path.read_bytes()
    except FileNotFoundError:
        return "", None
    try:
        output_text = output_bytes.decode("utf-8")
    except UnicodeError:
        # 表示用の置換文字を、正常に符号化された JSON として受理しない。
        output_text = output_bytes.decode("utf-8", errors="replace")
        output_json = None
    else:
        try:
            output_json = json.loads(output_text)
        except RecursionError, json.JSONDecodeError:
            output_json = None
    # Path.read_text() が行っていた改行変換を本文の返却でも保つ。
    return output_text.replace("\r\n", "\n").replace("\r", "\n"), output_json


def _read_required_output(path: Path) -> tuple[str, Any]:
    """Structured Output の本文と必須 JSON を一度の読み取りから返す。"""
    # {{work-root}}/spec/app_spec/codex_exec_rule.md
    # 欠落、空、malformed な output は JSON parse 不合格として補正対象にする。
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValueError(f"output file does not exist: {path}") from exc
    if not text.strip():
        raise ValueError(f"output file is empty: {path}")
    try:
        return text, json.loads(text, parse_constant=reject_non_json_constant)
    except (RecursionError, ValueError) as exc:
        raise ValueError(f"output file is not valid JSON: {exc}") from exc


def _display_validation_value(value: Any, *, limit: int = 1000) -> str:
    """補正に必要な観測値を、prompt を過大化しない JSON 表現へ整える。"""
    try:
        rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except TypeError, ValueError:
        rendered = repr(value)
    if len(rendered) <= limit:
        return rendered
    return f"{rendered[:limit]}... (truncated, {len(rendered)} characters total)"


def _parse_validation_issue(
    path: Path, exc: Exception
) -> StructuredOutputValidationIssue:
    """JSON parse failure を補正 prompt 用の共通表現へ変換する。"""
    if isinstance(exc.__cause__, json.JSONDecodeError):
        cause = exc.__cause__
        assert isinstance(cause, json.JSONDecodeError)
        location = f"line {cause.lineno}, column {cause.colno}, character {cause.pos}"
    else:
        location = str(path)
    return StructuredOutputValidationIssue(
        condition="JSON parse",
        location=location,
        expected="UTF-8 で符号化された空でない有効な JSON document",
        observed=str(exc),
    )


def _schema_validation_issues(
    output: Any, schema_validator: Validator
) -> tuple[StructuredOutputValidationIssue, ...]:
    """JSON Schema 違反を field ごとの補正可能なエラーへ変換する。"""
    errors = sorted(
        schema_validator.iter_errors(output),
        key=lambda error: (str(getattr(error, "json_path", "$")), error.message),
    )
    return tuple(
        StructuredOutputValidationIssue(
            condition=f"JSON Schema keyword `{error.validator}`",
            location=str(getattr(error, "json_path", "$")),
            expected=_display_validation_value(error.validator_value),
            observed=_display_validation_value(error.instance),
        )
        for error in errors
    )


def _validate_structured_output(
    path: Path,
    schema_validator: Validator,
    postcondition: StructuredOutputPostcondition | None,
    changed_paths: frozenset[str],
) -> tuple[str, Any, tuple[StructuredOutputValidationIssue, ...]]:
    """parse、schema、宣言済み事後条件を順番どおり検証する。"""
    # {{work-root}}/spec/app_spec/codex_exec_rule.md
    try:
        text, output = _read_required_output(path)
    except (UnicodeError, ValueError) as exc:
        return "", None, (_parse_validation_issue(path, exc),)
    issues = _schema_validation_issues(output, schema_validator)
    if issues or postcondition is None:
        return text, output, issues
    postcondition_issues = tuple(postcondition(output, changed_paths))
    if any(
        not isinstance(issue, StructuredOutputValidationIssue)
        for issue in postcondition_issues
    ):
        raise TypeError(
            "structured output postcondition must return validation issue objects"
        )
    return text, output, postcondition_issues


def _render_validation_issues(
    issues: tuple[StructuredOutputValidationIssue, ...],
) -> str:
    """検証エラーの四要素を補正 prompt と failure detail に共通利用する。"""
    sections: list[str] = []
    for index, issue in enumerate(issues, start=1):
        sections.extend(
            [
                f"### {index}",
                "",
                f"- 違反した条件: {issue.condition}",
                f"- 対象 field または位置: {issue.location}",
                f"- 期待値: {issue.expected}",
                f"- 観測値: {issue.observed}",
                "",
            ]
        )
    return "\n".join(sections).rstrip()


def _build_output_correction_prompt(
    issues: tuple[StructuredOutputValidationIssue, ...],
) -> str:
    """初回 prompt を加工せず、同じ session の次 turn 用入力を構築する。"""
    # {{work-root}}/spec/app_spec/codex_exec_rule.md
    return "\n".join(
        [
            "# Structured Output の出力補正",
            "",
            "直前の Structured Output は、初回 prompt で宣言済みの機械的検証に合格しなかった。",
            "作業成果物を変更せず、初回と同じ schema に従う完全な置換出力を返すこと。",
            "差分、patch、または不合格出力の一部分だけを返してはいけない。",
            "",
            "## 検証エラー",
            "",
            _render_validation_issues(issues),
            "",
        ]
    )


def _inspect_stdout_log(
    path: Path, returncode: int, resume_session_id: str | None = None
) -> CodexCallInspection:
    """保存記録を読み取れない失敗と、正常な記録に ID 通知がない場合を区別する。"""
    # 本命と probe のどちらでも、会話と終端を同じ保存本文から判定する。
    try:
        stdout = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        number = exc.object.count(b"\n", 0, exc.start) + 1
        return CodexCallInspection("failed", None, f"line {number}: invalid UTF-8")
    except OSError as exc:
        return CodexCallInspection("failed", None, f"cannot read stdout log: {exc}")
    return inspect_codex_call(stdout, returncode, resume_session_id=resume_session_id)


def _call_diagnostics(stderr_path: Path, inspection: CodexCallInspection) -> str:
    # 端末に本文を流さず、診断用の文字列に限って不正バイトを置換する。
    stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
    return "\n".join((stderr, inspection.diagnostics))


def _base_exec_argv(override_args: list[str], agent_call_cwd: Path) -> list[str]:
    """cmoc 側で検査済みの cwd と設定上書きを Codex exec argv にする。"""
    # {{work-root}}/spec/app_spec/codex_exec_rule.md
    # cmoc は linked worktree や生成 root から Codex を実行し得るため、repo の検証は
    # Codex CLI startup ではなく cmoc 自身の preflight が担う。
    # Codex の root parser が受理する共通の設定上書きは `exec` より前へ置く。
    return [
        "codex",
        *override_args,
        "exec",
        "--skip-git-repo-check",
        "--cd",
        str(agent_call_cwd),
    ]


def _quota_availability_probe_parameter(
    base_parameter: AgentCallParameter,
) -> AgentCallParameter:
    """quota判定用のprobe parameterをcanonical builderから作る。"""
    try:
        from reference.request_builder.common.quota_probe import (
            build_quota_availability_probe_request,
        )

        return build_quota_availability_probe_request(base_parameter.agent_call_cwd)
    except (AttributeError, ModuleNotFoundError) as exc:
        raise CmocError(
            "quota availability probe の builder が見つかりません。",
            ["cmoc のインストール内容を確認してから再実行してください。"],
            str(exc),
        ) from exc


def _codex_failure_detail(
    *,
    classification: str,
    returncode: int | None,
    call_path: Path,
    stdout_path: Path,
    stderr_path: Path,
) -> str:
    """失敗した Codex の本文を露出せず、調査先だけを返す。"""
    return "\n".join(
        [
            f"classification: {classification}",
            f"returncode: {returncode if returncode is not None else 'not started'}",
            f"call_log: {call_path}",
            f"stdout_log: {stdout_path}",
            f"stderr_log: {stderr_path}",
        ]
    )


def run_codex_exec(
    parameter: AgentCallParameter,
    *,
    root: Path | None = None,
    config: CmocConfig | None = None,
    purpose: str = "codex exec",
    structured_output_postcondition: StructuredOutputPostcondition | None = None,
    remediation: RemediationEndpoint | None = None,
    # 一時障害の確認間隔は未確定なので、runtime の暫定値として 5 分を使う。
    transient_poll_interval_sec: float = 300.0,
    probe_timeout_sec: float = 120.0,
    quota_poll_interval_sec: float = 1800.0,
    subcommand_logger: SubcommandLogger | None = None,
    tui_session_lease: CodexSessionLease | None = None,
) -> CodexExecResult:
    """Codex exec の再試行、Structured Output 補正、実行記録を一括制御する。"""
    # 修正用の接続と builder が選んだ作業先・結果の受け渡しを揃える。
    if parameter.enable_feedback_remediation_mcp != (remediation is not None) or (
        remediation is not None
        and (
            parameter.agent_call_cwd != remediation.worktree
            or parameter.structured_output_schema_path is not None
            or parameter.enable_feedback_reporting
        )
    ):
        raise CmocError("feedback 修正用 MCP の担当または作業先が不正です。", [], "")
    # 対話再開の入力不在を、非対話の補正・回復用 prompt と混同しない。
    # spec/app_spec/codex_tui_rule.md の「TUI の新規起動と対話 resume」。
    initial_prompt = parameter.prompt
    if initial_prompt is None:
        raise CmocError(
            "対話 TUI の再開パラメータは codex exec に渡せません。",
            ["対話 TUI の起動経路を使用してください。"],
            f"tui_resume_session_id: {parameter.tui_resume_session_id}",
        )
    tui_initial = any(
        parameter.agent_call_kind == builder.__name__
        for builder in TUI_REQUEST_BUILDERS.values()
    )
    if tui_initial and parameter.structured_output_schema_path is not None:
        raise CmocError(
            "TUI 起動用の初回 exec に Structured Output は指定できません。",
            ["TUI workload の builder が返したパラメータを使用してください。"],
            f"agent call kind: {parameter.agent_call_kind}",
        )
    # 設定の外部変更を correction・probe・resume へ持ち込まない。
    check_recovery_interruption()
    path_context = AgentCallPathContext(parameter.agent_call_cwd)
    root = root or path_context.repo_root
    config = deepcopy(config or load_config(path_context.work_root))
    agent_call_cwd = path_context.agent_call_cwd
    # {{work-root}}/spec/app_spec/codex_common_rule.md
    # 相対 CODEX_HOME は変更せず渡すため、preflight は Codex が実際の cwd から解決する
    # path を対象にする。
    codex_home = resolve_codex_home(agent_call_cwd)
    validate_codex_home(codex_home)

    # 起動できない home では、採番 DB と空の Codex ログディレクトリを作らない。
    logger = subcommand_logger or current_subcommand_logger()
    execution_id = (
        logger.execution_id if logger is not None else current_execution_id(root)
    )
    log_dir = codex_log_dir(root) / execution_id
    log_dir.mkdir(parents=True, exist_ok=True)
    codex_env = codex_subprocess_env(codex_home)
    agent_call_id = new_id(root, "ac")
    # 同一 agent call の再開に限り、最後の検証を引き継ぐ。
    validation_record = reserve_validation_record(parameter, log_dir, agent_call_id)
    override_args = prepare_codex_override_args(
        parameter,
        config,
        path_context=path_context,
        include_document_search=False,
        validation_record_path=validation_record,
    )
    schema_path: Path | None = None
    schema_validator: Validator | None = None
    schema_source_path = parameter.structured_output_schema_path
    if schema_source_path is not None:
        # {{work-root}}/spec/app_spec/codex_exec_rule.md
        # `--output-schema` は Codex 自身が linked worktree 内で動く場合も repo-root の
        # local schema store を指さなければならない。source の読み取り・UTF-8 decode、
        # JSON parse、schema validation を同じ local failure として扱う。
        try:
            schema_path, schema_text = prepare_schema(root, schema_source_path)
            # 保存に使った本文を検証し、同一内容の再読み取りを省く。
            schema_validator = checked_schema_validator(schema_text)
        except (
            OSError,
            UnicodeError,
            ValueError,
            SchemaError,
            TypeError,
            AttributeError,
        ) as exc:
            raise CmocError(
                "Structured Output schema が不正です。",
                [
                    "Structured Output schema の JSON と schema 定義を確認してください。",
                    "schema を修正してから同じ cmoc コマンドを再実行してください。",
                ],
                f"schema: {schema_path or schema_source_path}\nerror: {exc}",
            ) from exc
    elif structured_output_postcondition is not None:
        raise CmocError(
            "Structured Output の決定論的事後条件を検証できません。",
            ["postcondition を Structured Output schema と一緒に指定してください。"],
            "structured_output_schema_path is None",
        )

    # 開始前の状態は事後条件の path 照合にだけ使い、補正の復元には完了時の状態を使う。
    artifact_snapshot_before = (
        capture_worktree_snapshot(path_context.work_root)
        if structured_output_postcondition is not None
        else None
    )
    # Structured Output correction 全体で共有する論理 agent call ID を先に固定する。
    active_agent_call_id = agent_call_id
    active_agent_call_kind = parameter.agent_call_kind
    active_codex_call_id: str | None = None
    requested_session_id: str | None = None
    observed_session_id: str | None = None
    initial_process_state = "not_started"

    def _call_data(
        run_parameter: AgentCallParameter,
        run_codex_home: Path,
        run_agent_call_cwd: Path,
        run_config: CmocConfig = config,
    ) -> dict[str, str]:
        """call log に残す論理値を実際の呼び出し parameter に揃える。"""
        call_config = run_config.codex.agent_calls[run_parameter.agent_call_kind]
        return {
            "codex_home": str(
                run_codex_home.resolve() if tui_initial else run_codex_home
            ),
            "agent_call_kind": run_parameter.agent_call_kind,
            "model_provider": call_config.model_provider,
            "model": call_config.model,
            "reasoning_effort": call_config.reasoning_effort,
            "file_access_mode": run_parameter.file_access_mode.value,
            "cwd": str(run_agent_call_cwd.resolve()),
        }

    base_call_data = _call_data(parameter, codex_home, agent_call_cwd)
    initial_log_paths: dict[str, str] | None = None

    def _record_tui_initial(
        state: str,
        *,
        status: str | None = None,
        returncode: int | None = None,
        codex_session_id: str | None = None,
    ) -> None:
        """初回 exec の実際の call と、起動・停止・最終結果を即時記録する。"""
        # 初回だけの記録であり、他 workload の補正や probe の結果と混ぜない。
        nonlocal initial_log_paths
        if not tui_initial or logger is None:
            return
        # 初回 exec は再試行せず、同じ保存先を全状態の記録で共有する。
        if initial_log_paths is None:
            initial_log_paths = {
                "sub_command_log_path": str(logger.path.resolve()),
                "call_log_path": str(call_path.resolve()),
                "prompt_log_path": str(prompt_path.resolve()),
                "stdout_log_path": str(stdout_path.resolve()),
                "stderr_log_path": str(stderr_path.resolve()),
                "output_path": str(output_path.resolve()),
            }
        cancellation = current_recovery_cancellation()
        logger.event(
            "tui_initial_exec",
            tui_record_version=3,
            execution_id=execution_id,
            subcommand=logger.command,
            **initial_log_paths,
            agent_call_id=agent_call_id,
            codex_call_id=active_codex_call_id,
            **base_call_data,
            work_root=str(path_context.work_root),
            repo_root=str(path_context.repo_root),
            process_state=state,
            status=status,
            returncode=returncode,
            codex_session_id=codex_session_id,
            cancel_requested=cancellation is not None and cancellation.is_set(),
        )

    def _new_log_paths(codex_call_id: str) -> tuple[str, Path, Path, Path, Path, Path]:
        """発行済み Codex call ID の log path 群を予約する。"""
        run_call_path = log_dir / f"{codex_call_id}_call.json"
        run_call_path.open("x").close()
        return (
            timestamp(),
            log_dir / f"{codex_call_id}_prompt.md",
            log_dir / f"{codex_call_id}_stdout.jsonl",
            log_dir / f"{codex_call_id}_stderr.log",
            log_dir / f"{codex_call_id}_output.json",
            run_call_path,
        )

    def _build_argv(output_path: Path, resume_session_id: str | None) -> list[str]:
        """schema と resume 状態を反映した `codex exec` の argv を組み立てる。"""
        run_argv = _base_exec_argv(
            [
                *override_args,
                *document_search_mcp_override_args(
                    parameter,
                    config,
                    path_context=path_context,
                    codex_call_id=active_codex_call_id,
                    logger=logger,
                ),
            ],
            agent_call_cwd,
        )
        run_argv.extend(["--json", "--output-last-message", str(output_path)])
        if schema_path is not None:
            run_argv.extend(["--output-schema", str(schema_path)])
        if resume_session_id:
            run_argv.extend(["resume", resume_session_id])
        run_argv.append("-")
        return run_argv

    def _run_with_prompt_file(
        run_argv: list[str],
        run_prompt_path: Path,
        *,
        run_agent_call_cwd: Path = agent_call_cwd,
        run_codex_env: dict[str, str] = codex_env,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        """prompt logをstdinとしてCodex subprocessを起動する。"""
        # {{work-root}}/spec/app_spec/codex_exec_rule.md
        # prompt log file は `codex exec ... -` の stdin source である。
        check_recovery_interruption()
        with run_prompt_path.open(encoding="utf-8", newline="") as prompt_file:
            if tui_initial:
                # 中断時も CLI が既に出した診断を保持し、本文を console へ流さない。
                leased_session_id = None

                def process_started() -> None:
                    # Popen の成功後だけ、起動準備から起動確認へ進める。
                    nonlocal initial_process_state
                    initial_process_state = "started"
                    _record_tui_initial("started")

                def observe_stdout(line: bytes) -> None:
                    # 最初の ID だけを確保し、後続の矛盾は保存した全行で診断する。
                    nonlocal leased_session_id
                    if leased_session_id is not None:
                        return
                    try:
                        text = line.decode("utf-8")
                    except UnicodeDecodeError:
                        # 終了後に保存済み原文で行番号を特定して失敗にする。
                        return
                    session_id = inspect_codex_call(text, 0).session_id
                    if session_id is None:
                        return
                    if tui_session_lease is not None:
                        tui_session_lease.acquire(session_id)
                        tui_session_lease.process_started()
                    leased_session_id = session_id
                    _record_tui_initial("started", codex_session_id=session_id)

                with (
                    stdout_path.open("wb") as stdout_file,
                    stderr_path.open("wb") as stderr_file,
                ):
                    try:
                        result = run_codex_subprocess(
                            run_argv,
                            cwd=run_agent_call_cwd,
                            stdin=prompt_file,
                            stdout=stdout_file,
                            stderr=stderr_file,
                            env=run_codex_env,
                            start_new_session=True,
                            cancellation=current_recovery_cancellation(),
                            process_started_callback=process_started,
                            stdout_line_callback=observe_stdout,
                        )
                    except BaseException as exc:
                        if tui_session_lease is not None and isinstance(
                            getattr(exc, "cmoc_process_returncode", None), int
                        ):
                            tui_session_lease.process_stopped()
                        raise
                    if tui_session_lease is not None:
                        tui_session_lease.process_stopped()
                initial_process_state = "exited"
                return result
            return run_codex_subprocess(
                run_argv,
                cwd=run_agent_call_cwd,
                stdin=prompt_file,
                capture_output=True,
                env=run_codex_env,
                timeout=timeout,
                cancellation=current_recovery_cancellation(),
            )

    def _write_call_log(
        path: Path,
        *,
        run_purpose: str,
        run_ts: str,
        run_argv: list[str],
        run_prompt_path: Path,
        run_stdout_path: Path,
        run_stderr_path: Path,
        run_output_path: Path,
        run_schema_path: Path | None,
        run_call_data: dict[str, str] | None = None,
        run_agent_call_id: str | None = None,
        run_codex_call_id: str | None = None,
    ) -> None:
        """後から実行条件を追跡できる call log JSON を保存する。"""
        path.write_text(
            json.dumps(
                {
                    "purpose": run_purpose,
                    "execution_id": execution_id,
                    "timestamp": run_ts,
                    "argv": run_argv,
                    "agent_call_id": run_agent_call_id or active_agent_call_id,
                    "codex_call_id": run_codex_call_id or active_codex_call_id,
                    **(run_call_data or base_call_data),
                    "schema_path": str(run_schema_path) if run_schema_path else None,
                    "prompt_log_path": str(run_prompt_path),
                    "stdout_log_path": str(run_stdout_path),
                    "stderr_log_path": str(run_stderr_path),
                    "output_path": str(run_output_path),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    call_started_at = time.perf_counter()
    quota_wait_sec = 0.0
    transient_wait_sec = 0.0

    def _emit_codex_call_event(
        *,
        run_purpose: str,
        run_call_path: Path,
        run_prompt_path: Path,
        run_stdout_path: Path,
        run_stderr_path: Path,
        run_output_path: Path,
        run_schema_path: Path | None,
        started_at: float,
        returncode: int | None,
        status: str,
        error: str | None = None,
        start_failed: bool = False,
        run_codex_home: Path = codex_home,
    ) -> None:
        """Codex call の結果を subcommand log へ記録する。"""
        # プロセスを生成できなかった場合、出力に残らない失敗段階と原因を対応付ける。
        elapsed_sec = time.perf_counter() - started_at
        if start_failed:
            record = json.loads(run_call_path.read_text(encoding="utf-8"))
            record.update(failure_stage="process_start", error=error)
            run_call_path.write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        if logger is None:
            return
        payload: dict[str, Any] = {
            "purpose": run_purpose,
            "status": status,
            "returncode": returncode,
            "elapsed_sec": elapsed_sec,
            "quota_wait_sec": quota_wait_sec,
            "transient_wait_sec": transient_wait_sec,
            "quota_polls": quota_polls,
            "call_log_path": str(run_call_path),
            "prompt_log_path": str(run_prompt_path),
            "stdout_log_path": str(run_stdout_path),
            "stderr_log_path": str(run_stderr_path),
            "output_path": str(run_output_path),
            "codex_home": str(run_codex_home),
            "schema_path": str(run_schema_path) if run_schema_path else None,
        }
        if error is not None:
            payload["error"] = error
        if start_failed:
            payload["failure_stage"] = "process_start"
        payload.update(
            {
                "agent_call_id": active_agent_call_id,
                "agent_call_kind": active_agent_call_kind,
                "codex_call_id": active_codex_call_id,
                "resume_session_id": requested_session_id,
                "codex_session_id": observed_session_id,
            }
        )
        logger.event("codex_call", **payload)

    def _emit_structured_output_exhausted(
        last_failure_stage: str,
        run_call_path: Path,
    ) -> None:
        """正式出力を得られなかった stable diagnostic event を記録する。"""
        if logger is None or schema_path is None:
            return
        try:
            logger.event(
                "codex.structured_output_validation_exhausted",
                event_schema_version=1,
                event_id=uuid7_prefixed("evt_"),
                event_type="codex.structured_output_validation_exhausted",
                occurred_at=rfc3339_now(),
                subcommand_invocation_id=logger.execution_id,
                agent_call_id=active_agent_call_id,
                agent_call_kind=active_agent_call_kind,
                codex_call_id=active_codex_call_id,
                codex_session_id=correction_session_id or resume_session_id,
                call_log_path=str(run_call_path),
                schema_sha256=sha256_bytes(schema_path.read_bytes()),
                last_failure_stage=last_failure_stage,
            )
        except BaseException:
            # diagnostic の記録失敗を正式な Structured Output error へ混ぜない。
            return

    def _ensure_correction_artifacts_unchanged(
        frozen_snapshot: WorktreeSnapshot | None,
        *,
        run_call_path: Path,
        run_prompt_path: Path,
        run_stdout_path: Path,
        run_stderr_path: Path,
        run_output_path: Path,
        started_at: float,
        returncode: int | None,
        emit_exhausted: bool = True,
    ) -> None:
        """補正 turn の差分変動を復元し、補正不能な失敗として通知する。"""
        if frozen_snapshot is None:
            return
        try:
            current_snapshot = capture_worktree_snapshot(frozen_snapshot.root)
            changed = frozen_snapshot.changed_paths(current_snapshot)
            if not changed:
                return
            restore_worktree_snapshot(frozen_snapshot, current=current_snapshot)
        except Exception as exc:
            detail = f"artifact inspection or restoration failed: {exc!r}"
            if emit_exhausted:
                _emit_structured_output_exhausted("artifact_changed", run_call_path)
            _emit_codex_call_event(
                run_purpose=purpose,
                run_call_path=run_call_path,
                run_prompt_path=run_prompt_path,
                run_stdout_path=run_stdout_path,
                run_stderr_path=run_stderr_path,
                run_output_path=run_output_path,
                run_schema_path=schema_path,
                started_at=started_at,
                returncode=returncode,
                status="output_correction_failed",
                error=detail,
            )
            raise CmocError(
                "Structured Output 補正中の作業成果物を復元できませんでした。",
                ["run worktree と Codex call log を確認してください。"],
                detail,
            ) from exc
        detail = "\n".join(
            [
                "correction turn changed work artifacts",
                f"changed paths: {sorted(changed)!r}",
                "restoration: succeeded",
            ]
        )
        if emit_exhausted:
            _emit_structured_output_exhausted("artifact_changed", run_call_path)
        _emit_codex_call_event(
            run_purpose=purpose,
            run_call_path=run_call_path,
            run_prompt_path=run_prompt_path,
            run_stdout_path=run_stdout_path,
            run_stderr_path=run_stderr_path,
            run_output_path=run_output_path,
            run_schema_path=schema_path,
            started_at=started_at,
            returncode=returncode,
            status="output_correction_failed",
            error=detail,
        )
        raise CmocError(
            "Structured Output 補正 turn が作業成果物を変更しました。",
            ["復元済みの run worktree と Codex call log を確認してください。"],
            detail,
        )

    output_corrections = 0
    quota_polls = 0
    resume_session_id: str | None = None
    correction_session_id: str | None = None
    recovery_source_call_id: str | None = None
    current_prompt = initial_prompt
    frozen_artifact_snapshot: WorktreeSnapshot | None = None
    artifact_changed_paths: frozenset[str] = frozenset()

    def _probe_recovery(
        reason: RecoveryReason, inherited: bool, recovery_id: str
    ) -> CodexOutcome:
        # probe は独立した agent call。元の session や output correction を使わない。
        nonlocal active_agent_call_id, active_agent_call_kind, active_codex_call_id
        nonlocal requested_session_id, observed_session_id
        nonlocal quota_polls
        check_recovery_interruption()
        probe_parameter = _quota_availability_probe_parameter(parameter)
        # 開始時に固定した設定を共有し、probe の選択だけ別の map にする。
        probe_config = config
        if inherited:
            probe_config = replace(
                config,
                codex=replace(
                    config.codex,
                    agent_calls={
                        **config.codex.agent_calls,
                        probe_parameter.agent_call_kind: config.codex.agent_calls[
                            parameter.agent_call_kind
                        ],
                    },
                ),
            )
        # 正本 builder が cwd と Git context を検証済みなので、その結果を再利用する。
        probe_agent_call_cwd = probe_parameter.agent_call_cwd
        probe_codex_home = codex_home
        probe_args = prepare_codex_override_args(probe_parameter, probe_config)
        probe_call_data = _call_data(
            probe_parameter, probe_codex_home, probe_agent_call_cwd, probe_config
        )
        probe_call_data.update(
            recovery_id=recovery_id,
            stopped_agent_call_id=agent_call_id,
            stopped_codex_call_id=recovery_source_call_id or "",
        )
        active_agent_call_id = new_id(root, "ac")
        active_agent_call_kind = probe_parameter.agent_call_kind
        active_codex_call_id = new_id(root, "cc")
        requested_session_id = observed_session_id = None
        probe_ts, probe_prompt, probe_stdout, probe_stderr, probe_output, probe_call = (
            _new_log_paths(active_codex_call_id)
        )
        probe_argv = _base_exec_argv(probe_args, probe_agent_call_cwd)
        probe_argv.extend(["--json", "--output-last-message", str(probe_output), "-"])
        probe_purpose = (
            "quota availability probe"
            if reason == "quota"
            else "transient recovery probe"
        )
        assert probe_parameter.prompt is not None
        write_codex_prompt_log(probe_prompt, probe_parameter.prompt)
        _write_call_log(
            probe_call,
            run_purpose=probe_purpose,
            run_ts=probe_ts,
            run_argv=probe_argv,
            run_prompt_path=probe_prompt,
            run_stdout_path=probe_stdout,
            run_stderr_path=probe_stderr,
            run_output_path=probe_output,
            run_schema_path=None,
            run_call_data=probe_call_data,
        )
        started_at = time.perf_counter()
        probe_feedback = begin_feedback_call(
            agent_call_cwd=probe_agent_call_cwd,
            agent_call_id=active_agent_call_id,
            agent_call_kind=active_agent_call_kind,
            codex_call_id=active_codex_call_id,
            log_paths=[probe_call, probe_prompt, probe_stdout, probe_stderr],
            file_access_mode=probe_parameter.file_access_mode.value,
            enable_feedback_reporting=probe_parameter.enable_feedback_reporting,
        )
        outcome: CodexOutcome = "failed"
        returncode = None
        error = None
        start_failed = False
        try:
            if reason == "quota":
                quota_polls += 1
            poll = _run_with_prompt_file(
                probe_argv,
                probe_prompt,
                run_agent_call_cwd=probe_agent_call_cwd,
                run_codex_env=probe_feedback.subprocess_env(codex_env),
                timeout=probe_timeout_sec,
            )
            _save_process_log(probe_stdout, poll.stdout)
            _save_process_log(probe_stderr, poll.stderr)
            returncode = poll.returncode
            inspection = _inspect_stdout_log(probe_stdout, poll.returncode)
            observed_session_id = inspection.session_id
            outcome = inspection.outcome
            if outcome == "succeeded":
                # 今回の最終回答だけを、依頼文と共通の応答定義に照合する。
                from reference.request_builder.common.quota_probe import PROBE_RESPONSE

                try:
                    response = probe_output.read_text(encoding="utf-8").strip()
                except OSError, UnicodeError:
                    response = None
                if response != PROBE_RESPONSE:
                    outcome = "failed"
                    error = "probe response missing or invalid"
            else:
                error = (
                    _call_diagnostics(probe_stderr, inspection).strip()
                    or "probe failed"
                )
            check_recovery_interruption()
            return outcome
        except subprocess.TimeoutExpired as exc:
            # 部分 stdout の既知 marker だけで、無応答を以前の理由へ分類しない。
            returncode = getattr(exc, "cmoc_process_returncode", None)
            _save_interrupted_process_logs(exc, probe_stdout, probe_stderr)
            error = "recovery probe timed out"
            return "failed"
        except BaseException as exc:
            start_failed = codex_process_start_failed(exc)
            returncode = getattr(exc, "cmoc_process_returncode", returncode)
            error = format_codex_call_error(exc)
            outcome = "failed"
            _save_interrupted_process_logs(exc, probe_stdout, probe_stderr)
            raise
        finally:
            probe_feedback.close()
            _emit_codex_call_event(
                run_purpose=probe_purpose,
                run_call_path=probe_call,
                run_prompt_path=probe_prompt,
                run_stdout_path=probe_stdout,
                run_stderr_path=probe_stderr,
                run_output_path=probe_output,
                run_schema_path=None,
                started_at=started_at,
                returncode=returncode,
                status=(
                    f"{outcome}_waiting"
                    if outcome in {"quota", "transient"}
                    else outcome
                ),
                error=error,
                start_failed=start_failed,
                run_codex_home=probe_codex_home,
            )

    while True:
        check_recovery_interruption()
        active_codex_call_id = new_id(root, "cc")
        ts, prompt_path, stdout_path, stderr_path, output_path, call_path = (
            _new_log_paths(active_codex_call_id)
        )
        active_agent_call_id = agent_call_id
        active_agent_call_kind = parameter.agent_call_kind
        requested_session_id = resume_session_id
        observed_session_id = None
        current_argv = _build_argv(output_path, resume_session_id)
        write_codex_prompt_log(prompt_path, current_prompt)
        _write_call_log(
            call_path,
            run_purpose=purpose,
            run_ts=ts,
            run_argv=current_argv,
            run_prompt_path=prompt_path,
            run_stdout_path=stdout_path,
            run_stderr_path=stderr_path,
            run_output_path=output_path,
            run_schema_path=schema_path,
            run_call_data={
                **base_call_data,
                **(
                    {"resume_session_id": requested_session_id}
                    if requested_session_id
                    else {}
                ),
                **(
                    {"resumed_from_codex_call_id": recovery_source_call_id}
                    if recovery_source_call_id
                    else {}
                ),
            },
        )
        _record_tui_initial("prepared")
        attempt_started_at = time.perf_counter()
        feedback_call = begin_feedback_call(
            agent_call_cwd=agent_call_cwd,
            agent_call_id=active_agent_call_id,
            agent_call_kind=active_agent_call_kind,
            codex_call_id=active_codex_call_id,
            codex_session_id=resume_session_id,
            log_paths=[
                call_path,
                prompt_path,
                stdout_path,
                stderr_path,
            ],
            file_access_mode=parameter.file_access_mode.value,
            enable_feedback_reporting=parameter.enable_feedback_reporting,
        )
        try:
            call_environment = feedback_call.subprocess_env(codex_env)
            if parameter.enable_editor_input_handoff_mcp:
                source = None
                if logger is not None:
                    source = EditorInputHandoffSource(
                        subcommand=logger.command,
                        execution_id=execution_id,
                        codex_call_id=active_codex_call_id,
                        sub_command_log_path=logger.path.resolve(),
                    )
                    logger.event(
                        "editor_input_handoff_source",
                        subcommand=source.subcommand,
                        execution_id=source.execution_id,
                        codex_call_id=source.codex_call_id,
                        sub_command_log_path=str(source.sub_command_log_path),
                        call_log_path=str(call_path.resolve()),
                    )
                call_environment = editor_input_handoff_subprocess_env(
                    call_environment, path_context.repo_root, source
                )
            # retry・再開は同じ担当へ新たな接続を開き、独立した probe には渡さない。
            with remediation_connection(remediation, call_environment) as environment:
                result = _run_with_prompt_file(
                    current_argv,
                    prompt_path,
                    run_codex_env=environment,
                )
        except BaseException as exc:
            stopped_returncode = getattr(exc, "cmoc_process_returncode", None)
            if not tui_initial:
                _save_interrupted_process_logs(exc, stdout_path, stderr_path)
            if tui_initial:
                state = (
                    "exited"
                    if stopped_returncode is not None
                    else (
                        "unknown"
                        if initial_process_state == "started"
                        else initial_process_state
                    )
                )
                _record_tui_initial(
                    state,
                    status=(
                        "cancelled" if isinstance(exc, KeyboardInterrupt) else "failed"
                    ),
                    returncode=stopped_returncode,
                )
            _ensure_correction_artifacts_unchanged(
                frozen_artifact_snapshot,
                run_call_path=call_path,
                run_prompt_path=prompt_path,
                run_stdout_path=stdout_path,
                run_stderr_path=stderr_path,
                run_output_path=output_path,
                started_at=attempt_started_at,
                returncode=stopped_returncode,
                emit_exhausted=not isinstance(exc, KeyboardInterrupt),
            )
            startup_error = format_codex_call_error(exc)
            if (
                not isinstance(exc, KeyboardInterrupt)
                and schema_path is not None
                and output_corrections > 0
            ):
                _emit_structured_output_exhausted("resume_unavailable", call_path)
            _emit_codex_call_event(
                run_purpose=purpose,
                run_call_path=call_path,
                run_prompt_path=prompt_path,
                run_stdout_path=stdout_path,
                run_stderr_path=stderr_path,
                run_output_path=output_path,
                run_schema_path=schema_path,
                started_at=attempt_started_at,
                returncode=stopped_returncode,
                status="failed",
                error=startup_error,
                start_failed=codex_process_start_failed(exc),
            )
            if tui_initial and isinstance(exc, KeyboardInterrupt):
                raise TuiStartupCancelled from exc
            raise
        finally:
            feedback_call.close()
        if not tui_initial:
            _save_process_log(stdout_path, result.stdout)
            _save_process_log(stderr_path, result.stderr)
        inspection = _inspect_stdout_log(
            stdout_path, result.returncode, requested_session_id
        )
        observed_session_id = inspection.session_id
        _ensure_correction_artifacts_unchanged(
            frozen_artifact_snapshot,
            run_call_path=call_path,
            run_prompt_path=prompt_path,
            run_stdout_path=stdout_path,
            run_stderr_path=stderr_path,
            run_output_path=output_path,
            started_at=attempt_started_at,
            returncode=result.returncode,
        )
        # 最終 outcome を先に確定し、途中の error と回復済みの成功を区別する。
        try:
            check_recovery_interruption()
        except KeyboardInterrupt as exc:
            if tui_initial:
                _record_tui_initial(
                    "exited", status="cancelled", returncode=result.returncode
                )
                raise TuiStartupCancelled from exc
            if remediation is not None:
                # 終了直後の中断でも、取得済みの最終回答は成功判定と別に残す。
                _emit_codex_call_event(
                    run_purpose=purpose,
                    run_call_path=call_path,
                    run_prompt_path=prompt_path,
                    run_stdout_path=stdout_path,
                    run_stderr_path=stderr_path,
                    run_output_path=output_path,
                    run_schema_path=None,
                    started_at=attempt_started_at,
                    returncode=result.returncode,
                    status="cancelled",
                )
            raise
        resume_session_id = requested_session_id or observed_session_id
        outcome = inspection.outcome
        if outcome != "succeeded":
            error_text = _call_diagnostics(stderr_path, inspection)
            if not tui_initial and outcome in {"quota", "transient"}:
                _emit_codex_call_event(
                    run_purpose=purpose,
                    run_call_path=call_path,
                    run_prompt_path=prompt_path,
                    run_stdout_path=stdout_path,
                    run_stderr_path=stderr_path,
                    run_output_path=output_path,
                    run_schema_path=schema_path,
                    started_at=attempt_started_at,
                    returncode=result.returncode,
                    status=f"{outcome}_waiting",
                    error=error_text,
                )
                assert active_codex_call_id is not None
                recovery_source_call_id = active_codex_call_id
                try:
                    waited = wait_for_recovery(
                        key=(
                            logger.execution_id if logger else root.resolve(),
                            agent_call_cwd.resolve(),
                            codex_home.resolve(),
                            tuple(sorted(codex_env.items())),
                            tuple(override_args),
                            repr(config.codex),
                            current_recovery_cancellation(),
                        ),
                        reason=outcome,
                        probe=_probe_recovery,
                        quota_interval=quota_poll_interval_sec,
                        transient_interval=transient_poll_interval_sec,
                        logger=logger,
                        agent_call_id=agent_call_id,
                        stopped_codex_call_id=recovery_source_call_id,
                        call_log_path=str(call_path),
                    )
                except Exception:
                    # probe の失敗でも、正式出力を失った本来の call を記録する。
                    active_agent_call_id = agent_call_id
                    active_agent_call_kind = parameter.agent_call_kind
                    active_codex_call_id = recovery_source_call_id
                    _emit_structured_output_exhausted("resume_unavailable", call_path)
                    raise
                quota_wait_sec += waited["quota"]
                transient_wait_sec += waited["transient"]
                continue
            if schema_path is not None and output_corrections > 0:
                _emit_structured_output_exhausted("resume_unavailable", call_path)
            _record_tui_initial(
                "exited",
                status="failed",
                returncode=result.returncode,
                codex_session_id=resume_session_id,
            )
            _emit_codex_call_event(
                run_purpose=purpose,
                run_call_path=call_path,
                run_prompt_path=prompt_path,
                run_stdout_path=stdout_path,
                run_stderr_path=stderr_path,
                run_output_path=output_path,
                run_schema_path=schema_path,
                started_at=attempt_started_at,
                returncode=result.returncode,
                status="failed",
                error=error_text,
            )
            raise CmocError(
                "Codex CLI 呼び出しが失敗しました。",
                ["stderr/stdout log を確認して原因を解消してください。"],
                _codex_failure_detail(
                    classification="codex exec failed",
                    returncode=result.returncode,
                    call_path=call_path,
                    stdout_path=stdout_path,
                    stderr_path=stderr_path,
                ),
            )
        if schema_path is not None:
            assert schema_validator is not None
            try:
                # 事後条件の照合がなければ、成果物の固定は補正が必要になるまで待つ。
                if (
                    artifact_snapshot_before is not None
                    and frozen_artifact_snapshot is None
                ):
                    frozen_artifact_snapshot = capture_worktree_snapshot(
                        path_context.work_root
                    )
                    artifact_changed_paths = artifact_snapshot_before.changed_paths(
                        frozen_artifact_snapshot
                    )
                output_text, output_json, validation_issues = (
                    _validate_structured_output(
                        output_path,
                        schema_validator,
                        structured_output_postcondition,
                        artifact_changed_paths,
                    )
                )
            except Exception as exc:
                _emit_structured_output_exhausted(
                    "deterministic_postcondition", call_path
                )
                _emit_codex_call_event(
                    run_purpose=purpose,
                    run_call_path=call_path,
                    run_prompt_path=prompt_path,
                    run_stdout_path=stdout_path,
                    run_stderr_path=stderr_path,
                    run_output_path=output_path,
                    run_schema_path=schema_path,
                    started_at=attempt_started_at,
                    returncode=result.returncode,
                    status="structured_output_validation_failed",
                    error=f"structured output validation could not run: {exc!r}",
                )
                raise CmocError(
                    "Structured Output を機械的に検証できませんでした。",
                    [
                        "Codex call log、prompt、schema、および validator の整合性を確認してください。"
                    ],
                    f"schema: {schema_path}\noutput: {output_path}\nerror: {exc!r}",
                ) from exc
            if validation_issues:
                rendered_issues = _render_validation_issues(validation_issues)
                failure_reason: str | None = None
                if output_corrections >= _MAX_OUTPUT_CORRECTIONS:
                    failure_reason = (
                        f"maximum output corrections reached: {_MAX_OUTPUT_CORRECTIONS}"
                    )
                elif correction_session_id is None:
                    correction_session_id = resume_session_id
                    if correction_session_id is None:
                        failure_reason = "Codex session ID is unavailable"
                if failure_reason is None:
                    if frozen_artifact_snapshot is None:
                        frozen_artifact_snapshot = capture_worktree_snapshot(
                            path_context.work_root
                        )
                    output_corrections += 1
                    resume_session_id = correction_session_id
                    current_prompt = _build_output_correction_prompt(validation_issues)
                    _emit_codex_call_event(
                        run_purpose=purpose,
                        run_call_path=call_path,
                        run_prompt_path=prompt_path,
                        run_stdout_path=stdout_path,
                        run_stderr_path=stderr_path,
                        run_output_path=output_path,
                        run_schema_path=schema_path,
                        started_at=attempt_started_at,
                        returncode=result.returncode,
                        status="output_correction_requested",
                        error=rendered_issues,
                    )
                    continue
                if failure_reason == "Codex session ID is unavailable":
                    last_failure_stage = "resume_unavailable"
                elif any(
                    issue.condition == "JSON parse" for issue in validation_issues
                ):
                    last_failure_stage = "json_parse"
                elif any(
                    issue.condition.startswith("JSON Schema keyword")
                    for issue in validation_issues
                ):
                    last_failure_stage = "schema_validation"
                else:
                    last_failure_stage = "deterministic_postcondition"
                _emit_structured_output_exhausted(last_failure_stage, call_path)
                detail = "\n".join(
                    [
                        f"schema: {schema_path}",
                        f"output: {output_path}",
                        f"reason: {failure_reason}",
                        "validation errors:",
                        rendered_issues,
                    ]
                )
                _emit_codex_call_event(
                    run_purpose=purpose,
                    run_call_path=call_path,
                    run_prompt_path=prompt_path,
                    run_stdout_path=stdout_path,
                    run_stderr_path=stderr_path,
                    run_output_path=output_path,
                    run_schema_path=schema_path,
                    started_at=attempt_started_at,
                    returncode=result.returncode,
                    status="structured_output_validation_failed",
                    error=f"{failure_reason}\n{rendered_issues}",
                )
                raise CmocError(
                    "Codex CLI の Structured Output 検証に失敗しました。",
                    ["Codex call log、schema、および validator を確認してください。"],
                    detail,
                )
        else:
            output_text, output_json = _read_optional_output(output_path)
        _emit_codex_call_event(
            run_purpose=purpose,
            run_call_path=call_path,
            run_prompt_path=prompt_path,
            run_stdout_path=stdout_path,
            run_stderr_path=stderr_path,
            run_output_path=output_path,
            run_schema_path=schema_path,
            started_at=attempt_started_at,
            returncode=result.returncode,
            status="succeeded",
        )
        _record_tui_initial(
            "exited",
            status="succeeded",
            returncode=result.returncode,
            codex_session_id=resume_session_id,
        )
        if remediation is not None:
            # 提出や最終回答と区別して、確定時に参照する成功試行を記録する。
            record = json.loads(call_path.read_text(encoding="utf-8"))
            if (
                record.get("agent_call_id") != agent_call_id
                or record.get("codex_call_id") != active_codex_call_id
            ):
                raise CmocError(
                    "feedback 修正の呼び出し記録が一致しません。", [], str(call_path)
                )
            record["outcome"] = "succeeded"
            call_path.write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        return CodexExecResult(
            returncode=result.returncode,
            output_text=output_text,
            output_json=output_json,
            call_log_path=call_path,
            prompt_log_path=prompt_path,
            stdout_log_path=stdout_path,
            stderr_log_path=stderr_path,
            output_path=output_path,
            codex_home=codex_home,
            schema_path=schema_path,
            elapsed_sec=time.perf_counter() - call_started_at,
            quota_wait_sec=quota_wait_sec,
            transient_wait_sec=transient_wait_sec,
            quota_polls=quota_polls,
            validation_record_path=validation_record,
        )
