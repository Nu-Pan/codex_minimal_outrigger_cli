"""decision 形式検証の対象と、その call が確認した保存内容を照合する。"""

import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from reference.mcp.decision_validation import VALIDATION_TOOL_OUTPUT_SCHEMA

from .runtime_document_ids import DocumentIds
from .runtime_document_search import read_document_bytes
from .runtime_errors import CmocError
from .runtime_git import enumerate_cmoc_basic_instruction_files
from .runtime_logging import current_subcommand_logger
from .runtime_results import CodexExecResult


def _decisions(root: Path, ids: DocumentIds | None = None) -> dict[str, str]:
    # 検査と照合で対象の選別と読取方法を共用し、保存バイト列の違いも検出する。
    files = {}
    for path in enumerate_cmoc_basic_instruction_files(root).decision:
        name = path.relative_to(root).as_posix()
        try:
            content = read_document_bytes(root, name)
            files[name] = hashlib.sha256(content).hexdigest()
            if ids is not None:
                ids.add(name, content.decode("utf-8"), "decision")
        except Exception as exc:
            raise ValueError(f"{name}: {exc}") from exc
    return files


def validate_decisions(root: Path) -> dict[str, object]:
    """検査した全 path・内容と公開結果を一つの記録にまとめる。"""
    # 列挙・読取に失敗したときは部分結果を破棄する。
    ids = DocumentIds()
    try:
        files = _decisions(root, ids)
    except Exception as exc:
        reason = exc.detail if isinstance(exc, CmocError) else str(exc)
        return {
            "result": {
                "status": "error",
                "message": f"Decision validation failed: {reason}",
            }
        }
    return {
        "files": files,
        "result": {"status": "ok", "problems": ids.decision_problems()},
    }


def require_decision_validation(root: Path, output: CodexExecResult) -> None:
    """今回の最後の検査が合格し、現在の decision 全体に対応することを確かめる。"""
    # エージェントの申告を記録し、検証 MCP の成否とは独立に扱う。
    path = output.validation_record_path
    logger = current_subcommand_logger()
    if logger is not None:
        logger.event(
            "decision_format_report",
            report=output.output_text,
            validation_record=str(path),
        )
    try:
        if output.returncode != 0:
            raise ValueError(f"形式修正の終了コードは {output.returncode} です。")
        if (
            path is None
            or path.is_symlink()
            or not path.is_file()
            or not path.stat().st_size
        ):
            raise ValueError("decision 検証 MCP の実行結果がありません。")
        record = json.loads(path.read_bytes())
        result = record["result"]
        if not Draft202012Validator(VALIDATION_TOOL_OUTPUT_SCHEMA).is_valid(result):
            raise ValueError("decision 検証 MCP の結果が不正です。")
        if result["status"] != "ok" or result["problems"]:
            raise ValueError(json.dumps(result, ensure_ascii=False))
        if record["files"] != _decisions(root):
            raise ValueError("最後の検証後に decision のパスまたは内容が変わりました。")
    except Exception as exc:
        raise CmocError(
            "decision の形式検証が未完了です。",
            ["検証結果と decision の保存内容を確認してください。"],
            f"{exc}\nrecord: {path}\nreport: {output.output_text}",
        ) from exc
