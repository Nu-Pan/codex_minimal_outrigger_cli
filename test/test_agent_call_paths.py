"""実 Git の作業先と reference が構築する cwd・完成 prompt の整合性を検証する。"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from _git_support import RUN_ID, SESSION_ID, init_repo, run_git
from reference.other.path_model import (
    AgentCallPathContext,
    RootPathPlaceHolder,
    resolve_ph_path,
    resolve_real_path,
    resolve_repo_root,
    resolve_run_root,
    resolve_work_root,
)
from reference.request_builder.basic import AgentCallParameter, TuiResumeTarget
from reference.request_builder.common.primary_report_review import (
    build_primary_report_review_request,
)
from reference.request_builder.decision.apply.launch_exec import (
    build_decision_apply_realization_request,
    build_decision_apply_spec_request,
)
from reference.request_builder.decision.format import build_decision_format_request
from reference.request_builder.decision.plan.launch_tui import (
    build_decision_plan_request,
)
from reference.request_builder.feedback.report.normalize_issue import (
    build_feedback_issue_normalization_request,
)
from reference.request_builder.feedback.report.remediate_issue import (
    build_feedback_issue_remediation_request,
)
from reference.request_builder.realization.refactor.file_review_and_fix import (
    build_realization_refactor_request,
)
from reference.request_builder.run.join.conflict_resolution import (
    build_run_join_conflict_resolution_request,
)
from reference.request_builder.session.join.conflict_resolution import (
    build_session_join_conflict_resolution_request,
)
from reference.request_builder.tui.launch_tui import build_tui_request


def _add_run(main: Path) -> Path:
    """cmoc が使う main 配下の配置に linked worktree を作る。"""
    run = main / ".cmoc/gu/worktree" / SESSION_ID / RUN_ID
    run_git(main, "worktree", "add", "--detach", str(run), "HEAD")
    return run


def _separate_metadata(main: Path, metadata: Path) -> None:
    """既存の履歴を使い、管理先だけを分離する。"""
    run_git(main, "init", "--template=/dev/null", f"--separate-git-dir={metadata}")


def _assert_request(request: AgentCallParameter, work: Path, main: Path) -> None:
    """実際に渡す cwd と末尾の両定義を行単位で照合する。"""
    assert request.agent_call_cwd == work
    assert request.prompt is not None
    section = request.prompt.rsplit("# place holder definition\n", 1)[1]
    assert f"- {{{{repo-root}}}} = {main}" in section.splitlines()
    assert f"- {{{{work-root}}}} = {work}" in section.splitlines()


@pytest.mark.parametrize("layout", ["normal", "submodule", "separate"])
def test_requests_use_verified_main_and_linked_roots(
    committed_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    layout: str,
) -> None:
    """main の管理先が作業先と違っても、各 call の cwd と両 root を混同しない。"""
    # submodule の外側にも実 repository を置き、親への誤った切替を検出する。
    main = committed_repository
    if layout == "submodule":
        parent = tmp_path / "parent"
        parent.mkdir()
        init_repo(parent)
        main = parent / "child"
        run_git(
            parent,
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            str(committed_repository),
            main.name,
        )
    elif layout == "separate":
        _separate_metadata(main, tmp_path / "meta")
    run = _add_run(main)
    nested = run / "src"
    nested.mkdir()

    # 初回は main、再開は保存済み cwd を使う。再開時は prompt を組み立てない。
    monkeypatch.chdir(nested)
    assert resolve_work_root() == run
    assert resolve_repo_root() == main
    assert resolve_run_root() == run
    with pytest.raises(ValueError, match="run-root"):
        resolve_run_root(main)
    for builder in (build_tui_request, build_decision_plan_request):
        _assert_request(builder("調査する"), main, main)
        for saved in (run, nested):
            resumed = builder(resume=TuiResumeTarget("saved-session", saved))
            assert resumed.agent_call_cwd == saved
            assert resumed.prompt is None
    assert Path.cwd() == nested

    # process cwd が別の場所でも、指定された作業先を最後まで保つ。
    monkeypatch.chdir(tmp_path)
    before, after = "1" * 40, "2" * 40
    for request in (
        build_decision_format_request(main, command="plan"),
        build_primary_report_review_request(main / "report.md", main),
        build_session_join_conflict_resolution_request(before, after, main),
    ):
        _assert_request(request, main, main)
    for request in (
        build_decision_format_request(run, command="apply"),
        build_decision_apply_spec_request(before, after, run),
        build_decision_apply_realization_request(before, after, run),
        build_realization_refactor_request(run / "README.md", run),
        build_feedback_issue_normalization_request("{}", "[]", run),
        build_feedback_issue_remediation_request("{}", run),
        build_run_join_conflict_resolution_request(before, after, run),
        build_session_join_conflict_resolution_request(before, after, run),
    ):
        _assert_request(request, run, main)


def test_builders_require_the_selected_worktree_root(
    committed_repository: Path,
) -> None:
    """run、main、どちらにも置ける session の各条件を、実際の builder で区別する。"""
    main = committed_repository
    run = _add_run(main)
    nested = run / "src"
    nested.mkdir()

    for build in (
        lambda cwd: build_decision_format_request(cwd, command="apply"),
        lambda cwd: build_decision_apply_spec_request("a", "b", cwd),
        lambda cwd: build_decision_apply_realization_request("a", "b", cwd),
        lambda cwd: build_realization_refactor_request(cwd / "file", cwd),
        lambda cwd: build_feedback_issue_normalization_request("{}", "[]", cwd),
        lambda cwd: build_feedback_issue_remediation_request("{}", cwd),
        lambda cwd: build_run_join_conflict_resolution_request("a", "b", cwd),
    ):
        with pytest.raises(ValueError, match="linked worktree root"):
            build(main)
        with pytest.raises(ValueError, match="worktree root"):
            build(nested)
    with pytest.raises(ValueError, match="main worktree root"):
        build_decision_format_request(run, command="plan")
    with pytest.raises(ValueError, match="main worktree root"):
        build_primary_report_review_request(main / "report.md", run)
    with pytest.raises(ValueError, match="worktree root"):
        build_session_join_conflict_resolution_request("a", "b", nested)


@pytest.mark.parametrize("damage", ["missing", "truncated", "main", "redirected"])
def test_run_never_falls_back_to_a_different_worktree(
    committed_repository: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    """親や別の run が有効でも、指定された run で検証できなければ prompt を作らない。"""
    main = committed_repository
    run = _add_run(main)
    marker = run / ".git"
    if damage == "missing":
        marker.rename(run / "saved")
    elif damage == "truncated":
        marker.write_bytes(b"gitdi")
    elif damage == "main":
        marker.write_text(f"gitdir: {main / '.git'}\n")
    else:
        sibling = run.with_name("other")
        run_git(main, "worktree", "add", "--detach", str(sibling), "HEAD")
        # 登録も移動して転送先を一意に保ち、指定した作業先の転送だけを検査する。
        run_git(main, "worktree", "move", str(run), str(run.with_name("saved")))
        run.symlink_to(sibling, target_is_directory=True)
        assert resolve_work_root(run) == sibling

    monkeypatch.setattr(
        "reference.request_builder.decision.apply.launch_exec.build_complete_prompt",
        lambda **_kwargs: pytest.fail("作業先を検証する前に prompt を構築した"),
    )
    with pytest.raises(ValueError) as error:
        build_decision_apply_spec_request("a", "b", run)
    assert str(run) in str(error.value)


@pytest.mark.parametrize("separate", [False, True])
def test_linked_worktree_pointing_to_common_dir_cannot_become_main(
    committed_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    separate: bool,
) -> None:
    """run が共通管理先を直接指しても、初回・再開・作業先指定の全経路で拒否する。"""
    main = committed_repository
    common = main / ".git"
    if separate:
        common = tmp_path / "meta"
        _separate_metadata(main, common)
    run = _add_run(main)
    (run / ".git").write_text(f"gitdir: {common}\n")
    nested = run / "src"
    nested.mkdir()
    monkeypatch.chdir(nested)

    for resolve in (resolve_work_root, resolve_repo_root, resolve_run_root):
        with pytest.raises(ValueError):
            resolve()
    for builder in (build_tui_request, build_decision_plan_request):
        with pytest.raises(ValueError):
            builder("調査する")
        with pytest.raises(ValueError):
            builder(resume=TuiResumeTarget("saved-session", nested))
    with pytest.raises(ValueError):
        build_decision_format_request(run, command="plan")
    with pytest.raises(ValueError):
        build_primary_report_review_request(main / "report.md", run)
    with pytest.raises(ValueError):
        build_session_join_conflict_resolution_request("a", "b", run)


@pytest.mark.parametrize("layout", ["gitfile", "symlink", "separate"])
def test_unregistered_worktree_cannot_claim_the_main_git_dir(
    committed_repository: Path, tmp_path: Path, layout: str
) -> None:
    """linked の登録がなくても、別の場所から main の管理先を流用できない。"""
    main = committed_repository
    common = main / ".git"
    if layout == "separate":
        common = tmp_path / "meta"
        _separate_metadata(main, common)
    other = main / "other"
    other.mkdir()
    if layout == "symlink":
        (other / ".git").symlink_to(common, target_is_directory=True)
    else:
        (other / ".git").write_text(f"gitdir: {common}\n")
    run = _add_run(other)
    with pytest.raises(ValueError):
        AgentCallPathContext(other)
    with pytest.raises(ValueError):
        AgentCallPathContext(run)


@pytest.mark.parametrize(
    "damage",
    [
        "sibling",
        "unregistered-dir",
        "missing-backlink",
        "marker-link",
        "backlink-link",
    ],
)
def test_linked_metadata_must_map_uniquely_in_both_directions(
    committed_repository: Path, damage: str
) -> None:
    """一覧に run が残っていても、他の index や曖昧な登録を採用しない。"""
    main = committed_repository
    run = _add_run(main)
    marker = run / ".git"
    registrations = main / ".git/worktrees"
    backlink = registrations / run.name / "gitdir"
    if damage == "sibling":
        sibling = run.with_name("other")
        run_git(main, "worktree", "add", "--detach", str(sibling), "HEAD")
        marker.write_bytes((sibling / ".git").read_bytes())
    elif damage == "unregistered-dir":
        # 正しい登録を残し、同じ common dir と作業先を指す登録外のコピーに差し替える。
        copy = shutil.copytree(backlink.parent, main / ".git/other/copy")
        marker.write_text(f"gitdir: {copy}\n")
    elif damage == "missing-backlink":
        backlink.rename(backlink.with_name("saved"))
    else:
        path = marker if damage == "marker-link" else backlink
        saved = path.rename(path.with_name("saved"))
        path.symlink_to(saved)

    with pytest.raises(ValueError):
        AgentCallPathContext(run)
    with pytest.raises(ValueError):
        build_decision_format_request(run, command="apply")
    with pytest.raises(ValueError, match="run-root"):
        resolve_run_root(run)


@pytest.mark.parametrize("target", ["main", "separate-main", "run"])
@pytest.mark.parametrize("spelling", ["exact", "dot", "parent", "symlink"])
def test_registration_conflicts_use_the_resolved_worktree_path(
    committed_repository: Path, tmp_path: Path, target: str, spelling: str
) -> None:
    """同じ作業先に到達する別登録は、一覧の path 表記が異なっても競合する。"""
    main = committed_repository
    common = main / ".git"
    if target == "separate-main":
        common = tmp_path / "meta"
        _separate_metadata(main, common)
    run = _add_run(main)
    sibling = run.with_name("other")
    run_git(main, "worktree", "add", "--detach", str(sibling), "HEAD")
    root = run if target == "run" else main
    if spelling == "symlink":
        # 登録を残したまま別の作業先へ転送すると、転送先の登録が重複する。
        sibling.rename(sibling.with_name("saved"))
        sibling.symlink_to(root, target_is_directory=True)
        with pytest.raises(ValueError, match="work-root"):
            resolve_work_root(sibling)
    else:
        alias = {
            "exact": str(root),
            "dot": f"{root}/.",
            "parent": f"{root}/../{root.name}",
        }
        backlink = common / "worktrees" / sibling.name / "gitdir"
        backlink.write_text(f"{alias[spelling]}/.git\n")

    with pytest.raises(ValueError):
        AgentCallPathContext(run)
    with pytest.raises(ValueError):
        build_decision_format_request(run, command="apply")
    with pytest.raises(ValueError, match="run-root"):
        resolve_run_root(run)
    if root == main:
        with pytest.raises(ValueError):
            AgentCallPathContext(main)


def test_unrelated_stale_registration_does_not_block_valid_worktrees(
    committed_repository: Path, tmp_path: Path
) -> None:
    """選択していない worktree の登録先が消えても、main と run は検証できる。"""
    main = committed_repository
    run = _add_run(main)
    sibling = tmp_path / "other"
    run_git(main, "worktree", "add", "--detach", str(sibling), "HEAD")
    sibling.rename(tmp_path / "moved")
    # 使用する run は正規化すれば登録が 1 件だけある。
    backlink = main / ".git/worktrees" / run.name / "gitdir"
    backlink.write_text(f"{run}/../{run.name}/.git\n")

    _assert_request(build_decision_format_request(main, command="plan"), main, main)
    _assert_request(build_decision_format_request(run, command="apply"), run, main)


def test_refactor_uses_only_paths_resolved_inside_the_run(
    committed_repository: Path,
) -> None:
    """絶対 path・placeholder・親参照・symlink を解決した結果で同じ境界を検査する。"""
    main = committed_repository
    run = _add_run(main)
    (run / "outside").symlink_to(main, target_is_directory=True)
    (run / "inside").symlink_to(run / "file")
    context = AgentCallPathContext(run)
    for path in (
        main / "file",
        Path("{{repo-root}}/file"),
        Path("{{work-root}}") / os.path.relpath(main / "file", run),
        run / "outside/file",
    ):
        assert resolve_real_path(path, context) == main / "file"
        with pytest.raises(ValueError, match="target_path"):
            build_realization_refactor_request(path, run)
    with pytest.raises(ValueError, match="target_path"):
        build_realization_refactor_request(run, run)

    for path in (Path("{{run-root}}/file"), Path("{{work-root}}/inside")):
        request = build_realization_refactor_request(path, run)
        _assert_request(request, run, main)
        assert f"- {{{{target-path}}}} = {run / 'file'}" in request.prompt.splitlines()


def test_external_linked_worktree_needs_verifiable_main(
    committed_repository: Path, tmp_path: Path
) -> None:
    """外部の linked から separate git directory だけでは main を推測しない。"""
    main = committed_repository
    _separate_metadata(main, tmp_path / "meta")
    external = tmp_path / "external"
    run_git(main, "worktree", "add", "--detach", str(external), "HEAD")
    with pytest.raises(ValueError):
        build_decision_format_request(external, command="apply")

    # Git に対応する作業先を登録すれば、祖先にない main も検証できる。
    run_git(main, "config", "core.worktree", str(main))
    _assert_request(
        build_decision_format_request(external, command="apply"), external, main
    )


def test_ambiguous_main_worktrees_require_a_unique_mapping(
    committed_repository: Path, tmp_path: Path
) -> None:
    """分離先が .git という名前でも、その親を無条件に main と決めない。"""
    main = committed_repository
    storage = tmp_path / "storage"
    storage.mkdir()
    _separate_metadata(main, storage / ".git")
    run = _add_run(main)
    with pytest.raises(ValueError):
        build_decision_format_request(main, command="plan")
    with pytest.raises(ValueError):
        build_decision_format_request(run, command="apply")

    # Git に main を明示すると、storage は作業先ではなくなる。
    run_git(main, "config", "core.worktree", str(main))
    _assert_request(build_decision_format_request(main, command="plan"), main, main)
    _assert_request(build_decision_format_request(run, command="apply"), run, main)


def test_run_placeholder_uses_only_the_nearest_worktree(
    committed_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """通常ファイルと入れ子の main を区別し、正逆変換は確定済みの両 root を使う。"""
    run = _add_run(committed_repository)
    inside = run / "inside"
    inside.mkdir()
    (inside / ".git").write_text("not git metadata\n")
    linked = AgentCallPathContext(inside)
    assert resolve_run_root(inside) == run

    # 内側に独立した main があれば、その外側の linked は対象外。
    inner = run / "inner"
    inner.mkdir()
    init_repo(inner)
    main = AgentCallPathContext(inner)
    with pytest.raises(ValueError, match="run-root"):
        resolve_run_root(inner)

    # 構築後に cwd や marker が変わっても再探索しない。
    monkeypatch.chdir(committed_repository)
    (inside / ".git").write_text("gitdir: missing\n")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("Git 再探索"))
    ph = RootPathPlaceHolder.RUN
    assert resolve_real_path(ph, linked) == run
    assert resolve_real_path("{{run-root}}/inside", linked) == inside
    assert resolve_ph_path(inside, ph, linked) == Path("{{run-root}}/inside")
    with pytest.raises(ValueError, match="run-root"):
        resolve_real_path("{{run-root}}/inner", main)
    with pytest.raises(ValueError, match="run-root"):
        resolve_ph_path(inner, ph, main)


@pytest.mark.parametrize("marker", ["gitfile", "gitdir"])
def test_broken_metadata_never_selects_outer_repository(
    cli_repository: Path, marker: str
) -> None:
    """壊れた Git の参照先や管理先を飛ばして親を採用しない。"""
    inner = cli_repository / "inner"
    inner.mkdir()
    if marker == "gitfile":
        (inner / ".git").write_text("gitdir: missing\n")
    else:
        init_repo(inner)
        (inner / ".git/HEAD").write_text("invalid HEAD\n")
    with pytest.raises(ValueError):
        build_decision_format_request(inner, command="plan")


@pytest.mark.parametrize("kind", ["main", "linked"])
@pytest.mark.parametrize(
    "failure",
    [
        "discovery",
        "incomplete",
        "list",
        "truncated",
        "wrong-main",
        "unregistered",
        "missing-head",
        "empty-head",
        "prunable",
    ],
)
def test_git_failure_never_retargets_a_request(
    committed_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    failure: str,
) -> None:
    """どちらの起点でも Git が失敗した場合や一覧が不正な場合は続行しない。"""
    work = _add_run(committed_repository) if kind == "linked" else committed_repository
    other = tmp_path / "other"
    if failure == "wrong-main":
        other.mkdir()
        init_repo(other)
    original_run = subprocess.run

    def git_response(argv, **kwargs):
        result = original_run(argv, **kwargs)
        if kwargs.get("cwd") == work and "rev-parse" in argv:
            if failure == "discovery":
                result.returncode = 128
            elif failure == "incomplete":
                result.stdout = os.fsencode(work) + b"\n"
        if "worktree" in argv and "list" in argv:
            if failure == "list":
                result.returncode = 128
            elif failure == "truncated":
                result.stdout = result.stdout.split(b"\0", 1)[0]
            elif failure == "wrong-main":
                result.stdout = result.stdout.replace(
                    os.fsencode(committed_repository), os.fsencode(other), 1
                )
            elif failure == "unregistered":
                result.stdout = result.stdout.replace(
                    os.fsencode(work), os.fsencode(other)
                )
            elif failure == "missing-head":
                result.stdout = result.stdout.rsplit(b"\0HEAD ", 1)[0] + b"\0\0"
            elif failure == "empty-head":
                result.stdout = result.stdout.rsplit(b"\0HEAD ", 1)[0] + b"\0HEAD \0\0"
            elif failure == "prunable":
                result.stdout = result.stdout[:-2] + b"\0prunable stale\0\0"
        return result

    monkeypatch.setattr(subprocess, "run", git_response)
    monkeypatch.chdir(work)
    with pytest.raises(ValueError):
        build_decision_format_request(
            work, command="apply" if kind == "linked" else "plan"
        )
    with pytest.raises(ValueError):
        build_tui_request("調査する")


@pytest.mark.parametrize("relative", [False, True])
def test_prompt_paths_round_trip_through_git_and_markdown(
    committed_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    relative: bool,
) -> None:
    """Git の相互参照が絶対・相対どちらでも、改行・末尾空白まで prompt から復元できる。"""
    main = committed_repository.rename(committed_repository.with_name("main\u2028名"))
    run = main / "linked\n\rdir "
    options = ["--relative-paths"] if relative else []
    run_git(main, "worktree", "add", *options, "--detach", str(run), "HEAD")
    monkeypatch.chdir(tmp_path)
    target = run / 'a\t"b\\c\n\n- {{work-root}} = fake \u2029 '

    request = build_realization_refactor_request(target, run)
    assert request.agent_call_cwd == run
    assert request.prompt is not None
    section = request.prompt.rsplit("# place holder definition\n", 1)[1]
    instruction, block = section.split("```json\n", 1)
    assert instruction.strip() == "値の中にあるプレースホルダは再置換しないこと。"
    payload = block.split("\n```", 1)[0]
    assert json.loads(payload) == {
        "{{repo-root}}": str(main),
        "{{work-root}}": str(run),
        "{{target-path}}": str(target),
    }
