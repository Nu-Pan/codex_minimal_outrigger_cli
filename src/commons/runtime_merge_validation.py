"""両 join で統合前の帰属と、取り込み候補の文書参照を照合する。"""

import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .runtime_document_ids import DocumentIds
from .runtime_errors import CmocError
from .runtime_git import file_role, git_worktree_environment, run_git
from .runtime_run_lifecycle import tree_changes

type Entry = tuple[str, str]
type Tree = dict[str, Entry]


def _tree(root: Path, commit: str, *paths: str) -> Tree:
    # モードと object ID だけを取得し、禁止対象の本文は比較に使わない。
    entries = {}
    for entry in run_git(["ls-tree", "-rz", commit, "--", *paths], root).stdout.split(
        "\0"
    ):
        if entry:
            meta, path = entry.split("\t", 1)
            mode, _, oid = meta.split()
            entries[path] = (mode, oid)
    return entries


@dataclass(frozen=True)
class IntegrationIssue:
    """再検査用の識別情報と、今回の原文に即した診断を分ける。"""

    key: tuple[str, ...]
    detail: str
    paths: tuple[str, ...]


def mixed_moves(
    root: Path, left: str, right: str, index: dict[str, str]
) -> dict[str, tuple[str, str]]:
    """片側で人間の管理下へ移り、他方の編集が自動統合された候補を返す。"""
    # 元の区分を網羅的に復元せず、Git が認識した移動のうち混入の根拠があるものを探す。
    bases = run_git(["merge-base", "--all", left, right], root).stdout.splitlines()
    moves: dict[str, tuple[str, str]] = {}
    for base in bases:
        for side, other in ((left, right), (right, left)):
            candidates = [
                change.paths
                for change in tree_changes(root, base, side)
                if change.status.startswith("R")
                and file_role(root, root / change.paths[0]) in {"spec", "realization"}
                and file_role(root, root / change.paths[1]) in {"decision", "reference"}
            ]
            if not candidates:
                continue
            # もう一方でも同じ移動先を編集している場合は、片側だけの移動ではない。
            original, moved, opposite = (
                _tree(root, rev) for rev in (base, side, other)
            )
            for old, new in candidates:
                if (
                    new not in opposite
                    and old in opposite
                    and original[old] != opposite[old]
                ):
                    # 自動統合された版だけを識別する。競合中の内容や手動で再構成した結果に
                    # 移動側の原文との一致を求めない。
                    entry = index.get(new, "")
                    if entry.endswith(" 0") and entry != " ".join((*moved[new], "0")):
                        moves[new] = old, entry
    return moves


def marker_ranges(text: str) -> Iterator[tuple[int, int]]:
    """残存する競合ブロックと単独のマーカーを、行番号の半開区間で返す。"""
    # Markdown の区切り線やバイナリの内容を競合と誤認しない。
    if "\0" in text or not any(
        mark in text for mark in ("<<<<<<<", "|||||||", ">>>>>>>")
    ):
        return
    start = None
    for line, value in enumerate(text.splitlines()):
        if value.startswith("<<<<<<<"):
            if start is not None:
                yield start, start + 1
            start = line
        elif value.startswith(">>>>>>>"):
            yield line if start is None else start, line + 1
            start = None
        elif start is None and value.startswith("|||||||"):
            yield line, line + 1
    if start is not None:
        yield start, start + 1


def _document_entries(root: Path, rev: str) -> Tree:
    # Git tree で追跡されている通常ファイルだけを使う。
    return {
        path: entry
        for path, entry in _tree(root, rev, "decision", "spec").items()
        if entry[0].startswith("100")
        and file_role(root, root / path) in {"decision", "spec"}
    }


def _read_blobs(root: Path, objects: set[str]) -> Iterator[tuple[str, bytes]]:
    # 同じ blob は一度だけ読み、ファイル数による process 増加を避ける。
    ids = sorted(objects)
    if not ids:
        return
    result = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=root,
        env=git_worktree_environment(),
        input="".join(oid + "\n" for oid in ids).encode(),
        capture_output=True,
        check=True,
    )
    content = result.stdout
    offset = 0
    for oid in ids:
        end = content.index(b"\n", offset)
        actual, kind, length = content[offset:end].decode().split()
        offset = end + 1
        if actual != oid or kind != "blob":
            raise CmocError("検査用の Git object を確認できません。", [], oid)
        yield oid, content[offset : offset + int(length)]
        offset += int(length) + 1


def check_merged_documents(
    root: Path, left: str, right: str, staged: str
) -> list[IntegrationIssue]:
    """統合で新たに発生した ID 重複・参照切れを原文の位置とともに報告する。"""
    # index を正本とし、片側の文書をそのまま採用した場合は新規違反がない。
    trees = [_document_entries(root, rev) for rev in (left, right, staged)]
    if trees[-1] in trees[:2]:
        return []
    objects = {oid for tree in trees for _, oid in tree.values()}
    documents = {oid: data.decode("utf-8") for oid, data in _read_blobs(root, objects)}
    inventories = []
    for tree in trees:
        ids = DocumentIds()
        for name, (_, oid) in tree.items():
            # 検査自体の失敗は統合で生じた参照切れと分け、解析できなかった版を示す。
            try:
                ids.add(
                    name,
                    documents[oid],
                    "decision" if name.startswith("decision/") else "spec",
                )
            except ValueError as exc:
                raise CmocError(
                    "統合対象の文書を検査できません。",
                    [],
                    f"{name}: {exc} (blob {oid})",
                ) from exc
        inventories.append(ids)
    before = inventories[:2]
    merged = inventories[-1]
    issues: list[IntegrationIssue] = []
    for item, locations in merged.definitions.items():
        if len(locations) > max(
            1, *(len(old.definitions.get(item, ())) for old in before)
        ):
            issues.append(
                IntegrationIssue(
                    ("duplicate", item),
                    "\n".join(
                        f"{path}:{line}: duplicate {item}" for path, line in locations
                    ),
                    tuple(path for path, _ in locations),
                )
            )
    # 同じ項目の改題や移動によって既存の参照切れを新規扱いしない。
    for key, refs in merged.references.items():
        source, target = key
        if target not in merged.definitions and not any(
            key in old.references and target not in old.definitions for old in before
        ):
            issues.append(
                IntegrationIssue(
                    ("missing", source, target),
                    "\n".join(
                        f"{path}:{line}: {source} -> missing {target}"
                        for path, line in refs
                    ),
                    tuple(path for path, _ in refs),
                )
            )
    return issues


def check_staged_merge(root: Path) -> list[IntegrationIssue]:
    """未統合項目と、変更した通常テキストに残った競合マーカーを列挙する。"""
    # worktree の表現ではなく、確定候補の mode と blob を NUL 区切りで取得する。
    fields = run_git(
        ["diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "-z"], root
    ).stdout.split("\0")
    issues = []
    paths: dict[str, list[str]] = {}
    for metadata, relative in zip(fields[::2], fields[1::2]):
        _, mode, _, oid, status = metadata.split()
        if status == "U":
            issues.append(
                IntegrationIssue(
                    ("unmerged", relative),
                    f"{relative}: unmerged path が残っています。",
                    (relative,),
                )
            )
        elif mode.startswith("100"):
            paths.setdefault(oid, []).append(relative)

    # Git の通常ファイルのうち、テキストに残るマーカーだけを診断する。
    markers: dict[str, int] = {}
    for oid, data in _read_blobs(root, set(paths)):
        try:
            text = data.decode("utf-8")
        except UnicodeError:
            continue
        lines = None
        for start, end in marker_ranges(text):
            # 移動・行ずれでは同じ競合とみなし、別のブロックに変わった場合は再検査する。
            if lines is None:
                lines = text.splitlines()
            block = "\n".join(lines[start:end])
            for relative in paths[oid]:
                markers[block] = markers.get(block, 0) + 1
                issues.append(
                    IntegrationIssue(
                        ("marker", block, str(markers[block])),
                        f"{relative}:{start + 1}: conflict marker が残っています。",
                        (relative,),
                    )
                )
    return issues
