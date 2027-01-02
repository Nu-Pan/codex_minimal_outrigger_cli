"""decision の形式検証 MCP、保存状態の照合と apply の停止条件 [SPC-000411]。"""

import json
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from reference.mcp.decision_validation import (
    VALIDATION_TOOL_INPUT_SCHEMA,
    VALIDATION_TOOL_OUTPUT_SCHEMA,
)

import commons.runtime_decision_validation as validation
from commons.runtime_decision_validation import (
    require_decision_validation,
    validate_decisions,
)
from commons.runtime_decision_validation_mcp import _response
from commons.runtime_errors import CmocError


@pytest.mark.parametrize("parent", [False, True])
def test_validation_rejects_link_substituted_after_enumeration(
    cli_repository, monkeypatch, parent
):
    """列挙後に親またはファイルがリンクへ変わったら部分結果を返さない。"""
    root = cli_repository
    doc = root / "decision/sub/a.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# [DEC-900000] A\n")
    inventory = validation.enumerate_cmoc_basic_instruction_files(root)
    target = doc.parent if parent else doc
    moved = target.rename(root / "moved")
    target.symlink_to(moved)
    monkeypatch.setattr(
        validation, "enumerate_cmoc_basic_instruction_files", lambda _: inventory
    )
    result = validate_decisions(root)
    assert result["result"]["status"] == "error"
    assert "decision/sub/a.md" in result["result"]["message"]
    assert "files" not in result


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


def test_validation_excludes_code_in_image_descriptions(cli_repository):
    """表題と本文の画像内でも、コード例を除き実際の参照の原文と行を保つ。"""
    # 同じ ID をコードの内外に置き、画像全体の除外や出現順による取り違えを検出する。
    doc = cli_repository / "decision/images.md"
    doc.parent.mkdir()
    doc.write_text(
        "# [DEC-000001] ![例 `[DEC-000002]` と参照 [DEC-000002]](a.png)\n"
        "本文 [![外 ![内 `` [DEC-000004]\n"
        "`例` `` と参照 [DEC-000004]](b.png) `[DEC-000005]`](c.png)](link)\n"
        "例 [DEC-`[DEC-000006]`] と参照 [DEC-９]\n"
        "片方の括弧だけがコード内にある例 `[DEC-000007`] と [DEC-000008`]`\n"
    )

    # 複数行のコードの後でも診断行をずらさず、コードの前後をつないだ参照を作らない。
    result = validate_decisions(cli_repository)["result"]
    assert result["status"] == "ok"
    expected = {1: "[DEC-000002]", 3: "[DEC-000004]", 4: "[DEC-９]"}
    assert sorted(p["line"] for p in result["problems"]) == sorted(expected)
    for problem in result["problems"]:
        assert expected[problem["line"]] in problem["message"]


def test_validation_locates_ids_after_whitespace_only_lines(cli_repository):
    """見出しや引用内のリストでも、空白だけの行を含む原文の位置を報告する。"""
    # 下線付き見出しと段落の先頭に空白行を置き、末尾の空白行とも区別する。
    doc = cli_repository / "decision/lines.md"
    doc.parent.mkdir()
    doc.write_text(
        "# [DEC-000001] 先頭\n\n"
        "\u3000\n"
        "[DEC-000001] 重複と参照 [DEC-000002]\n"
        "---\n\n"
        "> - \u3000\n"
        ">   \u00a0\n"
        ">   本文 [DEC-000003] と例 `[DEC-000004]\n"
        ">   続き` と参照 [DEC-000005]\n"
        ">   \u3000\n",
        newline="\r\n",
    )

    # 同じ行の重複と参照切れを両方報告し、複数行のコード例は除く。
    result = validate_decisions(cli_repository)["result"]
    assert result["status"] == "ok"
    problems = result["problems"]
    expected = [
        (1, "[DEC-000001]"),
        (4, "[DEC-000001]"),
        (4, "[DEC-000002]"),
        (9, "[DEC-000003]"),
        (10, "[DEC-000005]"),
    ]
    assert len(problems) == len(expected)
    for line, item in expected:
        assert any(p["line"] == line and item in p["message"] for p in problems)


def test_validation_checks_nested_blocks_and_following_sections(cli_repository):
    """深い引用・リスト内の参照と、その後の見出しや本文も検査する。"""
    # リストは一段で list と list_item の二階層になり、引用より早く上限に達する。
    doc = cli_repository / "decision/nested.md"
    doc.parent.mkdir()
    doc.write_text(
        "# [DEC-000001] 先頭\n\n"
        + "> " * 20
        + "参照 [DEC-000002] と例 `[DEC-000003]`\n\n"
        + "- " * 10
        + "参照 [DEC-000004] と例 `[DEC-000005]`\n\n"
        "# [DEC-000001] 重複\n"
        "参照 [DEC-000006]\n"
    )

    # 途中のコードを誤検出せず、後続の重複は両方の定義位置を示す。
    result = validate_decisions(cli_repository)["result"]
    assert result["status"] == "ok"
    expected = {
        1: "[DEC-000001]",
        3: "[DEC-000002]",
        5: "[DEC-000004]",
        7: "[DEC-000001]",
        8: "[DEC-000006]",
    }
    assert sorted(p["line"] for p in result["problems"]) == sorted(expected)
    for problem in result["problems"]:
        assert expected[problem["line"]] in problem["message"]


def test_validation_rejects_incomplete_block_parsing(cli_repository):
    """入れ子が深すぎて本文が欠落するときは、部分的な検証結果を破棄する。"""
    # 空の引用が上限に達しても、後続の参照と上限直前の定義を照合する。
    doc = cli_repository / "decision/deep.md"
    doc.parent.mkdir()
    heading = "# [DEC-000001] 先頭\n\n"
    doc.write_text(
        heading
        + "> " * 100
        + "\n\n"
        + "参照 [DEC-000002]\n\n"
        + "> " * 99
        + "# [DEC-000002] 例 `[DEC-000003]`\n"
    )
    assert validate_decisions(cli_repository)["result"] == {
        "status": "ok",
        "problems": [],
    }

    # 先に見つけた違反も返さず、検査を完了できなかった場所と理由を示す。
    doc.write_text(heading + "参照 [DEC-000003]\n\n" + "> " * 100 + "本文\n")
    report = validate_decisions(cli_repository)
    assert "files" not in report
    result = report["result"]
    Draft202012Validator(VALIDATION_TOOL_OUTPUT_SCHEMA).validate(result)
    assert result["status"] == "error"
    assert "decision/deep.md" in result["message"]
    assert "line 5" in result["message"]
    assert "nesting" in result["message"]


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
