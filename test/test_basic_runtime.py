"""Root/worktree と path model の runtime 契約を検証する。

この file は 16,000 文字を超えるが、root placeholder の解決と managed worktree の
操作は同じ Git repository／worktree 境界を共有する。分割すると、Git fixture と
root 不変条件の検証文脈が複数 file に分散するため、一つの runtime 回帰として保つ。

根拠:
- {{work-root}}/reference/src/reference/other/path_model.py
- {{work-root}}/spec/branch_model.md
- {{work-root}}/spec/app_spec/run_isolation.md
"""

import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import reference.other.path_model as reference_path_model
from _git_support import (
    RUN_BRANCH,
    RUN_ID,
    SESSION_BRANCH,
    SESSION_ID,
    init_repo,
    make_repo,
    run_git,
)

import commons.runtime_git as runtime_git
import commons.runtime_paths as runtime_paths
from basic.path_model import (
    AgentCallPathContext,
    RootPathPlaceHolder,
    resolve_ph_path,
    resolve_real_path,
)
from cmoc_runtime import (
    CmocError,
    create_run_worktree,
    pushd,
    remove_worktree,
    repo_root,
    work_root,
)
from commons.runtime_run import (
    expected_run_worktree,
    worktree_for_branch_optional,
    worktrees_for_branches,
)


@pytest.fixture
def _cwd_lock_contention(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """実 RLock の競合を通知し、固定時間の待機なしで排他を検証する。"""
    # 既存の lock をそのまま使い、待つ理由だけを観測する。
    lock = runtime_paths._CMOC_PROCESS_CWD_LOCK
    contended = threading.Event()

    class _ObservedLock:
        def __enter__(self) -> None:
            # 再入は許し、別 thread との競合だけを通知する。
            if not lock.acquire(blocking=False):
                contended.set()
                lock.acquire()

        def __exit__(self, *_args: object) -> None:
            # 次の呼び出しも同じ実 lock を使えるよう、取得と解放を対応させる。
            lock.release()

    monkeypatch.setattr(runtime_paths, "_CMOC_PROCESS_CWD_LOCK", _ObservedLock())
    return contended


def test_path_model_resolves_token_path_inside_repo() -> None:
    """root placeholder path が repo 内の実 path から復元できる。"""
    cmoc_root = resolve_real_path(RootPathPlaceHolder.CMOC)
    token_path = resolve_ph_path(cmoc_root / "src", RootPathPlaceHolder.CMOC)

    assert token_path == Path("{{cmoc-root}}") / "src"


def test_make_repo_ignores_global_git_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """test repository が global Git 設定に依存しないことを検証する。"""
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    template = tmp_path / "git-template"
    template.mkdir()
    (template / ".gitignore").write_text("README.md\nreference/spec.md\n")
    global_ignore = tmp_path / "gitignore"
    global_ignore.write_text("README.md\nreference/spec.md\n")
    global_config = tmp_path / "gitconfig"
    global_config.write_text(
        f"[commit]\n\tgpgsign = true\n[core]\n\thooksPath = {hooks}\n"
        f"\texcludesFile = {global_ignore}\n[init]\n\ttemplateDir = {template}\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))

    root = make_repo(tmp_path)

    # commit 成功で署名・失敗する hook の隔離を、tree で global ignore の隔離を確認する。
    assert run_git(
        root, "ls-tree", "-r", "--name-only", "HEAD"
    ).stdout.splitlines() == [
        "README.md",
        "reference/spec.md",
    ]


@pytest.mark.parametrize("marker_kind", ["file", "directory"])
def test_root_resolution_ignores_dot_git_names_without_repository_metadata(
    cli_repository: Path,
    marker_kind: str,
) -> None:
    """通常の `.git` 名を内側の worktree metadata として扱わない。"""
    # root の導出に履歴は不要だが、偽 marker の外側には実 Git metadata を残す。
    root = cli_repository
    nested = root / "nested"
    nested.mkdir()
    marker = nested / ".git"
    if marker_kind == "file":
        marker.write_text("not git metadata\n")
    else:
        marker.mkdir()

    context = AgentCallPathContext(nested)

    assert context.work_root == root.resolve()
    assert context.repo_root == root.resolve()


def test_agent_call_path_context_resolves_submodule_repository(
    committed_repository: Path,
    tmp_path: Path,
) -> None:
    """submodule の Git metadata から submodule 自身の両 root を解決する。"""
    # clone 元は空 commit の HEAD だけを使い、追跡 file は準備しない。
    source = committed_repository
    # submodule を登録する親には履歴・追跡 file が不要。
    parent = tmp_path / "parent"
    parent.mkdir()
    init_repo(parent)
    submodule = parent / "nested"
    run_git(
        parent,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(source),
        submodule.name,
    )

    context = AgentCallPathContext(submodule)

    assert context.work_root == submodule.resolve()
    assert context.repo_root == submodule.resolve()


def test_agent_call_path_context_resolves_separate_git_directory(
    tmp_path: Path,
) -> None:
    """separate git directory でも worktree path を両 root として解決する。"""
    worktree = tmp_path / "separate-worktree"
    git_directory = tmp_path / "separate-metadata"
    worktree.mkdir()
    run_git(
        worktree,
        "init",
        "--template=/dev/null",
        f"--separate-git-dir={git_directory}",
    )

    context = AgentCallPathContext(worktree)

    assert context.work_root == worktree.resolve()
    assert context.repo_root == worktree.resolve()
    assert expected_run_worktree(worktree, RUN_BRANCH) == (
        worktree / ".cmoc" / "gu" / "worktree" / SESSION_ID / RUN_ID
    )


def test_run_lookup_uses_the_verified_main_with_separate_metadata(
    committed_repository: Path, tmp_path: Path
) -> None:
    """管理先を分離した main と相対参照の linked を、両方の起点から照合する。"""
    # main の一覧表示には作業先ではなく管理先の path が現れる。
    main = committed_repository.rename(tmp_path / "main\nworktree ")
    metadata = tmp_path / "meta"
    run_git(main, "init", "--template=/dev/null", f"--separate-git-dir={metadata}")
    run_git(main, "switch", "-c", SESSION_BRANCH)
    target = expected_run_worktree(main, RUN_BRANCH)
    run_git(
        main,
        "worktree",
        "add",
        "--relative-paths",
        "-b",
        RUN_BRANCH,
        str(target),
        "HEAD",
    )

    for anchor in (main, target):
        assert worktrees_for_branches(anchor, (SESSION_BRANCH, RUN_BRANCH)) == {
            SESSION_BRANCH: main,
            RUN_BRANCH: target,
        }
    assert remove_worktree(main, target).returncode == 0
    assert not target.exists()


def test_agent_call_path_context_ignores_repository_selection_environment(
    cli_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git の repository 選択環境変数で agent call の cwd 起点を上書きしない。"""
    # branch と ignore 規則の異なる二つの repository を用意する。履歴は不要。
    target = cli_repository
    # 空の main repository は metadata ごと独立コピーし、追加の init を省く。
    override = shutil.copytree(target, tmp_path / "override")
    run_git(override, "symbolic-ref", "HEAD", f"refs/heads/{SESSION_BRANCH}")
    local_branch = run_git(target, "branch", "--show-current").stdout.strip()
    (target / ".gitignore").write_text("ignored.txt\n")
    ignored = target / "ignored.txt"
    ignored.touch()
    monkeypatch.setenv("GIT_DIR", str(override / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(override))
    monkeypatch.setenv("GIT_COMMON_DIR", str(override / ".git"))

    context = AgentCallPathContext(target)

    assert context.work_root == target.resolve()
    assert context.repo_root == target.resolve()
    # 一覧の branch やファイルの分類にも、同じ作業先の Git を使う。
    assert worktrees_for_branches(target, (local_branch, SESSION_BRANCH)) == {
        local_branch: target
    }
    assert not runtime_git.classified_file_paths(target, [ignored], {"realization"})
    # 親プロセスの環境は残り、通常の Git は依然として override を参照する。
    assert run_git(target, "branch", "--show-current").stdout.strip() == SESSION_BRANCH


def test_agent_call_path_contexts_are_parallel_and_call_scoped(
    committed_repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """並列 call の root・cwd 隔離と、nested main の run root 拒否を検証する。"""
    # 並列 call と runtime root の検査で、実 Git の履歴・linked metadata を共用する。
    root = committed_repository
    worktrees = [tmp_path / "linked", root / "second-worktree"]
    for index, worktree in enumerate(worktrees):
        run_git(
            root,
            "worktree",
            "add",
            "-b",
            f"parallel-context-{index}",
            str(worktree),
            "HEAD",
        )
    monkeypatch.chdir(root)

    with ThreadPoolExecutor(max_workers=2) as executor:
        contexts = list(executor.map(AgentCallPathContext, worktrees))

    assert Path.cwd() == root
    for context, worktree in zip(contexts, worktrees, strict=True):
        assert context.agent_call_cwd == worktree.resolve()
        assert context.work_root == worktree.resolve()
        assert context.repo_root == root.resolve()
        assert context.root_placeholder_definitions() == {
            "repo-root": root.resolve(),
            "work-root": worktree.resolve(),
        }

    # runtime API でも同じ両 root を区別し、linked worktree を run root として返す。
    linked = worktrees[0]
    monkeypatch.chdir(linked)
    assert repo_root(linked) == root.resolve()
    assert resolve_real_path(RootPathPlaceHolder.RUN) == linked.resolve()
    assert work_root(linked) == linked.resolve()

    # context があればどの root も再探索せず、suffix も同じ作業先から解決する。
    monkeypatch.chdir(root)
    (linked / "alias").symlink_to(root, target_is_directory=True)
    with monkeypatch.context() as probe:
        probe.setattr(
            reference_path_model,
            "_resolve_git_worktree_roots",
            lambda *_args, **_kwargs: pytest.fail("確定済みの root を再探索した"),
        )
        for source, expected in (
            (RootPathPlaceHolder.RUN, linked),
            ("{{run-root}}", linked),
            (Path("{{run-root}}"), linked),
            (Path("{{run-root}}/missing/../result.py"), linked / "result.py"),
            ("{{run-root}}/alias/result.py", root / "result.py"),
            ("{{work-root}}/file", linked / "file"),
            ("{{repo-root}}/file", root / "file"),
        ):
            assert resolve_real_path(source, contexts[0]) == expected.resolve()

    # 内側の main repository に履歴は不要。外側の linked root を誤採用しない。
    nested_main = linked / "repo"
    nested_main.mkdir()
    init_repo(nested_main)
    monkeypatch.chdir(nested_main)

    with pytest.raises(ValueError, match="`{{run-root}}` was not found"):
        resolve_real_path(RootPathPlaceHolder.RUN)


def test_root_resolution_serializes_relative_cwd_and_accepts_missing_anchor(
    cli_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _cwd_lock_contention: threading.Event,
) -> None:
    """relativeな起点の解決をcwd切替と直列化し、未作成の祖先も受理する。"""
    # cwd の混線を検出するための二つの Git root だけを準備する。
    first = cli_repository
    second = shutil.copytree(first, tmp_path / "second")
    original = first.resolve()
    monkeypatch.chdir(original)
    first_ready = threading.Event()
    release_first = threading.Event()
    worker_finished = threading.Event()
    observed: list[Path] = []

    def hold_other_directory() -> None:
        """別threadのpushdがprocess-global cwdを保持する。"""
        with pushd(second):
            first_ready.set()
            release_first.wait(5)

    def resolve_relative_cwd() -> None:
        """相対cwdを解決し、呼び出し結果を記録する。"""
        first_ready.wait(5)
        observed.append(repo_root(Path(".")))
        worker_finished.set()

    holder = threading.Thread(target=hold_other_directory)
    worker = threading.Thread(target=resolve_relative_cwd)
    holder.start()
    assert first_ready.wait(5)
    worker.start()
    try:
        assert _cwd_lock_contention.wait(5)
        assert not worker_finished.is_set()
    finally:
        release_first.set()
        holder.join(5)
        worker.join(5)

    assert observed == [original]
    assert not holder.is_alive()
    assert not worker.is_alive()

    missing_anchor = original / "not-created" / "file.py"
    assert repo_root(missing_anchor) == original
    assert work_root(missing_anchor) == original


def test_pushd_serializes_process_global_cwd_changes(
    tmp_path: Path, _cwd_lock_contention: threading.Event
) -> None:
    """並列する pushd が process-global な cwd を混線させない。"""
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    original = Path.cwd()
    first_ready = threading.Event()
    second_entered = threading.Event()
    release_first = threading.Event()

    def hold_first_directory() -> None:
        """最初のpushdを保持して次のthreadを待たせる。"""
        with pushd(first):
            first_ready.set()
            release_first.wait(5)

    def enter_second_directory() -> None:
        """二つ目のpushdへ入り、lock解放後に進めることを記録する。"""
        first_ready.wait(5)
        with pushd(second):
            assert Path.cwd() == second
            second_entered.set()

    first_thread = threading.Thread(target=hold_first_directory)
    second_thread = threading.Thread(target=enter_second_directory)
    first_thread.start()
    second_thread.start()
    try:
        assert first_ready.wait(5)
        assert _cwd_lock_contention.wait(5)
        assert not second_entered.is_set()
        assert Path.cwd() == first
    finally:
        release_first.set()
        first_thread.join(5)
        second_thread.join(5)

    assert second_entered.is_set()
    assert not first_thread.is_alive()
    assert not second_thread.is_alive()
    assert Path.cwd() == original


def test_run_worktree_operations_reject_path_outside_managed_worktrees(
    cli_repository: Path,
    tmp_path: Path,
) -> None:
    """管理領域外の同じ path を、作成でも削除でも保護する。"""
    # path の拒否に履歴は不要だが、root 解決には実 Git repository を使う。
    root = cli_repository
    target = tmp_path / "unrelated"
    target.mkdir()
    (target / "keep.txt").write_text("keep\n")

    with pytest.raises(CmocError, match="run worktree path"):
        create_run_worktree(root, RUN_BRANCH, target)

    assert (target / "keep.txt").read_text() == "keep\n"

    with pytest.raises(CmocError, match="cmoc 管理外の worktree"):
        remove_worktree(root, target)

    assert (target / "keep.txt").read_text() == "keep\n"


def test_create_run_worktree_rejects_path_not_matching_branch(
    cli_repository: Path,
) -> None:
    """branchと一致しないmanaged pathをrun worktreeとして作成しないことを検証する。"""
    root = cli_repository
    target = root / ".cmoc" / "gu" / "worktree" / SESSION_ID / "other-run"
    target.mkdir(parents=True)
    (target / "keep.txt").write_text("keep\n")

    with pytest.raises(CmocError, match="run worktree path"):
        create_run_worktree(root, RUN_BRANCH, target)

    assert (target / "keep.txt").read_text() == "keep\n"


def test_run_worktree_rejects_noncanonical_branch(
    tmp_path: Path,
) -> None:
    """現行 ID を持たない branch を worktree の保存先へ解決しない。"""
    # 名前の拒否は root 探索より前に行うため、Git repository を準備しない。
    root = tmp_path

    # 全 branch 境界を両 API で検査し、root 探索へ進めば未初期化の root で失敗する。
    for branch in (
        f"cmoc/run/../{RUN_ID}",
        f"cmoc/run/{SESSION_ID}/..",
        f"cmoc/run/2026-09-29_15-04_07_123456789/{RUN_ID}",
        f"cmoc/run/{SESSION_ID}/2026-09-29_15-04_07_123456789",
    ):
        with pytest.raises(CmocError, match="run worktree"):
            expected_run_worktree(root, branch)
        with pytest.raises(CmocError, match="run worktree"):
            create_run_worktree(
                root, branch, root / ".cmoc" / "gu" / "worktree" / SESSION_ID / RUN_ID
            )


def test_run_worktree_lookup_and_removal_reject_symlink_components(
    committed_repository: Path, tmp_path: Path
) -> None:
    """symlink 化された run worktree の照会・削除を拒否し、内容を保護する。"""
    root = committed_repository
    managed = root / ".cmoc" / "gu" / "worktree"
    expected = managed / SESSION_ID / RUN_ID
    run_git(root, "worktree", "add", "-b", RUN_BRANCH, str(expected), "HEAD")
    (expected / "keep.txt").write_text("keep\n")

    # 照会・削除に同じ実 Git 登録を使い、末端・session 親・管理ルートを各々検査する。
    moved = tmp_path / "moved-worktree"
    for symlink_path in (expected, expected.parent, managed):
        symlink_path.rename(moved)
        symlink_path.symlink_to(moved, target_is_directory=True)

        assert worktree_for_branch_optional(root, RUN_BRANCH) is None, symlink_path
        with pytest.raises(CmocError, match="cmoc 管理外の worktree"):
            remove_worktree(root, expected)

        assert symlink_path.is_symlink(), symlink_path
        assert (expected / "keep.txt").read_text() == "keep\n", symlink_path

        # 拒否後の内容を確認してから元へ戻し、次の境界でも同じ登録を使う。
        symlink_path.unlink()
        moved.rename(symlink_path)


@pytest.mark.parametrize(
    "damage", ["duplicate", "same-branch", "unregistered", "foreign"]
)
def test_run_worktree_identity_is_required_for_lookup_and_removal(
    committed_repository: Path, tmp_path: Path, damage: str
) -> None:
    """登録と実体が一致しない run を利用・削除せず、置換先の内容を保つ。"""
    # 正しい run branch の登録は残し、実パスの重複や管理先の差し替えを作る。
    root = committed_repository
    target = expected_run_worktree(root, RUN_BRANCH)
    run_git(root, "worktree", "add", "-b", RUN_BRANCH, str(target), "HEAD")
    if damage == "duplicate":
        sibling = tmp_path / "other"
        run_git(root, "worktree", "add", "--detach", str(sibling), "HEAD")
        sibling.rename(tmp_path / "moved")
        sibling.symlink_to(target, target_is_directory=True)
    elif damage == "same-branch":
        run_git(root, "worktree", "add", "--force", str(tmp_path / "other"), RUN_BRANCH)
    elif damage == "unregistered":
        # 登録先の下にあるだけのディレクトリにも、同じ戻り先を書ける。
        copy = root / ".git/worktrees" / RUN_ID / "copy"
        copy.mkdir()
        (copy / "gitdir").write_text(f"{target / '.git'}\n")
        (target / ".git").write_text(f"gitdir: {copy}\n")
    else:
        # 同じ branch 名でも、別 repository の有効な linked worktree は使えない。
        target.rename(tmp_path / "moved")
        other = shutil.copytree(
            root,
            tmp_path / "foreign",
            ignore=shutil.ignore_patterns(".cmoc", "worktrees"),
        )
        run_git(other, "worktree", "add", str(target), RUN_BRANCH)

    # allow_missing は実在する作業先の照合を緩めない。
    (target / "keep.txt").write_text("keep\n")
    for allow_missing in (False, True):
        assert (
            worktree_for_branch_optional(root, RUN_BRANCH, allow_missing=allow_missing)
            is None
        )
    with pytest.raises(CmocError, match="cmoc 管理外の worktree"):
        remove_worktree(root, target)
    assert (target / "keep.txt").read_text() == "keep\n"


def test_run_creation_rejects_a_missing_but_registered_target(
    committed_repository: Path, tmp_path: Path
) -> None:
    """ディレクトリだけを移した登録先に新しい branch を作らない。"""
    # branch 名も実体も未使用で、登録先の実パスだけが衝突する。
    root = committed_repository
    target = expected_run_worktree(root, RUN_BRANCH)
    run_git(root, "worktree", "add", "--detach", str(target), "HEAD")
    target.rename(tmp_path / "moved")
    before = runtime_git.registered_worktrees(root)
    with pytest.raises(CmocError, match="cmoc 管理外の worktree"):
        create_run_worktree(root, RUN_BRANCH, target)
    assert not target.exists()
    assert not runtime_git.branch_exists(root, RUN_BRANCH)
    assert runtime_git.registered_worktrees(root) == before


def test_worktree_lookup_rejects_invalid_registered_paths(
    committed_repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """照会内で配置を再利用し、次回は stale な登録先と置換した内容を保護する。"""
    # 両 branch の検査で repository と空 commit を共用し、登録先は別々に保つ。
    root = committed_repository
    target = root / ".cmoc" / "gu" / "worktree" / SESSION_ID / RUN_ID
    run_git(
        root,
        "worktree",
        "add",
        "-b",
        RUN_BRANCH,
        str(target),
        "HEAD",
    )
    # CR や末尾空白を含む実パスも、登録単位で取得できることを確認する。
    session_worktree = tmp_path / "session\rworktree "
    run_git(
        root, "worktree", "add", "-b", SESSION_BRANCH, str(session_worktree), "HEAD"
    )

    queries: list[tuple[str, ...]] = []
    root_queries: list[Path] = []
    original_run = runtime_git.subprocess.run

    def record_query(argv, *args, **kwargs):
        if argv[0] == "git":
            queries.append(tuple(argv[1:]))
            if "--show-toplevel" in argv:
                root_queries.append(kwargs["cwd"])
        return original_run(argv, *args, **kwargs)

    monkeypatch.setattr(runtime_git.subprocess, "run", record_query)
    # main/linked の両起点で、同じ root・common dir を branch ごとに取り直さない。
    for anchor in (root, session_worktree):
        queries.clear()
        root_queries.clear()
        assert worktrees_for_branches(anchor, (RUN_BRANCH, SESSION_BRANCH)) == {
            RUN_BRANCH: target,
            SESSION_BRANCH: session_worktree,
        }
        # 起点に加え、異なる作業先だけを各 1 回検証する。
        assert set(root_queries) == {anchor, target, session_worktree}
        assert len(root_queries) == len(set(root_queries))
        assert (
            queries.count(("rev-parse", "--path-format=absolute", "--git-common-dir"))
            <= 1
        ), queries
        assert queries.count(("worktree", "list", "--porcelain", "-z")) == 1, queries

    target.rename(tmp_path / "moved-worktree")
    assert worktree_for_branch_optional(root, RUN_BRANCH) is None
    target.mkdir(parents=True)

    assert worktree_for_branch_optional(root, RUN_BRANCH) is None

    (target / "keep.txt").write_text("keep\n")
    with pytest.raises(CmocError, match="cmoc 管理外の worktree"):
        remove_worktree(root, target)

    assert (target / "keep.txt").read_text() == "keep\n"

    # session は管理領域外の linked worktree で、同じ stale 判定を検証する。
    target = session_worktree
    target.rename(tmp_path / "moved-session-worktree")

    # Git 登録は不変なので、欠損・file・directory 置換に同じ準備を使う。
    assert worktree_for_branch_optional(root, SESSION_BRANCH) is None

    target.write_text("not a worktree\n")
    assert worktree_for_branch_optional(root, SESSION_BRANCH) is None

    target.unlink()
    target.mkdir()

    assert worktree_for_branch_optional(root, SESSION_BRANCH) is None


def test_create_run_worktree_rejects_symlink_components(
    cli_repository: Path, tmp_path: Path
) -> None:
    """symlink componentを経由したrun worktree作成を拒否することを検証する。"""
    root = cli_repository
    managed = root / ".cmoc" / "gu" / "worktree"
    external = tmp_path / "external"
    external.mkdir()

    target = managed / SESSION_ID / RUN_ID
    target.parent.mkdir(parents=True)
    # 拒否で Git は変わらないため、内側から空の親を置き換えて準備を共用する。
    for symlink_path, destination in (
        (target, external / SESSION_ID / RUN_ID),
        (target.parent, external / SESSION_ID),
        (managed, external),
    ):
        if symlink_path.exists():
            symlink_path.rmdir()
        symlink_path.symlink_to(destination, target_is_directory=True)

        with pytest.raises(CmocError, match="run worktree path"):
            create_run_worktree(root, RUN_BRANCH, target)

        assert symlink_path.is_symlink(), symlink_path
        assert not (external / SESSION_ID / RUN_ID).exists(), symlink_path
        symlink_path.unlink()


def test_run_worktree_operations_reject_unregistered_managed_path(
    cli_repository: Path,
) -> None:
    """Git 未登録の同じ managed path を、作成でも削除でも保護する。"""
    root = cli_repository
    target = root / ".cmoc" / "gu" / "worktree" / SESSION_ID / RUN_ID
    target.mkdir(parents=True)
    (target / "keep.txt").write_text("keep\n")

    with pytest.raises(CmocError, match="run worktree path"):
        create_run_worktree(root, RUN_BRANCH, target)

    assert (target / "keep.txt").read_text() == "keep\n"

    with pytest.raises(CmocError, match="cmoc 管理外の worktree"):
        remove_worktree(root, target)

    assert (target / "keep.txt").read_text() == "keep\n"


def test_remove_worktree_rejects_non_run_branch_at_managed_path(
    committed_repository: Path,
) -> None:
    """管理領域内でもrun branchと対応しないworktreeを削除しない。"""
    root = committed_repository
    target = root / ".cmoc" / "gu" / "worktree" / SESSION_ID / RUN_ID
    run_git(root, "worktree", "add", "-b", "ordinary", str(target), "HEAD")

    # repository と linked metadata は tmp_path 内で完結し、Git による後処理は不要。
    with pytest.raises(CmocError, match="cmoc 管理外の worktree"):
        remove_worktree(root, target)
    assert target.exists()


def test_remove_worktree_rejects_noncanonical_run_ids(
    committed_repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧 ID は登録済みでも拒否し、不要な worktree 一覧取得を行わない。"""
    root = committed_repository
    old_id = "2026-09-29_15-04_07_123456789"
    target = root / ".cmoc/gu/worktree" / old_id / old_id
    run_git(root, "worktree", "add", "-b", f"cmoc/run/{old_id}/{old_id}", str(target))

    # 実登録と拒否後の保存を検査しつつ、ID だけで拒否できる候補の Git 起動を数える。
    git_queries = []
    original_run_git = runtime_git.run_git

    def record_query(args, repository, **kwargs):
        git_queries.append(args)
        return original_run_git(args, repository, **kwargs)

    monkeypatch.setattr(runtime_git, "run_git", record_query)
    with pytest.raises(CmocError, match="cmoc 管理外の worktree"):
        remove_worktree(root, target)
    assert target.is_dir()
    assert not any(args[:2] == ["worktree", "list"] for args in git_queries), (
        git_queries
    )
