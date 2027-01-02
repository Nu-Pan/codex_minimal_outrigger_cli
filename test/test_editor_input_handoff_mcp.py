"""editor input handoff の agent-facing MCP interface を検証する。

正本仕様:
- {{work-root}}/spec/app_spec/editor_input_handoff.md
- {{work-root}}/reference/src/reference/mcp/editor_input_handoff/overwrite_input.json
"""

import json
import socket
import sys
import threading
from contextlib import closing, nullcontext
from importlib import resources
from pathlib import Path
from unittest.mock import Mock

import pytest
from _handoff_support import handoff_body, handoff_input
from jsonschema.validators import Draft202012Validator
from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from reference.mcp.editor_input_handoff.body import build_editor_input_handoff_body
from reference.mcp.editor_input_handoff.guide import build_editor_input_handoff_guide
from reference.other.doc_ref_model import DocRef

import commons.runtime_editor_input_handoff_mcp as handoff_mcp
from commons.runtime_editor_input_handoff import start_editor_input_handoff
from commons.runtime_editor_input_handoff_protocol import (
    _HANDOFF_RESPONSE_LIMIT,
    EDITOR_INPUT_REPOSITORY_ENV,
    EDITOR_INPUT_SOURCE_ENV,
    read_handoff_message,
)


@pytest.fixture
def handoff_transport(tmp_path, monkeypatch):
    """MCP 側の検証では受信 thread を起動せず、上書き要求の送信を観測する。"""
    # 採番・route 登録は lifecycle test で検証し、ここでは解決結果だけを使う。
    target_id = "eit_000000_2026-09-29_15-04"
    connection = Mock()
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    monkeypatch.setattr(
        handoff_mcp,
        "parse_editor_input_handoff_target_id",
        lambda *_args: (("127.0.0.1", 1234), b"x" * 16),
    )
    monkeypatch.setattr(
        handoff_mcp.socket, "socket", lambda *_args: nullcontext(connection)
    )
    monkeypatch.setattr(
        handoff_mcp,
        "authenticate_editor_input_handoff_client",
        lambda *_args: True,
    )
    monkeypatch.setattr(
        handoff_mcp, "read_handoff_message", lambda *_args: {"status": "accepted"}
    )
    return target_id, connection


@pytest.fixture(scope="module")
def get_guide_result():
    """正本 schema を一度読み、各取得結果と MCP 表現を検査する。"""
    # MCP 実装とは独立に、不変の正本 resource から validator を用意する。
    schema = json.loads(
        resources.files("reference.mcp.editor_input_handoff")
        .joinpath("get_handoff_guide_result.json")
        .read_text(encoding="utf-8")
    )
    validator = Draft202012Validator(schema)

    def get_result(arguments):
        # 応答は毎回取得し、共有するのは検査の準備だけに限る。
        response = handoff_mcp._response(
            {
                "jsonrpc": "2.0",
                "id": "guide",
                "method": "tools/call",
                "params": {"name": "get_handoff_guide", "arguments": arguments},
            }
        )
        result = response["result"]
        value = result["structuredContent"]
        validator.validate(value)
        assert json.loads(result["content"][0]["text"]) == value
        assert result["isError"] is (value["status"] == "error")
        return value

    return get_result


# 実行・target ID の永続化は専用テストへ委ね、target・route・実接続の検査を保つ。
@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_handoff_guide_returns_complete_large_receiver_template(
    tmp_path, monkeypatch, get_guide_result
):
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    work = tmp_path / ".cmoc/gu/log/editor_input/input.md"
    work.parent.mkdir(parents=True)
    work.write_text("private editor content")
    # 上書き応答の上限を超える境界を、過剰な本文量なしで検証する。
    line = "受信先の制約"
    repeat_count = _HANDOFF_RESPONSE_LIMIT // len(line.encode("utf-8")) + 1
    skeleton = f"{line}\r\n" * repeat_count + "{{original-prompt-here}}"
    expected_guide = build_editor_input_handoff_guide(skeleton)
    assert len(expected_guide.encode("utf-8")) > _HANDOFF_RESPONSE_LIMIT
    target = start_editor_input_handoff(tmp_path, work, skeleton)
    monkeypatch.delenv(EDITOR_INPUT_SOURCE_ENV, raising=False)
    try:
        result = get_guide_result({"target_id": target.target_id})
        assert result == {
            "status": "ok",
            "guide_text": expected_guide,
        }
        assert "private editor content" not in json.dumps(result)
        assert work.read_text() == "private editor content"
    finally:
        target.close()
    assert not target.handoff_guide_path.exists()


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_unavailable_guide_never_returns_editor_content(
    tmp_path, input_path, monkeypatch, get_guide_result
):
    """同じ active target で各取得失敗と復帰を検証し、登録・受信 thread を共用する。"""
    # 差し替え先と元のガイドを区別できる本文を用意する。
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    body = b"private editor content"
    input_path.write_bytes(body)
    target = start_editor_input_handoff(
        tmp_path, input_path, "{{original-prompt-here}}"
    )
    try:
        guide_path = target.handoff_guide_path
        guide_bytes = guide_path.read_bytes()
        replacements = {
            "invalid_utf8": b"\xff",
            "same_size": body.ljust(len(guide_bytes)),
            "appended": guide_bytes + body,
            "line_endings": guide_bytes.replace(b"\n", b"\r\n"),
        }
        for damage in ("missing", "symlink", "hardlink", *replacements):
            guide_path.unlink()
            if damage == "symlink":
                guide_path.symlink_to(input_path)
            elif damage == "hardlink":
                guide_path.hardlink_to(input_path)
            elif damage in replacements:
                guide_path.write_bytes(replacements[damage])
            result = get_guide_result({"target_id": target.target_id})
            assert body.decode() not in json.dumps(result), damage
            assert result["status"] == "error", damage
            assert input_path.read_bytes() == body, damage

            # 正常取得へ戻し、前の失敗結果の使い回しが次の故障を隠さないようにする。
            guide_path.unlink(missing_ok=True)
            guide_path.write_bytes(guide_bytes)
            assert get_guide_result({"target_id": target.target_id}) == {
                "status": "ok",
                "guide_text": guide_bytes.decode("utf-8"),
            }, damage
    finally:
        target.close()


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_handoff_guide_rejects_extra_fields_for_active_target(
    tmp_path, input_path, monkeypatch, get_guide_result
):
    """宛先が有効でも、本文やパスを含む取得要求は受け付けない。"""
    # 上書きも受け付ける状態で、余分な入力だけを変えて結果を比べる。
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    target = start_editor_input_handoff(
        tmp_path, input_path, "{{original-prompt-here}}"
    )
    try:
        target.begin_editor_wait()
        arguments = {"target_id": target.target_id}
        for field in ("content", "file_path"):
            result = get_guide_result({**arguments, field: "private input"})
            assert result["status"] == "error", field
            assert "private input" not in json.dumps(result), field
            assert input_path.read_bytes() == b"", field
        assert get_guide_result(arguments)["status"] == "ok"
    finally:
        target.close()


@pytest.mark.parametrize(
    "arguments",
    [
        None,
        {},
        {"target_id": " "},
        {"target_id": 1},
        {"target_id": "unknown"},
        {"target_id": "\ud800"},
        {"target_id": "unknown", "content": "private input"},
        {"target_id": "unknown", "file_path": "private input"},
    ],
)
def test_handoff_guide_rejects_invalid_or_unknown_target_without_input_leak(
    tmp_path, monkeypatch, get_guide_result, arguments
):
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    result = get_guide_result(arguments)
    assert result["status"] == "error"
    assert "private input" not in json.dumps(result)


@pytest.mark.usefixtures("nonpersistent_handoff_ids", "recursive_json_decoder")
def test_handoff_guide_rejects_unreadable_route(
    tmp_path, input_path, monkeypatch, get_guide_result
):
    """宛先情報の解析が再帰上限に達しても、取得失敗を返す。"""
    # 取得可能な target の登録情報だけを壊し、存在しない ID での失敗と区別する。
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    with closing(start_editor_input_handoff(tmp_path, input_path, "guide")) as target:
        arguments = {"target_id": target.target_id}
        assert get_guide_result(arguments)["status"] == "ok"
        directory = tmp_path / ".cmoc/gu/state/editor_input_handoff"
        route = directory / f"{target.target_id}.json"
        depth = sys.getrecursionlimit()
        route.write_text("[" * depth + "]" * depth, encoding="utf-8")
        assert get_guide_result(arguments)["status"] == "error"


@pytest.mark.usefixtures("recursive_json_decoder")
@pytest.mark.parametrize("failure", ["integer", "nesting"])
def test_handoff_guide_rejects_undecodable_target_response(
    monkeypatch, handoff_transport, get_guide_result, failure
):
    """応答を解析できないときは、内容を転記せず取得失敗を返す。"""
    # schema 検査より前に JSON の整数変換または再帰の上限に達する応答を渡す。
    target_id, connection = handoff_transport
    if failure == "integer":
        value = b"9" * (sys.int_info.default_max_str_digits + 1)
    else:
        depth = sys.getrecursionlimit()
        value = b"[" * depth + b"]" * depth
    connection.recv.side_effect = [b'{"private input":' + value + b"}\n", b""]
    monkeypatch.setattr(handoff_mcp, "read_handoff_message", read_handoff_message)

    result = get_guide_result({"target_id": target_id})
    assert result["status"] == "error"
    assert "private input" not in json.dumps(result)
    connection.recv.assert_called()


@pytest.mark.parametrize(
    "target_result",
    [
        None,
        {"status": "ok"},
        {"status": "error", "message": " "},
        {"status": "ok", "guide_text": "public guide", "content": "private input"},
    ],
)
def test_handoff_guide_rejects_invalid_target_result_without_input_leak(
    monkeypatch, handoff_transport, get_guide_result, target_result
):
    """欠落・不正・余分な本文を含む受信応答はガイドとして返さない。"""
    target_id, connection = handoff_transport
    monkeypatch.setattr(
        handoff_mcp,
        "read_handoff_message",
        lambda *_args, **_kwargs: target_result,
    )
    result = get_guide_result({"target_id": target_id})
    assert result["status"] == "error"
    assert "private input" not in json.dumps(result)
    connection.sendall.assert_called_once()


def test_handoff_mcp_exposes_only_guide_and_overwrite_with_canonical_schemas() -> None:
    """取得と上書きだけを公開し、正本 schema を複製せず返す。"""
    initialized = handoff_mcp._response(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test-client", "version": "1"},
            },
        }
    )
    assert initialized is not None
    assert initialized["result"]["protocolVersion"] == "2025-06-18"
    assert initialized["result"]["capabilities"] == {"tools": {"listChanged": False}}

    listed = handoff_mcp._response(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    )
    assert listed is not None
    tools = listed["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["get_handoff_guide", "overwrite"]
    for tool in tools:
        expected_schema = json.loads(
            resources.files("reference.mcp.editor_input_handoff")
            .joinpath(f"{tool['name']}_input.json")
            .read_text(encoding="utf-8")
        )
        assert tool["inputSchema"] == expected_schema
    assert tools[0]["outputSchema"] == json.loads(
        resources.files("reference.mcp.editor_input_handoff")
        .joinpath("get_handoff_guide_result.json")
        .read_text(encoding="utf-8")
    )

    for method in ("resources/list", "prompts/list"):
        response = handoff_mcp._response(
            {"jsonrpc": "2.0", "id": method, "method": method, "params": {}}
        )
        assert response is not None
        assert response["error"]["code"] == -32601


@pytest.mark.parametrize(
    "message",
    [
        {"jsonrpc": "1.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "id": True, "method": "ping"},
        {"jsonrpc": "2.0", "id": [], "method": "ping"},
        {"jsonrpc": "2.0", "id": 1, "method": 1},
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": "invalid"},
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []},
    ],
)
def test_handoff_mcp_rejects_invalid_jsonrpc_request(
    message: dict[str, object],
) -> None:
    """JSON-RPC 2.0 の request 形状を満たさない入力を実行しない。"""
    assert handoff_mcp._response(message) == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Invalid Request"},
    }


@pytest.mark.parametrize("requested", ["2024-11-05", "future-version"])
def test_handoff_mcp_negotiates_only_supported_protocol_version(
    requested: str,
) -> None:
    """未対応の MCP protocol version をそのまま採用しない。"""
    response = handoff_mcp._response(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": requested,
                "capabilities": {},
                "clientInfo": {"name": "test-client", "version": "1"},
            },
        }
    )
    assert response is not None
    assert response["result"]["protocolVersion"] == "2025-06-18"


def test_handoff_mcp_requires_initialize_protocol_parameter() -> None:
    """initialize の必須 protocolVersion 欠落を method error にする。"""
    response = handoff_mcp._response(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    )
    assert response == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {"code": -32602, "message": "Invalid params"},
    }


@pytest.mark.parametrize(
    "params",
    [
        {
            "protocolVersion": "2025-06-18",
            "clientInfo": {"name": "client", "version": "1"},
        },
        {"protocolVersion": "2025-06-18", "capabilities": {}},
        {
            "protocolVersion": "2025-06-18",
            "capabilities": [],
            "clientInfo": {"name": "client", "version": "1"},
        },
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "client"},
        },
    ],
)
def test_handoff_mcp_requires_initialize_capabilities_and_client_info(
    params: dict[str, object],
) -> None:
    """initialize の capabilities と clientInfo を必須として扱う。"""
    response = handoff_mcp._response(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}
    )
    assert response == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {"code": -32602, "message": "Invalid params"},
    }


def test_handoff_mcp_rejects_invalid_input_without_returning_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """schema 違反と transport 不可能な文字列を、本文を漏らさず tool error にする。"""
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, "/tmp/repository")
    payloads: tuple[object, ...] = (
        {"target_id": "target", "content": ["private content"]},
        handoff_input("\ud800", "private content"),
    )

    for payload in payloads:
        response = handoff_mcp._response(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "overwrite", "arguments": payload},
            }
        )
        assert response is not None
        result = response["result"]
        value = result["structuredContent"]
        assert value["status"] == "rejected"
        assert value["code"] == "invalid_input"
        assert result["isError"] is True
        assert json.loads(result["content"][0]["text"]) == value
        assert "private content" not in json.dumps(response, ensure_ascii=True)


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_handoff_response_loss_reports_unknown_while_write_completes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handoff_source,
) -> None:
    """受付済み上書きの応答を失っても、非 active や未反映とは報告しない。"""
    work = tmp_path / ".cmoc/gu/log/editor_input/input.md"
    work.parent.mkdir(parents=True)
    work.write_text("initial", encoding="utf-8")
    target = start_editor_input_handoff(tmp_path, work, "{{original-prompt-here}}")
    entered = threading.Event()
    release = threading.Event()
    overwrite = target._overwrite
    read_response = handoff_mcp.read_handoff_message

    def delayed_overwrite(content: str) -> None:
        entered.set()
        assert release.wait(5)
        overwrite(content)

    def lose_response(connection: socket.socket, timeout: float) -> object:
        assert entered.wait(2)
        # EOF で応答だけを失わせる。timeout の結果判定は transport 境界で検証する。
        connection.shutdown(socket.SHUT_RD)
        return read_response(connection, timeout)

    monkeypatch.setattr(target, "_overwrite", delayed_overwrite)
    monkeypatch.setattr(handoff_mcp, "read_handoff_message", lose_response)
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    try:
        target.begin_editor_wait()
        response = handoff_mcp._response(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "overwrite",
                    "arguments": handoff_input(target.target_id, "private content"),
                },
            }
        )
        assert response is not None
        result = response["result"]["structuredContent"]
        assert result["status"] == "unknown"
        assert result["code"] == "transport_unavailable"
        assert result["retryable"] is False
        assert "may have been applied" in result["message"]
        assert "private content" not in json.dumps(response)
        assert work.read_text(encoding="utf-8") == "initial"
    finally:
        release.set()
        target.close()
    assert work.read_text(encoding="utf-8") == handoff_body(
        "private content", handoff_source
    )


@pytest.mark.usefixtures("handoff_source")
@pytest.mark.parametrize(
    ("stage", "error", "status", "retryable"),
    [
        ("connect", PermissionError(), "rejected", True),
        ("authenticate", TimeoutError(), "rejected", True),
        ("sendall", BrokenPipeError(), "unknown", False),
        ("recv", TimeoutError(), "unknown", False),
    ],
)
def test_handoff_transport_errors_distinguish_submission_uncertainty(
    monkeypatch: pytest.MonkeyPatch,
    handoff_transport,
    stage: str,
    error: OSError,
    status: str,
    retryable: bool,
) -> None:
    """送信前の失敗と、送信中・応答喪失による結果不明を区別する。"""
    target_id, connection = handoff_transport
    authenticate = Mock(return_value=True)
    if stage == "authenticate":
        authenticate.side_effect = error
    else:
        getattr(connection, stage).side_effect = error
    if stage == "recv":
        # 受信器を通した timeout を待機なしで起こし、応答喪失の unknown 判定を守る。
        monkeypatch.setattr(handoff_mcp, "read_handoff_message", read_handoff_message)
    monkeypatch.setattr(
        handoff_mcp, "authenticate_editor_input_handoff_client", authenticate
    )
    result = handoff_mcp._submit(handoff_input(target_id, "private content"))
    assert result["status"] == status
    assert result["code"] == "transport_unavailable"
    assert result["retryable"] is retryable
    assert "not active" not in result["message"]
    assert "private content" not in json.dumps(result)
    if stage == "recv":
        connection.sendall.assert_called_once()


@pytest.mark.usefixtures("handoff_source")
def test_handoff_mcp_strips_unexpected_target_result_fields(
    monkeypatch: pytest.MonkeyPatch,
    handoff_transport,
) -> None:
    """target response の余分な field を agent-facing result へ転送しない。"""
    target_id, _connection = handoff_transport
    monkeypatch.setattr(
        handoff_mcp,
        "read_handoff_message",
        lambda *_args: {
            "status": "rejected",
            "code": "write_failed",
            "message": "editor input overwrite failed",
            "retryable": False,
            "content": "private content",
        },
    )
    result = handoff_mcp._submit(handoff_input(target_id, "private content"))

    assert result == {
        "status": "rejected",
        "code": "write_failed",
        "message": "editor input overwrite failed",
        "retryable": False,
    }
    assert "private content" not in json.dumps(result)


@pytest.mark.usefixtures("handoff_source")
@pytest.mark.parametrize(
    "change",
    [
        {"goal": "  \n"},
        {"instructions": None},
        {"instructions": "\ud800private input"},
        {"background": ""},
        {"decisions": []},
        {"open_questions": "\t"},
        {"references": None},
        {"references": [{"file_path": "/document.md"}]},
        # schema を満たしても、後続の ID が DocRef の検査に通らなければ全体を拒否する。
        {
            "references": [
                {"description": "first", "file_path": "/document.md", "id": None},
                {
                    "description": "private input",
                    "file_path": None,
                    "id": "DEC-00000１",
                },
            ]
        },
        {
            "references": [
                {"description": "first", "file_path": None, "id": "DEC-000001"},
                {
                    "description": "second",
                    "file_path": "/document.md",
                    "id": None,
                    "extra": "private input",
                },
            ]
        },
        {"source": {"execution_id": "forged"}},
        {"content": "private input"},
    ],
)
def test_invalid_handoff_fields_leave_target_untouched(handoff_transport, change):
    """不正入力は拒否され、受信側へ上書き要求が届かない。"""
    # 参照の後続要素も含め、不正な項目が一つでもあれば接続前に拒否する。
    target_id, connection = handoff_transport
    result = handoff_mcp._submit(
        {**handoff_input(target_id, "private input"), **change}
    )
    assert result["status"] == "rejected"
    assert result["code"] == "invalid_input"
    assert "private input" not in json.dumps(result)
    connection.connect.assert_not_called()
    connection.sendall.assert_not_called()


@pytest.mark.usefixtures("handoff_source", "recursive_json_decoder")
@pytest.mark.parametrize(
    ("stage", "code"),
    [("schema", "invalid_input"), ("source", "source_unavailable")],
)
def test_handoff_overwrite_rejects_excessive_nesting(
    monkeypatch, handoff_transport, stage, code
):
    """検証中の再帰上限到達をその要求だけの失敗とし、次の上書きを受け付ける。"""

    # JSON の解析に成功しても、型違反を示すために深い配列を repr すると失敗し得る。
    class DeepArray(list):
        def __repr__(self):
            # C スタックの残量に依存せず検証時の失敗を再現する。
            raise RecursionError("private input")

    target_id, connection = handoff_transport
    fields = handoff_input(target_id, "private input")
    with monkeypatch.context() as patch:
        if stage == "schema":
            fields["instructions"] = DeepArray()
        else:
            depth = sys.getrecursionlimit()
            patch.setenv(EDITOR_INPUT_SOURCE_ENV, "[" * depth + "]" * depth)
        result = handoff_mcp._submit(fields)

    # 検証失敗時には接続せず、正常な入力と送信元に戻すと一度だけ送信する。
    assert result["status"] == "rejected"
    assert result["code"] == code
    assert "private input" not in json.dumps(result)
    connection.connect.assert_not_called()
    connection.sendall.assert_not_called()
    retry = handoff_mcp._submit(handoff_input(target_id, "next"))
    assert retry == {"status": "accepted"}
    connection.sendall.assert_called_once()


@pytest.mark.usefixtures("handoff_source")
@pytest.mark.parametrize(
    "reference_change",
    [
        {"description": ""},
        {"description": "private\nreference"},
        {"description": "private\rreference"},
        {"file_path": "relative.md"},
        {"file_path": None},
        {"id": "DEC-000001"},
        {"file_path": None, "id": "DEC-０００００１"},
        {"file_path": None, "id": "SPC-00000١"},
        {"file_path": None, "id": "[SPC-000001]"},
        {"file_path": None, "id": "SPC-000001\n"},
        {"file_path": None, "id": 1},
    ],
)
def test_invalid_handoff_references_leave_target_untouched(
    handoff_transport, reference_change
):
    """参照の構造・値が不正なら、本文や参照情報を漏らさず送信前に拒否する。"""
    target_id, connection = handoff_transport
    fields = handoff_input(target_id, "private input")
    fields["references"] = [
        {
            "description": "private reference",
            "file_path": "/document.md",
            "id": None,
            **reference_change,
        }
    ]

    result = handoff_mcp._submit(fields)

    assert result["status"] == "rejected"
    assert result["code"] == "invalid_input"
    assert "private" not in json.dumps(result)
    connection.connect.assert_not_called()
    connection.sendall.assert_not_called()


@pytest.mark.usefixtures("handoff_source")
@pytest.mark.parametrize(
    "source_change",
    [
        None,
        "malformed-json",
        {},
        {"execution_id": ""},
        {"subcommand": []},
        {"codex_call_id": "  "},
        {"sub_command_log_path": "relative.jsonl"},
    ],
)
def test_missing_or_invalid_source_refuses_handoff(
    monkeypatch, handoff_transport, source_change
):
    """送信元情報の欠落・破損時は上書き要求を送信しない。"""
    target_id, connection = handoff_transport
    if isinstance(source_change, dict) and source_change:
        source = json.loads(handoff_mcp.os.environ[EDITOR_INPUT_SOURCE_ENV])
        source.update(source_change)
        value = json.dumps(source)
    else:
        value = (
            json.dumps(source_change)
            if source_change != "malformed-json"
            else source_change
        )
    monkeypatch.setenv(EDITOR_INPUT_SOURCE_ENV, value)
    result = handoff_mcp._submit(handoff_input(target_id, "private input"))
    assert result["code"] == "source_unavailable"
    assert "private input" not in json.dumps(result)
    connection.sendall.assert_not_called()


def test_handoff_uses_canonical_body_and_typed_references(
    tmp_path, handoff_transport, handoff_source
):
    """ファイル参照と ID 参照を型付きの値へ変換し、正本 builder で本文へ組み込む。"""
    # 同じファイルへの複数の説明、repository 外の資料、両区分の ID を引き渡す。
    target_id, connection = handoff_transport
    reference_path = tmp_path / "src/worker.py"
    external_path = tmp_path.parent / '関連`"資料"\n- [DEC-000001].md'
    external_description = "  背景資料の `{{work-root}}`  "
    references = [
        DocRef("処理本体", reference_path, None),
        DocRef("Worker.run", reference_path, None),
        DocRef(external_description, external_path, None),
        DocRef("ログの決定事項", None, "DEC-000001"),
        DocRef("ログの仕様", None, "SPC-000002"),
    ]
    fields = handoff_input(target_id, "本文を保持する <!-- コメント -->\n続き")
    # 推測・提案やエージェントが補った仕様を、人間の決定と分けて渡す。
    fields["background"] = (
        "未読を見落としたくないのではないかと推測しています。\n"
        "未読を太字で示すのはエージェントが補った仕様です。"
    )
    fields["decisions"] = "一覧の既読表示を維持する。"
    fields["open_questions"] = (
        "探す手間を減らすため未読だけの表示を提案します。切り替えを追加しますか？"
    )
    fields["references"] = [
        {
            "description": ref.description,
            "file_path": str(ref.file_path) if ref.file_path is not None else None,
            "id": ref.id,
        }
        for ref in references
    ]
    # 同じ入力を二度送り、いずれも正本 builder による全文と一致することを確かめる。
    expected = build_editor_input_handoff_body(
        **{
            key: value
            for key, value in fields.items()
            if key not in {"target_id", "references"}
        },
        references=references,
        source=handoff_source,
    )
    for _ in range(2):
        connection.sendall.reset_mock()
        assert handoff_mcp._submit(fields) == {"status": "accepted"}
        sent = b"".join(call.args[0] for call in connection.sendall.call_args_list)
        request = json.loads(sent)
        assert request["payload"] == {"target_id": target_id, "content": expected}

    # 送信された本文の自由記述と送信元情報を、それぞれ対応する項目で確認する。
    body = request["payload"]["content"]
    background, rest = body.split("# 決定事項と理由\n")
    decisions, rest = rest.split("# 未確定事項\n")
    questions, rest = rest.split("# 参照情報\n")
    reference_list, source = rest.split("# 送信元情報\n")
    assert fields["background"] in background
    assert decisions.strip() == f"```markdown\n{fields['decisions']}\n```"
    assert fields["open_questions"] in questions
    assert "<!-- コメント -->" in background
    assert handoff_source.codex_call_id in source
    assert target_id not in body

    # 参照先ごとにインラインコードを JSON として復元し、ID とパスの中の文字列を区別する。
    [listing] = SyntaxTreeNode(MarkdownIt().parse(reference_list)).children
    assert listing.type == "bullet_list"
    groups = {}
    for item in listing.children:
        location, *descriptions = (
            json.loads(node.content) if node.type == "code_inline" else node.content
            for node in item.walk()
            if node.type in {"code_inline", "text"}
        )
        assert location not in groups
        groups[location] = descriptions
    assert groups == {
        str(reference_path): ["Worker.run", "処理本体"],
        str(external_path): [external_description],
        "[DEC-000001]": ["ログの決定事項"],
        "[SPC-000002]": ["ログの仕様"],
    }


@pytest.mark.usefixtures("handoff_source")
def test_handoff_builder_failure_does_not_leak_input_or_write(
    monkeypatch, handoff_transport
):
    """本文生成の例外は入力を漏らさず拒否し、上書き要求を送信しない。"""
    target_id, connection = handoff_transport

    def fail(**_kwargs):
        raise RuntimeError("private input")

    monkeypatch.setattr(handoff_mcp, "build_editor_input_handoff_body", fail)
    result = handoff_mcp._submit(handoff_input(target_id, "private input"))
    assert result["status"] == "rejected"
    assert "private input" not in json.dumps(result)
    connection.sendall.assert_not_called()
