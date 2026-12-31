"""decision 形式検証の対象と、その call が確認した保存内容を照合する。"""

import hashlib
import json
import os
import stat
from pathlib import Path

from jsonschema import Draft202012Validator
from reference.mcp.decision_validation import VALIDATION_TOOL_OUTPUT_SCHEMA

from .runtime_document_ids import DocumentIds
from .runtime_errors import CmocError
from .runtime_git import enumerate_cmoc_basic_instruction_files
from .runtime_logging import current_subcommand_logger
from .runtime_results import CodexExecResult


def _read_decision_bytes(root: Path, relative: str) -> bytes:
    """各 component の symlink を拒否し、確認した regular file だけを読む。"""
    # 列挙後のリンクへの差し替えを各階層で拒否する。
    parts = relative.split("/")
    descriptors: list[int] = []
    try:
        directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(directory_fd)
        for part in parts[:-1]:
            directory_fd = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd
            )
            descriptors.append(directory_fd)
        file_fd = os.open(
            parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd
        )
        descriptors.append(file_fd)
        opened = os.fstat(file_fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("document is not a regular file")
        with os.fdopen(os.dup(file_fd), "rb") as stream:
            content = stream.read()
        for depth, opened_fd in enumerate(descriptors[:-1]):
            current_directory = root.joinpath(*parts[:depth])
            current_info = current_directory.lstat()
            opened_info = os.fstat(opened_fd)
            if not stat.S_ISDIR(current_info.st_mode) or (
                current_info.st_dev,
                current_info.st_ino,
            ) != (opened_info.st_dev, opened_info.st_ino):
                raise ValueError("document parent changed during read")
        current = (root / relative).lstat()
        finished = os.fstat(file_fd)
        if (
            (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)
            != (
                opened.st_dev,
                opened.st_ino,
                opened.st_size,
                opened.st_mtime_ns,
            )
            or (finished.st_size, finished.st_mtime_ns)
            != (opened.st_size, opened.st_mtime_ns)
            or not stat.S_ISREG(current.st_mode)
        ):
            raise ValueError("document changed during read")
        return content
    except OSError as exc:
        raise ValueError("document could not be read safely") from exc
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _decisions(root: Path, ids: DocumentIds | None = None) -> dict[str, str]:
    # 検査と照合で対象の選別と読取方法を共用し、保存バイト列の違いも検出する。
    files = {}
    for path in enumerate_cmoc_basic_instruction_files(root).decision:
        name = path.relative_to(root).as_posix()
        try:
            content = _read_decision_bytes(root, name)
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
