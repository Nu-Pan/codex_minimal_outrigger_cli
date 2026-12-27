"""両 join で統合前の帰属と、取り込み候補の文書参照を照合する。"""

import subprocess
from collections import defaultdict
from pathlib import Path

from .runtime_document_ids import DocumentIds
from .runtime_errors import CmocError
from .runtime_git import file_role, run_git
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


def check_merge_roles(root: Path, left: str, right: str, managed_path: str) -> None:
    """初期競合の元ファイルと、人間の管理下に移動した自動統合結果を検査する。"""
    # 三つの tree と index の stage を結び、rename の両端で判断する。
    bases = run_git(["merge-base", "--all", left, right], root).stdout.splitlines()
    if left in bases or right in bases:
        return
    # 複数の共通祖先があっても、各候補で帰属を確認できれば統合できる。
    for base in bases:
        _check_merge_base(root, base, left, right, managed_path)


def _check_merge_base(
    root: Path, base: str, left: str, right: str, managed_path: str
) -> None:
    # 移動と競合の対応を確認するため、本文を含まない tree を取得する。
    trees = [_tree(root, rev) for rev in (base, left, right)]
    moves: dict[str, set[str]] = defaultdict(set)
    protected: dict[str, tuple[str, Entry]] = {}
    for side, rev in enumerate((left, right), 1):
        for change in tree_changes(root, base, rev):
            if not change.status.startswith("R"):
                continue
            old, new = change.paths
            moves[old].add(new)
            moves[new].add(old)
            if file_role(root, root / old) in {"spec", "realization"} and file_role(
                root, root / new
            ) in {"decision", "reference"}:
                protected[new] = old, trees[side][new]

    # Git の一時パスは元のパスと stage の blob まで照合する。
    staged: Tree = {}
    conflicts: dict[str, set[str]] = defaultdict(set)
    for entry in run_git(["ls-files", "--stage", "-z"], root).stdout.split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, oid, stage = meta.split()
        if stage == "0":
            staged[path] = mode, oid
            continue
        if path == managed_path and path not in moves:
            continue
        tree = trees[int(stage) - 1]
        related = {path}
        if path not in tree and "~" in path:
            related.update(name for name in tree if path.startswith(name + "~"))
        pending = list(related)
        while pending:
            for name in moves.get(pending.pop(), ()):
                if name not in related:
                    related.add(name)
                    pending.append(name)
        if not any(tree.get(name) == (mode, oid) for name in related):
            raise CmocError("競合ファイルの移動元を確認できません。", [], path)
        conflicts[path].update(related)

    for path, names in conflicts.items():
        for name in names:
            if file_role(root, root / name) not in {"spec", "realization"} or any(
                name in tree and not tree[name][0].startswith("100") for tree in trees
            ):
                raise CmocError("編集禁止対象を含む競合です。", [], f"{path}: {name}")
    for destination, (origin, expected) in protected.items():
        if staged.get(destination) != expected:
            raise CmocError(
                "人間が管理する移動先に別の変更が混入しています。",
                [],
                f"{origin} -> {destination}",
            )


def _document_entries(root: Path, rev: str) -> Tree:
    # Git tree で追跡されている通常ファイルだけを使う。
    return {
        path: entry
        for path, entry in _tree(root, rev, "decision", "spec").items()
        if entry[0].startswith("100")
        and file_role(root, root / path) in {"decision", "spec"}
    }


def _read_documents(root: Path, trees: list[Tree]) -> dict[str, str]:
    # 三つの tree で共通の blob は一度だけ読み、文書数による process 増加を避ける。
    ids = sorted({oid for tree in trees for _, oid in tree.values()})
    if not ids:
        return {}
    result = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=root,
        input="".join(oid + "\n" for oid in ids).encode(),
        capture_output=True,
        check=True,
    )
    content = result.stdout
    offset = 0
    documents = {}
    for oid in ids:
        end = content.index(b"\n", offset)
        actual, kind, length = content[offset:end].decode().split()
        offset = end + 1
        if actual != oid or kind != "blob":
            raise CmocError("文書の Git object を確認できません。", [], oid)
        documents[oid] = content[offset : offset + int(length)].decode("utf-8")
        offset += int(length) + 1
    return documents


def check_merged_documents(root: Path, left: str, right: str) -> None:
    """統合で新たに発生した ID 重複・参照切れを原文の位置とともに報告する。"""
    # index を正本とし、片側の文書をそのまま採用した場合は新規違反がない。
    staged = run_git(["write-tree"], root).stdout.strip()
    trees = [_document_entries(root, rev) for rev in (left, right, staged)]
    if trees[-1] in trees[:2]:
        return
    documents = _read_documents(root, trees)
    inventories = []
    for tree in trees:
        ids = DocumentIds()
        for name, (_, oid) in tree.items():
            ids.add(
                name,
                documents[oid],
                "decision" if name.startswith("decision/") else "spec",
            )
        inventories.append(ids)
    before = inventories[:2]
    merged = inventories[-1]
    errors: list[str] = []
    for item, locations in merged.definitions.items():
        if len(locations) > 1 and all(
            len(old.definitions.get(item, ())) <= 1 for old in before
        ):
            errors.extend(
                f"{path}:{line}: duplicate {item}" for path, line in locations
            )
    for key, refs in merged.references.items():
        source, target = key
        if target not in merged.definitions and not any(
            key in old.references and target not in old.definitions for old in before
        ):
            errors.extend(
                f"{path}:{line}: {source} -> missing {target}" for path, line in refs
            )
    if errors:
        raise CmocError(
            "統合により ID の重複または参照切れが生じます。", [], "\n".join(errors)
        )
