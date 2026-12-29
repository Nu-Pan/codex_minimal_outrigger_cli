"""修正用 stdio MCP と、論理 call を所有する cmoc とのプロセス単位の接続。"""

import json
import os
import secrets
import socket
import socketserver
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from reference.mcp.feedback.remediation import REMEDIATION_MCP_SERVER

from .runtime_json_schema import reject_non_json_constant

REMEDIATION_CONNECTION_ENV = "CMOC_FEEDBACK_REMEDIATION_CONNECTION"
_HOST = "127.0.0.1"


class RemediationEndpoint(Protocol):
    """起動側が一件の担当と作業先に結び付けた操作。"""

    worktree: Path
    tools: list[dict[str, object]]

    def call(self, name: str, arguments: object) -> dict[str, Any]:
        """担当・作業先の指定を受け取らず、固定された入力を使う。"""
        ...


@contextmanager
def remediation_connection(
    endpoint: RemediationEndpoint | None, environment: dict[str, str]
) -> Iterator[dict[str, str]]:
    """試行ごとに受付を開き、処理中の要求が完了してから制御を返す。"""
    # 呼び出し間で listener と接続用の秘密値を共有しない。
    if endpoint is None:
        yield environment
        return
    active = endpoint
    token = secrets.token_hex(32)
    closing = threading.Event()

    class Handler(socketserver.StreamRequestHandler):
        timeout = 5

        def handle(self) -> None:
            # 一接続一操作。単一の受付スレッドで照合と記録を直列化する。
            try:
                data = json.loads(
                    self.rfile.readline(), parse_constant=reject_non_json_constant
                )
                if (
                    not isinstance(data, dict)
                    or data.get("token") != token
                    or closing.is_set()
                ):
                    return
                if data.get("method") == "tools/list":
                    result = {"tools": active.tools}
                else:
                    result = active.call(data["name"], data["arguments"])
                self.wfile.write(json.dumps(result).encode() + b"\n")
            except OSError, ValueError, KeyError, TypeError:
                # 応答が失われても、受付済みの案は論理 call に残る。
                return

    # shutdown は処理中の handle の終了まで待つ。待機中の要求は次の試行へ渡さない。
    with socketserver.TCPServer((_HOST, 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield {
                **environment,
                REMEDIATION_CONNECTION_ENV: f"{server.server_address[1]}:{token}",
            }
        finally:
            closing.set()
            server.shutdown()
            thread.join()


def _forward(method: str, params: dict[str, Any]) -> dict[str, Any]:
    # 接続情報は起動管理側だけが設定し、tool 引数を envelope に展開しない。
    port, token = os.environ[REMEDIATION_CONNECTION_ENV].split(":", 1)
    message = {
        "token": token,
        "method": method,
        "name": params.get("name"),
        "arguments": params.get("arguments", {}),
    }
    with socket.create_connection((_HOST, int(port)), timeout=60) as client:
        client.sendall(json.dumps(message).encode() + b"\n")
        with client.makefile("rb") as stream:
            result = json.loads(stream.readline())
    if not isinstance(result, dict):
        raise ValueError("invalid response")
    return result


def _response(request: object) -> dict[str, Any] | None:
    # notification には応答せず、操作も実行しない。
    if isinstance(request, dict) and "id" not in request:
        return None
    if (
        not isinstance(request, dict)
        or request.get("jsonrpc") != "2.0"
        or type(request.get("id")) not in (str, int)
    ):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    base = {"jsonrpc": "2.0", "id": request["id"]}
    method, params = request.get("method"), request.get("params", {})
    result: dict[str, Any]
    if method == "initialize":
        result = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": REMEDIATION_MCP_SERVER, "version": "1"},
        }
    elif method == "ping":
        result = {}
    elif method in ("tools/list", "tools/call"):
        if not isinstance(params, dict) or (
            method == "tools/call" and not isinstance(params.get("name"), str)
        ):
            return {**base, "error": {"code": -32602, "message": "Invalid params"}}
        try:
            result = _forward(method, params)
        except OSError, KeyError, ValueError, OverflowError:
            return {
                **base,
                "error": {
                    "code": -32603,
                    "message": "Remediation connection unavailable",
                },
            }
        if method == "tools/call":
            result = {
                "content": [
                    {"type": "text", "text": json.dumps(result, ensure_ascii=False)}
                ],
                "structuredContent": result,
                "isError": result.get("status") == "rejected",
            }
    else:
        return {**base, "error": {"code": -32601, "message": "Method not found"}}
    return {**base, "result": result}


def main() -> None:
    """標準入出力の JSON-RPC 一行ごとに、現在の接続先へ転送する。"""
    # 不正な JSON を後続の要求に混ぜない。
    for line in sys.stdin.buffer:
        try:
            response = _response(
                json.loads(line, parse_constant=reject_non_json_constant)
            )
        except ValueError:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        if response is not None:
            print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
