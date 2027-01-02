"""Git repository の状態・worktree・path 分類を扱う共通境界。

この file は 16,000 文字を超えるが、Git command、branch/worktree、ignore、
四区分の file の分類は、同じ repository path・Git index・安全性の不変条件を
共有する一つの境界である。分割すると、path の正規化と Git 状態検証を各 module で
重複して追う必要が生じるため、現状は Git 境界として一箇所に保つ。

根拠: {{work-root}}/spec/app_spec/file_roles.md の
「realization file を扱う判断基準」
"""

import os
import shutil
import stat
import subprocess
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, NamedTuple

from .runtime_errors import CmocError
from .runtime_ids import is_common_id
from .runtime_paths import repo_root, reuse_root_queries, work_root, worktrees_dir
from .runtime_results import CommandResult

MANAGED_BRANCH_PREFIXES = ("cmoc/session/", "cmoc/run/")
CMOC_IGNORE_PATTERN = "/.cmoc/gu/"
# {{work-root}}/reference/src/reference/other/cmoc_config.py
# 他の child には広い user .cmoc/ rule を効かせつつ、追跡対象の repository config を
# 到達可能にし、その他の `.cmoc` data は ignore されたままにする。
CMOC_CONFIG_IGNORE_EXCEPTIONS = (
    "!/.cmoc/",
    "/.cmoc/*",
    "!/.cmoc/gt/",
    "/.cmoc/gt/*",
    "!/.cmoc/gt/config.json",
    "!/.cmoc/gt/realization/",
    "/.cmoc/gt/realization/*",
    "!/.cmoc/gt/realization/refactor/",
    "/.cmoc/gt/realization/refactor/*",
    "!/.cmoc/gt/realization/refactor/state.json",
)
CMOC_IGNORE_PROBE = ".cmoc/gu/.__cmoc_ignore_probe__"
_CODEX_SNAPSHOT_EXCLUDED_PREFIXES = (
    Path(".cmoc/gu/log"),
    Path(".cmoc/gu/schema"),
    Path(".cmoc/gu/state"),
)
_FILE_INVENTORY_EXCLUDED_ROOT_NAMES = frozenset(
    {".git", ".agents", ".codex", ".cmoc", "memo"}
)
_FILE_INVENTORY_EXCLUDED_FILE_NAMES = frozenset({"AGENTS.md"})
type FileRole = Literal["decision", "reference", "spec", "realization"]


class FileInventory(NamedTuple):
    """同じ走査で確定した四区分の絶対パスを保持する。"""

    decision: list[Path]
    reference: list[Path]
    spec: list[Path]
    realization: list[Path]


_GIT_PATH_QUERY_ARGS = frozenset(
    {
        ("rev-parse", "--path-format=absolute", "--git-common-dir"),
        ("rev-parse", "--git-path", "info/exclude"),
        ("rev-parse", "--git-path", "index"),
        ("config", "--path", "--get-all", "core.excludesFile"),
    }
)
_GitPathQueryKey = tuple[Path, tuple[str, ...], tuple[tuple[str, str], ...]]
_GIT_PATH_QUERIES: ContextVar[dict[_GitPathQueryKey, CommandResult] | None] = (
    ContextVar("cmoc_git_path_queries", default=None)
)


@contextmanager
def reuse_git_path_queries() -> Iterator[None]:
    """Git の配置と設定を変えない処理内で、path の問い合わせを再利用する。"""
    # 入れ子の読み取り処理も外側と同じ配置を使い、外側の終了時にまとめて破棄する。
    if _GIT_PATH_QUERIES.get() is not None:
        yield
        return
    # doctor が修復する index・HEAD・ignore 内容や判定結果は保存しない。
    # 設定変更を次の doctor へ持ち越さず、例外時にも必ず破棄する。
    token = _GIT_PATH_QUERIES.set({})
    try:
        with reuse_root_queries():
            yield
    finally:
        _GIT_PATH_QUERIES.reset(token)


@dataclass(frozen=True)
class WorktreeArtifact:
    """作業成果物 1 path の復元可能な filesystem 状態。"""

    kind: str
    content: bytes | str | None
    mode: int


@dataclass(frozen=True)
class WorktreeSnapshot:
    """Codex call の前後で比較する非 ignore 作業成果物の状態。"""

    root: Path
    entries: tuple[tuple[str, WorktreeArtifact], ...]
    paths: tuple[str, ...] | None = None

    def changed_paths(self, other: "WorktreeSnapshot") -> frozenset[str]:
        """2 snapshot 間で filesystem 状態が異なる repository 相対 path を返す。"""
        if self.root != other.root:
            raise ValueError("worktree snapshot roots do not match")
        before = dict(self.entries)
        after = dict(other.entries)
        return frozenset(
            path
            for path in before.keys() | after.keys()
            if before.get(path) != after.get(path)
        )


def capture_worktree_snapshot(
    root: Path, *, paths: Collection[str] | None = None
) -> WorktreeSnapshot:
    """追跡済みまたは非 ignore の作業成果物を復元可能な形で取得する。"""
    # {{work-root}}/spec/app_spec/codex_exec_rule.md
    # Codex call log、schema store、ID 採番を含む管理 state は snapshot へ含めず、
    # agent が扱う非 ignore の作業成果物だけを固定する。
    root = root.absolute()
    entries: dict[str, WorktreeArtifact] = {}
    if paths is not None:
        # 前処理の rollback は、所有する path だけを保存し、人間の差分を触らない。
        for selected_path in paths:
            artifact_path, artifact = _read_worktree_artifact(root, Path(selected_path))
            if artifact is not None:
                entries[artifact_path] = artifact
        return WorktreeSnapshot(root, tuple(sorted(entries.items())), tuple(paths))
    for repository in _snapshot_repositories(root):
        repository_root = repository.relative_to(root)
        for field in worktree_file_names(repository):
            repository_relative = Path(field)
            if repository_relative.is_absolute() or ".." in repository_relative.parts:
                raise CmocError(
                    "作業成果物の snapshot を取得できません。",
                    ["repository の Git index と path を確認してください。"],
                    f"invalid path: {field!r}",
                )
            relative = repository_root / repository_relative
            if any(
                relative == prefix or prefix in relative.parents
                for prefix in _CODEX_SNAPSHOT_EXCLUDED_PREFIXES
            ):
                continue
            artifact_path, artifact = _read_worktree_artifact(root, relative)
            if artifact is not None:
                entries[artifact_path] = artifact
    return WorktreeSnapshot(root, tuple(sorted(entries.items())))


def _snapshot_repositories(root: Path) -> tuple[Path, ...]:
    """root と配下の検証済み nested Git working tree を返す。"""
    repositories = [root]
    _collect_snapshot_repositories(root, root, repositories)
    return tuple(repositories)


def _collect_snapshot_repositories(
    work_root: Path, directory: Path, repositories: list[Path]
) -> None:
    """nested repository を symlink 非追跡で探索する。"""
    entries = _lstat_directory_entries(directory)
    nested_git_metadata: Path | None = None
    nested_git = _verified_nested_git_worktree(work_root, directory, entries)
    if nested_git is not None:
        nested_repository, nested_git_metadata = nested_git
        repositories.append(nested_repository)

    for path, mode in entries:
        if directory == work_root and path.name in _FILE_INVENTORY_EXCLUDED_ROOT_NAMES:
            continue
        if path == nested_git_metadata:
            continue
        if stat.S_ISDIR(mode):
            _collect_snapshot_repositories(work_root, path, repositories)


def restore_worktree_snapshot(
    snapshot: WorktreeSnapshot, *, current: WorktreeSnapshot | None = None
) -> None:
    """取得済みの現在状態があれば再利用し、snapshot と同じ状態へ戻す。"""
    # {{work-root}}/spec/app_spec/codex_exec_rule.md
    # Structured Output 補正 turn が変動させた path だけを初回 call 完了時へ戻す。
    frozen = dict(snapshot.entries)
    seen: set[frozenset[str]] = set()
    while True:
        if current is None:
            current = capture_worktree_snapshot(snapshot.root, paths=snapshot.paths)
        changed = snapshot.changed_paths(current)
        if not changed:
            return
        if changed in seen:
            raise CmocError(
                "補正 turn が変更した作業成果物を復元できませんでした。",
                ["run worktree の差分を確認してから同じコマンドを再実行してください。"],
                f"remaining paths: {sorted(changed)!r}",
            )
        seen.add(changed)
        ordered = sorted(changed, key=lambda item: (len(Path(item).parts), item))
        for relative in ordered:
            _remove_worktree_artifact(snapshot.root, Path(relative))
        for relative in ordered:
            artifact = frozen.get(relative)
            if artifact is not None:
                _write_worktree_artifact(snapshot.root, Path(relative), artifact)
        # 取得済み状態の再利用は初回だけとし、復元後は filesystem を再検査する。
        current = None


def _read_worktree_artifact(
    root: Path, relative: Path
) -> tuple[str, WorktreeArtifact | None]:
    """symlink の親をたどらず、最初の filesystem object を読み取る。"""
    candidate = root
    for index, part in enumerate(relative.parts):
        candidate /= part
        try:
            metadata = candidate.lstat()
        except FileNotFoundError:
            return str(relative), None
        is_last = index == len(relative.parts) - 1
        if not is_last and stat.S_ISDIR(metadata.st_mode):
            continue
        artifact_relative = candidate.relative_to(root)
        mode = stat.S_IMODE(metadata.st_mode)
        if stat.S_ISREG(metadata.st_mode):
            artifact = WorktreeArtifact("file", candidate.read_bytes(), mode)
        elif stat.S_ISLNK(metadata.st_mode):
            artifact = WorktreeArtifact("symlink", os.readlink(candidate), mode)
        elif stat.S_ISDIR(metadata.st_mode):
            artifact = WorktreeArtifact("directory", None, mode)
        else:
            raise CmocError(
                "作業成果物の snapshot を取得できません。",
                ["特殊 file を repository の作業成果物から取り除いてください。"],
                f"unsupported path: {artifact_relative}",
            )
        return str(artifact_relative), artifact
    return str(relative), None


def _remove_worktree_artifact(root: Path, relative: Path) -> None:
    """root 外の symlink をたどらず、補正 turn 後の object を取り除く。"""
    candidate = root
    for part in relative.parts:
        candidate /= part
        try:
            metadata = candidate.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(metadata.st_mode):
            if stat.S_ISLNK(metadata.st_mode) or stat.S_ISREG(metadata.st_mode):
                candidate.unlink()
            else:
                raise CmocError(
                    "補正 turn が変更した作業成果物を復元できませんでした。",
                    ["run worktree の差分を確認してください。"],
                    f"unsupported path: {candidate.relative_to(root)}",
                )
            return
    shutil.rmtree(candidate)


def _write_worktree_artifact(
    root: Path, relative: Path, artifact: WorktreeArtifact
) -> None:
    """snapshot の object を symlink のない親 directory 配下へ復元する。"""
    parent = root
    for part in relative.parts[:-1]:
        parent /= part
        try:
            metadata = parent.lstat()
        except FileNotFoundError:
            parent.mkdir()
            continue
        if not stat.S_ISDIR(metadata.st_mode):
            raise CmocError(
                "補正 turn が変更した作業成果物を復元できませんでした。",
                ["run worktree の差分を確認してください。"],
                f"non-directory parent: {parent.relative_to(root)}",
            )
    path = root / relative
    if artifact.kind == "file":
        assert isinstance(artifact.content, bytes)
        path.write_bytes(artifact.content)
        path.chmod(artifact.mode)
    elif artifact.kind == "symlink":
        assert isinstance(artifact.content, str)
        path.symlink_to(artifact.content)
    elif artifact.kind == "directory":
        path.mkdir(exist_ok=True)
        path.chmod(artifact.mode)
    else:
        raise AssertionError(f"unknown worktree artifact kind: {artifact.kind}")


def literal_pathspec(path: str) -> str:
    """Git が repository path を wildcard として解釈しない pathspec を返す。"""
    return f":(literal){path}"


def git_worktree_environment() -> dict[str, str]:
    """Git が指定した cwd から作業先を選ぶための子プロセス環境を返す。"""
    # AgentCallPathContext と同じ作業先を使い、親の環境や一時 index の指定は変えない。
    env = os.environ.copy()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
        env.pop(name, None)
    return env


def run_git(
    args: list[str], git_cwd: Path, check: bool = True, *, path_output: bool = False
) -> CommandResult:
    """Git を実行し、check が有効なら失敗を利用者向けのエラーに変換する。

    path_output は Git がパスを引用せず出力する場合に指定し、改行も名前の一部として保つ。
    """
    # {{work-root}}/spec/dev_rule/coding_rule.md
    # Git の実行場所は subprocess API の cwd とは異なる内部役割名で扱う。
    queries = _GIT_PATH_QUERIES.get()
    key = None
    if not path_output and queries is not None and tuple(args) in _GIT_PATH_QUERY_ARGS:
        key = (git_cwd.resolve(), tuple(args), tuple(sorted(os.environ.items())))
        if key in queries:
            return queries[key]
    # バイト列で受け取ったパスはファイルシステムの符号化で復元する。
    result = subprocess.run(
        ["git", *args],
        cwd=git_cwd,
        env=git_worktree_environment(),
        text=not path_output,
        capture_output=True,
    )
    command_result = CommandResult(
        result.returncode, os.fsdecode(result.stdout), os.fsdecode(result.stderr)
    )
    if queries is not None and key is not None and result.returncode == 0:
        queries[key] = command_result
    if check and result.returncode != 0:
        raise CmocError(
            "git コマンドが失敗しました。",
            ["git の状態を確認してから、同じ cmoc コマンドを再実行してください。"],
            f"command: git {' '.join(args)}\nstdout:\n{command_result.stdout}\nstderr:\n{command_result.stderr}",
        )
    return command_result


def worktree_file_names(root: Path) -> list[str]:
    """Git が返す追跡済みと無視されていない未追跡の相対パスを保つ。"""
    # 入れ子のリポジトリ自体のディレクトリ名も含む。各呼び出し元で実体を確認する。
    result = run_git(
        ["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        root,
        path_output=True,
    )
    return [name for name in result.stdout.split("\0") if name]


def current_branch(root: Path) -> str:
    """detached HEAD を cmoc の実行前提違反として扱う branch 取得 helper。"""
    result = run_git(["branch", "--show-current"], root)
    branch = result.stdout.strip()
    if not branch:
        raise CmocError(
            "detached HEAD 上では実行できません。",
            ["通常の local branch に checkout してから再実行してください。"],
            "git branch --show-current が空文字を返しました。",
        )
    return branch


def head_commit(root: Path) -> str:
    """cmoc state や report に記録する現在 HEAD commit を取得する。"""
    return run_git(["rev-parse", "HEAD"], root).stdout.strip()


def require_clean_worktree(root: Path, status: str | None = None) -> None:
    """未コミット差分を許容しない操作の事前条件を共通化する。"""
    if status is None:
        status = _git_status_short(root)
    if status:
        raise CmocError(
            "git 未コミット差分が存在します。",
            ["差分を commit または退避してから再実行してください。"],
            status,
        )


def _git_status_short(root: Path) -> str:
    """porcelain status を返す。"""
    return run_git(["status", "--short"], root).stdout.strip()


def status_path_statuses(
    root: Path,
    *,
    untracked_all: bool = False,
    include_rename_sources: bool = False,
    git: Callable[[list[str], Path], CommandResult] = run_git,
) -> list[tuple[str, Path]]:
    """git status porcelain v1 -z の path を quote なしで返す。"""
    args = ["status", "--porcelain=v1", "-z"]
    if untracked_all:
        args.append("-uall")
    fields = git(args, root).stdout.split("\0")
    paths: list[tuple[str, Path]] = []
    index = 0
    while index < len(fields):
        field = fields[index]
        index += 1
        if not field:
            continue
        status = field[:2]
        paths.append((status, root / field[3:]))
        if status[0] in {"R", "C"} or status[1] in {"R", "C"}:
            if include_rename_sources and index < len(fields) and fields[index]:
                paths.append((status, root / fields[index]))
            index += 1
    return paths


def is_managed_branch(branch: str) -> bool:
    """cmoc が作る branch namespace に入っているかを判定する。"""
    return branch.startswith(MANAGED_BRANCH_PREFIXES)


def branch_exists(root: Path, branch: str) -> bool:
    """git の quiet command を cmoc の boolean 判定へ変換する。"""
    return (
        run_git(
            ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
            root,
            check=False,
        ).returncode
        == 0
    )


@reuse_root_queries()
def create_run_worktree(
    root: Path, branch: str, worktree: Path, start_point: str = "HEAD"
) -> Path:
    """未使用 path に run 用 linked worktree を作る。"""
    # 管理パスを決めた repository と、新しい作業先から得た main を照合する。
    expected_worktree = expected_run_worktree(root, branch)
    main = repo_root(root)
    candidate = _absolute_path(worktree)
    # expected path の祖先には managed base も含まれるため、root を再探索しない。
    # 同じ lexical path は検査・正規化を共有し、異なる path は両方を検査する。
    same_path = candidate == expected_worktree
    if _first_symlink_component(expected_worktree) or (
        not same_path and _first_symlink_component(candidate)
    ):
        raise CmocError(
            "run worktree path は symlink を含められません。",
            ["branch 名と worktree path の対応を確認してください。"],
            f"branch: {branch}\nworktree: {worktree}\nexpected: {expected_worktree}",
        )
    expected_worktree = expected_worktree.resolve()
    candidate = expected_worktree if same_path else candidate.resolve()
    if candidate != expected_worktree:
        raise CmocError(
            "run worktree path が cmoc 管理領域と一致しません。",
            ["branch 名と worktree path の対応を確認してください。"],
            f"branch: {branch}\nworktree: {worktree}\nexpected: {expected_worktree}",
        )
    if candidate.exists() or has_run_registration(root, candidate, branch):
        # {{work-root}}/spec/branch_model.md
        # path が一致しても cmoc 作成の linked worktree とは限らないため、暗黙に削除しない。
        raise CmocError(
            "run worktree path または Git 登録が既に存在します。",
            ["既存の directory または worktree を確認してから再実行してください。"],
            str(candidate),
        )
    candidate.parent.mkdir(parents=True, exist_ok=True)
    run_git(["worktree", "add", "-b", branch, str(candidate), start_point], root)
    # Git の成功だけで作業先を公開せず、初回の書き込み前に登録と実体を確認する。
    if not matches_linked_worktree(main, candidate, branch):
        raise _unmanaged_worktree_error(candidate, worktrees_dir(main))
    return worktree


class WorktreeRemovalDeferred(CmocError):
    """旧版の保存物を保護するため、削除を開始できないことを示す。"""

    def warning(self) -> str:
        """join と abandon の両方に、削除を保留した対象と対処を伝える。"""
        # 上位の処理結果にかかわらず同じ案内を残す。
        return " ".join([self.summary, self.detail, *self.next_actions])


def _protect_legacy_search_data(worktree: Path) -> None:
    # 削除対象の内側だけを確認し、共有領域へのリンクはたどらない。
    path = worktree
    try:
        for part in (".cmoc", "gu", "document_search"):
            path /= part
            if not stat.S_ISDIR(path.lstat().st_mode):
                return
        with os.scandir(path) as entries:
            if next(entries, None) is None:
                return
    except FileNotFoundError:
        return
    except OSError as exc:
        reason = str(exc)
    else:
        reason = "旧版の検索データが残っています。"
    raise WorktreeRemovalDeferred(
        "run worktree と branch の削除を保留しました。",
        [
            "旧版の利用を終え、cmoc doctor --help の手順で対象を確認し、手動で削除してください。"
        ],
        f"{path}  {reason}",
    )


def remove_worktree(root: Path, worktree: Path) -> CommandResult:
    """登録済み worktree だけを git worktree として削除する。"""
    safe_worktree = _require_managed_worktree(root, worktree)
    _protect_legacy_search_data(safe_worktree)
    result = run_git(
        ["worktree", "remove", "--force", str(safe_worktree)], root, check=False
    )
    if result.returncode != 0:
        if safe_worktree.exists():
            # git コマンド中の状態変化後も、登録済み path だけを再帰削除する。
            safe_worktree = _require_managed_worktree(root, safe_worktree)
            _protect_legacy_search_data(safe_worktree)
            shutil.rmtree(safe_worktree)
        # Git 削除の成功時は登録も除去済みなので、残存 metadata の回収は失敗時だけ行う。
        run_git(["worktree", "prune"], root, check=False)
    return result


def delete_branch(root: Path, branch: str, force: bool = False) -> CommandResult:
    """削除失敗を caller が warning 化できる branch 削除 helper。"""
    return run_git(["branch", "-D" if force else "-d", branch], root, check=False)


def parse_run_branch_ids(branch: str) -> tuple[str, str] | None:
    """現行 run branch の session ID と run ID を取り出す。"""
    # {{work-root}}/spec/branch_model.md
    if not isinstance(branch, str):
        return None
    parts = branch.split("/")
    if (
        len(parts) != 4
        or parts[:2] != ["cmoc", "run"]
        or not is_common_id(parts[2], "sess")
        or not is_common_id(parts[3], "run")
    ):
        return None
    return parts[2], parts[3]


def expected_run_worktree(root: Path, branch: str) -> Path:
    """run branch 名から許可された run worktree path を求める。"""
    # state の読み取りと同じ ID 検証を通して保存先を決める。
    ids = parse_run_branch_ids(branch)
    if ids is None:
        raise CmocError(
            "run worktree を作成できない branch 名です。",
            ["cmoc run branch 名を確認してください。"],
            f"branch: {branch}",
        )
    return worktrees_dir(repo_root(root)) / ids[0] / ids[1]


@reuse_root_queries(fresh=True)
def _require_managed_worktree(root: Path, worktree: Path) -> Path:
    """削除対象が管理領域内の登録済みworktreeであることを検証する。"""
    # Git による削除失敗後も、直前に照合した作業先を信用しない。
    main = repo_root(root)
    base = worktrees_dir(main)
    candidate = _absolute_path(worktree)
    if _first_symlink_component(base) or _first_symlink_component(candidate):
        raise _unmanaged_worktree_error(worktree, base)
    base = base.resolve()
    resolved = candidate.resolve()
    try:
        relative = resolved.relative_to(base)
    except ValueError as exc:
        raise _unmanaged_worktree_error(worktree, base) from exc
    # {{work-root}}/spec/branch_model.md
    # work-root の削除は .cmoc/gu/worktree/{{session-id}}/{{run-id}} に限定する。
    if len(relative.parts) != 2 or not all(relative.parts):
        raise _unmanaged_worktree_error(worktree, base)
    # ID だけで拒否できる候補には、Git の worktree 一覧を取得しない。
    expected_branch = f"cmoc/run/{relative.parts[0]}/{relative.parts[1]}"
    if parse_run_branch_ids(expected_branch) is None:
        raise _unmanaged_worktree_error(worktree, base)
    # 起点の登録と、実体側から見た所属先・branch の両方を照合する。
    if not has_run_registration(root, resolved, expected_branch):
        raise _unmanaged_worktree_error(worktree, base)
    try:
        resolved.lstat()
    except FileNotFoundError:
        # 実体がないと確認できた場合は、残った登録だけを回収する。
        return resolved
    except OSError as exc:
        raise _unmanaged_worktree_error(worktree, base) from exc
    if not matches_linked_worktree(main, resolved, expected_branch):
        raise _unmanaged_worktree_error(worktree, base)
    return resolved


def _absolute_path(path: Path) -> Path:
    """symlink 検査前に相対 path を絶対 path へ変換する。"""
    return path if path.is_absolute() else Path.cwd() / path


def _first_symlink_component(path: Path) -> Path | None:
    """path を順にたどり、最初に見つかった symlink component を返す。"""
    # {{work-root}}/spec/branch_model.md
    # resolve() 前の lexical path を検査し、管理領域外へ向く symlink も検出する。
    absolute = _absolute_path(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        if part in {"", "."}:
            continue
        if part == "..":
            current = current.parent
            continue
        current /= part
        if current.is_symlink():
            return current
    return None


def registered_worktrees(root: Path) -> list[tuple[Path, str | None]]:
    """重複や detached の登録も保ち、Git の登録先と local branch を返す。"""
    # パス内の改行・末尾空白をフィールド区切りと混同しない。
    output = run_git(
        ["worktree", "list", "--porcelain", "-z"], root, path_output=True
    ).stdout
    invalid = CmocError(
        "Git の worktree 登録を確認できません。",
        ["git worktree list で登録先を確認してください。"],
        str(root),
    )
    if not output.endswith("\0\0"):
        raise invalid
    entries: list[tuple[Path, str | None]] = []
    for record in output.removesuffix("\0\0").split("\0\0"):
        header, *fields = record.split("\0")
        path = Path(header.removeprefix("worktree "))
        if not header.startswith("worktree ") or not path.is_absolute():
            raise invalid
        # 先頭の main には管理先が表示されることがある。検証済みの作業先を使う。
        if not entries:
            path = repo_root(root)
        branch = next(
            (
                field.removeprefix("branch refs/heads/")
                for field in fields
                if field.startswith("branch refs/heads/")
            ),
            None,
        )
        entries.append((path, branch))
    return entries


def has_run_registration(root: Path, worktree: Path, branch: str) -> bool:
    """run の登録の有無を確認し、配置と branch が一意に対応しなければ停止する。"""
    # 同じ実パスの別登録も、別の場所で checkout された同名 branch も流用しない。
    matches = [
        (path, name)
        for path, name in registered_worktrees(root)
        if name == branch or path.resolve() == worktree
    ]
    if matches and matches != [(worktree, branch)]:
        raise _unmanaged_worktree_error(worktree, worktrees_dir(repo_root(root)))
    return bool(matches)


@reuse_root_queries()
def matches_linked_worktree(main: Path, worktree: Path, branch: str) -> bool:
    """指定した main に属する一意な linked worktree と checkout 先を照合する。"""
    # 両 root は同じ AgentCallPathContext で検証する。祖先や転送先への切替も拒否する。
    try:
        if (
            worktree == main
            or work_root(worktree) != worktree
            or repo_root(worktree) != main
        ):
            return False
        # 一覧の取得後に branch が変わっていないことを作業先で確認する。
        head = run_git(["symbolic-ref", "--quiet", "HEAD"], worktree, check=False)
        return head.returncode == 0 and head.stdout == f"refs/heads/{branch}\n"
    except CmocError, OSError, ValueError:
        return False


def _unmanaged_worktree_error(worktree: Path, base: Path) -> CmocError:
    """管理外worktreeを拒否するための共通エラーを作る。"""
    return CmocError(
        "cmoc 管理外の worktree は利用・削除できません。",
        [
            "git worktree list と作業先の branch、session state file を確認してください。"
        ],
        f"worktree: {worktree}\nmanaged_base: {base}",
    )


def git_common_dir(root: Path) -> Path:
    """Git common directory の絶対 path を返す。"""
    common = run_git(
        ["rev-parse", "--path-format=absolute", "--git-common-dir"], root
    ).stdout.strip()
    return Path(common).resolve()


def _git_info_exclude_path(root: Path) -> Path:
    """Git の repository-local info/exclude path を返す。"""
    return (
        root / run_git(["rev-parse", "--git-path", "info/exclude"], root).stdout.strip()
    )


def _global_git_ignore_paths(root: Path) -> list[Path]:
    """Git が読む global excludes file の path を返す。"""
    configured = run_git(
        ["config", "--path", "--get-all", "core.excludesFile"],
        root,
        check=False,
    )
    if configured.returncode == 0:
        paths: list[Path] = []
        seen: set[Path] = set()
        for line in configured.stdout.splitlines():
            if line:
                path = Path(line)
                resolved = path if path.is_absolute() else root / path
                # {{work-root}}/spec/app_spec/file_enumeration.md
                # の
                # 「Git ignore 判定の性能不変条件」
                # 同じ ignore source の検証結果を一度の列挙内で再利用する。
                source_key = resolved.resolve()
                if source_key not in seen:
                    seen.add(source_key)
                    paths.append(resolved)
        return paths
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home) if config_home else Path.home() / ".config"
    return [base / "git" / "ignore"]


def _validate_git_ignore_sources(
    root: Path,
    candidates: Collection[Path],
    *,
    strict_local: bool = False,
) -> None:
    """候補の Git ignore source を、共通の親を含め一度ずつ種類検証する。"""
    # {{work-root}}/spec/app_spec/doctor_preprocess.md
    root = root.absolute()
    validate_local = _validate_ignore_path if strict_local else _reject_non_file_path
    validate_local(root / ".gitignore", ".gitignore")
    validate_local(_git_info_exclude_path(root), "Git info/exclude")

    # 再利用はこの候補集合内に限定し、次の分類では設定と種類を取り直す。
    validated_directories: set[Path] = {root}
    for candidate in candidates:
        relative = candidate.absolute().relative_to(root)
        directory = root
        for part in relative.parts[:-1]:
            directory /= part
            if directory in validated_directories:
                continue
            try:
                mode = directory.lstat().st_mode
            except FileNotFoundError:
                break
            if not stat.S_ISDIR(mode):
                break
            _reject_non_file_path(directory / ".gitignore", "Git nested .gitignore")
            validated_directories.add(directory)

    for path in _global_git_ignore_paths(root):
        _validate_global_git_ignore_path(path)


def _validate_global_git_ignore_path(path: Path) -> None:
    """global excludes の特殊 file を検証し、無害な /dev/null だけ許可する。"""
    if path.resolve() == Path(os.devnull).resolve():
        return
    _reject_non_file_path(path, "Git global excludes file")


def _git_ignore_error(command: list[str], result: CommandResult) -> CmocError:
    """check-ignore の判定不能を分類エラーへ変換する。"""
    # {{work-root}}/spec/app_spec/file_enumeration.md
    # の「分類結果」
    # file の分類条件を満たすか不明なまま、ignore されていない扱いにしてはならない。
    return CmocError(
        "Git ignore 判定に失敗しました。",
        ["Git repository と ignore source を確認してください。"],
        f"command: git {' '.join(command)}\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}",
    )


def _check_git_ignore(root: Path, relative: Path, *, no_index: bool) -> bool:
    """check-ignore が受け付ける literal な repository 相対 path を判定する。"""
    args = ["check-ignore"]
    if no_index:
        args.append("--no-index")
    # check-ignore は :(literal) magic を受け付けないため、pathspec magic として
    # 解釈されない ./ を付けて path 名をそのまま渡す。
    command_args = [*args, "-q", "--", f"./{relative}"]
    result = run_git(command_args, root, check=False)
    if result.returncode not in {0, 1}:
        raise _git_ignore_error(command_args, result)
    return result.returncode == 0


def _cmoc_ignore_status(root: Path) -> tuple[str, int]:
    """.cmoc/gu の追跡有無と ignore 判定を取得する。"""
    # {{work-root}}/spec/app_spec/doctor_preprocess.md
    # git check-ignore は repository-local、nested、global の ignore file を読むため、
    # FIFO などの非通常 file を拒否してからコマンドを実行する。
    _validate_git_ignore_sources(
        root,
        (root / CMOC_IGNORE_PROBE,),
        strict_local=True,
    )
    return _cmoc_tracked_paths(root), _cmoc_ignore_returncode(root)


def _cmoc_tracked_paths(root: Path) -> str:
    """.cmoc/gu の index 内容を取得し、修復後も取り直せるようにする。"""
    # ignore の成否とは分けて問い合わせ、index 修復の要否を決める。
    return run_git(["ls-files", "--", ".cmoc/gu"], root).stdout.strip()


def _cmoc_ignore_returncode(root: Path) -> int:
    """将来の管理 file に対する ignore probe の結果を返す。"""
    # 修復経路では .gitignore と index を更新した後に一度だけ実行する。
    return run_git(
        ["check-ignore", "-q", CMOC_IGNORE_PROBE],
        root,
        check=False,
    ).returncode


def with_cmoc_ignore_pattern(content: str) -> str:
    """既存の末尾改行を崩さず cmoc の ignore 規則を追加する。"""
    lines = content.splitlines()
    patterns: list[str] = []
    if any(line in {".cmoc/", "/.cmoc/"} for line in lines):
        patterns.extend(
            pattern for pattern in CMOC_CONFIG_IGNORE_EXCEPTIONS if pattern not in lines
        )
    if CMOC_IGNORE_PATTERN not in lines:
        patterns.append(CMOC_IGNORE_PATTERN)
    if not patterns:
        return content
    separator = "\n" if lines and lines[-1] != "" else ""
    newline = "" if content == "" or content.endswith("\n") else "\n"
    added = "\n".join(patterns)
    return f"{content}{newline}{separator}{added}\n"


def _reject_symlinked_path(path: Path, description: str) -> None:
    """cmoc が更新する ignore file を symlink 経由で扱わない。"""
    # Path.write_text() は symlink を追従するため、修復対象外への書き込みを防ぐ。
    if _first_symlink_component(path) is not None:
        raise CmocError(
            f"{description} は symlink 経由で更新できません。",
            ["ignore file の symlink を通常の file に戻してから再実行してください。"],
            str(path),
        )


def _reject_non_file_path(path: Path, description: str) -> None:
    """ignore file の読み書きを通常 file に限定する。"""
    # {{work-root}}/spec/app_spec/doctor_preprocess.md
    # FIFO や device を read_text/write_text すると doctor が停止または block するため、
    # symlink 検査後に既存 path の種別を検証する。
    if path.exists() and not path.is_file():
        raise CmocError(
            f"{description} は通常の file ではありません。",
            [f"{description} を通常の file に戻してから再実行してください。"],
            str(path),
        )


def _validate_ignore_path(path: Path, description: str) -> None:
    """ignore file の symlink と非通常 file をまとめて拒否する。"""
    _reject_symlinked_path(path, description)
    _reject_non_file_path(path, description)


def ensure_cmoc_ignored(root: Path) -> bool:
    """.gitignore と index を更新できる場面で .cmoc/gu を追跡対象外にする。"""
    # 更新・Git 実行の前に全 source を検証し、内容と index の修復を先に済ませる。
    _validate_git_ignore_sources(root, (root / CMOC_IGNORE_PROBE,), strict_local=True)
    tracked = _cmoc_tracked_paths(root)
    gitignore = root / ".gitignore"
    content = gitignore.read_text() if gitignore.exists() else ""
    updated_content = with_cmoc_ignore_pattern(content)
    repaired = bool(tracked) or updated_content != content
    if updated_content != content:
        gitignore.write_text(updated_content)

    # 追跡対象がなければ、ignore 修復だけで済むため index 更新は起動しない。
    if tracked:
        run_git(["rm", "--cached", "-f", "-r", "--ignore-unmatch", ".cmoc/gu"], root)
        tracked = _cmoc_tracked_paths(root)

    # 修復前の probe と重複した source 検証を省き、最終状態だけで完了を判定する。
    ignored_returncode = _cmoc_ignore_returncode(root)
    if tracked or ignored_returncode != 0:
        raise CmocError(
            ".cmoc/gu を git 追跡対象外にできませんでした。",
            [".gitignore と git index の状態を確認してください。"],
            f"tracked:\n{tracked}\ncheck-ignore returncode: {ignored_returncode}",
        )
    return repaired


@reuse_git_path_queries()
def ensure_cmoc_ignored_in_exclude(root: Path) -> None:
    """clean worktree を保つ必要がある caller 用に git exclude で .cmoc ignore を保証する。

    根拠:
    - {{work-root}}/spec/app_spec/sub_command/session_fork.md
    - {{work-root}}/spec/app_spec/sub_command/editing_run.md
    """
    # exclude の修復と検査で保存先を共有し、内容や index の判定は毎回実行する。
    exclude_path = _git_info_exclude_path(root)
    _validate_ignore_path(exclude_path, "Git info/exclude")
    content = exclude_path.read_text() if exclude_path.exists() else ""
    updated_content = with_cmoc_ignore_pattern(content)
    if updated_content != content:
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        exclude_path.write_text(updated_content)
    tracked, ignored_returncode = _cmoc_ignore_status(root)
    if tracked or ignored_returncode != 0:
        raise CmocError(
            ".cmoc/gu を git 追跡対象外にできませんでした。",
            [".gitignore と git index の状態を確認してください。"],
            f"tracked:\n{tracked}\ncheck-ignore returncode: {ignored_returncode}",
        )


def require_cmoc_ignored(root: Path) -> None:
    """初期化済み repository として .cmoc/gu ignore 状態を検査する。"""
    tracked, ignored_returncode = _cmoc_ignore_status(root)
    if tracked or ignored_returncode != 0:
        raise CmocError(
            ".cmoc/gu が git 追跡対象外に初期化されていません。",
            ["cmoc doctor を実行してから再実行してください。"],
            f"tracked:\n{tracked}\ncheck-ignore returncode: {ignored_returncode}",
        )


def is_git_ignored(root: Path, path: Path) -> bool:
    """対象 path が owning repository で git ignore されるか判定する。"""
    candidate = path if path.is_absolute() else root / path
    repository = _repository_context_for_path(root, candidate)
    if repository is None:
        return False
    rel = candidate.absolute().relative_to(repository.absolute())
    _validate_git_ignore_sources(repository, (candidate,))
    return _check_git_ignore(repository, rel, no_index=True)


def is_untracked_git_ignored(root: Path, path: Path) -> bool:
    """未追跡 path が owning repository の通常 ignore 判定に一致するか返す。"""
    # {{work-root}}/spec/app_spec/file_enumeration.md
    # の「分類結果」
    # 四区分の file の定義は通常の git check-ignore 挙動を使う。
    # ignore pattern に一致しても、追跡済み file は対象に残す。
    candidate = path if path.is_absolute() else root / path
    repository = _repository_context_for_path(root, candidate)
    if repository is None:
        return False
    return _is_untracked_git_ignored_in_repository(repository, candidate)


def _is_untracked_git_ignored_in_repository(repository: Path, candidate: Path) -> bool:
    """検証済み owning repository で単一候補の通常 ignore 判定を行う。"""
    rel = candidate.absolute().relative_to(repository.absolute())
    _validate_git_ignore_sources(repository, (candidate,))
    return _check_git_ignore(repository, rel, no_index=False)


def enumerate_cmoc_basic_instruction_files(
    root: Path,
) -> FileInventory:
    """work root の四区分の file を一括列挙する。

    根拠: {{work-root}}/spec/app_spec/file_enumeration.md
    の「分類結果」
    """
    # 常時対象外 root と検証済み Git metadata だけを事前 pruning し、ignored
    # directory も含む残りの tree から regular file と symlink を収集する。
    work_root = root.absolute()
    candidates_by_repository: dict[Path, list[Path]] = {}
    _collect_file_inventory_candidates(
        work_root,
        work_root,
        work_root,
        candidates_by_repository,
    )

    # Git ignore は owning repository ごとに source を一度検証し、候補全件を
    # 一括判定する。候補数を増やしても subprocess 数を増やさない。
    included: list[Path] = []
    for repository, candidates in sorted(
        candidates_by_repository.items(), key=lambda item: item[0].as_posix()
    ):
        _validate_git_ignore_sources(repository, (repository,))
        ignored = _batch_untracked_git_ignored(repository, candidates)
        for candidate in candidates:
            if candidate in ignored:
                continue
            if not _is_regular_file(candidate):
                raise _file_inventory_error(
                    candidate,
                    "symlink が untracked かつ ignored ではありません。",
                )
            included.append(candidate)

    # Git 判定後の regular file を repository path だけで分類する。
    inventory = FileInventory([], [], [], [])
    for candidate in sorted(included):
        role = file_role(work_root, candidate)
        if role is not None:
            getattr(inventory, role).append(candidate)
    return inventory


def _collect_file_inventory_candidates(
    work_root: Path,
    directory: Path,
    owning_repository: Path,
    candidates_by_repository: dict[Path, list[Path]],
) -> None:
    """directory 直下を lstat し、pruning 後の候補 path を収集する。"""
    # 同じ directory の `.git` を他 entry より先に検証し、直下の file にも
    # 最内側の repository context を適用する。
    entries = _lstat_directory_entries(directory)
    current_repository = owning_repository
    nested_git_metadata: Path | None = None
    nested_git = _verified_nested_git_worktree(work_root, directory, entries)
    if nested_git is not None:
        current_repository, nested_git_metadata = nested_git

    for path, mode in entries:
        is_root_exclusion = (
            directory == work_root and path.name in _FILE_INVENTORY_EXCLUDED_ROOT_NAMES
        )
        if is_root_exclusion or path == nested_git_metadata:
            _require_inventory_entry_kind(path, mode)
            continue

        if stat.S_ISDIR(mode):
            _collect_file_inventory_candidates(
                work_root,
                path,
                current_repository,
                candidates_by_repository,
            )
        elif stat.S_ISREG(mode) or stat.S_ISLNK(mode):
            candidates_by_repository.setdefault(current_repository, []).append(path)
        else:
            raise _file_inventory_error(
                path, "directory、regular file、または symlink ではありません。"
            )


def _verified_nested_git_worktree(
    work_root: Path,
    directory: Path,
    entries: list[tuple[Path, int]],
) -> tuple[Path, Path] | None:
    """directory の nested Git metadata と worktree を検証して返す。"""
    if directory == work_root:
        return None
    git_entry = next(
        ((path, mode) for path, mode in entries if path.name == ".git"), None
    )
    if git_entry is None:
        return None
    git_path, git_mode = git_entry
    _require_inventory_entry_kind(git_path, git_mode)
    if not is_git_worktree_root(directory):
        return None
    return directory, git_path


def _lstat_directory_entries(directory: Path) -> list[tuple[Path, int]]:
    """directory entry を symlink 非追跡で検証して path 順に返す。"""
    try:
        with os.scandir(directory) as iterator:
            entries = [
                (Path(entry.path), entry.stat(follow_symlinks=False).st_mode)
                for entry in iterator
            ]
    except OSError as exc:
        raise _file_inventory_error(
            directory, f"directory を走査できません: {exc}"
        ) from exc
    return sorted(entries, key=lambda item: item[0].name)


def _require_inventory_entry_kind(path: Path, mode: int) -> None:
    """列挙領域と pruning 境界を directory または regular file に限定する。"""
    if stat.S_ISDIR(mode) or stat.S_ISREG(mode):
        return
    raise _file_inventory_error(path, "directory または regular file ではありません。")


def is_git_worktree_root(directory: Path) -> bool:
    """入れ子の .git があるディレクトリが作業ツリーのルートかどうかを Git に確認する。"""
    # パスの末尾にある空白や改行を保ち、Git が付加した LF だけを除く。
    result = run_git(
        ["rev-parse", "--path-format=absolute", "--show-toplevel"],
        directory,
        check=False,
        path_output=True,
    )
    if result.returncode != 0 or not result.stdout.endswith("\n"):
        return False
    reported = Path(result.stdout[:-1])
    return reported.is_absolute() and reported.resolve() == directory.resolve()


def _repository_context_for_path(
    root: Path,
    candidate: Path,
    *,
    worktree_checks: dict[Path, bool] | None = None,
) -> Path | None:
    """単一 path を所有する最内側の検証済み Git working tree を返す。"""
    # 一括分類では Git による同じ directory の確認だけを共有する。
    # 各 path と metadata の種類は引き続き検査し、次の分類へ結果を持ち越さない。
    if worktree_checks is None:
        worktree_checks = {}
    work_root = root.absolute()
    absolute_candidate = candidate.absolute()
    try:
        relative_candidate = absolute_candidate.relative_to(work_root)
    except ValueError:
        return None
    if ".." in relative_candidate.parts:
        return None

    # {{work-root}}/spec/app_spec/file_enumeration.md
    # の「traversal と事前 pruning」
    # symlink の親を通る path は参照先を repository context や分類へ混入させるため、
    # 最終 component の symlink path だけを扱う ignore 判定と区別して拒否する。
    parent = work_root
    for part in relative_candidate.parts[:-1]:
        parent /= part
        try:
            metadata = parent.lstat()
        except FileNotFoundError:
            break
        except OSError as exc:
            raise _file_inventory_error(
                parent, f"path を検証できません: {exc}"
            ) from exc
        if stat.S_ISLNK(metadata.st_mode):
            return None
    if absolute_candidate == work_root:
        return work_root

    # 深い ancestor から調べ、nested repository の metadata 自体は分類しない。
    directory = absolute_candidate.parent
    while directory != work_root:
        metadata_path = directory / ".git"
        try:
            mode = metadata_path.lstat().st_mode
        except FileNotFoundError:
            directory = directory.parent
            continue
        except OSError as exc:
            raise _file_inventory_error(
                metadata_path, f"Git metadata を検証できません: {exc}"
            ) from exc
        _require_inventory_entry_kind(metadata_path, mode)
        if directory not in worktree_checks:
            worktree_checks[directory] = is_git_worktree_root(directory)
        if worktree_checks[directory]:
            if (
                absolute_candidate == metadata_path
                or metadata_path in absolute_candidate.parents
            ):
                return None
            return directory
        directory = directory.parent
    return work_root


def _batch_untracked_git_ignored(repository: Path, candidates: list[Path]) -> set[Path]:
    """候補を通常の index-aware な check-ignore で一括判定する。"""
    if not candidates:
        return set()

    encoded_candidates: dict[bytes, Path] = {}
    for candidate in candidates:
        relative = candidate.relative_to(repository).as_posix()
        encoded_candidates[os.fsencode(f"./{relative}")] = candidate
    payload = b"".join(path + b"\0" for path in encoded_candidates)
    result = subprocess.run(
        ["git", "check-ignore", "--stdin", "-z"],
        cwd=repository,
        env=git_worktree_environment(),
        input=payload,
        capture_output=True,
    )
    if result.returncode not in {0, 1}:
        raise _git_ignore_error(
            ["check-ignore", "--stdin", "-z"],
            CommandResult(
                result.returncode,
                result.stdout.decode(errors="replace"),
                result.stderr.decode(errors="replace"),
            ),
        )

    ignored: set[Path] = set()
    for output_path in result.stdout.split(b"\0"):
        if not output_path:
            continue
        matched_candidate = encoded_candidates.get(output_path)
        if matched_candidate is None:
            raise CmocError(
                "Git ignore 判定に失敗しました。",
                ["Git repository と候補 path を確認してください。"],
                f"unexpected check-ignore output: {os.fsdecode(output_path)!r}",
            )
        ignored.add(matched_candidate)
    return ignored


def file_role(root: Path, candidate: Path) -> FileRole | None:
    """対象外条件適用後の repository path を四区分に分類する。"""
    try:
        relative = candidate.absolute().relative_to(root.absolute())
    except ValueError:
        return None
    if (
        not relative.parts
        or ".." in relative.parts
        or candidate.name in _FILE_INVENTORY_EXCLUDED_FILE_NAMES
    ):
        return None
    # 各区分の root と同名の通常ファイルは配下のファイルではない。
    if len(relative.parts) > 1:
        if relative.parts[0] == "reference":
            return "reference"
        if relative.name.endswith(".md"):
            if relative.parts[0] == "decision":
                return "decision"
            if relative.parts[0] == "spec":
                return "spec"
    if relative.parts[0] in _FILE_INVENTORY_EXCLUDED_ROOT_NAMES:
        return None
    return "realization"


def _is_regular_file(path: Path) -> bool:
    """path 自身が symlink 非追跡で regular file か返す。"""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _path_exists_without_following_symlinks(path: Path) -> bool:
    """dangling symlink を含め、path entry 自身が存在するか返す。"""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _file_inventory_error(path: Path, reason: str) -> CmocError:
    """四区分の file 列挙の path 種別エラーを構築する。"""
    return CmocError(
        "四区分の file を列挙できません。",
        ["対象 path を directory または regular file に戻して再実行してください。"],
        f"path: {path}\nreason: {reason}",
    )


def is_realization_file_path(
    root: Path,
    path: Path,
    *,
    branch: str | None = None,
    fallback_branch: str | None = None,
) -> bool:
    """repository path と Git 状態から realization file か判定する。"""
    # 単一 path も差分検査と同じ分類・tree fallback を使う。
    return bool(
        classified_file_paths(
            root,
            (path,),
            {"realization"},
            branch=branch,
            fallback_branch=fallback_branch,
        )
    )


@reuse_git_path_queries()
def classified_file_paths(
    root: Path,
    paths: Collection[Path],
    roles: Collection[FileRole],
    *,
    branch: str | None = None,
    fallback_branch: str | None = None,
) -> set[Path]:
    """許可された区分の file を owning repository ごとに一括判定する。

    apply worktree が無い復旧経路では branch の tree を追跡状態の正本にする。
    欠落 path だけは fallback_branch も確認し、現在の file は index-aware に判定する。
    根拠: {{work-root}}/spec/app_spec/file_enumeration.md
    の「分類結果」
    """
    # path と実体の検査は省略せず、現在の regular file だけを repository 別に集める。
    work_root = root.absolute()
    included: set[Path] = set()
    candidates_by_repository: dict[Path, list[Path]] = {}
    missing_by_repository: dict[Path, list[Path]] = {}
    worktree_checks: dict[Path, bool] = {}
    for path in dict.fromkeys(paths):
        candidate = (path if path.is_absolute() else root / path).absolute()
        if file_role(work_root, candidate) not in roles:
            continue
        repository = _repository_context_for_path(
            work_root, candidate, worktree_checks=worktree_checks
        )
        if repository is None:
            continue
        if branch and not _path_exists_without_following_symlinks(candidate):
            missing_by_repository.setdefault(repository, []).append(candidate)
        elif _is_regular_file(candidate):
            candidates_by_repository.setdefault(repository, []).append(candidate)

    # repository 共通の source と各親の .gitignore を、候補間で重複検証しない。
    for repository, candidates in candidates_by_repository.items():
        _validate_git_ignore_sources(repository, candidates)

    # rename 元・削除 path も一括判定し、nested は自身の HEAD だけを参照する。
    for repository, candidates in missing_by_repository.items():
        references = (branch, fallback_branch) if repository == work_root else ("HEAD",)
        included.update(_regular_tree_files(repository, candidates, references))

    # 列挙と同じ NUL framing の一括判定を使い、tracked な ignored file も保持する。
    for repository, candidates in candidates_by_repository.items():
        ignored = _batch_untracked_git_ignored(repository, candidates)
        included.update(
            candidate for candidate in candidates if candidate not in ignored
        )
    return included


def _regular_tree_files(
    repository: Path,
    candidates: Collection[Path],
    references: Collection[str | None],
) -> set[Path]:
    # 欠落 path だけを補完し、symlink や Gitlink を regular file として許可しない。
    pending = {
        candidate.relative_to(repository).as_posix(): candidate
        for candidate in candidates
    }
    included: set[Path] = set()
    for reference in dict.fromkeys(references):
        if not pending:
            break
        if not reference:
            continue
        entries = run_git(
            [
                "ls-tree",
                "-r",
                "-z",
                reference,
                "--",
                *(literal_pathspec(relative) for relative in pending),
            ],
            repository,
        ).stdout.split("\0")
        for entry in entries:
            metadata, separator, entry_path = entry.partition("\t")
            if separator and entry_path in pending:
                try:
                    mode = int(metadata.split()[0], 8)
                except IndexError, ValueError:
                    continue
                if stat.S_ISREG(mode):
                    included.add(pending.pop(entry_path))
    return included
