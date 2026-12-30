"""共有・個別 call の設定選択と起動前拒否を Fake Codex CLI で検証する。

根拠: spec/dev_rule/test_rule.md の「agent call の設定選択と固定」。
"""

import json
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import pytest
import reference.other.path_model as path_model
from _codex_support import (
    codex_arg_value,
    codex_override_config,
    script_codex_calls,
    setup_codex_home,
)
from reference.mcp.feedback.remediation import REMEDIATION_MCP_SERVER, RemediationTool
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
from reference.request_builder.run.join.conflict_resolution import (
    build_run_join_conflict_resolution_request,
)
from reference.request_builder.session.join.conflict_resolution import (
    build_session_join_conflict_resolution_request,
)
from reference.request_builder.tui.build_request import build_tui_request

from commons.runtime_codex_exec import run_codex_exec
from commons.runtime_config import config_from_dict, config_to_dict
from commons.runtime_errors import CmocError
from commons.runtime_feedback import FeedbackInvocation
from commons.runtime_feedback_state import validate_observation_envelope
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
    # ここで使う入力はすべて中立の識別子で、引用や人間向けの案内を含まない。
    prompt = call["prompt"]
    assert not any(
        word in prompt for word in ("自分", "ください", "下さい", "ます。", "です。")
    )
    if "resume" not in call["argv"]:
        assert prompt == parameter.prompt
        if parameter.agent_call_kind == "build_feedback_issue_normalization_request":
            assert "問題を報告したエージェントの申告内容" in prompt
            assert "同じ問題を扱う候補があるか判定すること。" in prompt
        if parameter.enable_feedback_remediation_mcp:
            assert "今回あなたが担当するのは" in prompt
            assert "観測元のエージェントによる申告" in prompt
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
    validation = override["mcp_servers"]["cmoc_decision_validation"]
    assert validation["enabled"] == parameter.enable_decision_validation_mcp
    assert validation["command"] != "external"
    repair = override["mcp_servers"][REMEDIATION_MCP_SERVER]
    assert repair["enabled"] == parameter.enable_feedback_remediation_mcp
    assert repair["command"] != "external"
    if repair["enabled"]:
        assert repair["enabled_tools"] == list(RemediationTool)
        assert "--output-schema" not in call["argv"]
    else:
        assert repair["enabled_tools"] == []
    if not parameter.enable_decision_validation_mcp:
        assert not validation["enabled_tools"]
        assert validation["disabled_tools"] == ["validate"]
    assert (
        override["mcp_servers"]["cmoc_document_search"]["enabled"]
        == parameter.enable_document_search_mcp
    )
    assert override["mcp_servers"]["cmoc_feedback"]["enabled"] == (
        parameter.enable_feedback_reporting
    )


@pytest.mark.parametrize(
    "shared_kind", ["realization_edit", "build_merge_conflict_resolution_request"]
)
def test_shared_builders_use_one_entry_and_distinct_agent_call_ids(
    settings_root, monkeypatch, shared_kind
):
    root = settings_root
    run = root / "run"
    if shared_kind == "realization_edit":
        parameters = [
            build_decision_apply_realization_request("base", "head", run),
            build_realization_refactor_request(run / "src.py", run),
            build_feedback_issue_remediation_request(run),
        ]
    else:
        parameters = [
            build_run_join_conflict_resolution_request("run", "session", run),
            build_session_join_conflict_resolution_request("session", "home", root),
        ]
    assert {parameter.agent_call_kind for parameter in parameters} == {shared_kind}
    config = configured_calls()
    call_count = len(parameters) * 2
    calls = script_codex_calls(monkeypatch, [(0, SUCCESS, "done")] * call_count)
    logs = []
    for version in range(2):
        for parameter in parameters:
            # schema 受理は各 workload のテストに残し、設定選択を全 builder で検査する。
            result = run_codex_exec(
                replace(parameter, structured_output_schema_path=None),
                root=root,
                config=config,
                remediation=Mock(worktree=run)
                if parameter.enable_feedback_remediation_mcp
                else None,
            )
            assert_launch(calls[-1], config, parameter)
            log = json.loads(result.call_log_path.read_text())
            assert log["agent_call_kind"] == shared_kind
            assert log["model"] == config.codex.agent_calls[shared_kind].model
            logs.append(log)
        if version == 0:
            config.codex.model_providers["changed"] = CodexModelProviderConfig(
                {"base_url": "https://changed.invalid/v1", "env_key": "CHANGED_AUTH"}
            )
            config.codex.agent_calls[shared_kind] = CodexCallConfig(
                "changed", "changed-model", "changed-effort"
            )
    assert len(calls) == len(logs) == call_count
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
        "realization_edit",
        "build_merge_conflict_resolution_request",
    }
    calls = script_codex_calls(monkeypatch, [(0, SUCCESS, "done")] * len(parameters))
    for parameter in parameters:
        run_codex_exec(
            replace(parameter, structured_output_schema_path=None),
            root=root,
            config=config,
        )
        assert_launch(calls[-1], config, parameter)
    assert len({codex_arg_value(call["argv"], "--model") for call in calls}) == len(
        parameters
    )


def test_shared_settings_remain_fixed_across_output_corrections(
    settings_root, monkeypatch, unchanged_artifacts
):
    root = settings_root
    run = root / "run"
    parameter = build_realization_refactor_request(run / "src.py", run)
    config = configured_calls()
    original = deepcopy(config)

    def change_source(index, _call):
        if index == 1:
            config.codex.agent_calls["realization_edit"] = CodexCallConfig(
                "openai", "changed", "low"
            )
            config.codex.model_providers["provider_0"].settings["base_url"] = (
                "https://changed.invalid"
            )

    accepted = {
        "status": "completed",
        "changed_paths": [],
        "report": "調査済み。変更不要。",
    }
    calls = script_codex_calls(
        monkeypatch,
        [(0, SUCCESS, "{"), (0, SUCCESS, "{}"), (0, SUCCESS, json.dumps(accepted))],
        on_call=change_source,
    )
    result = run_codex_exec(parameter, root=root, config=config)
    assert result.output_json == accepted
    assert len(calls) == 3
    logs = [
        json.loads(path.read_text())
        for path in (root / ".cmoc/gu/log/codex").glob("*/*_call.json")
    ]
    assert len({log["agent_call_id"] for log in logs}) == 1
    assert len({log["codex_call_id"] for log in logs}) == 3
    for call in calls:
        assert_launch(call, original, parameter)


@pytest.mark.parametrize(
    "invalid",
    ["missing_shared", "override", "missing_provider", "missing_assist", "old_key"],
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
        del data["codex"]["agent_calls"]["realization_edit"]
    elif invalid == "override":
        data["codex"]["agent_calls"]["realization_edit"]["overrides"] = {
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
    monkeypatch.setattr("commons.runtime_feedback.current_branch", lambda _root: "main")
    monkeypatch.setattr("commons.runtime_feedback.head_commit", lambda _root: "a" * 40)
    logger = SubcommandLogger(root, "settings test")
    calls = script_codex_calls(monkeypatch, [(0, SUCCESS, "{}")] * 6)
    # 共有設定を使っても、要求する出力と再発判定の作業は異なる。
    run = root / "run"
    parameters = [
        build_decision_apply_realization_request("base", "head", run),
        build_realization_refactor_request(run / "src.py", run),
    ]
    for parameter in parameters:
        with pytest.raises(CmocError, match="Structured Output"):
            run_codex_exec(
                parameter, root=root, config=CmocConfig(), subcommand_logger=logger
            )
    diagnostics = [
        event
        for event in logger.event_records()
        if event.get("event_type") == "codex.structured_output_validation_exhausted"
    ]
    assert len(diagnostics) == 2
    assert {event["agent_call_kind"] for event in diagnostics} == {"realization_edit"}
    assert len({event["agent_call_id"] for event in diagnostics}) == 2
    # 分類検査では実ディスクの同期を待たない。同期順序・失敗は
    # test_feedback_store.py、実同期との結合は test_feedback.py の
    # repairs_sequential_waves_and_preserves_late_intake に残す。
    monkeypatch.setattr("os.fsync", lambda _fd: None)
    for command, event in zip(
        ("decision apply", "realization refactor"), diagnostics, strict=True
    ):
        FeedbackInvocation(root, root, command, logger).detect_event(event, logger.path)
    for ignored in ("settings test", "feedback report"):
        FeedbackInvocation(root, root, ignored, logger).detect_event(
            diagnostics[0], logger.path
        )
    observations = [
        json.loads(path.read_text()) for path in iter_observation_paths(root)
    ]
    assert len(observations) == 2
    for item in observations:
        assert validate_observation_envelope(item) == []
        assert item["payload"]["subject_type"] == "agent_call_kind_and_task"
    assert {item["payload"]["normalized_subject_id"] for item in observations} == {
        "realization_edit/decision_apply",
        "realization_edit/realization_refactor",
    }
    assert len(calls) == 6
