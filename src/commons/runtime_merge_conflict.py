"""両 join の内容統合、検査と再依頼、未解消時の部分成果を扱う。"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from reference.request_builder.basic import AgentCallParameter

from .runtime_codex import run_codex_exec
from .runtime_errors import CmocError, error_detail
from .runtime_git import (
    WorktreeArtifact,
    capture_worktree_snapshot,
    file_role,
    literal_pathspec,
    run_git,
    status_path_statuses,
)
from .runtime_logging import current_subcommand_logger
from .runtime_merge_proposal import MergeEdits, proposal_edits, save_proposal
from .runtime_merge_validation import (
    IntegrationIssue,
    check_merged_documents,
    check_staged_merge,
    mixed_moves,
)
from .runtime_paths import refactor_state_path, repo_root
from .runtime_primary_report import update_primary_report_fields
from .runtime_refactor import merge_refactor_states
from .runtime_results import CodexExecCallable


def unmerged_paths(root: Path) -> list[str]:
    """marker の有無に依存せず Git index の未統合 path を列挙する。"""
    # 改行を含む path を分割しない。
    return [
        path
        for path in run_git(
            ["diff", "--name-only", "-z", "--diff-filter=U"], root
        ).stdout.split("\0")
        if path
    ]


def _index(root: Path) -> dict[str, str]:
    # 未統合の場合も全 stage を記録し、変更・削除のどちらが残ったかを照合する。
    entries: dict[str, str] = {}
    for row in run_git(["ls-files", "--stage", "-z"], root).stdout.split("\0"):
        if row:
            metadata, name = row.split("\t", 1)
            entries[name] = (entries.get(name, "") + " " + metadata).strip()
    return entries


def _snapshot(root: Path, index: dict[str, str]) -> dict[str, WorktreeArtifact]:
    # 既に自動統合されたファイルや、初期競合一覧外の追加・削除も比較する。
    paths = set(index)
    paths.update(
        name
        for name in run_git(
            ["ls-files", "--others", "--exclude-standard", "-z"], root
        ).stdout.split("\0")
        if name
    )
    # memo は本文を取得せず、パスと変更の有無だけを扱う。
    private = {p for p in paths if p == "memo" or p.startswith("memo/")}
    entries = dict(capture_worktree_snapshot(root, paths=paths - private).entries)
    for name in private:
        try:
            info = (root / name).lstat()
        except FileNotFoundError:
            continue
        entries[name] = WorktreeArtifact("private", str(info.st_ctime_ns), info.st_mode)
    return entries


def _observe_edits(
    root: Path,
    before: dict[str, WorktreeArtifact],
    after: dict[str, WorktreeArtifact],
    conflicts: set[str],
    edits: MergeEdits,
    call: dict[str, Any],
) -> set[str]:
    # 行った編集と、内容を変えずに staging する競合を区別する。
    changed = {
        path
        for path in before.keys() | after.keys()
        if before.get(path) != after.get(path)
    }
    call["changed_paths"] = sorted(changed)
    forbidden = []
    for name in changed | conflicts:
        pair = before.get(name), after.get(name)
        if file_role(root, root / name) is None or any(
            artifact is not None and artifact.kind != "file" for artifact in pair
        ):
            forbidden.append(name)
            continue
        if name in changed:
            # 再依頼後も当初の基準を保持し、管理物や一度戻した編集を混ぜない。
            original = edits.get(name, pair)[0]
            if original == pair[1]:
                edits.pop(name, None)
            else:
                edits[name] = original, pair[1]
    if forbidden:
        raise CmocError(
            "競合解消で編集禁止対象が変更されました。", [], "\n".join(sorted(forbidden))
        )
    return changed


def _stage(root: Path, paths: set[str]) -> None:
    # 確認した path だけを追加し、編集されなかった変更・削除競合も確定対象にする。
    if paths:
        run_git(
            ["add", "-A", "--", *(literal_pathspec(path) for path in sorted(paths))],
            root,
        )


def resolve_merge_conflicts(
    root: Path,
    build_parameter: Callable[[str], AgentCallParameter],
    *,
    target_commit: str,
    source_commit: str,
    initial_conflicts: list[str],
    codex_exec: CodexExecCallable | None = None,
    purpose: str,
    before_commit: Callable[[], None] | None = None,
    record_result: Callable[[dict[str, Any]], None] | None = None,
    sync_managed_entries: bool = True,
) -> dict[str, Any]:
    """Git の統合結果を両 HEAD に対して検査し、合格した tree だけを確定する。"""
    # 初期状態は後続の staging では復元できないため、呼び出し前に残す。
    conflicts = set(initial_conflicts)
    managed = refactor_state_path(root).relative_to(root).as_posix()
    content = conflicts - {managed}
    kinds = (
        {
            path.relative_to(root).as_posix(): status
            for status, path in status_path_statuses(root)
            if path.relative_to(root).as_posix() in conflicts
        }
        if conflicts
        else {}
    )
    result: dict[str, Any] = {
        "source_commit": source_commit,
        "target_commit": target_commit,
        "initial_conflicts": initial_conflicts,
        # 後から index に追加された別の変更を準備時の差分と見なさない。
        "merge_paths": sorted(
            conflicts
            | {
                path
                for path in run_git(
                    ["diff", "--cached", "--name-only", "--no-renames", "-z"], root
                ).stdout.split("\0")
                if path
            }
        ),
        "conflict_kinds": kinds,
        "content_conflicts": sorted(content),
        "agent_status": "not_needed",
        "agent_report": None,
        "call_log": None,
        "incidental_paths": [],
        "calls": [],
        "checks": [],
    }

    def save() -> None:
        # 途中の失敗でも最外側の report と復旧記録から直前の状態を追跡できるようにする。
        update_primary_report_fields(conflict_resolution=result)
        if record_result is not None:
            record_result(result)

    def request_edits(
        diagnostics: str, index: dict[str, str], pending_content: set[str]
    ) -> set[str] | None:
        # 各回の正式な回答と編集範囲を記録し、解消したときだけ staging 対象を返す。
        call: dict[str, Any] = {
            "integration_issues": diagnostics,
            "agent_status": "started",
            "resolution_status": None,
            "agent_report": None,
            "call_log": None,
        }
        result["calls"].append(call)
        result.update(call)
        save()
        logger = current_subcommand_logger()
        event_start = logger.event_count() if logger else 0
        try:
            parameter = build_parameter(diagnostics)
            before = _snapshot(root, index)
            output = (codex_exec or run_codex_exec)(
                parameter, root=repo_root(root), purpose=purpose
            )
        except BaseException as exc:
            # 正式な回答がない場合も、この依頼に属する最後の試行と出力先を記録する。
            if logger:
                for event in logger.event_records(start=event_start):
                    if (
                        event.get("event") == "codex_call"
                        and event.get("purpose") == purpose
                    ):
                        call.update(
                            call_log=event.get("call_log_path"),
                            output_path=event.get("output_path"),
                        )
            call.update(agent_status="failed", error=error_detail(exc))
            result.update(call)
            save()
            raise
        log = getattr(output, "call_log_path", None)
        call.update(
            agent_status="completed",
            resolution_status=output.output_json["status"],
            agent_report=output.output_json["report"],
            call_log=str(log) if log else None,
        )
        result.update(call)
        # 停止確認や編集の観測中に中断しても、差分案の要否が判明するまで戻さない。
        if call["resolution_status"] == "unresolved":
            result["proposal_status"] = "pending"
        save()
        if before_commit is not None:
            before_commit()

        # Git 管理の変更があれば帰属を確認できないため staging しない。
        heads = run_git(["rev-parse", "HEAD", "MERGE_HEAD"], root, check=False)
        if (
            heads.returncode
            or heads.stdout.split() != [target_commit, source_commit]
            or index != _index(root)
        ):
            result["ownership_error"] = (
                "解消中に HEAD、MERGE_HEAD または index が変更されました。"
            )
            save()
            raise CmocError(result["ownership_error"], [], "")
        after = _snapshot(root, index)
        resolved = call["resolution_status"] == "resolved"
        changed = _observe_edits(
            root,
            before,
            after,
            pending_content if resolved else set(),
            edits,
            call,
        )
        result["incidental_paths"] = sorted(
            set(result["incidental_paths"]) | (changed - content)
        )
        save()
        return changed if resolved else None

    # 比較元と最初の競合状態を以後の検査でも共有する。
    save()
    index = _index(root)
    moves = mixed_moves(root, target_commit, source_commit, index)
    result["initial_stages"] = {name: index.get(name) for name in sorted(content)}
    edits: MergeEdits = {}
    seen: set[frozenset[tuple[str, ...]]] = set()
    previous: frozenset[tuple[str, ...]] = frozenset()
    diagnostics = ""
    pending = conflicts.copy()
    while True:
        # Git の競合だけなら検査結果を付けず、再検査からは毎回新しい call にする。
        stage = pending.copy()
        if pending - {managed} or diagnostics:
            changed = request_edits(diagnostics, index, pending - {managed})
            if changed is None:
                break
            stage.update(changed)

        # 管理物は cmoc が統合し、内容の staging 後に検査する。
        if managed in pending:
            merge_refactor_states(
                root, (target_commit, source_commit), sync_entries=sync_managed_entries
            )
        _stage(root, stage)
        issues = check_staged_merge(root)
        if stage:
            index = _index(root)
        if content or moves:
            result["conflict_outcomes"] = {
                name: index.get(name, "deleted") for name in sorted(content)
            }
            for destination, (origin, expected) in moves.items():
                if index.get(destination) == expected:
                    issues.append(
                        IntegrationIssue(
                            ("move", origin, destination),
                            f"{origin} -> {destination}: 人間が管理する移動先に別の変更が混入しています。",
                            (destination,),
                        )
                    )
        pending = {issue.paths[0] for issue in issues if issue.key[0] == "unmerged"}
        if not pending:
            tree = run_git(["write-tree"], root).stdout.strip()
            issues.extend(
                check_merged_documents(root, target_commit, source_commit, tree)
            )
        diagnostics = "\n".join(issue.detail for issue in issues)
        result["checks"].append({"passed": not issues, "issues": diagnostics})
        save()
        if not issues:
            run_git(["commit", "--no-edit"], root)
            return result

        # 現在の行番号や無関係な本文変更では再依頼を続けない。
        keys = frozenset(issue.key for issue in issues)
        if keys in seen or (previous and previous <= keys):
            result["stop_reason"] = (
                "統合結果の検査で進展がないか、既出の問題に戻りました。"
            )
            break
        seen.add(keys)
        previous = keys

    # 未解消の停止では、差分案の検証が終わるまで外側の復旧による取消も防ぐ。
    if edits:
        result.update(proposal_status="pending", remaining_paths=sorted(edits))
        save()
    try:
        selected = proposal_edits(edits)
        if selected:
            patch = save_proposal(repo_root(root), selected, result)
            result.update(proposal_status="saved", proposal_path=str(patch))
        else:
            result["proposal_status"] = "none"
    except Exception as exc:
        result.update(proposal_status="failed", proposal_error=error_detail(exc))
        save()
        raise
    save()
    raise CmocError(
        "未解決の競合があります。",
        [],
        "\n".join(
            filter(
                None, [result.get("stop_reason"), diagnostics, result["agent_report"]]
            )
        ),
    )
