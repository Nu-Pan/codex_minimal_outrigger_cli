"""Fake Codex CLI から修正用 stdio MCP と issue の確定・取り消しを検証する。"""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import pytest
from _cli_support import detail_path, runner, terminal_primary_report
from _codex_support import (
    codex_arg_value,
    codex_override_config,
    script_codex_calls,
    setup_codex_home,
)
from _git_support import SESSION_ID, run_git
from _request_builder_support import reference_schema_path
from reference.mcp.feedback.remediation import (
    REMEDIATION_MCP_SERVER,
    build_remediation_tools,
)
from reference.mcp.feedback.remediation import RemediationTool as Tool
from reference.request_builder.common.quota_probe import PROBE_RESPONSE
from test_feedback import _context, _payload, _remediation_output, _store_agent_issue

from commons.runtime_feedback_remediation_mcp import REMEDIATION_CONNECTION_ENV
from commons.runtime_feedback_state import current_pointer_path, load_report_cut
from commons.runtime_feedback_store import sha256_bytes, store_agent_observation
from main import app
from sub_commands.feedback import decision, remediation, report

_SUCCESS = '{"type":"turn.completed"}\n'
_QUOTA = '{"type":"error","message":"Quota exceeded"}\n'
_STARTED = '{"type":"thread.started","thread_id":"repair"}\n'


@pytest.fixture
def issue_run(
    ready_join_session,
    tmp_path,
    monkeypatch,
    feedback_without_transport,
    nonpersistent_feedback_ids,
    nonpersistent_codex_ids,
):
    # 同名の設定を持つ利用環境で、既知の一件から修正を始める。
    root = ready_join_session[0]
    home = setup_codex_home(tmp_path, monkeypatch)
    (home / "config.toml").write_text(
        f'[mcp_servers.{REMEDIATION_MCP_SERVER}]\ncommand = "external"\n'
    )
    monkeypatch.setattr(
        remediation, "doctor_preprocess_for_join", lambda **kwargs: None
    )
    monkeypatch.setattr(
        report,
        "run_codex_exec",
        partial(report.run_codex_exec, quota_poll_interval_sec=0),
    )
    _, raw, identity = _store_agent_issue(root, SESSION_ID)
    return root, raw, identity


@contextmanager
def _stdio(call):
    # Fake が受け取った起動引数と環境だけで専用の stdio process を起動する。
    servers = codex_override_config(call["argv"])["mcp_servers"]
    server = servers[REMEDIATION_MCP_SERVER]
    assert server["enabled"] and server["required"] and server["command"] != "external"
    assert "cmoc_document_search" not in servers
    assert not servers["cmoc_feedback"]["enabled"]
    assert "--output-schema" not in call["argv"]
    assert server["cwd"] == str(call["cwd"])
    env = {name: call["env"][name] for name in server["env_vars"]}
    with subprocess.Popen(
        [server["command"], *server["args"]],
        cwd=server["cwd"],
        env={**env, **server["env"]},
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as process:
        # 初期化から tool 呼び出しまで、一つの stdio 接続を使う。
        initialize = {"jsonrpc": "2.0", "id": 0, "method": "initialize"}
        print(json.dumps(initialize), file=process.stdin, flush=True)
        info = json.loads(process.stdout.readline())["result"]
        assert info["serverInfo"]["name"] == REMEDIATION_MCP_SERVER
        assert "tools" in info["capabilities"]
        print(
            '{"jsonrpc":"2.0","method":"notifications/initialized"}',
            file=process.stdin,
            flush=True,
        )

        def invoke(name=None, arguments=None, *, lose_response=False):
            # 応答途絶のケースでは提出を送信したまま、結果を読み取らず終了する。
            message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            if name:
                message.update(
                    method="tools/call",
                    params={"name": name, "arguments": arguments or {}},
                )
            print(json.dumps(message), file=process.stdin, flush=True)
            if lose_response:
                return None
            reply = json.loads(process.stdout.readline())
            if "error" in reply:
                return reply
            result = reply["result"]
            return result["structuredContent"] if name else result["tools"]

        try:
            yield invoke
        finally:
            process.stdin.close()
            process.wait(timeout=5)


def _failure(identity):
    # 続行できない理由と未実行の検証を残し、変更パスは申告しない。
    return {
        "result": {
            "issue_id": identity,
            "error": "検証を続行できない",
            "verification": [
                {"method": "pytest", "status": "not_run", "summary": "環境がありません"}
            ],
        }
    }


def _checked(invoke, value):
    # 提出に使えるのは検査済みの案の ID だけである。
    checked = invoke(Tool.VALIDATE_RESULT, value)
    assert "validation_id" in checked, checked
    return {"validation_id": checked["validation_id"]}


def _rejected(result, path=None):
    # 再検査に必要な箇所と理由を確認する。
    assert result["status"] == "rejected" and result["reason"] and result["path"], (
        result
    )
    if path is not None:
        assert result["path"] == path, result
    return result["reason"]


def _check_proposal_errors(invoke, candidate, identity):
    # 判定と作業失敗のどちらでも、別の形式の必須項目を要求しない。
    for proposal in (candidate, _failure(identity)):
        for changes, path in (
            ({"issue_id": "fbi_" + "z" * 26}, "$.result.issue_id"),
            ({"verification": []}, "$.result.verification"),
            ({"extra": 1}, "$.result"),
        ):
            reason = _rejected(
                invoke(Tool.VALIDATE_RESULT, {"result": proposal["result"] | changes}),
                path,
            )
            assert "required property" not in reason and "$.result.status" not in reason

    # 形式を判別できない入力では、判定や作業失敗の一方を決めつけない。
    for fields in ({}, {"status": "fixed", "error": "中断"}):
        reason = _rejected(invoke(Tool.VALIDATE_RESULT, {"result": fields}), "$.result")
        assert "status" in reason and "error" in reason
    unknown = candidate["result"] | {"status": "unknown"}
    _rejected(invoke(Tool.VALIDATE_RESULT, {"result": unknown}), "$.result.status")

    # 部分修正でも、失敗した検証を示し、正しい変更パスや人間への依頼を否定しない。
    for status in ("fixed", "human_required"):
        value = _remediation_output(identity, status)
        value["result"]["changed_paths"] = candidate["result"]["changed_paths"]
        value["result"]["verification"][0]["status"] = "failed"
        reason = _rejected(
            invoke(Tool.VALIDATE_RESULT, value), "$.result.verification[0].status"
        )
        assert "passed" in reason
        assert "changed_paths" not in reason and "human_action" not in reason

    # 分類が一意なら、変更パスと検証記録の誤りをともに示す。
    fixed = _remediation_output(identity, "fixed")
    fixed["result"]["verification"][0]["status"] = "failed"
    reason = _rejected(invoke(Tool.VALIDATE_RESULT, fixed), "$.result")
    assert "$.result.changed_paths" in reason
    assert "$.result.verification[0].status" in reason

    # 人間対応で差分なしの場合は不合格の検証も許される。
    unchanged = _remediation_output(identity, "human_required")
    unchanged["result"]["verification"][0].update(status="failed", method="")
    unchanged["result"]["human_action"] = None
    reason = _rejected(invoke(Tool.VALIDATE_RESULT, unchanged), "$.result")
    assert "$.result.verification[0].method" in reason
    assert "$.result.human_action" in reason
    assert "changed_paths" not in reason and "passed" not in reason
    del unchanged["result"]["changed_paths"]
    reason = _rejected(invoke(Tool.VALIDATE_RESULT, unchanged), "$.result")
    assert "changed_paths" in reason and "passed" not in reason

    # 変更パスの過不足と重複は申告欄に対応付ける。
    paths = candidate["result"]["changed_paths"]
    for incorrect, problem in (
        ([paths[1]], paths[0]),
        (paths + ["other"], "other"),
        (paths + paths, "重複"),
    ):
        reason = _rejected(
            invoke(
                Tool.VALIDATE_RESULT,
                {"result": candidate["result"] | {"changed_paths": incorrect}},
            ),
            "$.result.changed_paths",
        )
        assert problem in reason
    assert invoke(Tool.GET_ISSUE)["submission"] is None


def test_retry_resume_proposal_and_receipt(issue_run, monkeypatch):
    # 最初の試行で移動したファイルを、二度の再開後も開始時の HEAD と比較する。
    root, raw, identity = issue_run
    attempts = []
    start = run_git(root, "rev-parse", "HEAD").stdout
    candidate = _remediation_output(identity, "fixed")
    paths = ["README.md", "moved.md"]
    candidate["result"]["changed_paths"] = paths
    submitted = {}
    checkpoints = []
    original = remediation.write_immutable_artifact

    def capture(repo, path, value):
        # publication 後に消費される前に正式な判定と監査記録を控える。
        if value.get("kind") == "remediation":
            checkpoints.append(value)
        return original(repo, path, value)

    monkeypatch.setattr(remediation, "write_immutable_artifact", capture)

    def agent(index, call):
        # quota probe には担当の接続情報を渡さない。
        server = codex_override_config(call["argv"])["mcp_servers"][
            REMEDIATION_MCP_SERVER
        ]
        if index in (2, 4):
            assert (
                not server["enabled"] and REMEDIATION_CONNECTION_ENV not in call["env"]
            )
            return
        attempts.append(call)
        worktree = call["cwd"]
        assert raw.exists() and not current_pointer_path(root).exists()
        with _stdio(call) as invoke:
            issue = invoke(Tool.GET_ISSUE)
            assert issue["issue_id"] == identity
            if index == 1:
                # 初期 prompt と照会結果を分け、公開定義以外の入力を拒否する。
                assert not issue["is_recheck"] and issue["submission"] is None
                assert (
                    _payload()["summary"] not in call["prompt"]
                    and _payload()["evidence"][0]["text"] not in call["prompt"]
                )
                assert Tool.GET_ISSUE.qualified_name in call["prompt"]
                tools = invoke()
                assert len(tools) == 6 and tools == build_remediation_tools()
                # 判定案と作業失敗を受け取るのは修正用 MCP の検査操作だけ。
                [validate] = [
                    tool for tool in tools if tool["name"] == Tool.VALIDATE_RESULT
                ]
                assert validate["inputSchema"] == json.loads(
                    reference_schema_path(
                        "feedback/report/remediate_issue.json"
                    ).read_bytes()
                )
                assert "cmoc_feedback.submit_observation" not in call["prompt"]
                assert "提出状況" in call["prompt"] and "日本語" in call["prompt"]
                _rejected(invoke(Tool.GET_ISSUE, {"issue_id": identity}))
                _rejected(invoke(Tool.INSPECT_CHANGES, {"worktree": str(root)}))
                _rejected(invoke(Tool.GET_EVIDENCE, {"section": "unknown"}))
                evidence = invoke(Tool.GET_EVIDENCE)
                assert evidence["recheck"] is None
                assert (
                    evidence["observation"]["representative_evidence"][0]["workload"][
                        "workload_limitation"
                    ]
                    == _payload()["workload_limitation"]
                )
                for section in ("observation", "recheck"):
                    assert invoke(Tool.GET_EVIDENCE, {"section": section}) == {
                        section: evidence[section]
                    }
                assert invoke(Tool.GET_EVIDENCE) == evidence
                # rename の両端を含め、想定外の変更と申告漏れを検出する。
                (worktree / "README.md").rename(worktree / "moved.md")
                (worktree / "reference/spec.md").write_text("forbidden")
                assert invoke(Tool.INSPECT_CHANGES) == {
                    "changed_paths": paths,
                    "unexpected_paths": ["reference/spec.md"],
                }
                reason = _rejected(invoke(Tool.VALIDATE_RESULT, candidate), "worktree")
                assert "reference/spec.md" in reason
                (worktree / "reference/spec.md").write_bytes(
                    (root / "reference/spec.md").read_bytes()
                )
                _check_proposal_errors(invoke, candidate, identity)
                failure = _checked(invoke, _failure(identity))
                _rejected(invoke(Tool.SUBMIT_RESULT, failure))
                _rejected(invoke(Tool.SUBMIT_RESULT, {"validation_id": "unknown"}))
                # 検査後にパスが増えた場合も、再検査を求めて元の ID を失効させる。
                before_add = _checked(invoke, candidate)
                extra = worktree / "extra.md"
                extra.write_text("extra")
                reason = _rejected(
                    invoke(Tool.SUBMIT_RESULT, before_add), "$.result.changed_paths"
                )
                assert "extra.md" in reason and "再検査" in reason
                extra.unlink()
                _rejected(invoke(Tool.SUBMIT_RESULT, before_add), "validation_id")
                # パスが同じでも mode と内容の変化はそれぞれ再検査を必要とする。
                moved = worktree / "moved.md"
                mode = moved.stat().st_mode
                before_chmod = _checked(invoke, candidate)
                moved.chmod(mode ^ 0o100)
                _rejected(invoke(Tool.SUBMIT_RESULT, before_chmod))
                moved.chmod(mode)
                old = _checked(invoke, candidate)
                _rejected(invoke(Tool.REPORT_FAILURE, old))
                original = (worktree / "moved.md").read_bytes()
                (worktree / "moved.md").write_text("updated\n")
                _rejected(invoke(Tool.SUBMIT_RESULT, old))
                (worktree / "moved.md").write_bytes(original)
                _rejected(invoke(Tool.SUBMIT_RESULT, old))
                (worktree / "moved.md").write_text("updated\n")
                candidate["result"]["verification"][0]["summary"] = (
                    worktree / "moved.md"
                ).read_text()
                submitted.update(_checked(invoke, candidate))
            elif index == 3:
                # 閉じた接続から次の試行にはアクセスできない。
                with _stdio(attempts[0]) as closed:
                    assert "error" in closed(Tool.GET_ISSUE)
                assert "resume" in call["argv"] and issue["submission"] is None
                assert invoke(Tool.INSPECT_CHANGES)["changed_paths"] == paths
                other = _checked(invoke, candidate)
                # 二つの独立した stdio process から競合する案を提出する。
                with _stdio(call) as second, ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [
                        pool.submit(client, Tool.SUBMIT_RESULT, args)
                        for client, args in ((invoke, submitted), (second, other))
                    ]
                    replies = [future.result() for future in futures]
                assert sorted(item["status"] for item in replies) == [
                    "accepted",
                    "rejected",
                ]
                if replies[1]["status"] == "accepted":
                    submitted.update(other)
            else:
                # 受付後の再開では同じ提出の再送だけを認める。
                assert "resume" in call["argv"] and issue["submission"] == {
                    "kind": "result",
                    **submitted,
                }
                assert invoke(Tool.SUBMIT_RESULT, submitted) == {
                    "status": "accepted",
                    **issue["submission"],
                }
                _rejected(invoke(Tool.SUBMIT_RESULT, _checked(invoke, candidate)))
            assert not checkpoints and raw.exists()
            assert run_git(worktree, "rev-parse", "HEAD").stdout == start

    # 受付の前後で回復待ちを挟み、確定を一度だけ行う。
    calls = script_codex_calls(
        monkeypatch,
        [
            (1, _STARTED + _QUOTA, "検査のみ"),
            (0, _SUCCESS, PROBE_RESPONSE),
            (1, _QUOTA, "提出済み"),
            (0, _SUCCESS, PROBE_RESPONSE),
            (0, _SUCCESS, "再送済み"),
        ],
        on_call=agent,
    )
    result = runner.invoke(app, ["feedback", "report"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert len(calls) == 5 and len(attempts) == 3
    assert len({call["env"][REMEDIATION_CONNECTION_ENV] for call in attempts}) == 3
    assert not raw.exists() and (root / "moved.md").read_text() == "updated\n"
    [checkpoint] = checkpoints
    assert checkpoint["proposal"] == candidate
    audit = checkpoint["audit"]
    assert audit["submission"] == {"kind": "result", **submitted}
    assert audit["commit"] and len(set(audit["inspection_hashes"].values())) == 1
    detail = detail_path(terminal_primary_report(result.output)).read_text()
    assert submitted["validation_id"] in detail
    for call in attempts:
        assert (
            Path(codex_arg_value(call["argv"], "--output-last-message")).read_text()
            in detail
        )


@pytest.mark.parametrize(
    "fault",
    [
        "answer",
        "validation",
        "content",
        "dependency",
        "failure",
        "failure_and_call",
        "call",
        "interrupt",
    ],
)
def test_unconfirmed_submission_rolls_back(issue_run, monkeypatch, fault):
    # 最終回答の内容とは独立に、提出と呼び出しの状態を変える。
    root, raw, identity = issue_run
    output = _remediation_output(identity, "fixed")
    output["result"]["changed_paths"] = ["README.md"]
    # 差分パスに含まれない依存条件の変化を、比較する入力の収集境界で再現する。
    if fault == "dependency":
        output = _remediation_output(identity, "already_resolved")
        dependency = root.parent / "dependency"
        dependency.write_text("original")
        inputs = decision.worktree_inputs
        monkeypatch.setattr(
            decision,
            "worktree_inputs",
            lambda worktree: (
                inputs(worktree)
                | {"dependency.conf": sha256_bytes(dependency.read_bytes())}
            ),
        )
    reported = fault.startswith("failure")
    failed_call = fault.endswith("call")

    def agent(index, call):
        # 受付の前後で差分と検証条件を変え、有効性を確認できない状態を作る。
        assert index == 1
        target = call["cwd"] / "README.md"
        if fault != "dependency":
            target.write_text("unconfirmed")
        with _stdio(call) as invoke:
            assert invoke(Tool.GET_ISSUE)["submission"] is None
            if fault == "answer":
                return
            proposal = _checked(invoke, _failure(identity) if reported else output)
            if fault == "validation":
                return
            if fault == "dependency":
                dependency.write_text("changed before submission")
                assert invoke(Tool.INSPECT_CHANGES)["changed_paths"] == []
                _rejected(invoke(Tool.SUBMIT_RESULT, proposal))
                proposal = _checked(invoke, output)
            operation = Tool.REPORT_FAILURE if reported else Tool.SUBMIT_RESULT
            receipt = invoke(operation, proposal)
            assert receipt["status"] == "accepted"
            assert invoke(Tool.GET_ISSUE)["submission"] == {
                "kind": "failure" if reported else "result",
                **proposal,
            }
            assert invoke(operation, proposal) == receipt
            if fault == "content":
                target.write_text("after submission")
            if fault == "dependency":
                dependency.write_text("changed after submission")

    # 成功した最終回答でも未提出や受付後の変化を補えないことを確認する。
    response = (
        KeyboardInterrupt()
        if fault == "interrupt"
        else (
            1 if failed_call else 0,
            '{"type":"turn.failed","error":{"message":"failed"}}\n'
            if failed_call
            else _SUCCESS,
            json.dumps(output),
        )
    )
    calls = script_codex_calls(monkeypatch, [response], on_call=agent)
    result = runner.invoke(app, ["feedback", "report"], catch_exceptions=False)
    assert result.exit_code == (0 if fault == "interrupt" else 1), result.output
    assert len(calls) == 1 and raw.exists() and not current_pointer_path(root).exists()
    assert (root / "README.md").read_text() == "# repo\n"
    if fault != "interrupt":
        assert (calls[0]["cwd"] / "README.md").read_text() == "# repo\n"
        manifest, _ = load_report_cut(root)
        assert not manifest["processing"]["remediation_checkpoints"]
        assert manifest["run"]["join_intent"] is None
    text = detail_path(terminal_primary_report(result.output)).read_text()
    assert ("報告された作業失敗" in text) == reported
    assert ("処理の失敗" in text) == (fault not in ("failure", "interrupt"))
    if fault in ("answer", "validation"):
        assert ("検査のみ" if fault == "validation" else "未提出") in text
    if reported:
        assert "検証を続行できない" in text and "環境がありません" in text
        primary = terminal_primary_report(result.output).read_text()
        assert "検証を続行できない" in primary and "環境がありません" in primary
    if fault != "interrupt":
        assert json.dumps(output) in text


@pytest.mark.parametrize("second", ["confirm", "failure", "call", "interrupt"])
def test_recheck_keeps_first_commit_and_rejects_previous_id(
    issue_run, monkeypatch, second
):
    # 最初の修正と、後着の観測に基づく別 call の判定を追跡する。
    root, raw, identity = issue_run
    first = _remediation_output(identity, "fixed")
    first["result"]["changed_paths"] = ["README.md"]
    handles = []
    raw_paths = [raw]
    commits = []
    original = remediation.write_immutable_artifact

    def capture(repo, path, value):
        # 差分なしの再確認でも checkpoint を記録し、空 commit は作らない。
        if value.get("kind") == "remediation":
            commits.append(value["audit"]["commit"])
        return original(repo, path, value)

    monkeypatch.setattr(remediation, "write_immutable_artifact", capture)

    def agent(index, call):
        # 再確認での応答途絶後も、probe に修正用接続は渡さない。
        if index == 5:
            servers = codex_override_config(call["argv"])["mcp_servers"]
            assert not servers[REMEDIATION_MCP_SERVER]["enabled"]
            assert REMEDIATION_CONNECTION_ENV not in call["env"]
            return
        if index in (2, 3):
            # 後着分との同一性判定には、出力 schema と補正を適用する。
            servers = codex_override_config(call["argv"])["mcp_servers"]
            assert (
                not servers[REMEDIATION_MCP_SERVER]["enabled"]
                and not servers["cmoc_feedback"]["enabled"]
            )
            assert "--output-schema" in call["argv"]
            assert ("resume" in call["argv"]) == (index == 3)
            return
        with _stdio(call) as invoke:
            issue = invoke(Tool.GET_ISSUE)
            if index == 6:
                # 再開した接続だけから、消失した応答の受付状況を復元できる。
                assert "resume" in call["argv"] and issue["is_recheck"]
                assert issue["submission"] == {"kind": "result", **handles[-1]}
                assert invoke(Tool.SUBMIT_RESULT, handles[-1]) == {
                    "status": "accepted",
                    **issue["submission"],
                }
                return
            assert issue["issue_id"] == identity and issue["submission"] is None
            evidence = invoke(Tool.GET_EVIDENCE)
            target = call["cwd"] / "README.md"
            if index == 1:
                target.write_text("confirmed\n")
                later = _payload(text="後着の追加根拠")
                later["evidence"].append(
                    {"kind": "file", "path": "reference/spec.md", "text": "別の根拠"}
                )
                _, path = store_agent_observation(
                    root, _context(root, session_id=SESSION_ID), later
                )
                raw_paths.append(path)
                assert invoke(Tool.GET_EVIDENCE) == evidence
                value = first
            else:
                assert (
                    index == 4
                    and issue["is_recheck"]
                    and target.read_text() == "confirmed\n"
                )
                assert evidence["recheck"]["previous_result"] == first["result"]
                assert evidence["recheck"]["changes"]["evidence_changed"]
                assert "後着の追加根拠" in str(evidence["observation"])
                for section in ("observation", "recheck"):
                    assert invoke(Tool.GET_EVIDENCE, {"section": section}) == {
                        section: evidence[section]
                    }
                assert invoke(Tool.GET_EVIDENCE) == evidence
                _rejected(invoke(Tool.SUBMIT_RESULT, handles[0]))
                if second == "confirm":
                    value = _remediation_output(identity, "already_resolved")
                else:
                    target.write_text("unconfirmed\n")
                    value = _failure(identity) if second == "failure" else first
            handles.append(_checked(invoke, value))
            operation = (
                Tool.REPORT_FAILURE
                if "error" in value["result"]
                else Tool.SUBMIT_RESULT
            )
            if index == 4 and second == "confirm":
                invoke(operation, handles[-1], lose_response=True)
            else:
                assert invoke(operation, handles[-1])["status"] == "accepted"

    # 正常な中断なら確定済みの分だけ取り込み、失敗では自動 join しない。
    final = (
        KeyboardInterrupt()
        if second == "interrupt"
        else (1 if second == "call" else 0, _SUCCESS, "再確認を提出")
    )
    calls = script_codex_calls(
        monkeypatch,
        [
            (0, _SUCCESS, "修正を提出"),
            (0, _STARTED + _SUCCESS, "{}"),
            (0, _SUCCESS, json.dumps({"existing_issue_id": identity})),
            *(
                [(1, _STARTED + _QUOTA, "応答途絶"), (0, _SUCCESS, PROBE_RESPONSE)]
                if second == "confirm"
                else []
            ),
            final,
        ],
        on_call=agent,
    )
    result = runner.invoke(app, ["feedback", "report"], catch_exceptions=False)
    joined = second in ("confirm", "interrupt")
    assert result.exit_code == (0 if joined else 1), result.output
    assert len(calls) == (6 if second == "confirm" else 4) and commits[0]
    assert commits[1:] == ([None] if second == "confirm" else [])
    assert all(path.exists() == (second != "confirm") for path in raw_paths)
    assert current_pointer_path(root).exists() == (second == "confirm")
    assert (root / "README.md").read_text() == ("confirmed\n" if joined else "# repo\n")
    if not joined:
        manifest, _ = load_report_cut(root)
        [checkpoint] = manifest["processing"]["remediation_checkpoints"]
        assert (
            json.loads((root / checkpoint["path"]).read_bytes())["audit"]["commit"]
            == commits[0]
        )
        assert manifest["run"]["join_intent"] is None
        assert (calls[-1]["cwd"] / "README.md").read_text() == "confirmed\n"
