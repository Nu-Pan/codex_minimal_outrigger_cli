"""共通 fixture で CLI repository と外部副作用を隔離する。"""

import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.request
from functools import partial
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from _codex_support import assert_no_permission_overrides, setup_codex_home
from _command_support import write_python_executable
from _git_support import SESSION_BRANCH, SESSION_ID, current_branch, init_repo, run_git
from reference.mcp.editor_input_handoff.body import EditorInputHandoffSource

import commons.prompt_editor_input as prompt_editor_input_module
import commons.runtime_cli as runtime_cli
import commons.runtime_codex_exec as runtime_codex_exec
import commons.runtime_codex_update as codex_update
import commons.runtime_doctor as runtime_doctor
import commons.runtime_editor_input_handoff_protocol as handoff_protocol
import commons.runtime_feedback as runtime_feedback
import commons.runtime_feedback_run_state as feedback_run_state
import commons.runtime_feedback_state as feedback_state
import commons.runtime_feedback_store as feedback_store
import commons.runtime_logging as runtime_logging
import commons.runtime_primary_report_review as report_review
import commons.runtime_run_lifecycle as run_lifecycle
import commons.runtime_windows_toast as runtime_windows_toast
import sub_commands.feedback.remediation as remediation_module
from commons.runtime_config import write_config
from commons.runtime_doctor import _check_common_environment
from commons.runtime_editor_input_handoff_protocol import EDITOR_INPUT_SOURCE_ENV
from commons.runtime_refactor import sync_refactor_state, write_refactor_state
from commons.runtime_state import SessionPart, SessionState, state_path, write_state
from config.cmoc_config import CmocConfig


@pytest.fixture
def recursive_json_decoder(monkeypatch):
    """深い JSON の解析で Python の再帰上限を使う標準デコーダーを選ぶ。"""
    # 3.14 の C デコーダーは利用可能なスタック量によって同じ深さでも成否が変わる。
    # オプション付きの loads と、既定のデコーダーを再利用する loads の両方に適用する。
    monkeypatch.setattr(json.scanner, "make_scanner", json.scanner.py_make_scanner)
    monkeypatch.setattr(json, "_default_decoder", json.JSONDecoder())


@pytest.fixture(scope="session")
def _empty_repository_seed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """履歴不要な test に複製する空の Git repository を一度だけ初期化する。"""
    root = tmp_path_factory.mktemp("empty-repository-seed")
    init_repo(root)
    return root


@pytest.fixture
def cli_repository(tmp_path: Path, _empty_repository_seed: Path) -> Path:
    """履歴を参照しない CLI lifecycle test に実 Git root を用意する。"""
    # Git の初期化だけを共有し、設定・index・refs は各 test 内に独立して複製する。
    return shutil.copytree(_empty_repository_seed, tmp_path / "repo")


@pytest.fixture(scope="session")
def _committed_repository_seed(
    tmp_path_factory: pytest.TempPathFactory, _empty_repository_seed: Path
) -> Path:
    """HEAD だけが必要な test に複製する初期履歴を一度だけ作る。"""
    # 修復や linked metadata の作成は各ケースで行い、準備用の init・commit を共有する。
    root = shutil.copytree(
        _empty_repository_seed,
        tmp_path_factory.mktemp("committed-repository-seed") / "repo",
    )
    run_git(root, "commit", "--allow-empty", "-m", "initial")
    return root


@pytest.fixture
def committed_repository(tmp_path: Path, _committed_repository_seed: Path) -> Path:
    """独立した index・refs・設定を持つ実 repository を各 test 内に用意する。"""
    # hardlink や linked worktree を使わず、変更可能な Git metadata もすべて複製する。
    return shutil.copytree(_committed_repository_seed, tmp_path / "repo")


def _prepare_run_session(
    root: Path,
    *,
    with_content: bool,
    with_managed_files: bool = False,
) -> Path:
    """必要な初期内容と設定を一つの commit に揃えて session を用意する。"""
    # doctor と公開 CLI の session 作成は統合 test に残し、ここでは前提だけ作る。
    init_repo(root)
    (root / ".gitignore").write_text("/.cmoc/gu/\n")
    for relative in ("decision", "reference", "spec"):
        (root / relative).mkdir(parents=True, exist_ok=True)
    if with_content:
        # 初期内容を session fork 後に追加する履歴は利用側の検査に不要。
        # apply の比較範囲は test_decision_apply_fork_and_run_join_use_common_state で検査する。
        (root / "README.md").write_text("# repo\n")
        (root / "reference").mkdir(exist_ok=True)
        (root / "reference/spec.md").write_text("# spec\n")
    # CLI preflight が必要とする設定を正規の型で用意し、doctor 修復は本処理に残す。
    write_config(root / ".cmoc/gt/config.json", CmocConfig())
    if with_managed_files:
        # HEAD を固定する検査には、管理物も初期 commit に揃えて修復 commit を省く。
        agents = root / ".agents"
        agents.mkdir()
        (agents / ".gitkeep").touch()
        # state 自身を含む entry 集合を、初期内容がすべて揃ってから同期する。
        write_refactor_state(root, {})
        sync_refactor_state(root)
    run_git(root, "add", ".")
    run_git(root, "commit", "-m", "session seed")
    home_branch = current_branch(root)
    fork_commit = run_git(root, "rev-parse", "HEAD").stdout.strip()
    run_git(root, "switch", "-c", SESSION_BRANCH, fork_commit)
    path = state_path(root, SESSION_ID)
    write_state(
        path,
        SessionState(
            session=SessionPart(
                session_home_branch=home_branch, session_fork_commit=fork_commit
            )
        ),
    )
    return root


def _copy_run_session(
    seed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, str, Path]:
    """空 directory も複製し、各 test の index・refs・state を独立させる。"""
    root = shutil.copytree(seed, tmp_path / "repo")
    monkeypatch.chdir(root)
    return root, SESSION_BRANCH, state_path(root, SESSION_ID)


@pytest.fixture(scope="session")
def _ready_run_session_seed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """run の前提だけの init・commit・branch 作成を一度だけ行う。"""
    return _prepare_run_session(
        tmp_path_factory.mktemp("run-session-seed"), with_content=False
    )


@pytest.fixture
def ready_run_session(
    tmp_path: Path, _ready_run_session_seed: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, str, Path]:
    """run lifecycle の検査に必要な clean session と保存済み state を用意する。"""
    return _copy_run_session(_ready_run_session_seed, tmp_path, monkeypatch)


@pytest.fixture(scope="session")
def _ready_content_session_seed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """reference・realization の初期内容を含む履歴も一度だけ作る。"""
    return _prepare_run_session(
        tmp_path_factory.mktemp("content-session-seed"), with_content=True
    )


@pytest.fixture
def ready_content_session(
    tmp_path: Path, _ready_content_session_seed: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, str, Path]:
    """run の検査に使う reference と realization の初期内容を用意する。"""
    return _copy_run_session(_ready_content_session_seed, tmp_path, monkeypatch)


@pytest.fixture(scope="session")
def _ready_join_session_seed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """join の前提となる初期履歴・管理物・state を一度だけ作る。"""
    # fixture では doctor 全体を実行しない。修復は CLI 本処理と
    # test_doctor_cli.py に残し、join 前後の HEAD と state の比較条件を保つ。
    return _prepare_run_session(
        tmp_path_factory.mktemp("join-session-seed"),
        with_content=True,
        with_managed_files=True,
    )


@pytest.fixture
def ready_join_session(
    tmp_path: Path, _ready_join_session_seed: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, str, Path]:
    """同期済み管理物と独立した Git metadata を各 test の session に複製する。"""
    return _copy_run_session(_ready_join_session_seed, tmp_path, monkeypatch)


@pytest.fixture
def feedback_remediation_request_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """state 検査では実際の担当・提出処理を通し、共通の prompt 組み立てだけを省く。"""
    # builder と起動設定の結合は test_feedback_remediation_mcp.py で検査する。
    monkeypatch.setattr(
        remediation_module,
        "build_feedback_issue_remediation_request",
        lambda root: SimpleNamespace(
            agent_call_cwd=root, structured_output_schema_path=None
        ),
    )


@pytest.fixture
def feedback_publication_session(
    ready_join_session: tuple[Path, str, Path],
    feedback_without_transport: None,
    nonpersistent_feedback_ids: None,
    feedback_remediation_request_stub: None,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """案件の publication 検査には、修復不要の session と同期を待たない保存を使う。"""
    # doctor の修復・設定検査は test_doctor_cli.py、feedback との結合は
    # test_feedback.py の repairs_sequential_waves_and_preserves_late_intake に残す。
    # fsync の順序・失敗・再保存は test_feedback_store.py、実同期との結合は
    # 上記の wave test に残す。write・rename・hash 検査と recovery は実行する。
    monkeypatch.setattr("os.fsync", lambda _fd: None)
    # Git・判定根拠・join・publication・cleanup は製品の処理を検査する。
    monkeypatch.setattr(
        remediation_module, "doctor_preprocess_for_join", lambda **_kwargs: None
    )
    root, _session_branch, _state_path = ready_join_session
    return root


@pytest.fixture
def nonpersistent_execution_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """採番を検査しない CLI test に、保存を伴わない実行 ID を用意する。"""
    # 永続採番は test_runtime_ids.py、logger との結合は test_runtime_cli.py の
    # test_subcommand_logger_keeps_one_file_per_execution に残し、ID の対応は実検査する。
    ids = count()
    monkeypatch.setattr(
        runtime_logging,
        "new_id",
        lambda _root, prefix: f"{prefix}_{next(ids):06d}_2000-01-01_00-00",
    )


@pytest.fixture
def nonpersistent_feedback_ids(
    nonpersistent_execution_ids: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """publication・close の検査に、保存を伴わない feedback・編集 run ID を用意する。"""
    # SQLite の FULL 同期は os.fsync の置換では省けない。永続採番は
    # test_runtime_ids.py と test_codex_runtime_paths.py、feedback との結合は
    # test_feedback.py の後続 wave test と test_feedback_close.py の reported_case に残す。
    # 各検査では ID の対応・再発時の非再利用・recovery での固定 target を保つ。
    # 編集 run の採番も同じ対象とし、状態遷移ごとの SQLite 同期を重ねない。
    for module in (
        feedback_run_state,
        feedback_state,
        feedback_store,
        remediation_module,
        run_lifecycle,
    ):
        monkeypatch.setattr(module, "new_id", runtime_logging.new_id)


@pytest.fixture
def nonpersistent_codex_ids(
    nonpersistent_execution_ids: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """永続採番を検査しない exec test で、実行・agent・Codex call ID を生成する。"""
    # 永続採番は test_runtime_ids.py、実採番と log の結合・process 間の共有は
    # test_codex_runtime_paths.py に残し、ログ間の ID 対応はここでも検査する。
    monkeypatch.setattr(runtime_codex_exec, "new_id", runtime_logging.new_id)


@pytest.fixture
def nonpersistent_handoff_ids(
    nonpersistent_execution_ids: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """採番を検査しない handoff test で、実行・target ID の永続保存を省く。"""
    # 永続採番は test_runtime_ids.py、実採番と target の結合は
    # test_editor_input_handoff.py の editor 待機ケースに残す。
    # route の保存・解決・削除と TCP lifecycle は実処理を通す。
    monkeypatch.setattr(handoff_protocol, "new_id", runtime_logging.new_id)


@pytest.fixture
def cli_terminal_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    nonpersistent_execution_ids: None,
) -> Path:
    """表示・通知・前処理失敗に不要な外部処理と永続採番を準備しない。"""
    # 実 Git の cwd・linked worktree 境界は test_runtime_cli.py で検証する。
    # collector の TCP 受付・保存・drain は test_feedback.py に残す。
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr(runtime_cli, "work_root", lambda: root)
    monkeypatch.setattr(runtime_cli, "repo_root", lambda: root)
    monkeypatch.setattr(
        runtime_cli, "start_feedback_invocation", lambda *_args: (None, None)
    )
    # pending の inventory・件数・通知境界は test_feedback.py、結果の引き渡しは
    # test_runtime_cli.py に残し、表示・report の検査で空の store を毎回検証しない。
    monkeypatch.setattr(
        runtime_cli, "feedback_completion_counts", lambda _root: (0, [])
    )
    return root


@pytest.fixture
def input_path(tmp_path: Path) -> Path:
    """予約・採番を検査しないケースには、所定 directory の通常 file だけ用意する。"""
    path = tmp_path / ".cmoc/gu/log/editor_input/input.md"
    path.parent.mkdir(parents=True)
    path.touch()
    return path


@pytest.fixture
def editor_popen(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """editor の起動と終了待ちを別々に制御し、他の subprocess は実行する。"""
    process = MagicMock(spec=subprocess.Popen)
    process.__enter__.return_value = process
    process.wait.return_value = 0
    popen = Mock(return_value=process)
    monkeypatch.setattr(
        prompt_editor_input_module, "subprocess", SimpleNamespace(Popen=popen)
    )
    return popen


@pytest.fixture
def handoff_start(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """保存・editor 制御の検査では TCP lifecycle を専用の結合テストへ委ねる。"""
    # 実 target の登録・guide・無効化は test_editor_input_handoff.py に残す。
    target = SimpleNamespace(
        target_id="eit_000000_2026-09-29_15-04", begin_editor_wait=Mock(), close=Mock()
    )
    start = Mock(return_value=target)
    monkeypatch.setattr(prompt_editor_input_module, "start_editor_input_handoff", start)
    return start


@pytest.fixture
def toast_clock(monkeypatch):
    """callback drain の時計だけを進め、process と thread の待機は実時間に保つ。"""
    clock = SimpleNamespace(now=100.0)

    def advance(seconds):
        clock.now += seconds

    clock.monotonic = lambda: clock.now
    clock.sleep = advance
    # 共有 time module を変更せず、通知 module 内の時計だけを置き換える。
    monkeypatch.setattr(runtime_windows_toast, "time", clock)
    return clock


@pytest.fixture(scope="session")
def _noop_external_commands(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """書き換えない外部コマンドの no-op をテストセッション内で共有する。"""
    # 被テスト cmoc の成果物は各 tmp_path に隔離し、固定の補助実行ファイルだけ共有する。
    executable = tmp_path_factory.mktemp("noop-commands") / "powershell.exe"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o555)
    # 子 process の editor も同じ no-op を使い、書き込みと chmod を一度にする。
    (executable.parent / "code").hardlink_to(executable)
    return executable.parent


@pytest.fixture(autouse=True)
def _isolate_windows_toast_transport(
    _noop_external_commands: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """test が利用者の Windows 通知履歴へ toast を残さないようにする。"""
    # {{work-root}}/spec/app_spec/windows_toast_notification.md
    # subprocess callback も同じ隔離先を使えるよう、PATH に fake transport を置く。
    executable = _noop_external_commands / "powershell.exe"
    monkeypatch.setenv("PATH", f"{executable.parent}:{os.environ.get('PATH', '')}")
    monkeypatch.setattr(runtime_windows_toast, "_WINDOWS_POWERSHELL", executable)
    monkeypatch.setattr(
        runtime_windows_toast,
        "_run_windows_toast_transport",
        lambda _title, _message: True,
    )


@pytest.fixture(autouse=True)
def isolated_codex_update(monkeypatch):
    """通常検証で利用者の CLI や配布元に接続しない。"""
    # 更新の専用テストだけが、取得先を置換して実際の開始処理を戻す。
    start = codex_update.CodexUpdate.start
    monkeypatch.setattr(codex_update.CodexUpdate, "start", lambda *_: None)
    return start


@pytest.fixture
def fake_codex_update(monkeypatch, isolated_codex_update):
    """Fake CLI と配布情報の取得、端末への書き込みの時点と結果を制御する。"""
    fake = SimpleNamespace(
        now=0.0, current="1.9.0", latest="1.10.0", calls=[], pending=[], writes=[]
    )

    def schedule(*, target, args, daemon):
        assert daemon
        return SimpleNamespace(
            start=lambda: fake.pending.append(partial(target, *args))
        )

    def read(_, argv, root, env, deadline):
        fake.calls.append(argv)
        if argv[0] == "codex":
            assert_no_permission_overrides(argv, env)
            return f"codex-cli {fake.current}\n".encode()
        if isinstance(fake.latest, Exception):
            raise fake.latest
        return json.dumps(
            {
                "tag_name": f"rust-v{fake.latest}",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {
                        "name": f"codex-{os.uname().machine}-unknown-linux-musl.tar.gz",
                        "state": "uploaded",
                    }
                ],
            }
        ).encode()

    def write(message):
        fake.writes.append(message)
        print(message, file=sys.stderr)

    # 他の thread や時計を変更せず、取得の完了を任意の処理に挟めるようにする。
    monkeypatch.setattr(codex_update.CodexUpdate, "start", isolated_codex_update)
    monkeypatch.setattr(codex_update.CodexUpdate, "_read", read)
    monkeypatch.setattr(codex_update, "monotonic", lambda: fake.now)
    monkeypatch.setattr(
        codex_update, "threading", SimpleNamespace(Lock=threading.Lock, Thread=schedule)
    )
    monkeypatch.setattr(codex_update, "_write_notice", write)
    return fake


@pytest.fixture(autouse=True)
def _isolate_primary_report_editor(monkeypatch: pytest.MonkeyPatch) -> None:
    """通常の in-process test は保存した report の外部表示を起動しない。"""
    monkeypatch.setattr(
        runtime_cli, "open_primary_report_in_editor", lambda _path: None
    )


@pytest.fixture(autouse=True)
def primary_report_review_runner(monkeypatch):
    """一般の CLI 検査では確認の起動準備と応答を置換し、実 runner を渡す。"""
    # 専用の review_runtime は正本 builder と実 runner を戻して、prompt・schema・
    # 起動設定・回復・補正・取消を検査する。一般の CLI 検査では消費されない
    # prompt の構築と Git 探索を省き、入力固定・report の組み立てと保存は実行する。
    runner = report_review.run_codex_exec
    monkeypatch.setattr(
        report_review,
        "build_primary_report_review_request",
        lambda **_kwargs: object(),
    )
    monkeypatch.setattr(
        report_review,
        "run_codex_exec",
        lambda *_args, **_kwargs: SimpleNamespace(
            output_json={
                "result": {
                    "status": "no_findings",
                    "outcomes": [],
                    "verification": [],
                    "findings": [],
                }
            }
        ),
    )
    return runner


@pytest.fixture
def primary_report_review_builder(primary_report_review_runner, monkeypatch):
    """確認の起動引数や Git 境界を検査するケースでは正本 builder を使う。"""
    from reference.request_builder.common.primary_report_review import (
        build_primary_report_review_request,
    )

    monkeypatch.setattr(
        report_review,
        "build_primary_report_review_request",
        build_primary_report_review_request,
    )


@pytest.fixture(autouse=True)
def _isolate_doctor_environment(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実際の配置先と外部コマンドをテスト環境から分離する。"""
    monkeypatch.setattr(
        runtime_doctor, "cmoc_root", lambda: request.getfixturevalue("tmp_path")
    )
    monkeypatch.setattr(runtime_doctor, "_check_common_environment", lambda: None)


@pytest.fixture
def without_search_runtime(tmp_path, monkeypatch):
    """検索依存のない共通環境を検査し、取得や推論の試行も検出する。"""
    # 共通検査を有効に戻し、Codex CLI は --version 専用の fake に限定する。
    home = setup_codex_home(tmp_path, monkeypatch)
    write_python_executable(
        tmp_path / "codex", ["import sys", "assert sys.argv[-1] == '--version'"]
    )
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.setattr(
        runtime_doctor, "_check_common_environment", _check_common_environment
    )
    monkeypatch.setitem(sys.modules, "sqlite_vec", None)
    original = subprocess.Popen

    def launch(args, *rest, **options):
        if isinstance(args, (tuple, list)):
            executable = Path(args[0]).name
            if executable == "codex":
                assert args.count("--no-daemon") == 1
                assert_no_permission_overrides(args, options["env"])
            if executable in {"node", "npm", "curl", "wget"}:
                pytest.fail(f"unexpected command: {executable}")
        return original(args, *rest, **options)

    def reject_download(*args, **kwargs):
        pytest.fail("unexpected asset download")

    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", reject_download)
    return home


@pytest.fixture(
    params=[
        pytest.param((None, None), id="unset"),
        pytest.param(
            ('approval_policy = "never"\n', 'sandbox_mode = "danger-full-access"\n'),
            id="disabled",
        ),
        pytest.param(
            (
                'sandbox_mode = "workspace-write"\napprovals_reviewer = "user"\n'
                "[sandbox_workspace_write]\nexclude_slash_tmp = true\n"
                "exclude_tmpdir_env_var = true\nnetwork_access = false\n",
                'approval_policy = "untrusted"\nsandbox_mode = "read-only"\n',
            ),
            id="restricted",
        ),
    ]
)
def codex_permissions(request):
    """ユーザー・リポジトリの設定を用意し、両方の有無と内容を照合する。"""

    # 同名の外部 MCP など、各テストが先に用意した設定は残す。
    def prepare(home, root):
        paths = (home / "config.toml", root / ".codex/config.toml")

        def snapshot():
            # 改行や空ファイルの生成も区別する。
            return [path.read_bytes() if path.exists() else None for path in paths]

        # 権限だけを変えて、各起動経路を同じ条件で比較する。
        for path, content in zip(paths, request.param, strict=True):
            if content is not None:
                path.parent.mkdir(exist_ok=True)
                previous = path.read_bytes() if path.exists() else b""
                path.write_bytes(content.encode() + previous)
        before = snapshot()

        def assert_unchanged():
            # コマンド間でファイルが書き換えられていないかも確認する。
            assert snapshot() == before

        return assert_unchanged

    return prepare


@pytest.fixture
def feedback_without_transport(monkeypatch):
    """保存済み観測と fake 応答による state 検査では TCP の準備を省く。"""
    # stdio・TCP の受理・拒否・drain と linked worktree からの追加観測は
    # test_feedback.py の transport・後続 wave 結合 test で検証する。
    monkeypatch.setattr(
        runtime_cli, "start_feedback_invocation", lambda *_args: (None, None)
    )
    monkeypatch.setattr(
        runtime_doctor, "validate_feedback_reporter_availability", lambda: None
    )


@pytest.fixture(autouse=True)
def real_stdio_reporter_probe(monkeypatch):
    """stdio 起動の検証を専用ケースへ集約し、実際の検査関数を渡す。"""
    # schema・TCP collector の検査は、transport を使う CLI test でも実行する。
    # test_feedback.py の正常起動・不正応答のケースだけが実 stdio 検査を使う。
    probe = runtime_feedback._validate_stdio_reporter
    monkeypatch.setattr(
        runtime_feedback, "_validate_stdio_reporter", lambda _schema, _root: None
    )
    return probe


@pytest.fixture
def handoff_source(tmp_path, monkeypatch):
    """実行中の送信側 TUI に結び付いた MCP context を用意する。"""
    source = EditorInputHandoffSource(
        "decision assist",
        "exec_000002_2026-09-29_15-04",
        "cc_000011_2026-09-29_15-04",
        tmp_path / "sender.jsonl",
    )
    monkeypatch.setenv(
        EDITOR_INPUT_SOURCE_ENV,
        json.dumps(
            {
                "subcommand": source.subcommand,
                "execution_id": source.execution_id,
                "codex_call_id": source.codex_call_id,
                "sub_command_log_path": str(source.sub_command_log_path),
            }
        ),
    )
    return source
