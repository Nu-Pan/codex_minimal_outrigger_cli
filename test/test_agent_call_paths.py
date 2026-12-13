"""実 Git の作業先と reference が構築する cwd・完成 prompt の整合性を検証する。"""

import json
import os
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
        resumed = builder(resume=TuiResumeTarget("saved-session", run))
        assert resumed.agent_call_cwd == run
        assert resumed.prompt is None
    assert Path.cwd() == nested

    # process cwd が別の場所でも、指定された作業先を最後まで保つ。
    monkeypatch.chdir(tmp_path)
    before, after = "1" * 40, "2" * 40
    for request in (
        build_decision_format_request(run),
        build_decision_apply_spec_request(before, after, run),
        build_decision_apply_realization_request(before, after, run),
        build_realization_refactor_request(run / "README.md", run),
        build_feedback_issue_normalization_request("{}", "[]", run),
        build_feedback_issue_remediation_request("{}", run),
        build_run_join_conflict_resolution_request(before, after, run),
        build_session_join_conflict_resolution_request(before, after, run),
    ):
        _assert_request(request, run, main)


def test_external_linked_worktree_needs_verifiable_main(
    committed_repository: Path, tmp_path: Path
) -> None:
    """外部の linked から separate git directory だけでは main を推測しない。"""
    main = committed_repository
    _separate_metadata(main, tmp_path / "meta")
    external = tmp_path / "external"
    run_git(main, "worktree", "add", "--detach", str(external), "HEAD")
    with pytest.raises(ValueError):
        build_decision_format_request(external)

    # Git に対応する作業先を登録すれば、祖先にない main も検証できる。
    run_git(main, "config", "core.worktree", str(main))
    _assert_request(build_decision_format_request(external), external, main)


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
        build_decision_format_request(run)

    # Git に main を明示すると、storage は作業先ではなくなる。
    run_git(main, "config", "core.worktree", str(main))
    _assert_request(build_decision_format_request(run), run, main)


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
        build_decision_format_request(inner)


@pytest.mark.parametrize(
    "failure",
    ["discovery", "incomplete", "list", "truncated", "wrong-main", "unregistered"],
)
def test_git_failure_never_retargets_a_request(
    committed_repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """内側で Git が失敗した場合や一覧が不正な場合、別の作業先で続行しない。"""
    run = _add_run(committed_repository)
    other = tmp_path / "other"
    if failure == "wrong-main":
        other.mkdir()
        init_repo(other)
    original_run = subprocess.run

    def git_response(argv, **kwargs):
        result = original_run(argv, **kwargs)
        if kwargs.get("cwd") == run and "rev-parse" in argv:
            if failure == "discovery":
                result.returncode = 128
            elif failure == "incomplete":
                result.stdout = os.fsencode(run) + b"\n"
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
                    os.fsencode(run), os.fsencode(other)
                )
        return result

    monkeypatch.setattr(subprocess, "run", git_response)
    monkeypatch.chdir(run)
    with pytest.raises(ValueError):
        build_decision_format_request(run)
    with pytest.raises(ValueError):
        build_tui_request("調査する")


def test_prompt_paths_round_trip_through_git_and_markdown(
    committed_repository: Path,
) -> None:
    """改行・区切り文字・末尾空白を値の一部として完成 prompt から復元できる。"""
    main = committed_repository.rename(committed_repository.with_name("main\u2028名"))
    run = main / "linked\n\rdir "
    run_git(main, "worktree", "add", "--detach", str(run), "HEAD")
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
