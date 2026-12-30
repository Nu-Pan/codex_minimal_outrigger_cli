"""join の自動統合後に行われた編集を、取り込みとは独立した差分案にする。"""

import json
import os
import subprocess
import tempfile
from dataclasses import replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .runtime_git import WorktreeArtifact, require_cmoc_ignored
from .runtime_logging import current_execution_id
from .runtime_merge_validation import marker_ranges
from .runtime_paths import untracked_data_dir

type MergeEdits = dict[str, tuple[WorktreeArtifact | None, WorktreeArtifact | None]]


def _without_marker_edits(
    original: WorktreeArtifact | None, edited: WorktreeArtifact | None
) -> WorktreeArtifact | None:
    # 未解消ブロックが残る場合も、その外側の独立した変更を取り出す。
    if edited is None:
        return None
    assert isinstance(edited.content, bytes)
    try:
        text = edited.content.decode("utf-8")
        blocked = list(marker_ranges(text))
        if not blocked:
            return edited
        previous = original.content if original else b""
        assert isinstance(previous, bytes)
        old = previous.decode("utf-8").splitlines(keepends=True)
    except UnicodeError:
        return edited
    new = text.splitlines(keepends=True)
    parts: list[str] = []
    for tag, i, j, start, end in SequenceMatcher(
        None, old, new, autojunk=False
    ).get_opcodes():
        if tag == "insert":
            # 新規ファイルや連続した追記では、同じ挿入の中にも独立した行がある。
            parts.extend(
                new[line]
                for line in range(start, end)
                if not any(left <= line < right for left, right in blocked)
            )
        elif tag != "equal" and any(
            start < right and end > left for left, right in blocked
        ):
            parts.extend(old[i:j])
        else:
            parts.extend(new[start:end])
    if original is None and not parts:
        return None
    return replace(edited, content="".join(parts).encode("utf-8"))


def proposal_edits(edits: MergeEdits) -> MergeEdits:
    """Git で再現できる差分のうち、未解消のマーカーを持ち込む編集を除く。"""
    # 追跡外のパーミッションだけの差分や、取り消された編集は patch に含めない。
    selected = {}
    for name, (before, after) in edits.items():
        candidate = _without_marker_edits(before, after)
        if (
            before
            and candidate
            and before.content == candidate.content
            and not ((before.mode ^ candidate.mode) & 0o100)
        ):
            continue
        if before != candidate:
            selected[name] = before, candidate
    return selected


def _patch(edits: MergeEdits) -> bytes:
    # 両ディレクトリには実際に編集された通常ファイルだけを復元する。
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        for side in ("a", "b"):
            (root / side).mkdir()
        for name, pair in edits.items():
            for side, artifact in zip(("a", "b"), pair, strict=True):
                if artifact is None:
                    continue
                assert isinstance(artifact.content, bytes)
                path = root / side / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(artifact.content)
                path.chmod(artifact.mode)

        # index を介さず、削除と追加に分けた移動やバイナリも git apply で再現可能にする。
        result = subprocess.run(
            [
                "git",
                "diff",
                "--no-index",
                "--no-prefix",
                "--no-renames",
                "--binary",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                "--",
                "a",
                "b",
            ],
            cwd=root,
            capture_output=True,
        )
        if result.returncode != 1 or not result.stdout:
            raise OSError(f"git diff --no-index failed: {result.stderr!r}")
        return result.stdout


def _store(path: Path, data: bytes) -> None:
    # 部分的な書き込みや既存試行の上書きを成功として扱わない。
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if path.read_bytes() != data:
        raise OSError(f"join proposal verification failed: {path}")


def save_proposal(repo: Path, edits: MergeEdits, resolution: dict[str, Any]) -> Path:
    """今回の両 commit と各回の回答、編集の基準・対象、再利用可能な patch を保存する。"""
    # worktree の取消で消えない最外側の実行ごとの非追跡領域を使う。
    require_cmoc_ignored(repo)
    directory = untracked_data_dir(repo) / "join" / current_execution_id(repo)
    if directory.parent.is_symlink():
        raise OSError(f"unsafe join proposal directory: {directory.parent}")
    directory.mkdir(parents=True, exist_ok=False)
    patch = directory / "changes.patch"
    _store(patch, _patch(edits))

    # 自由文から採否を推定せず、同じファイル内の部分変更も回答と照合できるようにする。
    metadata = {
        **resolution,
        "proposal_status": "saved",
        "base": "Git 統合後、最初の解消依頼直前の作業ツリー",
        "paths": sorted(edits),
        "patch": str(patch),
        "usage": "各回の回答と検査結果を照合し、独立した変更を選んで利用すること。未取り込み。",
    }
    _store(
        directory / "proposal.json",
        json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"),
    )
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return patch
