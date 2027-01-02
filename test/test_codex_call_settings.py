"""共有・個別 call の設定選択と起動前拒否を Fake Codex CLI で検証する。

agent call の設定選択と固定 [SPC-000642] を扱う。
"""

import json
import os
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
import reference.other.path_model as path_model
from _codex_support import (
    assert_no_permission_overrides,
    codex_arg_value,
    codex_override_config,
    script_codex_calls,
    setup_codex_home,
)
from _request_builder_support import assert_output_schema, successful_answer
from reference.mcp.decision_validation import (
    VALIDATION_MCP_SERVER,
    VALIDATION_TOOL_NAME,
)
from reference.mcp.feedback.remediation import REMEDIATION_MCP_SERVER, RemediationTool
from reference.request_builder.basic import FileAccessMode
from reference.request_builder.common.primary_report_review import (
    build_primary_report_review_request,
)
from reference.request_builder.common.quota_probe import (
    PROBE_RESPONSE,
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

import sub_commands.feedback.report as feedback_report
from commons.runtime_codex_exec import run_codex_exec
from commons.runtime_config import config_from_dict, config_to_dict
from commons.runtime_errors import CmocError
from commons.runtime_feedback import FeedbackInvocation, begin_feedback_call
from commons.runtime_feedback_state import (
    machine_canonical_key,
    validate_observation_envelope,
)
from commons.runtime_feedback_store import iter_observation_paths
from commons.runtime_git import WorktreeSnapshot
from commons.runtime_logging import SubcommandLogger
from config.cmoc_config import CmocConfig, CodexCallConfig, CodexModelProviderConfig

SUCCESS = (
    '{"type":"thread.started","thread_id":"11111111-1111-4111-8111-111111111111"}\n'
    '{"type":"turn.completed"}\n'
)


@pytest.fixture
def settings_root(tmp_path, monkeypatch, nonpersistent_codex_ids):
    """設定選択には解決済み root を使い、CLI の入出力とログ処理を通す。"""
    root = tmp_path / "repo"
    root.mkdir()
    run = root / "run"
    run.mkdir()
    home = setup_codex_home(tmp_path, monkeypatch)
    (home / "config.toml").write_text(
        '[mcp_servers.cmoc_decision_validation]\ncommand = "external"\nenabled = true\n'
    )
    monkeypatch.chdir(root)
    monkeypatch.setattr(
        path_model,
        "_resolve_git_worktree_roots",
        lambda cwd: (run if cwd == run else root, root),
    )
    return root


@pytest.fixture
def unchanged_artifacts(monkeypatch):
    """成果物を変更しない設定・診断検査では、空の snapshot を使う。"""
    # 実差分の照合と補正中の変動検出・復元は test_codex_runtime_retry.py の
    # corrects_declared_postcondition と restores_artifacts_changed_by_correction に残す。
    monkeypatch.setattr(
        "commons.runtime_codex_exec.capture_worktree_snapshot",
        lambda root: WorktreeSnapshot(root, ()),
    )


def configured_calls():
    """誤った entry の選択を区別できるよう、全項目に異なる値を与える。"""
    config = CmocConfig()
    for index, kind in enumerate(config.codex.agent_calls):
        provider = f"provider_{index}"
        config.codex.model_providers[provider] = CodexModelProviderConfig(
            {
                "base_url": f"https://provider-{index}.invalid/v1",
                "env_key": f"AUTH_{index}",
            }
        )
        config.codex.agent_calls[kind] = CodexCallConfig(
            provider, f"model-{index}", f"effort-{index}"
        )
    return config_from_dict(config_to_dict(config))


def assert_launch(call, config, parameter):
    # 初回の指示と、補正や再開時の入力は分けて照合する。
    prompt = call["prompt"]
    if "resume" not in call["argv"]:
        assert prompt == parameter.prompt
    assert call["cwd"] == parameter.agent_call_cwd
    assert codex_arg_value(call["argv"], "--cd") == str(parameter.agent_call_cwd)
    assert_no_permission_overrides(call["argv"], call["env"])
    selected = config.codex.agent_calls[parameter.agent_call_kind]
    assert codex_arg_value(call["argv"], "--model") == selected.model
    override = codex_override_config(call["argv"])
    assert override["model_provider"] == selected.model_provider
    assert override["model_reasoning_effort"] == selected.reasoning_effort
    assert override["model_providers"] == {
        selected.model_provider: config.codex.model_providers[
            selected.model_provider
        ].settings
    }
    assert "cmoc_document_search" not in override["mcp_servers"]
    feedback = override["mcp_servers"]["cmoc_feedback"]
    assert feedback["tools"]["submit_observation"]["approval_mode"] == "approve"
    for name, enabled, tools in (
        (
            VALIDATION_MCP_SERVER,
            parameter.enable_decision_validation_mcp,
            [VALIDATION_TOOL_NAME],
        ),
        (
            "cmoc_editor_input",
            parameter.enable_editor_input_handoff_mcp,
            ["get_handoff_guide", "overwrite"],
        ),
        ("cmoc_feedback", parameter.enable_feedback_reporting, ["submit_observation"]),
        (
            REMEDIATION_MCP_SERVER,
            parameter.enable_feedback_remediation_mcp,
            list(RemediationTool),
        ),
    ):
        server = override["mcp_servers"][name]
        assert server["command"] != "external"
        assert server["enabled"] == enabled
        assert server["enabled_tools"] == (tools if enabled else [])
        assert server["disabled_tools"] == ([] if enabled else tools)


def _successful_calls(monkeypatch, root, parameters):
    # プロンプトの作業別検査と同じ回答例を使い、設定を変えても schema を外さない。
    def inspect_schema(index, call):
        # 呼び出し開始前に保存された本文を委任先と比較する。
        source = parameters[index - 1].structured_output_schema_path
        assert_output_schema(
            call["argv"], root, source.read_bytes() if source else None
        )

    return script_codex_calls(
        monkeypatch,
        [(0, SUCCESS, successful_answer(parameter)) for parameter in parameters],
        on_call=inspect_schema,
    )


@pytest.mark.parametrize(
    "shared_kind", ["development_edit", "build_merge_conflict_resolution_request"]
)
def test_shared_builders_use_one_entry_and_distinct_agent_call_ids(
    settings_root, monkeypatch, shared_kind
):
    root = settings_root
    run = root / "run"
    if shared_kind == "development_edit":
        parameters = [
            build_decision_apply_realization_request("base", "head", run),
            build_refactor_request(run / "src.py", run),
            build_feedback_issue_remediation_request(run),
        ]
        assert [p.file_access_mode for p in parameters] == [
            FileAccessMode.REALIZATION_WRITE,
            FileAccessMode.SPEC_AND_REALIZATION_WRITE,
            FileAccessMode.SPEC_AND_REALIZATION_WRITE,
        ]
    else:
        parameters = [
            build_run_join_conflict_resolution_request("run", "session", run),
            build_session_join_conflict_resolution_request("session", "home", root),
        ]
        assert {p.file_access_mode for p in parameters} == {
            FileAccessMode.JOIN_CONFLICT_RESOLUTION
        }
    assert {parameter.agent_call_kind for parameter in parameters} == {shared_kind}
    config = configured_calls()
    call_count = len(parameters) * 2
    calls = _successful_calls(monkeypatch, root, parameters * 2)
    feedback = Mock(wraps=begin_feedback_call)
    monkeypatch.setattr("commons.runtime_codex_exec.begin_feedback_call", feedback)
    logs = []
    for version in range(2):
        for parameter in parameters:
            # 同じ設定でも作業ごとの起動条件を使い、ログと報告の分類は一致させる。
            result = run_codex_exec(
                parameter,
                root=root,
                config=config,
                remediation=Mock(worktree=run)
                if parameter.enable_feedback_remediation_mcp
                else None,
            )
            assert_launch(calls[-1], config, parameter)
            log = json.loads(result.call_log_path.read_text())
            assert log["agent_call_kind"] == shared_kind
            assert log["file_access_mode"] == parameter.file_access_mode.value
            assert log["model"] == config.codex.agent_calls[shared_kind].model
            for key in (
                "agent_call_id",
                "agent_call_kind",
                "codex_call_id",
                "file_access_mode",
            ):
                assert feedback.call_args.kwargs[key] == log[key]
            assert (
                feedback.call_args.kwargs["enable_feedback_reporting"]
                == parameter.enable_feedback_reporting
            )
            logs.append(log)
        if version == 0:
            config.codex.model_providers["changed"] = CodexModelProviderConfig(
                {"base_url": "https://changed.invalid/v1", "env_key": "CHANGED_AUTH"}
            )
            config.codex.agent_calls[shared_kind] = CodexCallConfig(
                "changed", "changed-model", "changed-effort"
            )
    assert len(calls) == len(logs) == feedback.call_count == call_count
    assert len({log["agent_call_id"] for log in logs}) == call_count


def test_individual_builders_select_their_own_entries(settings_root, monkeypatch):
    root = settings_root
    builders_and_args = [
        (build_tui_request, ("task",)),
        (build_decision_assist_request, ("question",)),
        (build_decision_format_request, (root / "run",)),
        (build_feedback_issue_normalization_request, ("{}", "[]", root / "run")),
        (build_primary_report_review_request, (root / "report.md", root)),
        (build_quota_availability_probe_request, (root,)),
    ]
    parameters = []
    for builder, args in builders_and_args:
        parameter = builder(*args)
        assert parameter.agent_call_kind == builder.__name__
        parameters.append(parameter)
    spec = build_decision_apply_spec_request("base", "head", root / "run")
    assert spec.agent_call_kind == "spec_edit"
    parameters.append(spec)
    config = configured_calls()
    kinds = {parameter.agent_call_kind for parameter in parameters}
    assert kinds == config.codex.agent_calls.keys() - {
        "development_edit",
        "build_merge_conflict_resolution_request",
    }
    calls = _successful_calls(monkeypatch, root, parameters)
    for parameter in parameters:
        run_codex_exec(parameter, root=root, config=config)
        assert_launch(calls[-1], config, parameter)
    assert len({codex_arg_value(call["argv"], "--model") for call in calls}) == len(
        parameters
    )


@pytest.mark.parametrize("task", ["refactor", "normalize"])
def test_settings_tools_and_schema_remain_fixed_across_retry_and_corrections(
    settings_root, monkeypatch, unchanged_artifacts, task, codex_permissions
):
    # 報告の有効・無効が異なる作業で、初回の定義をテスト領域へ取り出す。
    root = settings_root
    run = root / "run"
    unchanged = codex_permissions(Path(os.environ["CODEX_HOME"]), run)
    request = (
        build_refactor_request(run / "src.py", run)
        if task == "refactor"
        else build_feedback_issue_normalization_request("{}", "[]", run)
    )
    accepted = successful_answer(request)
    schema = request.structured_output_schema_path.read_bytes()
    source = root.parent / "source.json"
    source.write_bytes(schema)
    parameter = replace(request, structured_output_schema_path=source)
    probe = build_quota_availability_probe_request(run)
    config = configured_calls()
    original = deepcopy(config)

    def change_source(index, call):
        # probe に本命の schema は渡さず、再試行・補正・再開では初回の保存先を使う。
        is_probe = index in (2, 5)
        assert_output_schema(call["argv"], root, None if is_probe else schema)
        assert_launch(call, original, probe if is_probe else request)
        unchanged()
        if index == 1:
            # 変更後の schema なら空 object も通る。機械検証が差し替わると再補正されない。
            source.write_text("{}")
            kind = request.agent_call_kind
            provider = config.codex.agent_calls[kind].model_provider
            config.codex.agent_calls[kind] = CodexCallConfig("openai", "changed", "low")
            config.codex.model_providers[provider].settings["base_url"] = (
                "https://changed.invalid"
            )

    # 最初は会話 ID なしで再実行し、補正中の再発では同じ会話へ戻る。
    quota = (1, '{"type":"error","message":"Quota exceeded"}\n', None)
    recovered = (0, SUCCESS, PROBE_RESPONSE)
    calls = script_codex_calls(
        monkeypatch,
        [
            quota,
            recovered,
            (0, SUCCESS, "{"),
            quota,
            recovered,
            (0, SUCCESS, "{}"),
            (0, SUCCESS, accepted),
        ],
        on_call=change_source,
    )
    result = run_codex_exec(
        parameter, root=root, config=config, quota_poll_interval_sec=0
    )
    assert result.output_json == json.loads(accepted)
    unchanged()
    assert len(calls) == 7
    assert calls[0]["prompt"] == calls[2]["prompt"] == request.prompt
    assert calls[3]["prompt"] == calls[5]["prompt"] != request.prompt
    assert [i for i, call in enumerate(calls) if "resume" in call["argv"]] == [3, 5, 6]

    # 二つの独立した probe と、一続きの本命 call を区別する。
    logs = [
        json.loads(path.read_text())
        for path in (root / ".cmoc/gu/log/codex").glob("*/*_call.json")
    ]
    work = [log for log in logs if log["agent_call_kind"] == request.agent_call_kind]
    assert len(work) == 5
    assert len({log["agent_call_id"] for log in work}) == 1
    assert len({log["agent_call_id"] for log in logs}) == 3
    assert len({log["codex_call_id"] for log in logs}) == 7


@pytest.mark.parametrize(
    "invalid",
    [
        "missing_shared",
        "old_shared",
        "override",
        "missing_provider",
        "missing_assist",
        "old_key",
    ],
)
def test_invalid_saved_settings_fail_before_codex_launch(
    settings_root, monkeypatch, invalid
):
    root = settings_root
    parameter = build_decision_apply_realization_request("base", "head", root / "run")
    data = config_to_dict(CmocConfig())
    if invalid in {"old_key", "missing_assist"}:
        calls = data["codex"]["agent_calls"]
        if invalid == "old_key":
            calls["build_decision_plan_request"] = calls[
                "build_decision_assist_request"
            ]
        else:
            del calls["build_decision_assist_request"]
        parameter = build_decision_assist_request("相談する")
    elif invalid == "missing_shared":
        del data["codex"]["agent_calls"]["development_edit"]
    elif invalid == "old_shared":
        calls = data["codex"]["agent_calls"]
        calls["realization_edit"] = calls.pop("development_edit")
    elif invalid == "override":
        data["codex"]["agent_calls"]["development_edit"]["overrides"] = {
            "model": "other"
        }
    else:
        data["codex"]["model_providers"].clear()
    path = root / ".cmoc/gt/config.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data))
    calls = script_codex_calls(monkeypatch, [])

    with pytest.raises(CmocError):
        run_codex_exec(parameter, root=root)
    assert calls == []
    assert not (root / ".cmoc/gu/log/codex").exists()


def test_shared_structured_output_failures_keep_feedback_kind_and_call_ids(
    settings_root,
    monkeypatch,
    unchanged_artifacts,
):
    """共通設定の異なる作業を分け、用途不明の記録や feedback 自身は集計しない。"""
    # 分類と ID の検査には Git 読み取り結果だけを渡し、repository の複製を省く。
    # 実 HEAD の取得は test_feedback.py の machine_detector_observation_id_is_idempotent、
    # 後続 event の HEAD 更新は machine_detector_masks_secret_in_event_values_and_keys に残す。
    root = settings_root
    monkeypatch.setattr("commons.runtime_feedback.head_commit", lambda _root: "a" * 40)
    logger = SubcommandLogger(root, "settings test")
    invalid = (0, SUCCESS, "{}")
    incomplete = json.dumps(
        {"status": "incomplete", "changed_paths": [], "report": "未完了"}
    )
    calls = script_codex_calls(monkeypatch, [invalid] * 10 + [(0, SUCCESS, incomplete)])
    # 共有設定を使っても、要求する出力と再発判定の作業は異なる。
    run = root / "run"
    parameters = [
        build_decision_apply_realization_request("base", "head", run),
        build_refactor_request(run / "src.py", run),
        build_refactor_request(run / "other.py", run),
    ]
    for parameter in parameters:
        with pytest.raises(CmocError, match="Structured Output"):
            run_codex_exec(
                parameter, root=root, config=CmocConfig(), subcommand_logger=logger
            )
    # 補正で受理された未完了報告は失敗の回数に含めない。
    result = run_codex_exec(
        parameters[-1], root=root, config=CmocConfig(), subcommand_logger=logger
    )
    assert result.output_json == json.loads(incomplete)
    diagnostics = [
        event
        for event in logger.event_records()
        if event.get("event_type") == "codex.structured_output_validation_exhausted"
    ]
    assert len(diagnostics) == 3
    assert {event["agent_call_kind"] for event in diagnostics} == {"development_edit"}
    assert len({event["agent_call_id"] for event in diagnostics}) == 3
    # 分類検査では実ディスクの同期を待たない。同期順序・失敗は
    # test_feedback_store.py、実同期との結合は test_feedback.py の
    # repairs_sequential_waves_and_preserves_late_intake に残す。
    monkeypatch.setattr("os.fsync", lambda _fd: None)
    commands = ("decision apply", "refactor", "refactor")
    for index, (command, event) in enumerate(zip(commands, diagnostics, strict=True)):
        branch = f"cmoc/session/sess_{index:06d}_2026-09-29_15-04"
        monkeypatch.setattr(
            "commons.runtime_feedback.current_branch",
            lambda _root, branch=branch: branch,
        )
        FeedbackInvocation(root, root, command, logger).detect_event(event, logger.path)
    for ignored in ("settings test", "feedback report"):
        FeedbackInvocation(root, root, ignored, logger).detect_event(
            diagnostics[0], logger.path
        )
    observations = [
        json.loads(path.read_text()) for path in iter_observation_paths(root)
    ]
    assert len(observations) == 3
    observations.sort(key=lambda item: item["context"]["cmoc_session_id"])
    candidates = {}
    aggregates = {}
    for index, item in enumerate(observations):
        assert validate_observation_envelope(item) == []
        assert item["payload"]["subject_type"] == "agent_call_kind_and_task"
        assert item["payload"]["normalized_subject_id"] == (
            "development_edit/decision_apply"
            if index == 0
            else "development_edit/refactor"
        )
        key = machine_canonical_key(item)
        aggregates = feedback_report._process_machine_observations(
            root, {"cut_at": item["observed_at"]}, candidates, aggregates, {key: [item]}
        )
        # 異なる session で同じ用途が 2 回失敗した時点だけで候補を作る。
        assert [candidate["canonical_key"] for candidate in candidates.values()] == (
            [key] if index == 2 else []
        )
    assert len(calls) == 11
