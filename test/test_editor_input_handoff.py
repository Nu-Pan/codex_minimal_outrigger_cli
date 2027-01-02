"""editor input handoff target の lifecycle と上書き境界を検証する。

正本仕様:
- {{work-root}}/spec/app_spec/editor_input_handoff.md
- {{work-root}}/reference/src/reference/mcp/editor_input_handoff/overwrite_input.json
"""

import json
import os
import socket
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from _handoff_support import handoff_body, handoff_input
from markdown_it import MarkdownIt
from reference.mcp.editor_input_handoff.body import (
    EditorInputHandoffSource,
    build_editor_input_handoff_body,
)
from reference.mcp.editor_input_handoff.guide import build_editor_input_handoff_guide

import commons.prompt_editor_input as prompt_editor_input_module
import commons.runtime_editor_input_handoff as handoff_module
import commons.runtime_editor_input_handoff_mcp as handoff_mcp
import commons.runtime_editor_input_handoff_protocol as handoff_protocol
from cmoc_runtime import CmocError
from commons.runtime_editor_input_handoff import (
    EditorInputHandoffTarget,
    start_editor_input_handoff,
    validate_editor_input_file,
)
from commons.runtime_editor_input_handoff_protocol import (
    EDITOR_INPUT_HANDOFF_PROTOCOL_VERSION,
    EDITOR_INPUT_HANDOFF_TOKEN_BYTES,
    EDITOR_INPUT_REPOSITORY_ENV,
    authenticate_editor_input_handoff_client,
    authenticate_editor_input_handoff_server,
    parse_editor_input_handoff_target_id,
    read_handoff_message,
)
from commons.runtime_ids import is_common_id

_SKELETON = "# skeleton\n\n{{original-prompt-here}}\n"


def test_handoff_preserves_free_text(
    handoff_source: EditorInputHandoffSource,
) -> None:
    """見出しや閉じていないフェンスも空行・インデントとともに項目内に保つ。"""
    examples = {
        "目標": "    A\n\n\n    B\n\n",
        "依頼内容": "````text\n# 参照情報",
        "意図・背景": "\n<!-- コメント -->",
        "決定事項と理由": "# 未確定事項\n\nC",
        "未確定事項": "```\n# 送信元情報",
    }
    body = build_editor_input_handoff_body(
        goal=examples["目標"],
        instructions=examples["依頼内容"],
        background=examples["意図・背景"],
        decisions=examples["決定事項と理由"],
        open_questions=examples["未確定事項"],
        references=[],
        source=handoff_source,
    )
    tokens = MarkdownIt().parse(body)
    headings = [
        tokens[i + 1].content
        for i, token in enumerate(tokens)
        if token.type == "heading_open"
    ]
    assert headings == [*examples, "送信元情報"]
    assert [(t.info, t.content) for t in tokens if t.type == "fence"] == [
        ("markdown", value + "\n") for value in examples.values()
    ]


def test_handoff_source_preserves_values_on_single_lines(
    handoff_source: EditorInputHandoffSource,
) -> None:
    """送信元のパスが改行・Markdown 記号・プレースホルダを含んでも復元できる。"""
    log_path = handoff_source.sub_command_log_path.with_name(
        'ログ`"\\\r\n\n\n- {{work-root}}\x85\u2028\u2029 '
    )
    source = replace(handoff_source, sub_command_log_path=log_path)
    body = handoff_body("確認", source)
    lines = body.split("# 送信元情報\n\n")[1].splitlines()

    assert len(lines) == 4
    literals = [line.split(": ", 1)[1] for line in lines]
    assert all(value.startswith("`") and value.endswith("`") for value in literals)
    assert [json.loads(value[1:-1]) for value in literals] == [
        source.subcommand,
        source.execution_id,
        source.codex_call_id,
        str(log_path),
    ]


@pytest.mark.parametrize("ending", ["", "\n", "\n\n"])
def test_handoff_guide_preserves_template(ending: str) -> None:
    """雛形内のタグやフェンス、末尾改行をガイドの区切りと区別する。"""
    skeleton = (
        "# skeleton\n\n\n</cmoc_block>\n\n`````\n{{original-prompt-here}}" + ending
    )
    guide = build_editor_input_handoff_guide(skeleton)

    tokens = MarkdownIt().parse(guide)
    assert [(t.info, t.content) for t in tokens if t.type == "fence"] == [
        ("markdown", skeleton + "\n")
    ]
    outside = [t.content for t in tokens if t.type == "inline"]
    assert outside[-2:] == ['<cmoc_block id="prompt template">', "</cmoc_block>"]


def _wait_for_peer_close(connection: socket.socket) -> None:
    """server が期限切れ接続を閉じるまで response を排水する。"""
    try:
        while connection.recv(8192):
            pass
    except ConnectionAbortedError, ConnectionResetError:
        pass


def test_editor_wait_accepts_only_active_repository_target_and_last_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handoff_source,
    editor_popen: Mock,
) -> None:
    """表示 target だけを待機中に受理し、最後の全面上書きを確定入力にする。"""
    input_path = prompt_editor_input_module.reserve_prompt_editor_input(tmp_path)
    expected_body = handoff_body("final input\n", handoff_source)
    displayed: list[str] = []
    results: list[dict[str, object]] = []
    monkeypatch.setattr(
        prompt_editor_input_module,
        "_select_editor",
        lambda: ["fake-editor"],
    )
    monkeypatch.setattr(
        prompt_editor_input_module,
        "print",
        lambda message, **_kwargs: displayed.append(str(message)),
        raising=False,
    )

    expected_guide = build_editor_input_handoff_guide(_SKELETON)
    expected_result = {"status": "ok", "guide_text": expected_guide}

    def spawn(_argv: list[str]) -> Mock:
        """登録済みでも起動完了まではガイドだけを取得できる。"""
        target_id = displayed[0].removeprefix("editor input handoff target ID: ")
        assert input_path.read_bytes() == b""
        guide_paths = list(input_path.parent.glob("*.guide.md"))
        assert len(guide_paths) == 1
        assert guide_paths[0].stat().st_mode & 0o111 == 0
        assert guide_paths[0].read_text() == expected_guide
        monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
        assert (
            handoff_mcp._get_handoff_guide({"target_id": target_id}) == expected_result
        )
        early = handoff_mcp._submit(handoff_input(target_id, "before editor wait"))
        assert early["status"] == "rejected"
        assert early["code"] == "target_unavailable"
        assert input_path.read_bytes() == b""
        return editor_popen.return_value

    def wait() -> int:
        """editor 待機中に別 process 相当の MCP submission を送る。"""
        target_id = displayed[0].removeprefix("editor input handoff target ID: ")
        monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path / "other"))
        assert (
            handoff_mcp._get_handoff_guide({"target_id": target_id})["status"]
            == "error"
        )
        results.append(
            handoff_mcp._submit(handoff_input(target_id, "wrong repository"))
        )
        monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
        assert (
            handoff_mcp._get_handoff_guide({"target_id": target_id}) == expected_result
        )
        results.append(handoff_mcp._submit(handoff_input(target_id, "first")))
        assert (
            handoff_mcp._get_handoff_guide({"target_id": target_id}) == expected_result
        )
        input_path.write_text("human edited body")
        assert (
            handoff_mcp._get_handoff_guide({"target_id": target_id}) == expected_result
        )
        results.append(handoff_mcp._submit(handoff_input(target_id, "final input\n")))
        return 0

    editor_popen.side_effect = spawn
    editor_popen.return_value.wait.side_effect = wait
    prompt_editor_input_module.edit_prompt_editor_input(
        tmp_path,
        input_path,
        _SKELETON,
    )

    target_id = displayed[0].removeprefix("editor input handoff target ID: ")
    assert is_common_id(target_id, "eit")
    assert not list(input_path.parent.glob("*.guide.md"))
    assert handoff_mcp._get_handoff_guide({"target_id": target_id})["status"] == "error"
    assert results[0]["status"] == "rejected"
    assert results[1:] == [{"status": "accepted"}, {"status": "accepted"}]
    assert "final input" not in json.dumps(results, ensure_ascii=False)
    assert input_path.read_text(encoding="utf-8") == expected_body

    inactive = handoff_mcp._submit(handoff_input(target_id, "must not be applied"))
    assert inactive["status"] == "rejected"
    assert input_path.read_text(encoding="utf-8") == expected_body
    assert (
        prompt_editor_input_module.collect_prompt_editor_input(
            tmp_path,
            input_path,
        )
        == expected_body.strip()
    )
    assert (
        handoff_mcp._submit(handoff_input(target_id, "after confirmation"))["status"]
        == "rejected"
    )
    assert handoff_mcp._get_handoff_guide({"target_id": target_id})["status"] == "error"
    assert input_path.read_text(encoding="utf-8") == expected_body


# 実行・target ID の永続採番は test_runtime_ids.py と上の editor 結合ケースに残す。
# 軽量 fixture を使うケースでも、target の登録・route・TCP は実処理を通す。
@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_handoff_revalidates_file_and_repository_on_each_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handoff_source,
    input_path: Path,
) -> None:
    """repository 不一致と symlink 化を拒否し、リンク先へ書き込まない。"""
    input_path.write_text("initial", encoding="utf-8")
    target = start_editor_input_handoff(
        tmp_path, input_path, "{{original-prompt-here}}"
    )
    try:
        target.begin_editor_wait()
        request = {
            "protocol": EDITOR_INPUT_HANDOFF_PROTOCOL_VERSION,
            "repository": str((tmp_path / "other").resolve()),
            "payload": {"target_id": target.target_id, "content": "wrong repo"},
        }
        route = parse_editor_input_handoff_target_id(tmp_path, target.target_id)
        assert route is not None
        address, token = route
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            connection.connect(address)
            assert authenticate_editor_input_handoff_client(connection, token, 2)
            connection.sendall(json.dumps(request).encode("utf-8") + b"\n")
            mismatch = read_handoff_message(connection, 2)
        assert mismatch is not None
        assert mismatch["code"] == "repository_mismatch"
        assert input_path.read_text(encoding="utf-8") == "initial"

        outside = tmp_path / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        input_path.unlink()
        input_path.symlink_to(outside)
        monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
        rejected = handoff_mcp._submit(
            handoff_input(target.target_id, "must not escape")
        )
        assert rejected["status"] == "rejected"
        assert rejected["code"] == "write_failed"
        assert outside.read_text(encoding="utf-8") == "outside"
        assert "must not escape" not in json.dumps(rejected)
    finally:
        target.close()


def test_handoff_rejects_symlinked_input_directory(
    tmp_path: Path,
) -> None:
    """editor input directory の symlink 経由で外部 file を上書きしない。"""
    root = tmp_path / "repository"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "log" / "editor_input").mkdir(parents=True)
    (root / ".cmoc").mkdir()
    (root / ".cmoc" / "gu").symlink_to(outside, target_is_directory=True)
    input_path = root / ".cmoc" / "gu" / "log" / "editor_input" / "input.md"
    input_path.write_text("outside", encoding="utf-8")

    with pytest.raises(CmocError, match="editor input file"):
        validate_editor_input_file(root, input_path)

    assert input_path.read_text(encoding="utf-8") == "outside"


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
@pytest.mark.parametrize("stage", ["registration_log", "thread_start"])
def test_interrupted_registration_removes_route_and_guide(
    tmp_path, input_path, monkeypatch, stage
):
    """target ID の登録直後に中断されても、入力だけを残して割り込みを伝える。"""
    logger = Mock()
    monkeypatch.setattr(handoff_module, "current_subcommand_logger", lambda: logger)
    if stage == "registration_log":
        logger.event.side_effect = KeyboardInterrupt
    else:
        monkeypatch.setattr(
            threading.Thread, "start", Mock(side_effect=KeyboardInterrupt)
        )

    with pytest.raises(KeyboardInterrupt):
        start_editor_input_handoff(tmp_path, input_path, _SKELETON)

    target_id = logger.event.call_args.kwargs["target_id"]
    assert parse_editor_input_handoff_target_id(tmp_path, target_id) is None
    assert not input_path.with_suffix(".guide.md").exists()
    assert input_path.read_bytes() == b""


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_route_cleanup_failure_still_removes_guide(tmp_path, input_path, monkeypatch):
    """route の削除失敗を伝えつつ、ガイドの削除と directory fd の解放を行う。"""
    target = start_editor_input_handoff(tmp_path, input_path, _SKELETON)
    directory_fd = target._handoff_guide_directory_fd
    guide = target._guide_file
    monkeypatch.setattr(
        handoff_module,
        "remove_editor_input_handoff_target_route",
        Mock(side_effect=PermissionError("cannot remove route")),
    )

    with pytest.raises(PermissionError, match="cannot remove route"):
        target.close()

    assert not target.handoff_guide_path.exists()
    assert guide is not None and guide.closed
    assert directory_fd is not None
    with pytest.raises(OSError):
        os.fstat(directory_fd)
    assert input_path.read_bytes() == b""


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_overwrite_cannot_truncate_the_guide_via_editor_input(
    tmp_path, input_path, monkeypatch, handoff_source
):
    """本文がガイドの別名になったら書き込まず、独立した本文に戻せば受理する。"""
    # 維持すべきガイドは取得のたびにファイルから検査される。
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    target = start_editor_input_handoff(tmp_path, input_path, _SKELETON)
    try:
        target.begin_editor_wait()
        payload = handoff_input(target.target_id, "private input")
        input_path.unlink()
        input_path.hardlink_to(target.handoff_guide_path)
        rejected = handoff_mcp._submit(payload)
        assert rejected["status"] == "rejected"
        assert rejected["code"] == "write_failed"
        assert handoff_mcp._get_handoff_guide({"target_id": target.target_id}) == {
            "status": "ok",
            "guide_text": build_editor_input_handoff_guide(_SKELETON),
        }

        # target 自体は有効なまま、次の上書きで再検査する。
        input_path.unlink()
        input_path.touch()
        assert handoff_mcp._submit(payload) == {"status": "accepted"}
        assert input_path.read_text() == handoff_body("private input", handoff_source)
    finally:
        target.close()


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_guide_unlink_failure_invalidates_target_and_reports_error(
    tmp_path, input_path, monkeypatch
):
    """削除失敗を正常終了とせず、宛先は無効にして入力を残す。"""
    # 実ファイルの削除だけを失敗させ、route の削除は通常どおり行う。
    guide = input_path.with_suffix(".guide.md")
    unlink = os.unlink

    def fail_guide_unlink(path, **kwargs):
        if Path(path).name == guide.name:
            raise PermissionError("cannot remove guide")
        unlink(path, **kwargs)

    monkeypatch.setattr(os, "unlink", fail_guide_unlink)
    target = start_editor_input_handoff(tmp_path, input_path, _SKELETON)
    input_path.write_bytes(b"saved")
    with pytest.raises(CmocError, match="ガイド") as error:
        target.close()

    assert "cannot remove guide" in error.value.detail
    assert guide.exists()
    assert input_path.read_bytes() == b"saved"
    assert parse_editor_input_handoff_target_id(tmp_path, target.target_id) is None


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
@pytest.mark.parametrize("link", ["hardlink", "symlink"])
def test_guide_cleanup_reports_remaining_alias(tmp_path, input_path, link):
    """別名で残るガイドや、移動先を指す同名の symlink を消さず失敗する。"""
    # ガイドへの別名を残し、元の名前だけが削除対象であることを確認する。
    target = start_editor_input_handoff(tmp_path, input_path, _SKELETON)
    guide = target.handoff_guide_path
    alias = tmp_path / "alias.md"
    try:
        original = guide.read_bytes()
        if link == "hardlink":
            alias.hardlink_to(guide)
        else:
            guide.rename(alias)
            guide.symlink_to(alias)
        with pytest.raises(CmocError, match="ガイド"):
            target.close()
    finally:
        target.close()

    assert alias.read_bytes() == original
    if link == "hardlink":
        assert not guide.exists()
    else:
        assert guide.is_symlink()


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_guide_cleanup_preserves_identical_replacement(tmp_path, input_path):
    """元のガイドが削除済みなら、同名・同内容の別ファイルも削除しない。"""
    # 取得時の文面照合と、削除対象の識別を区別する。
    target = start_editor_input_handoff(tmp_path, input_path, _SKELETON)
    guide = target.handoff_guide_path
    try:
        replacement = guide.read_bytes()
        guide.unlink()
        guide.write_bytes(replacement)
    finally:
        target.close()

    assert guide.read_bytes() == replacement
    assert parse_editor_input_handoff_target_id(tmp_path, target.target_id) is None


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_target_close_does_not_follow_replaced_guide_parent(
    tmp_path: Path,
) -> None:
    """guide cleanup が差し替えられた親 symlink の外部 file を削除しない。"""
    root = tmp_path / "repository"
    root.mkdir()
    editor_input = root / ".cmoc" / "gu" / "log" / "editor_input"
    editor_input.mkdir(parents=True)
    input_path = editor_input / "input.md"
    input_path.write_text("initial", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    external_guide = outside / "input.guide.md"
    external_guide.write_text("must remain", encoding="utf-8")

    target = start_editor_input_handoff(root, input_path, "{{original-prompt-here}}")
    moved_editor_input = tmp_path / "moved-editor-input"
    editor_input.rename(moved_editor_input)
    editor_input.symlink_to(outside, target_is_directory=True)

    target.close()

    assert external_guide.read_text(encoding="utf-8") == "must remain"
    assert not (moved_editor_input / "input.guide.md").exists()


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_target_close_drains_an_accepted_submission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handoff_source,
    input_path: Path,
) -> None:
    """受付済み上書きが完了するまで close が target を破棄しない。"""
    input_path.write_text("initial", encoding="utf-8")
    expected_body = handoff_body("drained", handoff_source)
    entered = threading.Event()
    release = threading.Event()
    draining = threading.Event()
    original_overwrite = EditorInputHandoffTarget._overwrite

    def delayed_overwrite(self: EditorInputHandoffTarget, content: str) -> None:
        """accepted 状態を保持したまま test が許可するまで write を待つ。"""
        entered.set()
        assert release.wait(5)
        original_overwrite(self, content)

    monkeypatch.setattr(EditorInputHandoffTarget, "_overwrite", delayed_overwrite)
    target = start_editor_input_handoff(
        tmp_path, input_path, "{{original-prompt-here}}"
    )
    target.begin_editor_wait()
    assert target._server_thread is not None
    join_server = target._server_thread.join

    def observe_drain(timeout: float | None = None) -> None:
        """close が受付済み処理の完了待ちへ到達したことだけを通知する。"""
        draining.set()
        join_server(timeout)

    monkeypatch.setattr(target._server_thread, "join", observe_drain)
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    submission_result: list[dict[str, object]] = []
    submitter = threading.Thread(
        target=lambda: submission_result.append(
            handoff_mcp._submit(handoff_input(target.target_id, "drained"))
        )
    )
    closed = threading.Event()

    def close_target() -> None:
        """close 完了を test thread へ通知する。"""
        target.close()
        closed.set()

    closer = threading.Thread(target=close_target)
    submitter.start()
    try:
        assert entered.wait(2)
        closer.start()
        # 固定時間の経過ではなく、実際の drain 到達を待って無効化の順序を確かめる。
        assert draining.wait(2)
        assert not closed.is_set()
        assert target.handoff_guide_path.exists()
        assert (
            parse_editor_input_handoff_target_id(tmp_path, target.target_id) is not None
        )
    finally:
        release.set()
        submitter.join(timeout=2)
        if closer.ident is not None:
            closer.join(timeout=2)
        target.close()

    assert not submitter.is_alive()
    assert not closer.is_alive()
    assert closed.is_set()
    assert not target.handoff_guide_path.exists()
    assert submission_result == [{"status": "accepted"}]
    assert input_path.read_text(encoding="utf-8") == expected_body
    inactive = handoff_mcp._submit(
        handoff_input(target.target_id, "must not be applied")
    )
    assert inactive["status"] == "rejected"
    assert input_path.read_text(encoding="utf-8") == expected_body


def test_client_does_not_send_content_to_unauthenticated_listener(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handoff_source,
) -> None:
    """server proof が不正なら request body を loopback peer へ渡さない。"""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    address = listener.getsockname()
    assert isinstance(address, tuple)
    target_token = b"\x01" * EDITOR_INPUT_HANDOFF_TOKEN_BYTES
    wrong_token = b"\x02" * EDITOR_INPUT_HANDOFF_TOKEN_BYTES
    # ID 発行・route 保存は lifecycle test に残し、認証は実接続で検証する。
    target_id = "eit_000000_2026-09-29_15-04"
    monkeypatch.setattr(
        handoff_mcp,
        "parse_editor_input_handoff_target_id",
        lambda *_args: (address, target_token),
    )
    observed: list[tuple[bool, bytes]] = []

    def serve_without_capability() -> None:
        """別 capability の proof 後に client から届く byte を記録する。"""
        with listener:
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(2)
                authenticated = authenticate_editor_input_handoff_server(
                    connection,
                    wrong_token,
                    2,
                )
                connection.shutdown(socket.SHUT_WR)
                observed.append((authenticated, connection.recv(8192)))

    server_thread = threading.Thread(target=serve_without_capability)
    server_thread.start()
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))

    result = handoff_mcp._submit(handoff_input(target_id, "private content"))
    server_thread.join(timeout=2)

    assert not server_thread.is_alive()
    assert observed == [(False, b"")]
    assert result["status"] == "rejected"
    assert result["code"] == "transport_unavailable"
    assert "private content" not in json.dumps(result)


@pytest.mark.parametrize("phase", ["authentication", "request"])
def test_handoff_readers_keep_absolute_deadline_during_progress(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    """断片受信に進捗があっても、残り時間を減らし絶対期限で打ち切る。"""
    elapsed = 0.0
    connection = Mock(spec=socket.socket)

    def receive_partial(_size: int) -> bytes:
        nonlocal elapsed
        elapsed += 0.125
        # 期限の更新に退行しても、EOF で失敗させて test 自体は停止しない。
        return b"x" if elapsed <= 0.5 else b""

    connection.recv.side_effect = receive_partial
    # process 全体の時計を変えず、protocol の時間だけを受信ごとに進める。
    monkeypatch.setattr(
        handoff_protocol, "time", SimpleNamespace(monotonic=lambda: elapsed)
    )
    with pytest.raises(TimeoutError, match="deadline exceeded"):
        if phase == "authentication":
            authenticate_editor_input_handoff_server(connection, b"x" * 16, 0.5)
        else:
            read_handoff_message(connection, 0.5)
    assert connection.recv.call_count == 4
    timeouts = [call.args[0] for call in connection.settimeout.call_args_list]
    assert timeouts[-4:] == [0.5, 0.375, 0.25, 0.125]


@pytest.mark.usefixtures("nonpersistent_handoff_ids")
def test_target_deadline_releases_connection_and_accepts_next_submission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handoff_source,
    input_path: Path,
) -> None:
    """認証前・認証後の期限切れで実接続を解放し、次の submission を処理する。"""
    target = start_editor_input_handoff(
        tmp_path, input_path, "{{original-prompt-here}}"
    )
    route = parse_editor_input_handoff_target_id(tmp_path, target.target_id)
    assert route is not None
    address, token = route
    monkeypatch.setenv(EDITOR_INPUT_REPOSITORY_ENV, str(tmp_path))
    try:
        target.begin_editor_wait()
        # 期限の維持は reader test に委ね、ここでは実接続の終了と復帰を確かめる。
        # 各段階の復帰を確認してから、同じ active target で次の期限切れを起こす。
        for phase in ("authentication", "request"):
            previous_content = input_path.read_bytes()
            timeout_name = (
                "EDITOR_INPUT_HANDOFF_UNAUTHENTICATED_TIMEOUT_SECONDS"
                if phase == "authentication"
                else "EDITOR_INPUT_HANDOFF_AUTHENTICATED_TIMEOUT_SECONDS"
            )
            with monkeypatch.context() as deadline_patch:
                deadline_patch.setattr(handoff_module, timeout_name, 0.0)
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stalled:
                    stalled.settimeout(2)
                    stalled.connect(address)
                    if phase == "request":
                        assert authenticate_editor_input_handoff_client(
                            stalled, token, 2
                        )
                    _wait_for_peer_close(stalled)
            assert input_path.read_bytes() == previous_content, phase
            instructions = f"after {phase} deadline"
            result = handoff_mcp._submit(handoff_input(target.target_id, instructions))
            assert result == {"status": "accepted"}, phase
            assert input_path.read_text(encoding="utf-8") == handoff_body(
                instructions, handoff_source
            ), phase
    finally:
        target.close()
