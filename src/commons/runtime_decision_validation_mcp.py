"""対話と形式修正で、呼び出しごとに固定した work-root だけを検査する stdio MCP。"""

import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from reference.mcp.decision_validation import (
    VALIDATION_MCP_SERVER,
    VALIDATION_TOOL_ANNOTATIONS,
    VALIDATION_TOOL_DESCRIPTION,
    VALIDATION_TOOL_INPUT_SCHEMA,
    VALIDATION_TOOL_NAME,
    VALIDATION_TOOL_OUTPUT_SCHEMA,
)

from .runtime_decision_validation import validate_decisions


def _error(request_id: object, code: int, message: str) -> dict[str, object]:
    # 検査完了時の指摘と protocol error を区別する。
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _response(
    request: object, root: Path, record_path: Path
) -> dict[str, object] | None:
    # server の起動引数だけから検証先と記録先を受け取る。
    if (
        not isinstance(request, dict)
        or request.get("jsonrpc") != "2.0"
        or not isinstance(request.get("method"), str)
    ):
        return _error(None, -32600, "Invalid Request")
    if "id" not in request:
        return None
    request_id = request["id"]
    if type(request_id) not in (str, int):
        return _error(None, -32600, "Invalid Request")
    method = request["method"]
    result: dict[str, object]
    if method == "initialize":
        params = request.get("params")
        if not isinstance(params, dict) or not isinstance(
            params.get("protocolVersion"), str
        ):
            return _error(request_id, -32602, "Invalid params")
        result = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": VALIDATION_MCP_SERVER, "version": "1"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": VALIDATION_TOOL_NAME,
                    "description": VALIDATION_TOOL_DESCRIPTION,
                    "inputSchema": VALIDATION_TOOL_INPUT_SCHEMA,
                    "outputSchema": VALIDATION_TOOL_OUTPUT_SCHEMA,
                    "annotations": VALIDATION_TOOL_ANNOTATIONS,
                }
            ]
        }
    elif method == "tools/call":
        # 入力不正・中断・出力失敗のときも前回の合格を残さない。
        record_path.write_text("{}", encoding="utf-8")
        params = request.get("params")
        if (
            not isinstance(params, dict)
            or params.get("name") != VALIDATION_TOOL_NAME
            or not Draft202012Validator(VALIDATION_TOOL_INPUT_SCHEMA).is_valid(
                params.get("arguments", {})
            )
        ):
            return _error(request_id, -32602, "Invalid params")
        record = validate_decisions(root)
        value = record["result"]
        assert isinstance(value, dict)
        result = {
            "structuredContent": value,
            "content": [
                {"type": "text", "text": json.dumps(value, ensure_ascii=False)}
            ],
            "isError": value["status"] == "error",
        }
        record_path.write_text(json.dumps(record), encoding="utf-8")
    else:
        return _error(request_id, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def main() -> None:
    """一行ごとに JSON-RPC を受け付け、最後の検査結果だけを残す。"""
    # 正常な応答を返せなければ取得不能として扱う。
    root, record = map(Path, sys.argv[1:])
    response: dict[str, object] | None
    for line in sys.stdin.buffer:
        try:
            try:
                request = json.loads(line)
            except ValueError:
                record.write_text("{}", encoding="utf-8")
                response = _error(None, -32700, "Parse error")
            else:
                response = _response(request, root, record)
            if response is not None:
                print(json.dumps(response), flush=True)
        except BaseException:
            record.write_text("{}", encoding="utf-8")
            raise


if __name__ == "__main__":
    main()
