"""decision の形式検証 MCP、保存状態の照合と plan の停止条件 [SPC-000411]。"""

import json
from types import SimpleNamespace

import pytest
from _cli_support import runner
from _git_support import run_git
from jsonschema import Draft202012Validator
from reference.mcp.decision_validation import (
    VALIDATION_TOOL_INPUT_SCHEMA,
    VALIDATION_TOOL_OUTPUT_SCHEMA,
)

import commons.runtime_cli as runtime_cli
import sub_commands.decision.plan as plan
from commons.runtime_decision_validation import (
    require_decision_validation,
    validate_decisions,
)
from commons.runtime_decision_validation_mcp import _response
from commons.runtime_errors import CmocError
from main import app


def test_validation_checks_exact_ids_across_documents(cli_repository):
    """表題、本文、表、インラインコードやフェンス内で同じ表記を区別する。"""
    root = cli_repository
    assert validate_decisions(root)["result"] == {"status": "ok", "problems": []}
    (root / "decision/sub").mkdir(parents=True)
    (root / "spec").mkdir()
    (root / "spec/ignored.md").write_bytes(b"\xff")
    (root / "decision/AGENTS.md").write_text("ignored")
    (root / "decision/ignored.txt").write_text("ignored")
    (root / "decision/blank.md").write_text("\n  \t\n")
    (root / "decision/sub/b.md").write_text("[DEC-900000] B\n=========\n")
    doc = root / "decision/a.md"
    valid = (
        "# [DEC-000000] A [DEC-900000]\n"
        "参照 [DEC-900000] と [SPC-000001] と `[DEC-000003]`\n\n"
        "~~~md\n# [DEC-000000] [DEC-000005]\n~~~\n"
        "\n    # [DEC-999999]\n\n"
        "| 記法 |\n|---|\n| ``[DEC-9]`` |\n"
    )
    doc.write_text(valid)
    report = validate_decisions(root)
    assert set(report["files"]) == {
        "decision/a.md",
        "decision/blank.md",
        "decision/sub/b.md",
    }
    assert report["result"] == {"status": "ok", "problems": []}

    doc.write_text(
        "# [DEC-900000] 重複 [DEC-222222]\n"
        "参照 [DEC-９０００００] と [DEC-9] と [DEC-900000]\n"
        "## `[DEC-000002]` [DEC-000003]\n"
        "## [DEC-０００００４]\n"
        "\n| 表 |\n|---|\n| [DEC-] |\n"
    )
    (root / "decision/empty.md").write_text("本文だけ\n")
    result = validate_decisions(root)["result"]
    Draft202012Validator(VALIDATION_TOOL_OUTPUT_SCHEMA).validate(result)
    assert result["status"] == "ok"
    problems = result["problems"]
    assert sorted((p["path"], p["line"]) for p in problems) == (
        [("decision/a.md", n) for n in (1, 1, 2, 2, 2, 3, 3, 4, 4, 8)]
        + [("decision/empty.md", 1), ("decision/sub/b.md", 1)]
    )
    assert any("[DEC-９０００００]" in p["message"] for p in problems)


def test_validation_only_accepts_the_last_success_for_exact_saved_tree(
    cli_repository, tmp_path
):
    """古い合格、入力エラー、検証後のパスと内容の変化を許可しない。"""
    root = cli_repository
    (root / "decision").mkdir()
    doc = root / "decision/saved.md"
    doc.write_text("# [DEC-000123] 原文\n")
    record = tmp_path / "result.json"
    output = SimpleNamespace(
        validation_record_path=record, output_text="合格しました", returncode=0
    )

    def call(method="tools/call", **arguments):
        return _response(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": method,
                "params": {"name": "validate", "arguments": arguments},
            },
            root,
            record,
        )

    def reject():
        with pytest.raises(CmocError, match="未完了"):
            require_decision_validation(root, output)

    reject()
    (tool,) = call("tools/list")["result"]["tools"]
    assert tool["name"] == "validate"
    assert tool["inputSchema"] == VALIDATION_TOOL_INPUT_SCHEMA
    assert tool["outputSchema"] == VALIDATION_TOOL_OUTPUT_SCHEMA
    original = doc.read_bytes()
    response = call()["result"]
    assert response["isError"] is False
    assert (
        json.loads(response["content"][0]["text"])
        == response["structuredContent"]
        == {"status": "ok", "problems": []}
    )
    require_decision_validation(root, output)
    other = doc.with_name("added.md")
    other.write_text("")
    reject()
    other.unlink()
    doc.unlink()
    reject()
    doc.write_bytes(original + b"\n")
    reject()
    doc.write_bytes(original)
    assert call(root=str(tmp_path))["error"]["code"] == -32602
    reject()
    for bad in (b"# invalid", b"\xff"):
        call()
        doc.write_bytes(bad)
        response = call()["result"]
        value = response["structuredContent"]
        Draft202012Validator(tool["outputSchema"]).validate(value)
        if bad == b"\xff":
            assert response["isError"] and value["status"] == "error"
        else:
            assert response["isError"] is False and value["problems"]
        doc.write_bytes(original)
        reject()
    call()
    saved = json.loads(record.read_bytes())
    saved["result"]["extra"] = 1
    record.write_text(json.dumps(saved))
    reject()


def test_plan_keeps_edits_and_stops_when_validation_is_stale(
    ready_content_session, tmp_path, monkeypatch
):
    """形式修正が合格後に変わったら、利用者の各差分と未確定の修正を残す。"""
    root, _, _ = ready_content_session
    readme = root / "README.md"
    readme.write_text("staged\n")
    run_git(root, "add", "README.md")
    readme.write_text("unstaged\n")
    (root / "new.txt").write_text("user\n")
    head = run_git(root, "rev-parse", "HEAD").stdout
    monkeypatch.setattr(runtime_cli, "run_doctor_preprocess", lambda *_: None)
    monkeypatch.setattr(
        plan,
        "edit_prompt_editor_input",
        lambda _root, path, _guide: path.write_text("提案してください"),
    )
    monkeypatch.setattr(
        plan, "run_codex_tui", lambda *args, **kwargs: pytest.fail("stale validation")
    )

    def format_document(parameter, **kwargs):
        assert parameter.agent_call_cwd == root
        assert "提案してください" not in parameter.prompt
        path = root / "decision/new.md"
        path.write_text("# [DEC-000010] 修正\n")
        record = tmp_path / "result.json"
        record.write_text(json.dumps(validate_decisions(root)))
        path.write_text("# [DEC-000010] 再修正\n")
        return SimpleNamespace(
            returncode=0, validation_record_path=record, output_text="修正完了"
        )

    monkeypatch.setattr(plan, "run_codex_exec", format_document)
    result = runner.invoke(app, ["decision", "plan"], catch_exceptions=False)
    assert result.exit_code == 1, result.output
    assert "最後の検証後" in result.output
    assert run_git(root, "rev-parse", "HEAD").stdout == head
    assert run_git(root, "show", ":README.md").stdout == "staged\n"
    assert readme.read_text() == "unstaged\n"
    assert (root / "new.txt").read_text() == "user\n"
    assert (root / "decision/new.md").read_text() == "# [DEC-000010] 再修正\n"
