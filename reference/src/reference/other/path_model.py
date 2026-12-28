"""
# path model

## パス表記の基本ルール

- このモデルで root を表すには絶対パス、または `{{work-root}}/src/foo.py` のように root を指定したパスを使う
- 個別の入出力で基準ディレクトリが決まっている相対パスは、その入出力の規定に従う

## ルートパスプレースホルダ一覧

- クラス `RootPathPlaceHolder` で定義

## パスの表記例

- ユーザーは `{{repo-root}}` をカレントとして `{{cmoc-root}}/bin/cmoc` を呼び出す
- `cmoc decision assist` と `cmoc tui` の初回は所属 repository の main worktree を agent call の cwd とし、再開時は保存済みの cwd を使う
- decision の検証 MCP は assist では対話と同じ main worktree、apply の形式検証・修正では run worktree を対象とする
- `cmoc decision apply`、`cmoc realization refactor`、feedback report の同一性判定と修正では、隔離用の linked worktree の `{{run-root}}` を cwd とする
- 編集 run の自動 join と明示 join の競合解消 call は、session を統合中の run worktree を agent call の cwd とする
- session join の競合解消 call は、home を統合中の session worktree の root を cwd とする
- agent call の call-scoped path context は `AgentCallPathContext` を正本とする

NOTE
    root placeholder の名前と解決はこの module が所有し、prompt builder はこの model を使う。
"""

# std
import os
import subprocess
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Generator, Literal, Self


class RootPathPlaceHolder(StrEnum):
    """
    ルートパスプレースホルダ一覧
    """

    # cmoc 自体のリポジトリのルートディレクトリ
    # 起動中の cmoc の配置先。開発対象の worktree とは区別する
    CMOC = "{{cmoc-root}}"

    # AgentCallPathContext.repo_root に対応する placeholder
    REPO = "{{repo-root}}"

    # cmoc が run の隔離作業用に作る linked worktree のルートを指す
    RUN = "{{run-root}}"

    # AgentCallPathContext.work_root に対応する placeholder
    WORK = "{{work-root}}"


@dataclass(frozen=True)
class AgentCallPathContext:
    """1 回の agent call で共有する root path の正本モデル。

    constructor は決定済みの AgentCallParameter.agent_call_cwd だけを受け取る。
    work_root と repo_root は agent_call_cwd と Git repository metadata から導出し、
    呼び出し側から指定させない。
    Git の登録を実パスで照合し、main と作業先を一意に検証できなければ構築を中止する。
    構築後の値は変更できず、同じ agent call の prompt 全体で共有する。

    NOTE
        worktree root を指定する builder は for_worktree_root で作業先を照合する。
        任意のディレクトリからの探索と保存済み cwd での再開には通常の constructor を使う。
        並列 call 間では context を共有しない。
    """

    # prompt 構築前に builder が決定する agent call の cwd
    # cmoc process の cwd から暗黙に補完してはならない
    agent_call_cwd: Path

    # `{{work-root}}` として使う、agent_call_cwd を含む最寄りの Git worktree root
    # agent_call_cwd が main worktree 上なら repo_root と同値になる
    # agent_call_cwd が `{{cmoc-run-worktree}}` 上なら `{{run-root}}` と同値になり、repo_root とは異なる
    work_root: Path = field(init=False)

    # `{{repo-root}}` として使う、work_root が属する Git repository の main worktree root
    repo_root: Path = field(init=False)

    def __post_init__(self) -> None:
        """agent_call_cwd を正規化し、同じ起点から派生 root を初期化する。"""
        # 相対パスを process の cwd で補わない。
        if not self.agent_call_cwd.is_absolute():
            raise ValueError("agent_call_cwd must be absolute")
        resolved_agent_call_cwd = self.agent_call_cwd.resolve()
        if not resolved_agent_call_cwd.is_dir():
            raise ValueError(
                "AgentCallParameter.agent_call_cwd is not directory "
                f"(agent_call_cwd={resolved_agent_call_cwd})"
            )

        # 同じ repository の Git metadata から両 root を決める
        work_root, repo_root = _resolve_git_worktree_roots(resolved_agent_call_cwd)
        object.__setattr__(self, "agent_call_cwd", resolved_agent_call_cwd)
        object.__setattr__(self, "work_root", work_root)
        object.__setattr__(self, "repo_root", repo_root)

    @classmethod
    def for_worktree_root(
        cls, agent_call_cwd: Path, *, kind: Literal["main", "linked", "any"]
    ) -> Self:
        """指定した場所と種別に一致する worktree root だけを作業先として受け付ける。

        any は main・linked のどちらにも置ける作業先に使う。
        どの種別でも親の worktree や symlink の転送先への切替は許さない。
        """
        try:
            if not agent_call_cwd.is_absolute():
                raise ValueError("agent_call_cwd must be absolute")
            requested = Path(os.path.normpath(agent_call_cwd))
            if agent_call_cwd.resolve(strict=True) != requested:
                raise ValueError("Worktree path is redirected by a symlink")
            context = cls(requested)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError(
                f"Cannot verify worktree {agent_call_cwd!r}: {exc}"
            ) from exc

        if context.agent_call_cwd != requested or context.work_root != requested:
            raise ValueError(
                f"Expected worktree root {requested!r}, found {context.work_root!r}"
            )
        actual = "main" if context.work_root == context.repo_root else "linked"
        if kind != "any" and kind != actual:
            raise ValueError(
                f"Expected {kind} worktree root, found {actual} at {requested!r}"
            )
        return context

    def root_placeholder_definitions(self) -> dict[str, str | Path]:
        """call-scoped root placeholder の全定義を返す。

        NOTE
            call-scoped root の名前と値は、この関数を唯一の取得元とする。
        """
        return {
            "repo-root": self.repo_root,
            "work-root": self.work_root,
        }


def resolve_real_path(
    source: RootPathPlaceHolder | str | Path,
    path_context: AgentCallPathContext | None = None,
) -> Path:
    """
    ルートパスプレースホルダそのもの、あるいはルートパスプレースホルダを含むパスを、実際の絶対パスに解決する。

    path_context が指定された場合、agent call に依存する root は同じ context から解決する。
    """
    if isinstance(source, RootPathPlaceHolder):
        # agent call に依存する root は、指定済み context を process cwd より優先する。
        match source:
            case RootPathPlaceHolder.CMOC:
                return resolve_cmoc_root()
            case RootPathPlaceHolder.REPO:
                if path_context is not None:
                    return path_context.repo_root
                return resolve_repo_root()
            case RootPathPlaceHolder.RUN:
                if path_context is not None:
                    return _require_linked_worktree(
                        path_context.work_root, path_context.repo_root
                    )
                return resolve_run_root()
            case RootPathPlaceHolder.WORK:
                if path_context is not None:
                    return path_context.work_root
                return resolve_work_root()
            case _:
                raise ValueError(f"{source} is invalid RootPathPlaceHolder.")
    elif isinstance(source, str):
        return resolve_real_path(Path(source), path_context)
    elif isinstance(source, Path):
        # 絶対 path は placeholder 解決の対象外だが、symlink を含むため正規化する。
        if source.is_absolute():
            return source.resolve()
        if not source.parts:
            raise ValueError(f"source is empty like path (source={source})")
        # root placeholder は相対 path の先頭 token にだけ許可する。
        head_part = source.parts[0]
        for root_path_ph in RootPathPlaceHolder:
            if head_part == root_path_ph.value:
                result = resolve_real_path(root_path_ph, path_context) / Path(
                    *source.parts[1:]
                )
                return result.resolve()
        else:
            raise ValueError(
                f"source is relative path without root path place holder (source={source})"
            )
    else:
        raise TypeError(f"{source} is unexpected type")


def resolve_cmoc_root(
    start_path: Path | None = None,
) -> Path:
    """
    `{{cmoc-root}}` を返す。
    これは内部実装であり、`resolve_real_path` からのみ呼び出される想定。
    自身の絶対パスを起点として

    - `.git` ディレクトリを直下に持つディレクトリ
    - `bin/cmoc` ファイルを直下に持つディレクトリ

    を探索する。
    """
    # 直下に `.git` ディレクトリを持つディレクトリを探す
    for candidate in _enumerate_candidates(start_path, Path(__file__)):
        if (candidate / ".git").is_dir():
            return candidate
        elif (candidate / "bin" / "cmoc").is_file():
            return candidate
    else:
        raise ValueError("`{{cmoc-root}}` was not found")


def _git_output(git_cwd: Path, env: dict[str, str], *args: str) -> bytes:
    """Git が付けた区切りと path 内の改行を区別できるよう、バイト列で受け取る。"""
    # 失敗したコマンドの部分出力は使わない。
    result = subprocess.run(["git", *args], cwd=git_cwd, capture_output=True, env=env)
    result.check_returncode()
    return result.stdout


def _directory(raw_path: bytes) -> Path:
    """空の応答や相対 path を process cwd で補完せず拒否する。"""
    # Git が返した絶対 path だけを正規化する。
    path = Path(os.fsdecode(raw_path))
    if not path.is_absolute() or not path.is_dir():
        raise ValueError(f"Invalid Git directory path: {path!r}")
    return path.resolve()


def _git_search_start(start: Path) -> tuple[Path, Path | None]:
    """Git を起動する位置と、探索で越えてはいけない最寄りの境界を返す。"""
    # 未作成の起点や file では、最寄りの既存 directory から探索する。
    git_cwd = next((path for path in (start, *start.parents) if path.is_dir()), start)
    for ancestor in (git_cwd, *git_cwd.parents):
        marker = ancestor / ".git"
        if marker.is_file():
            # 通常ファイルは Git の探索を遮る。壊れた gitfile は飛ばさない。
            with marker.open("rb") as stream:
                if stream.read(7) == b"gitdir:":
                    return git_cwd, ancestor
            git_cwd = ancestor.parent
        elif marker.is_dir() and any(
            (marker / name).exists() for name in ("HEAD", "objects", "refs")
        ):
            return git_cwd, ancestor
    return git_cwd, None


def _discover_worktree(start: Path, env: dict[str, str]) -> tuple[Path, Path, Path]:
    """最寄りの worktree とその git dir・common dir を一組として確定する。"""
    # 内側の metadata が壊れていて Git が親を返す場合も検出する。
    git_cwd, boundary = _git_search_start(start)
    if boundary is None:
        raise ValueError("No Git worktree metadata")

    def query(*fields: str) -> bytes:
        # rev-parse が末尾に加えた LF だけを除く。
        data = _git_output(git_cwd, env, "rev-parse", "--path-format=absolute", *fields)
        if not data.endswith(b"\n"):
            raise ValueError("Incomplete Git worktree metadata")
        return data[:-1]

    # 通常は一度で取得する。LF が path に含まれるときだけ各値を個別に取得する。
    options = ("--show-toplevel", "--absolute-git-dir", "--git-common-dir")
    data = query(*options)
    paths = data.split(b"\n")
    if len(paths) > len(options):
        paths = [query(option) for option in options]
        if b"\n".join(paths) != data:
            raise ValueError("Inconsistent Git worktree metadata")
    if len(paths) != len(options):
        raise ValueError("Incomplete Git worktree metadata")
    work_root, git_dir, common_dir = map(_directory, paths)
    if work_root != boundary:
        raise ValueError("Git worktree does not match the nearest repository")
    return work_root, git_dir, common_dir


def _verify_linked_worktree(work_root: Path, git_dir: Path, common_dir: Path) -> None:
    """Git が .git から辿った管理先が、同じ作業先を指し返すことを確かめる。"""
    marker = work_root / ".git"
    backlink = git_dir / "gitdir"
    if (
        git_dir.parent != common_dir / "worktrees"
        or marker.is_symlink()
        or not marker.is_file()
        or backlink.is_symlink()
        or not backlink.is_file()
    ):
        raise ValueError(f"Invalid linked worktree metadata for {work_root!r}")

    # 相対参照の基準は管理先。path の途中の改行・空白を保持する。
    raw_path = backlink.read_bytes().removesuffix(b"\n")
    if (git_dir / os.fsdecode(raw_path)).resolve(strict=True) != marker:
        raise ValueError(f"Git backlink {backlink!r} does not point to {marker!r}")


def _listed_worktrees(
    work_root: Path, common_dir: Path, env: dict[str, str]
) -> list[tuple[Path, list[bytes]]]:
    """確定済みの common dir から main を先頭とする登録一覧を取得する。"""
    listing = _git_output(
        work_root,
        env,
        f"--git-dir={common_dir}",
        "worktree",
        "list",
        "--porcelain",
        "-z",
    )
    if not listing.endswith(b"\0\0"):
        raise ValueError("Incomplete Git worktree list")
    entries = []
    for record in listing[:-2].split(b"\0\0"):
        header, *fields = record.split(b"\0")
        path = Path(os.fsdecode(header.removeprefix(b"worktree ")))
        if not header.startswith(b"worktree ") or not path.is_absolute():
            raise ValueError(f"Invalid Git worktree entry: {header!r}")
        entries.append((path, fields))
    return entries


def _verify_worktree_entry(path: Path, fields: list[bytes]) -> None:
    """今回使う登録だけに、空でない HEAD 欄と実在するディレクトリを要求する。"""
    if (
        not fields
        or not fields[0].startswith(b"HEAD ")
        or not fields[0].removeprefix(b"HEAD ")
        or any(field.startswith(b"prunable") for field in fields)
        or not path.is_dir()
    ):
        raise ValueError(f"Invalid Git worktree entry: {path!r}")


def _is_main_worktree(main: Path, common_dir: Path, env: dict[str, str]) -> bool:
    """候補が同じ repository の main worktree root か Git に問い合わせる。"""
    # main 自身であること（worktree 内かつ prefix が空）と、両管理先の一致を検査する。
    actual = _git_output(
        main,
        env,
        "rev-parse",
        "--is-inside-work-tree",
        "--show-prefix",
        "--path-format=absolute",
        "--absolute-git-dir",
        "--git-common-dir",
    )
    # 既知の path で応答全体を照合すれば、path 中の LF を分割せずに済む。
    return actual == os.fsencode(f"true\n\n{common_dir}\n{common_dir}\n")


def _main_worktree_candidate(
    listed: Path, candidate: Path | None, common_dir: Path, env: dict[str, str]
) -> Path:
    """一覧・設定と探索元から main の候補を決め、競合する候補があれば拒否する。"""
    # 一覧には管理先自体が出ることがある。管理先の名前が .git ならその親が出る。
    main = None if listed == common_dir else listed
    if listed != candidate and (listed == common_dir or listed / ".git" == common_dir):
        # submodule などの core.worktree は Git の管理先を基準に解釈する。
        configured = _git_output(
            common_dir,
            env,
            "config",
            "--path",
            "-z",
            "--default",
            "",
            "--get",
            "core.worktree",
        )
        if not configured.endswith(b"\0"):
            raise ValueError("Invalid Git core.worktree")
        if configured[:-1]:
            main = (common_dir / os.fsdecode(configured[:-1])).resolve()

    if main is None:
        # 管理先しか分からない場合は、候補とその外側が同じ管理先を使っていないか調べる。
        if candidate is None:
            raise ValueError("Missing main Git worktree")
        main = candidate
        _, alternative = _git_search_start(main.parent)
    else:
        alternative = candidate

    if (
        alternative is not None
        and alternative != main
        and _is_main_worktree(alternative, common_dir, env)
    ):
        raise ValueError("Ambiguous main Git worktree")
    return main


def _verify_worktree_registrations(
    work_root: Path, common_dir: Path, env: dict[str, str], *, linked: bool
) -> Path:
    """探索した作業先の種別と登録が一致し、両 root が一意なら main を返す。"""
    (listed, fields), *others = _listed_worktrees(work_root, common_dir, env)
    _verify_worktree_entry(listed, fields)
    # 分離した管理先から main が分からないときの候補は、作業先自身か run の外側。
    candidate = _git_search_start(work_root.parent)[1] if linked else work_root
    main = _main_worktree_candidate(listed.resolve(), candidate, common_dir, env)
    # 作業先の root と両管理先は探索時に照合済み。別の root だけを追加で検証する。
    if linked:
        if main == work_root or not _is_main_worktree(main, common_dir, env):
            raise ValueError("Could not verify the main Git worktree")
    elif work_root != main:
        raise ValueError(f"Expected main Git worktree {main!r}, found {work_root!r}")

    matches = 0
    for path, fields in others:
        # 別表記の重複も数える。無関係な登録先は移動・削除済みでもよい。
        root = Path(os.path.realpath(path))
        if root == main:
            raise ValueError(f"Main Git worktree also registered as linked: {main!r}")
        if root == work_root:
            _verify_worktree_entry(path, fields)
            matches += 1
    if linked and matches != 1:
        raise ValueError(f"Found {matches} Git registrations for {work_root!r}")
    return main


def _resolve_git_worktree_roots(
    start_path: Path | None = None,
) -> tuple[Path, Path]:
    """最寄りの worktree を確定し、同じ repository の main だけを返す。"""
    # repository 選択用の環境変数で cwd 起点の探索を上書きさせない。
    env = os.environ.copy()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
        env.pop(name, None)

    # 取得・検証に失敗しても、外側の別 repository から探索をやり直さない。
    try:
        start = (Path.cwd() if start_path is None else start_path).resolve()
        work_root, git_dir, common_dir = _discover_worktree(start, env)
        linked = git_dir != common_dir
        if linked:
            _verify_linked_worktree(work_root, git_dir, common_dir)
        main = _verify_worktree_registrations(work_root, common_dir, env, linked=linked)
        return work_root, main
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise ValueError("Could not resolve Git worktree roots") from exc


def resolve_repo_root(
    start_path: Path | None = None,
) -> Path:
    """
    `{{repo-root}}` を返す。
    agent call path context の構築と root placeholder の解決に使用する。
    start_path が指定されていれば、その探索開始 path を起点とする。
    start_path が省略されていれば、cmoc process の cwd を探索開始 path とする。
    Git repository metadata から、所属 repository の main worktree を特定する。
    """
    try:
        _, repo_root = _resolve_git_worktree_roots(start_path)
    except ValueError:
        raise ValueError("`{{repo-root}}` was not found") from None
    return repo_root


def _require_linked_worktree(work_root: Path, repo_root: Path) -> Path:
    """最寄りが main なら、外側に linked worktree があっても採用しない。"""
    # 同じ repository について検証済みの両 root だけを使う。
    if work_root == repo_root:
        raise ValueError("`{{run-root}}` was not found")
    return work_root


def resolve_run_root(start_path: Path | None = None) -> Path:
    """起点を含む最寄りの worktree が linked の場合だけ `{{run-root}}` を返す。"""
    # context がない呼び出しでも、他の root と同じ探索結果から判定する。
    try:
        roots = _resolve_git_worktree_roots(start_path)
    except ValueError:
        raise ValueError("`{{run-root}}` was not found") from None
    return _require_linked_worktree(*roots)


def resolve_work_root(
    start_path: Path | None = None,
) -> Path:
    """
    `{{work-root}}` を返す。
    agent call path context の構築と root placeholder の解決に使用する。
    start_path が指定されていれば、その探索開始 path を起点とする。
    start_path が省略されていれば、cmoc process の cwd を探索開始 path とする。
    Git repository metadata から、探索開始 path を含む最寄りの worktree を特定する。
    """
    # 他の root と同様に、解決できなかった placeholder を呼び出し元へ伝える。
    try:
        return _resolve_git_worktree_roots(start_path)[0]
    except ValueError:
        raise ValueError("`{{work-root}}` was not found") from None


def resolve_ph_path(
    real_path: Path,
    rpph: RootPathPlaceHolder,
    path_context: AgentCallPathContext | None = None,
) -> Path:
    """
    実パス (`real_path`) を root path place holder 表記に変換する。
    変換先は `rpph` で指定し、マッチしなかった場合は例外を投げる。
    """
    real_path = real_path.resolve()
    root_real_path = resolve_real_path(rpph, path_context)
    try:
        relative_path = real_path.relative_to(root_real_path)
    except ValueError:
        raise ValueError(
            f"real_path is not matched with rpph (real_path={real_path}, rpph={rpph})"
        )
    return Path(rpph.value) / relative_path


def _enumerate_candidates(
    start_path: Path | None,
    default_path: Path,
) -> Generator[Path, None, None]:
    """
    `resolve_***_root` 系関数向けにルートパスプレースホルダと対応する実パスの候補を列挙する。
    """
    # 始点パスを正規化
    if start_path is None:
        start_path = default_path.resolve()
    else:
        start_path = start_path.resolve()
    # start_path 自体がディレクトリなら、まずはそれを返す
    if start_path.is_dir():
        yield start_path
    # 親ディレクトリを子側から順番に返す
    for p in start_path.parents:
        yield p
