"""run/session join の準備・取り込み・復旧を共有する。"""

import json
import os
import tempfile
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from reference.request_builder.basic import AgentCallParameter

from .runtime_errors import CmocError, error_detail
from .runtime_git import (
    current_branch,
    head_commit,
    require_clean_worktree,
    run_git,
)
from .runtime_merge_conflict import resolve_merge_conflicts, unmerged_paths
from .runtime_primary_report import (
    current_primary_report_fields,
    update_primary_report_fields,
)
from .runtime_refactor import merge_refactor_states
from .runtime_results import CodexExecCallable
from .runtime_run import (
    run_process_tracking,
    stop_tracked_codex_children,
    write_run_process_id,
)
from .runtime_run_lifecycle import commit_work_unit, tree_changes, worktree_change_paths

MANUAL_RECOVERY = (
    "成果と記録を保持し、人間が Codex CLI を直接起動して対処してください。"
    "対処後に元の作業を再開できる保証はありません。"
)


class JoinRecoveryError(CmocError):
    """同じ試行で取り消しや資源の破棄を続けられない停止を表す。"""


def import_report_fields(
    *, merge_status: str, **results: str | None
) -> dict[str, str | None]:
    """取り込みを照合できなかった試行では、復旧記録の値を確定結果として示さない。"""
    # 停止後に記録を再読した場合も、同じ invocation での照合失敗を優先する。
    if current_primary_report_fields().get("merge_status") == "not_confirmed":
        return {"merge_status": "not_confirmed", **dict.fromkeys(results)}
    return {"merge_status": merge_status, **results}


def report_join_stop(error: BaseException, *worktrees: Path) -> None:
    """復旧できない理由と、変更せずに観測できた残存状態を最外側に残す。"""
    # 診断で一方の状態を取得できなくても、もう一方の記録を残す。
    remaining: dict[str, object] = {}
    for worktree in dict.fromkeys(worktrees):
        try:
            if not worktree.is_dir() or worktree.is_symlink():
                remaining[str(worktree)] = "作業先を確認できません"
                continue
            remaining[str(worktree)] = {
                "head": head_commit(worktree),
                "changes": worktree_change_paths(worktree, include_rename_sources=True),
            }
        except Exception as exc:
            remaining[str(worktree)] = error_detail(exc)
    update_primary_report_fields(
        recovery_error=error_detail(error),
        remaining_changes=remaining,
        recovery_next_actions=(MANUAL_RECOVERY,),
    )


@dataclass(frozen=True)
class MergeContext:
    """取り込み元と取り込み先、および復旧処理が所有する repository。"""

    repo: Path
    session_id: str
    source_branch: str
    source_worktree: Path
    target_branch: str
    target_worktree: Path


@dataclass(kw_only=True)
class MergeRecord(ABC):
    """取り込み確定を境界に復旧方法を選ぶ、両 join 共通の進行記録。"""

    original_source_head: str
    target_head: str | None = None
    prepared_head: str | None = None
    sync_commit: str | None = None
    resolution: dict[str, Any] = field(default_factory=dict)
    preparation_started: bool = False
    owned_source_head: str | None = None
    pending_action: str | None = None
    attempts: list[dict[str, Any]] = field(default_factory=list)
    import_started: bool = False
    imported: bool = False
    join_commit: str | None = None
    target_commit: str | None = None
    target_tree: str | None = None
    finished: bool = False

    def __post_init__(self) -> None:
        if self.owned_source_head is None:
            self.owned_source_head = self.original_source_head

    @property
    @abstractmethod
    def endpoints(self) -> MergeContext:
        """コマンド固有の identity を共通の branch 対応として返す。"""

    @abstractmethod
    def save(self) -> None:
        """資源を削除した後も再開できる場所へ進行記録を保存する。"""


def require_regular_record_path(path: Path) -> None:
    """復旧情報を symlink や特殊 file 経由で読み書きしない。"""
    if any(parent.is_symlink() for parent in (path, *path.parents)) or (
        path.exists() and not path.is_file()
    ):
        raise CmocError(
            "join 復旧記録の path が不正です。", [MANUAL_RECOVERY], str(path)
        )


def read_merge_record(path: Path) -> dict[str, Any]:
    """通常の join にも保存されていた空の旧項目だけを読み飛ばす。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("context"), dict):
        raise ValueError("invalid join record")
    # 対象 path や保留中の旧操作が残る記録は、呼び出し元の検証で拒否する。
    if data.get("force_paths") == []:
        del data["force_paths"]
        if data["context"].get("revert_base") is None:
            data["context"].pop("revert_base", None)
    return data


def save_merge_record(path: Path, record: MergeRecord) -> None:
    """置換と directory flush を終えてから次の不可逆操作へ進む。"""
    require_regular_record_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = asdict(record)
    data["context"] = {
        key: str(value) if isinstance(value, Path) else value
        for key, value in data["context"].items()
    }
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = stream.name
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def validate_merge_record(record: MergeRecord) -> None:
    """Git 照合前に記録の型と未確定操作の種類を確認する。"""
    for name in (
        "original_source_head",
        "target_head",
        "prepared_head",
        "sync_commit",
        "join_commit",
        "target_commit",
        "target_tree",
        "owned_source_head",
    ):
        value = getattr(record, name)
        if value is not None and (
            not isinstance(value, str)
            or len(value) != 40
            or any(char not in "0123456789abcdef" for char in value)
        ):
            raise ValueError(f"invalid {name}")
    if record.original_source_head is None or not isinstance(record.resolution, dict):
        raise ValueError("invalid outcome")
    for name in ("preparation_started", "import_started", "imported", "finished"):
        if type(getattr(record, name)) is not bool:
            raise ValueError(f"invalid {name}")
    if record.pending_action not in {None, "doctor", "merge", "sync"}:
        raise ValueError("invalid preparation action")
    if not isinstance(record.attempts, list) or any(
        not isinstance(attempt, dict)
        or set(attempt) != {"target_head", "prepared_head", "sync_commit", "resolution"}
        for attempt in record.attempts
    ):
        raise ValueError("invalid preparation history")


def branch_head(root: Path, branch: str) -> str:
    """remote-tracking ref や同名 tag を使わず local branch の HEAD を取得する。"""
    return run_git(
        ["rev-parse", "--verify", f"refs/heads/{branch}"], root
    ).stdout.strip()


def rollback_join_preparation(record: MergeRecord) -> None:
    """取り込み前の準備だけを戻し、確定済み成果と人間の変更を保持する。"""
    # 照合・停止・取り消しの失敗を外側の例外処理で再試行しない。
    context = record.endpoints
    try:
        if confirm_import(record) or not record.preparation_started:
            return
        update_primary_report_fields(process_stop="unconfirmed")
        stop_tracked_codex_children(context.repo, context.session_id)
        update_primary_report_fields(process_stop="confirmed")
        # 停止中に取り込み先が進んでいれば、取り消す前にもう一度照合する。
        if not record.import_started or not confirm_import(record):
            _rollback_preparation(record, context)
    except BaseException as exc:
        report_join_stop(exc, context.source_worktree, context.target_worktree)
        update_primary_report_fields(
            merge_rollback="failed", rollback_error=error_detail(exc)
        )
        raise JoinRecoveryError(
            f"join の準備を復旧できませんでした。{exc}",
            [MANUAL_RECOVERY],
            error_detail(exc),
        ) from exc


def _rollback_preparation(record: MergeRecord, context: MergeContext) -> None:
    # 差分案と両側の帰属を確認し終えるまで merge を中止しない。
    if record.resolution.get("ownership_error"):
        raise CmocError(
            "解消中に Git の状態が変わり、準備変更の帰属を確認できません。",
            [
                "作業ツリーと index の差分を退避し、両 HEAD と merge の状態を確認してください。"
            ],
            f"{context.source_worktree}: {record.resolution['ownership_error']}",
        )
    if record.resolution.get("proposal_status") in {"pending", "failed"}:
        raise CmocError(
            "未解消の差分案を保存できず、準備の復旧が未完了です。",
            [
                "作業ツリーの部分成果を退避し、保存先と未完了の merge を確認してください。"
            ],
            f"{context.source_worktree}: {record.resolution.get('remaining_paths')}\n"
            f"{record.resolution.get('proposal_error', '保存未確認')}\n"
            "残存差分を退避し、準備前の成果と照合して復旧してください。",
        )
    source, target = context.source_worktree, context.target_worktree
    on_target = current_branch(target) == context.target_branch
    if source == target and on_target:
        # home へ切り替えた後も、session 側が準備した HEAD であることを先に確かめる。
        if (
            not record.import_started
            or branch_head(context.repo, context.source_branch) != record.prepared_head
        ):
            raise CmocError(
                "join の取り込み元の帰属を確認できません。", [], context.source_branch
            )
    else:
        if current_branch(source) != context.source_branch:
            raise CmocError("join の取り込み元 branch が変更されています。", [], "")
        require_preparation_ownership(record)
    if run_git(
        ["ls-tree", "-r", "--name-only", record.original_source_head, "--", ".cmoc/gu"],
        source,
    ).stdout:
        # doctor が追跡を外した管理領域を reset で戻すと、今回の記録を上書きし得る。
        raise CmocError(
            "管理領域を再追跡する準備前の tree へは自動復旧できません。",
            ["管理領域の保存内容を保持して、追跡状態と準備変更を確認してください。"],
            record.original_source_head,
        )
    if record.import_started:
        if not on_target and source != target:
            raise CmocError(
                "取り込み先 branch が変更されています。", [], context.target_branch
            )
        if on_target:
            merge_head = _merge_head(target)
            if merge_head is not None:
                if (
                    merge_head != record.prepared_head
                    or head_commit(target) != record.target_head
                    or run_git(["write-tree"], target).stdout.strip()
                    != tree_id(context.repo, record.prepared_head or "")
                    or run_git(["diff", "--quiet"], target, check=False).returncode
                    or run_git(
                        ["ls-files", "--others", "--exclude-standard"], target
                    ).stdout
                ):
                    raise CmocError(
                        "取り込み先の未確定差分の帰属を確認できません。", [], ""
                    )
                run_git(["merge", "--abort"], target)
            require_clean_worktree(target)
            if source == target:
                run_git(["switch", "--no-guess", context.source_branch], source)
                require_preparation_ownership(record)

    # 別の merge や、復旧情報のない変更を無条件に取り消さない。
    merging = _merge_head(source)
    if merging is not None:
        if record.pending_action != "merge" or merging != record.target_head:
            raise CmocError("進行中の merge の帰属を確認できません。", [], merging)
        run_git(["merge", "--abort"], source)
    run_git(["reset", "--hard", record.original_source_head], source)
    run_git(["clean", "-fd"], source)
    record.attempts.append(
        {
            "target_head": record.target_head,
            "prepared_head": record.prepared_head,
            "sync_commit": record.sync_commit,
            "resolution": record.resolution,
        }
    )
    record.target_head = record.prepared_head = record.sync_commit = None
    record.resolution = {}
    record.preparation_started = record.import_started = False
    record.owned_source_head = record.original_source_head
    record.pending_action = None
    record.save()
    update_primary_report_fields(merge_rollback="completed", process_stop="confirmed")


def _merge_head(worktree: Path) -> str | None:
    # 未開始と照会失敗を区別する。
    result = run_git(
        ["rev-parse", "-q", "--verify", "MERGE_HEAD"], worktree, check=False
    )
    if result.returncode not in {0, 1}:
        raise CmocError("merge の状態を確認できません。", [], result.stderr)
    return result.stdout.strip() if result.returncode == 0 else None


class _JoinRequestBuilder(Protocol):
    # 両 join の引数名が異なる三つの入力と、検査結果の共通キーワードを区別する。
    def __call__(
        self, target: str, source: str, root: Path, /, *, integration_issues: str
    ) -> AgentCallParameter: ...


def prepare_and_import(
    record: MergeRecord,
    build_request: _JoinRequestBuilder,
    *,
    warnings: list[str],
    codex_exec: CodexExecCallable | None = None,
) -> None:
    """取り込み元で統合・検証し、その tree を取り込み先へ確定する。"""
    context = record.endpoints
    source, target = context.source_worktree, context.target_worktree
    try:
        if confirm_import(record):
            update_primary_report_fields(join_recovery="post_join")
            return
        if current_branch(source) != context.source_branch:
            raise CmocError("join の取り込み元 branch が変更されています。", [], "")
        require_clean_worktree(source)
        if target != source:
            require_clean_worktree(target)
        baseline = record.target_head or branch_head(
            context.repo, context.target_branch
        )
        if branch_head(context.repo, context.target_branch) != baseline:
            raise CmocError("準備中に取り込み先 HEAD が変更されました。", [], "")
        record.target_head = baseline
        record.preparation_started = True
        source_head = require_preparation_ownership(record)
        record.owned_source_head = source_head
        record.pending_action = "merge"
        record.save()
        update_primary_report_fields(
            join_phase="merge preparation", merge_status="started"
        )
        merge = run_git(
            ["merge", "--ff", "--no-commit", "--no-edit", baseline], source, check=False
        )
        record.resolution = {
            "agent_status": "not_needed",
            "initial_conflicts": [],
            "target_commit": source_head,
            "source_commit": baseline,
        }
        conflicts = unmerged_paths(source) if merge.returncode else []
        if merge.returncode and not conflicts:
            raise CmocError(
                "merge 失敗時の競合 path を特定できません。", [], merge.stderr
            )
        # fast-forward と no-op は片側の tree そのもので、準備 commit を必要としない。
        if (
            conflicts
            or run_git(
                ["rev-parse", "--verify", "-q", "MERGE_HEAD"], source, check=False
            ).returncode
            == 0
        ):

            def request(diagnostics: str) -> AgentCallParameter:
                # Git の自動統合だけで検査に合格したときは agent を起動しない。
                write_run_process_id(context.repo, context.session_id, os.getpid())
                return build_request(
                    source_head, baseline, source, integration_issues=diagnostics
                )

            def stop_writers() -> None:
                # 機械検査前に、その回の書き込み得る process を停止する。
                try:
                    warnings.extend(
                        stop_tracked_codex_children(context.repo, context.session_id)
                        or []
                    )
                except BaseException as error:
                    update_primary_report_fields(process_stop="unconfirmed")
                    report_join_stop(error, source, target)
                    record.resolution["process_stop_error"] = error_detail(error)
                    record.save()
                    raise JoinRecoveryError(
                        "競合解消 process の停止を確認できません。",
                        [MANUAL_RECOVERY],
                        error_detail(error),
                    ) from error

            def save_resolution(result: dict[str, Any]) -> None:
                # 検査・再依頼の途中経過も停止後の復旧記録へ反映する。
                record.resolution = dict(result)
                record.save()

            with run_process_tracking(context.repo, context.session_id):
                resolve_merge_conflicts(
                    source,
                    request,
                    target_commit=source_head,
                    source_commit=baseline,
                    initial_conflicts=conflicts,
                    codex_exec=codex_exec,
                    purpose="join conflict resolution",
                    before_commit=stop_writers,
                    record_result=save_resolution,
                    sync_managed_entries=False,
                )
        merged_head = require_preparation_ownership(record)
        record.resolution["verified_commit"] = merged_head
        record.owned_source_head = merged_head
        record.pending_action = "sync"
        record.save()
        update_primary_report_fields(join_phase="refactor state sync")
        merge_refactor_states(source, (source_head, baseline))
        record.sync_commit = commit_work_unit(
            source, "cmoc refactor state sync before join"
        )
        record.prepared_head = require_preparation_ownership(record)
        record.owned_source_head = record.prepared_head
        record.pending_action = None
        require_clean_worktree(source)
        record.save()
        # branch 切替や取り込みを開始する前に、停止後の復旧に必要な境界を保存する。
        if branch_head(context.repo, context.target_branch) != baseline:
            raise CmocError("準備中に取り込み先 HEAD が変更されました。", [], "")
        record.import_started = True
        record.save()
        update_primary_report_fields(join_phase="merge import")
        if source == target:
            run_git(["switch", "--no-guess", context.target_branch], target)
        if current_branch(target) != context.target_branch:
            raise CmocError("join の取り込み先 branch が変更されています。", [], "")
        require_clean_worktree(target)
        if (
            head_commit(target) != baseline
            or branch_head(context.repo, context.source_branch) != record.prepared_head
        ):
            raise CmocError("準備後に join 対象 HEAD が変更されました。", [], "")
        if source != target:
            require_clean_worktree(source)
        if record.prepared_head == baseline:
            record.target_commit = baseline
            record.target_tree = tree_id(context.repo, baseline)
            record.imported = True
            record.save()
        else:
            run_git(["merge", "--no-ff", "--no-commit", record.prepared_head], target)
            if (
                head_commit(target) != baseline
                or run_git(["write-tree"], target).stdout.strip()
                != tree_id(context.repo, record.prepared_head)
                or run_git(["diff", "--quiet"], target, check=False).returncode
                or run_git(
                    ["ls-files", "--others", "--exclude-standard"], target
                ).stdout
                or branch_head(context.repo, context.source_branch)
                != record.prepared_head
            ):
                raise CmocError("join の取り込み条件が変更されました。", [], "")
            if source != target:
                require_clean_worktree(source)
            run_git(["commit", "--no-edit"], target)
            if not confirm_import(record):
                raise CmocError("join の取り込み成立を確認できません。", [], "")
        update_primary_report_fields(merge_status="completed")
    except JoinRecoveryError:
        raise
    except BaseException:
        rollback_join_preparation(record)
        raise


def tree_id(root: Path, commit: str) -> str:
    """記録した commit の tree を取得する。"""
    return run_git(["rev-parse", f"{commit}^{{tree}}"], root).stdout.strip()


def confirm_import(record: MergeRecord) -> bool:
    """保存直前の停止も、両 parent と tree の一致から取り込みを確認する。"""
    # 照合不能を未取り込みとして扱わず、どの呼び出し元でも破棄と再取り込みを止める。
    try:
        return _confirm_import(record)
    except Exception as exc:
        # 失敗後に復旧記録を再読しても、未検証の成立記録で報告を上書きしない。
        update_primary_report_fields(merge_status="not_confirmed")
        raise JoinRecoveryError(str(exc), [MANUAL_RECOVERY], error_detail(exc)) from exc


def _confirm_import(record: MergeRecord) -> bool:
    # 到達可能性だけでは、準備や別の取り込みを成功と読み替えない。
    context = record.endpoints
    if record.imported:
        if (
            record.target_commit is None
            or record.target_tree is None
            or record.prepared_head is None
            or record.target_head is None
        ):
            raise CmocError("join の取り込み記録が不完全です。", [], "")
        # 同じ immutable commit の tree と親を、照合ごとに一括で取り直す。
        commits = run_git(
            [
                "log",
                "--no-walk=unsorted",
                "--format=%H %T %P",
                record.target_commit,
                record.prepared_head,
            ],
            context.repo,
        ).stdout.splitlines()
        metadata = {
            fields[0]: fields[1:] for line in commits if (fields := line.split())
        }
        if (
            record.target_commit not in metadata
            or record.prepared_head not in metadata
            or metadata[record.target_commit][0] != record.target_tree
            or metadata[record.prepared_head][0] != record.target_tree
        ):
            raise CmocError("記録した取り込み成果を確認できません。", [], "")
        if record.join_commit is None:
            valid = record.target_commit == record.target_head == record.prepared_head
        else:
            valid = record.join_commit == record.target_commit and metadata[
                record.target_commit
            ][1:] == [record.target_head, record.prepared_head]
        if not valid:
            raise CmocError("join の取り込み履歴と基準が一致しません。", [], "")
        # 不整合な記録では ref 照会を省き、正常な記録では毎回到達可能性を検査する。
        if (
            run_git(
                [
                    "merge-base",
                    "--is-ancestor",
                    record.target_commit,
                    f"refs/heads/{context.target_branch}",
                ],
                context.repo,
                check=False,
            ).returncode
            != 0
        ):
            raise CmocError("記録した取り込み成果を確認できません。", [], "")
        return True
    # 操作の開始前や no-op の記録前に、到達可能性から成立を推定しない。
    if record.target_commit or record.target_tree or record.join_commit:
        raise CmocError("join の取り込み記録が不完全です。", [MANUAL_RECOVERY], "")
    if not record.import_started:
        return False
    if record.prepared_head is None or record.target_head is None:
        raise CmocError("join の取り込み基準が不完全です。", [MANUAL_RECOVERY], "")
    if record.prepared_head == record.target_head:
        # no-op は成立記録が境界となる。
        return False
    commits = run_git(
        [
            "log",
            "--first-parent",
            "--format=%H %T %P",
            f"{record.target_head}..refs/heads/{context.target_branch}",
        ],
        context.repo,
    ).stdout.splitlines()
    # 親と tree を履歴と一括取得し、候補ごとの process 起動を避ける。
    candidates = [
        (fields[0], fields[1])
        for line in commits
        if (fields := line.split())[2:] == [record.target_head, record.prepared_head]
    ]
    if not candidates:
        if branch_head(context.repo, context.target_branch) == record.target_head:
            return False
        raise CmocError(
            "join の取り込み履歴と基準が一致しません。",
            [MANUAL_RECOVERY],
            context.target_branch,
        )
    prepared_tree = tree_id(context.repo, record.prepared_head)
    matches = [commit for commit, tree in candidates if tree == prepared_tree]
    if len(matches) > 1:
        raise CmocError("join の取り込み成立を一意に確認できません。", [], "")
    if not matches:
        raise CmocError(
            "join の取り込み先 tree と準備完了 tree が一致しません。",
            [MANUAL_RECOVERY],
            str(candidates),
        )
    record.imported = True
    record.join_commit = record.target_commit = matches[0]
    record.target_tree = prepared_tree
    record.save()
    return True


def require_preparation_ownership(record: MergeRecord) -> str:
    """準備が所有する commit と差分だけを復旧対象として認める。"""
    # commit 作成と記録保存の間に停止した場合だけ、保留した操作と履歴を照合する。
    # 確認した HEAD を直後の記録にも使い、次の操作後は改めて検査する。
    context = record.endpoints
    head = head_commit(context.source_worktree)
    pending_paths = set(
        worktree_change_paths(context.source_worktree, include_rename_sources=True)
    )
    if record.resolution.get("process_stop_error") and (
        pending_paths or head != record.owned_source_head
    ):
        # 停止を確認できなかった回では、同じパスや親を持つ人間の編集もあり得る。
        raise CmocError(
            "競合解消 process の停止確認に失敗した後の変更の帰属を確認できません。",
            [],
            head,
        )
    if not _preparation_paths_match(record, pending_paths):
        raise CmocError(
            "取り込み元の未確定差分の帰属を確認できません。",
            [],
            "\n".join(sorted(pending_paths)),
        )
    if head == record.owned_source_head:
        if record.pending_action is None:
            require_clean_worktree(context.source_worktree)
        return head
    parents = run_git(["show", "-s", "--format=%P", head], context.repo).stdout.split()
    expected = [record.owned_source_head]
    allowed = False
    if record.pending_action == "merge":
        allowed = parents == [record.owned_source_head, record.target_head] or (
            head == record.target_head
            and run_git(
                ["merge-base", "--is-ancestor", record.owned_source_head or "", head],
                context.repo,
                check=False,
            ).returncode
            == 0
        )
    elif parents == expected and record.pending_action in {"doctor", "sync"}:
        changes = tree_changes(context.repo, record.owned_source_head or "", head)
        paths = {path for change in changes for path in change.paths}
        allowed = _preparation_paths_match(record, paths) and all(
            change.status == "D"
            for change in changes
            if any(path.startswith(".cmoc/gu/") for path in change.paths)
        )
    if not allowed:
        raise CmocError(
            "取り込み元の準備変更の帰属を確認できません。",
            ["取り込み元の履歴と差分を確認してください。"],
            head,
        )
    return head


def _preparation_paths_match(record: MergeRecord, paths: set[str]) -> bool:
    # 管理更新の保留中に、無関係な差分を巻き込んで戻さない。
    if record.pending_action == "sync":
        return paths <= {".cmoc/gt/realization/refactor/state.json"}
    if record.pending_action == "doctor":
        return all(
            path
            in {
                ".gitignore",
                ".cmoc/gt/config.json",
                ".cmoc/gt/realization/refactor/state.json",
            }
            or path.startswith(".agents/")
            or path.startswith(".cmoc/gu/")
            for path in paths
        )
    if record.pending_action == "merge" and paths:
        # 担当外の未確定差分を巻き込まないよう、進行中の統合と観測した編集に限定する。
        root = record.endpoints.source_worktree
        if _merge_head(root) != record.target_head:
            return False
        known = set(record.resolution.get("merge_paths", ()))
        for call in record.resolution.get("calls", ()):
            known.update(call.get("changed_paths", ()))
        return paths <= known
    return not paths
