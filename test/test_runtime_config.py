"""CmocConfig の既定値・永続化・入力検証を検証する。

設定 I/O は通常の directory で検証し、Git 追跡は test_doctor_cli.py で扱う。

この file は 16,000 文字を超えるが、既定値、JSON 変換、保存、および入力拒否は
同じ config schema と round-trip 契約を共有する。分割すると、設定 field ごとの
受理条件と永続化結果が複数 file に分散するため、一つの config 回帰として保つ。

根拠:
- {{work-root}}/reference/src/reference/other/cmoc_config.py
- {{work-root}}/spec/app_spec/codex_model_provider.md
- {{work-root}}/spec/app_spec/error_handling.md
"""

import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import cast

import pytest
from reference.other import cmoc_config
from reference.other.cmoc_config import (
    CodexCallConfig,
    CodexModelProviderConfig,
    JsonTomlValue,
)

from cmoc_runtime import (
    CmocError,
    config_from_dict,
    config_to_dict,
    load_config,
    render_error,
    sync_config,
    write_config,
)
from commons.runtime_config import parse_config_json
from config.cmoc_config import CmocConfig


@pytest.fixture
def config_data():
    """検証対象の項目以外は正本の既定状態で満たす。"""
    return asdict(CmocConfig())


def test_config_defaults_define_direct_settings_for_every_agent_call() -> None:
    """共有設定と個別設定の正本既定値を JSON 変換で保持する。"""
    # 既定値と種別一覧の変更元は委任先だけにし、全項目を往復して照合する。
    assert CmocConfig is cmoc_config.CmocConfig
    config = CmocConfig()
    assert config.codex.agent_calls
    for agent_call_kind, call_config in config.codex.agent_calls.items():
        assert agent_call_kind
        assert call_config.model_provider in config.codex.model_providers
        assert call_config.model
        assert call_config.reasoning_effort
    restored = config_from_dict(config_to_dict(config))
    assert restored == config
    assert config_to_dict(restored) == asdict(config)


def test_config_json_preserves_reference_member_order(tmp_path: Path) -> None:
    """入れ子の provider 定義や agent call も正本のメンバー順で保存する。"""
    # 辞書の等価性だけでは順序の入れ替わりを検出できない。
    config = CmocConfig()
    path = tmp_path / ".cmoc/gt/config.json"
    write_config(path, config)
    data = json.loads(path.read_text())

    assert json.dumps(data) == json.dumps(asdict(config))
    assert config_from_dict(dict(reversed(data.items()))) == config


@pytest.mark.parametrize("legacy_config", [False, True])
def test_load_config_missing_points_to_doctor(
    tmp_path: Path, legacy_config: bool
) -> None:
    """新配置に設定がなければ、旧配置に依存せず doctor の実行を案内する。"""
    root = tmp_path
    if legacy_config:
        write_config(root / ".cmoc/gt/ar/config.json", CmocConfig())

    with pytest.raises(CmocError) as exc_info:
        load_config(root)

    assert "設定ファイルが存在しません" in exc_info.value.summary
    assert str(root / ".cmoc/gt/config.json") in exc_info.value.detail
    assert "cmoc doctor" in exc_info.value.next_actions[0]
    assert not (root / ".cmoc/gt/config.json").exists()


def test_config_round_trips_through_json_file(tmp_path: Path, config_data) -> None:
    """設定を config.json へ保存しても全 section の値を復元できる。"""
    root = tmp_path / "repo"
    config_data["num_parallel"] = 3
    config_data["codex"]["model_providers"]["provider"] = {
        "settings": {"endpoint": "http://127.0.0.1"}
    }
    config_data["codex"]["agent_calls"]["development_edit"] = {
        "model_provider": "provider",
        "model": "local-model",
        "reasoning_effort": "deliberate",
    }
    config = config_from_dict(config_data)

    config_path = root / ".cmoc" / "gt" / "config.json"
    write_config(config_path, config)

    assert config_to_dict(load_config(root)) == config_to_dict(config)


def test_saved_agent_call_settings_require_all_call_kinds_and_provider_definitions(
    tmp_path: Path,
) -> None:
    """通常起動と明示 doctor は既存の agent call 設定を暗黙補完しない。"""
    root = tmp_path / "repo"
    path = root / ".cmoc/gt/config.json"
    path.parent.mkdir(parents=True)
    data = config_to_dict(CmocConfig())
    data["codex"]["agent_calls"].pop("build_tui_request")
    path.write_text(json.dumps(data) + "\n")

    for repair_missing in (False, True):
        with pytest.raises(CmocError) as exc_info:
            sync_config(root, repair_missing=repair_missing)
        assert "codex.agent_calls.build_tui_request" in exc_info.value.detail

    data = config_to_dict(CmocConfig())
    data["codex"]["agent_calls"]["build_tui_request"]["model_provider"] = "missing"
    path.write_text(json.dumps(data) + "\n")
    with pytest.raises(CmocError) as exc_info:
        load_config(root)
    assert "codex.agent_calls.build_tui_request.model_provider" in exc_info.value.detail


@pytest.mark.parametrize("kind", list(CmocConfig().codex.agent_calls))
def test_saved_config_rejects_missing_call_without_doctor_completion(
    tmp_path, config_data, kind
):
    """共有設定も個別設定も必須とし、既存の設定を補完しない。"""
    path = tmp_path / ".cmoc/gt/config.json"
    path.parent.mkdir(parents=True)
    del config_data["codex"]["agent_calls"][kind]
    original = json.dumps(config_data) + "\n"
    path.write_text(original)

    with pytest.raises(CmocError) as error:
        config_from_dict(config_data)
    assert f"codex.agent_calls.{kind}" in error.value.detail
    with pytest.raises(CmocError) as error:
        sync_config(tmp_path, repair_missing=True)
    assert f"codex.agent_calls.{kind}" in error.value.detail
    assert str(path) in error.value.detail
    assert "手動" in error.value.next_actions[0]
    assert path.read_text() == original


@pytest.mark.parametrize(
    ("kind", "original_kind"),
    [
        ("build_decision_apply_realization_request", "development_edit"),
        ("build_refactor_request", "development_edit"),
        ("realization_edit", "development_edit"),
        ("build_feedback_issue_remediation_request", "development_edit"),
        (
            "build_run_join_conflict_resolution_request",
            "build_merge_conflict_resolution_request",
        ),
        (
            "build_session_join_conflict_resolution_request",
            "build_merge_conflict_resolution_request",
        ),
        ("build_decision_apply_spec_request", "spec_edit"),
        ("build_decision_plan_request", "build_decision_assist_request"),
        ("custom_call", "development_edit"),
    ],
)
@pytest.mark.parametrize(
    "replace_original", [False, True], ids=["extra", "replacement"]
)
def test_saved_config_rejects_unrecognized_call_keys(
    tmp_path, config_data, kind, original_kind, replace_original
):
    """builder 別 entry と未知の種別を、追加・共有設定の代用のどちらでも拒否する。"""
    # 代用を試す場合は、該当する作業が実際に使う設定を取り除く。
    calls = config_data["codex"]["agent_calls"]
    calls[kind] = dict(calls[original_kind])
    if replace_original:
        del calls[original_kind]
    path = tmp_path / ".cmoc/gt/config.json"
    path.parent.mkdir(parents=True)
    original = json.dumps(config_data) + "\n"
    path.write_text(original)

    for repair_missing in (False, True):
        with pytest.raises(CmocError) as error:
            sync_config(tmp_path, repair_missing=repair_missing)
        field = original_kind if replace_original else kind
        assert "手動" in error.value.next_actions[0]
        assert f"codex.agent_calls.{field}" in error.value.detail
        assert path.read_text() == original


@pytest.mark.parametrize(
    "location",
    [
        (),
        ("codex",),
        ("codex", "agent_calls", "development_edit"),
        ("codex", "model_providers", "openai"),
    ],
)
@pytest.mark.parametrize("operation", ["missing", "unknown", "replacement"])
def test_config_validates_record_fields_without_defaults(
    tmp_path, config_data, location, operation
):
    """項目数が同じ置換も拒否し、欠落の診断と保存内容を保つ。"""
    record = config_data
    for field in location:
        record = record[field]
    if operation in ("missing", "replacement"):
        field = next(iter(record))
        del record[field]
    if operation == "unknown":
        field = "overrides"
    if operation in ("unknown", "replacement"):
        record["overrides"] = {"model": "per-call-model"}
    path = tmp_path / ".cmoc/gt/config.json"
    path.parent.mkdir(parents=True)
    original = json.dumps(config_data) + "\n"
    path.write_text(original)

    for repair_missing in (False, True):
        with pytest.raises(CmocError) as error:
            sync_config(tmp_path, repair_missing=repair_missing)
        record_name = ".".join(location) or "config"
        assert f"reason: {record_name}.{field}:" in error.value.detail
        if operation == "replacement":
            assert "追加" in error.value.detail
            assert f"{record_name}.overrides:" in error.value.detail
            assert "除去" in error.value.detail
            assert "per-call-model" not in error.value.detail
        assert path.read_text() == original


def test_config_rejects_missing_provider_without_inserting_builtin(
    tmp_path, config_data
):
    """組み込み provider も定義が必須で、doctor は暗黙に追加しない。"""
    config_data["codex"]["model_providers"].clear()
    path = tmp_path / ".cmoc/gt/config.json"
    path.parent.mkdir(parents=True)
    original = json.dumps(config_data) + "\n"
    path.write_text(original)

    for repair_missing in (False, True):
        with pytest.raises(CmocError) as error:
            sync_config(tmp_path, repair_missing=repair_missing)
        assert "model_provider" in error.value.detail
        assert path.read_text() == original


def test_new_config_rejects_nested_secret_before_creation(tmp_path):
    """新規生成時も、設定内の配列要素まで検査してからファイルを作る。"""
    # provider 固有のキー名に依存せず、誤って渡された認証情報を検出する。
    secret = "sk-dummy-credential-123456789"
    config = CmocConfig()
    config.codex.model_providers["openai"].settings["custom"] = [secret]
    path = tmp_path / ".cmoc/gt/config.json"
    with pytest.raises(CmocError, match="秘密情報") as error:
        write_config(path, config)
    assert not path.exists()
    assert "settings.custom[0]" in error.value.detail
    assert secret not in render_error(error.value)


@pytest.mark.parametrize(
    ("key", "suffix"),
    [
        ("extra.env_http_headers", '["extra.env_http_headers"]'),
        ("extra\nkey", '["extra\\nkey"]'),
        ("nested", ".nested[0].env_http_headers"),
    ],
)
def test_config_checks_credentials_by_actual_provider_path(tmp_path, key, suffix):
    """環境変数名の例外を、同じ末尾の別の項目へ広げない。"""
    # provider ID と設定名がそれぞれ一つのキーだと分かる位置を案内する。
    secret = "dummy-unprefixed-credential"
    headers = {"Authorization": secret}
    config = CmocConfig()
    config.codex.model_providers["local.dev"] = CodexModelProviderConfig(
        {key: [{"env_http_headers": headers}] if key == "nested" else headers}
    )
    path = tmp_path / ".cmoc/gt/config.json"
    with pytest.raises(CmocError, match="秘密情報") as error:
        write_config(path, config)

    field = f'config.codex.model_providers["local.dev"].settings{suffix}.Authorization'
    assert field in error.value.detail
    assert field in error.value.next_actions[0]
    assert secret not in render_error(error.value)
    assert not path.exists()


def test_config_tracking_checks_overwritten_headers_in_context(tmp_path, config_data):
    """重複キーで隠れた値も、元のヘッダー設定に応じて検査する。"""
    # 環境変数名は受理し、固定ヘッダーの認証情報には完全な修正箇所を示す。
    path = tmp_path / ".cmoc/gt/config.json"
    provider = config_data["codex"]["model_providers"]["openai"]

    def with_duplicate_header(key, first, last):
        # 通常の dict では表現できない重複だけを JSON の原文に追加する。
        provider["settings"] = {key: {"Authorization": last}}
        return json.dumps(config_data).replace(
            '"Authorization":', f'"Authorization": "{first}", "Authorization":'
        )

    content = with_duplicate_header("env_http_headers", "OLD_NAME", "NEW_NAME")
    assert parse_config_json(path, content, for_tracking=True) == config_data

    # 変数名を指定する項目でも、認証情報の書式に一致する値は保存しない。
    for key, secret in (
        ("http_headers", "dummy-unprefixed-credential"),
        ("env_http_headers", "sk-dummy-credential-123456789"),
    ):
        content = with_duplicate_header(key, secret, "")
        with pytest.raises(CmocError, match="秘密情報") as error:
            parse_config_json(path, content, for_tracking=True)
        assert f"settings.{key}.Authorization" in error.value.detail
        assert secret not in render_error(error.value)


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity"])
def test_config_reports_non_json_numbers_outside_strings(tmp_path, number):
    """旧キー内でも JSON 構文違反は拒否し、同名の文字列とは位置を区別する。"""
    # 引用符のエスケープと CRLF を含む原文の行・列を確かめる。
    path = tmp_path / ".cmoc/gt/config.json"
    path.parent.mkdir(parents=True)
    original = (
        '{"document_search": [\r\n'
        + json.dumps(f'unrelated "{number}"')
        + f",\r\n  {number}]}}"
    ).encode()
    path.write_bytes(original)
    for repair in (False, True):
        with pytest.raises(CmocError, match="JSON") as error:
            sync_config(tmp_path, repair_missing=repair)
        assert str(path) in error.value.detail
        assert "line 3 column 3" in error.value.detail
        assert number in error.value.detail
        assert "手動" in error.value.next_actions[0]
        assert "unrelated" not in render_error(error.value)
        assert path.read_bytes() == original


def test_config_ignores_oversized_integer_only_in_legacy_setting(tmp_path, config_data):
    """変換上限を超える JSON 整数でも、旧キーの内容を起動条件にしない。"""
    # 実行環境の整数変換上限は変更せず、設定ファイルの原文も保つ。
    path = tmp_path / ".cmoc/gt/config.json"
    path.parent.mkdir(parents=True)
    limit = sys.get_int_max_str_digits()
    digits = "9" * (limit + 100)
    config_data["document_search"] = [{"unused": "oversized"}]
    original = json.dumps(config_data).replace('"oversized"', digits)
    path.write_text(original)
    for repair in (False, True):
        result = sync_config(tmp_path, repair_missing=repair)
        assert result.config == CmocConfig()
        assert not result.generated
        assert path.read_text() == original
    parse_config_json(path, original, for_tracking=True)

    # 現行の provider では、通常の 64 bit 制約を該当箇所とともに示す。
    config_data["codex"]["model_providers"]["openai"]["settings"] = {
        "retry": "oversized"
    }
    path.write_text(json.dumps(config_data).replace('"oversized"', digits))
    with pytest.raises(CmocError) as error:
        load_config(tmp_path)
    assert "settings.retry" in error.value.detail
    assert "64 bit" in error.value.detail
    assert digits not in render_error(error.value)

    # 実行環境に変換上限があれば、通常の整数項目でも桁数の問題と分かる。
    if limit:
        data = asdict(CmocConfig())
        data["num_parallel"] = "oversized"
        path.write_text(json.dumps(data).replace('"oversized"', digits))
        with pytest.raises(CmocError) as error:
            load_config(tmp_path)
        assert "num_parallel" in error.value.detail
        assert "上限" in error.value.detail
        assert digits not in render_error(error.value)


@pytest.mark.parametrize(
    "payload",
    [
        b"{",
        b"\xff",
        b'{"unused": NaN}',
        b'{"unused": Infinity}',
        b'{"unused": -Infinity}',
    ],
)
def test_load_config_rejects_unreadable_json(tmp_path: Path, payload: bytes) -> None:
    """壊れた JSON または UTF-8 の config を利用者向けエラーへ変換する。"""
    root = tmp_path / "repo"
    config_path = root / ".cmoc" / "gt" / "config.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_bytes(payload)

    with pytest.raises(CmocError) as exc_info:
        load_config(root)

    assert exc_info.value.summary == "cmoc config JSON を読み込めません。"


def test_load_config_rejects_excessively_nested_json(
    tmp_path: Path, recursive_json_decoder
) -> None:
    """JSON parser の recursion error を利用者向け設定エラーへ変換する。"""
    root = tmp_path / "repo"
    config_path = root / ".cmoc" / "gt" / "config.json"
    config_path.parent.mkdir(parents=True)
    depth = sys.getrecursionlimit() * 20
    config_path.write_text("[" * depth + "0" + "]" * depth)

    with pytest.raises(CmocError) as exc_info:
        load_config(root)

    assert exc_info.value.summary == "cmoc config JSON を読み込めません。"
    assert isinstance(exc_info.value.__cause__, RecursionError)


def test_load_config_rejects_non_file_config_path(tmp_path: Path) -> None:
    """config path が通常ファイルでない場合も読み込みエラーへ変換する。"""
    root = tmp_path / "repo"
    (root / ".cmoc" / "gt" / "config.json").mkdir(parents=True)

    with pytest.raises(CmocError) as exc_info:
        load_config(root)

    assert exc_info.value.summary == "cmoc config JSON を読み込めません。"


@pytest.mark.parametrize("data", [[], "invalid", set()])
def test_config_rejects_non_object_top_level(data: object) -> None:
    """直接呼び出しでも top-level の非 object を設定エラーへ変換する。"""
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(cast(dict[str, object], data))

    assert exc_info.value.summary == "cmoc config が不正です。"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are unavailable")
def test_config_rejects_named_pipe_config_path(tmp_path: Path) -> None:
    """config path が named pipe の場合に read/write で block しない。"""
    root = tmp_path / "repo"
    config_path = root / ".cmoc" / "gt" / "config.json"
    config_path.parent.mkdir(parents=True)
    os.mkfifo(config_path)

    with pytest.raises(CmocError, match="cmoc config JSON"):
        load_config(root)
    with pytest.raises(CmocError, match="cmoc config path"):
        write_config(config_path, CmocConfig())


@pytest.mark.parametrize("link_kind", ["file", "parent"])
@pytest.mark.parametrize("target_exists", [False, True])
def test_config_rejects_symlinked_path_without_touching_link_target(
    tmp_path: Path,
    link_kind: str,
    target_exists: bool,
) -> None:
    """file・親 directory の symlink は link 先がなくても読み書きしない。"""
    root = tmp_path / "repo"
    config_path = root / ".cmoc" / "gt" / "config.json"
    link = config_path if link_kind == "file" else config_path.parent
    target = tmp_path / "outside"
    outside_config = target if link_kind == "file" else target / "config.json"
    if target_exists:
        outside_config.parent.mkdir(parents=True, exist_ok=True)
        outside_config.write_text("original\n")
    link.parent.mkdir(parents=True)
    link.symlink_to(target, target_is_directory=link_kind == "parent")

    with pytest.raises(CmocError, match="cmoc config path"):
        load_config(root)
    with pytest.raises(CmocError, match="cmoc config path"):
        write_config(config_path, CmocConfig())

    if target_exists:
        assert outside_config.read_text() == "original\n"
    else:
        assert not target.exists()


@pytest.mark.parametrize("value", [False, None, [], "gpt"])
def test_config_rejects_non_object_codex_agent_call_settings(
    config_data, value: object
) -> None:
    """agent call 設定に object 以外を指定した config を拒否する。"""
    config_data["codex"]["agent_calls"]["development_edit"] = value
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(config_data)

    assert exc_info.value.summary == "cmoc config が不正です。"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model_provider", False),
        ("model_provider", None),
        ("model_provider", []),
        ("model_provider", ""),
        ("model_provider", "  "),
        ("model_provider", "\ud800"),
        ("model", ""),
        ("model", "  "),
        ("model", None),
        ("model", "\x00"),
        ("model", "\ud800"),
        ("reasoning_effort", False),
        ("reasoning_effort", None),
        ("reasoning_effort", []),
        ("reasoning_effort", {}),
        ("reasoning_effort", ""),
        ("reasoning_effort", "  "),
        ("reasoning_effort", "\ud800"),
    ],
)
def test_config_rejects_invalid_codex_agent_call_settings(
    config_data,
    field: str,
    value: object,
) -> None:
    """不正な必須文字列を拒否し、surrogate の診断も UTF-8 出力できる。"""
    # 他の call にも同名の項目があるため、種別と項目を両方確認する。
    config_data["codex"]["agent_calls"]["development_edit"][field] = value
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(config_data)

    assert exc_info.value.summary == "cmoc config が不正です。"
    detail = exc_info.value.detail
    assert f"codex.agent_calls.development_edit.{field}:" in detail
    assert "文字列" in detail
    if value == "\x00":
        assert "NUL" in detail
    if value == "\ud800":
        report = render_error(exc_info.value)
        report.encode("utf-8")
        assert "\\ud800" in report


@pytest.mark.parametrize("field", ["model_providers", "agent_calls"])
@pytest.mark.parametrize("value", [None, [], "invalid"])
def test_config_rejects_non_object_codex_name_maps(
    config_data, field: str, value: object
) -> None:
    """codex の map field にオブジェクト以外を指定した config を拒否する。"""
    config_data["codex"][field] = value
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(config_data)

    assert exc_info.value.summary == "cmoc config が不正です。"
    assert f"codex.{field}: object" in exc_info.value.detail


@pytest.mark.parametrize(
    ("definition", "invalid_field"),
    [
        (None, "provider"),
        ({"settings": None}, "provider.settings"),
        ({"settings": []}, "provider.settings"),
    ],
)
def test_config_rejects_invalid_model_provider_definitions(
    config_data,
    definition: object,
    invalid_field: str,
) -> None:
    """provider 定義と settings に object 以外を指定した config を拒否する。"""
    # 他の call が参照する既定の provider 定義には触れない。
    config_data["codex"]["model_providers"]["provider"] = definition
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(config_data)

    assert exc_info.value.summary == "cmoc config が不正です。"
    assert f"codex.model_providers.{invalid_field}: object" in exc_info.value.detail


@pytest.mark.parametrize("value", [None, [], "invalid"])
def test_config_rejects_non_object_codex_section(config_data, value: object) -> None:
    """codex section にオブジェクト以外を指定した config を拒否する。"""
    config_data["codex"] = value
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(config_data)

    assert exc_info.value.summary == "cmoc config が不正です。"


@pytest.mark.parametrize(
    "data",
    [
        {"num_parallel": True},
        {"num_parallel": "3"},
    ],
)
def test_config_rejects_non_integer_int_values(
    config_data, data: dict[str, object]
) -> None:
    """整数を要求する設定項目が bool や文字列を受け入れない。"""
    with pytest.raises(CmocError) as exc_info:
        config_from_dict({**config_data, **data})

    assert exc_info.value.summary == "cmoc config が不正です。"
    assert "num_parallel: 整数" in exc_info.value.detail


def test_config_preserves_generic_model_provider_settings(config_data) -> None:
    """任意 ID と再帰的な JSON/TOML 共通値を読み込みと JSON 化で保持する。"""
    # 同じ container の再出現を循環と誤判定せず、値として保存できる。
    shared = {"answer": 42}
    settings: dict[str, JsonTomlValue] = {
        "name.with.dot": "local provider",
        "enabled": True,
        "retries": 2,
        "ratio": 0.5,
        "nested": ["value", shared, shared],
        "unicode": "\ud7ff\ue000\U0010ffff",
    }
    config_data["codex"]["model_providers"].update(
        {
            "provider.with.dot": {"settings": settings},
            "builtin": {"settings": {}},
        }
    )
    config_data["codex"]["agent_calls"]["development_edit"] = {
        "model_provider": "provider.with.dot",
        "model": "local-model",
        "reasoning_effort": "deliberate",
    }
    config = config_from_dict(config_data)

    assert config.codex.model_providers == {
        "openai": CodexModelProviderConfig(),
        "provider.with.dot": CodexModelProviderConfig(settings),
        "builtin": CodexModelProviderConfig(),
    }
    assert config.codex.agent_calls["development_edit"] == CodexCallConfig(
        "provider.with.dot", "local-model", "deliberate"
    )
    assert config_to_dict(config)["codex"]["model_providers"] == {
        "openai": {"settings": {}},
        "provider.with.dot": {"settings": settings},
        "builtin": {"settings": {}},
    }


@pytest.mark.parametrize(
    "setting",
    [None, float("nan"), float("inf"), 2**63, object(), "\udfff", {"\ud800": "value"}],
)
def test_config_rejects_values_without_unique_json_toml_encoding(
    config_data,
    setting: object,
) -> None:
    """null、非有限数、範囲外整数などを provider-local 値として拒否する。"""
    config_data["codex"]["model_providers"]["provider"] = {
        "settings": {"setting": setting}
    }
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(config_data)

    assert exc_info.value.summary == "cmoc config が不正です。"
    assert "codex.model_providers.provider.settings.setting" in exc_info.value.detail


@pytest.mark.parametrize(
    ("invalid", "condition"),
    [(None, "null"), (2**63, "64"), (float("inf"), "有限")],
)
def test_provider_diagnostic_identifies_nested_value(config_data, invalid, condition):
    """ドットを含むキーと階層を区別し、失敗した配列要素の条件を示す。"""
    # 有効な要素に含まれる値は診断に転記しない。
    config_data["codex"]["model_providers"]["local.dev"] = {
        "settings": {"a.b": ["unrelated-value", {"retry": invalid}]}
    }
    with pytest.raises(CmocError) as error:
        config_from_dict(config_data)
    detail = error.value.detail
    assert 'codex.model_providers["local.dev"].settings["a.b"][1].retry:' in detail
    assert condition in detail
    assert "unrelated-value" not in detail


@pytest.mark.parametrize("provider_id", ["", "  ", "\ud800"])
def test_config_identifies_invalid_provider_key(config_data, provider_id):
    """空白や単独サロゲートを含む不正な provider ID も表示可能にする。"""
    # 空のキーも区別できるように引用した位置を検査する。
    config_data["codex"]["model_providers"][provider_id] = {"settings": {}}
    with pytest.raises(CmocError) as error:
        config_from_dict(config_data)
    detail = error.value.detail
    detail.encode("utf-8")
    assert f"codex.model_providers[{json.dumps(provider_id)}]:" in detail
    assert "文字列" in detail


def test_config_rejects_excessively_nested_provider_setting(config_data) -> None:
    """深すぎる provider-local 値を利用者向け設定エラーへ変換する。"""
    nested: object = 0
    for _ in range(sys.getrecursionlimit()):
        nested = [nested]

    config_data["codex"]["model_providers"]["provider"] = {
        "settings": {"nested": nested}
    }
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(config_data)

    assert exc_info.value.summary == "cmoc config が不正です。"
    assert "codex.model_providers.provider.settings.nested:" in exc_info.value.detail
    assert "入れ子" in exc_info.value.detail
    render_error(exc_info.value).encode("utf-8")


@pytest.mark.parametrize("container_kind", ["list", "dict"])
def test_config_rejects_cyclic_provider_setting(
    config_data, container_kind: str
) -> None:
    """循環値も設定エラーへ変換し、診断を UTF-8 出力できる。"""
    if container_kind == "list":
        setting = []
        setting.append(setting)
    else:
        setting = {}
        setting["self"] = setting

    config_data["codex"]["model_providers"]["provider"] = {
        "settings": {"cycle": setting}
    }
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(config_data)

    assert exc_info.value.summary == "cmoc config が不正です。"
    suffix = "[0]" if container_kind == "list" else ".self"
    assert f"settings.cycle{suffix}:" in exc_info.value.detail
    assert "循環" in exc_info.value.detail
    render_error(exc_info.value).encode("utf-8")


def test_config_to_dict_rejects_invalid_in_memory_provider_setting() -> None:
    """型注釈を迂回した null も永続化境界では拒否する。"""
    config = CmocConfig()
    config.codex.model_providers["provider"] = CodexModelProviderConfig(
        {"setting": cast(JsonTomlValue, None)}
    )

    with pytest.raises(TypeError):
        config_to_dict(config)


@pytest.mark.parametrize("model", ["\x00", "\ud800"])
def test_config_to_dict_rejects_unusable_in_memory_model_name(model: str) -> None:
    """型注釈を迂回した model 名も永続化境界で拒否する。"""
    config = CmocConfig()
    config.codex.agent_calls["development_edit"] = CodexCallConfig(
        "openai", model, "high"
    )

    with pytest.raises(TypeError):
        config_to_dict(config)


def test_config_rejects_obsolete_recovery_setting(config_data) -> None:
    """旧設定を暗黙に無視しない。"""
    value = 4
    config_data["codex"]["num_try_falv_recovery"] = value
    with pytest.raises(CmocError) as exc_info:
        config_from_dict(config_data)

    assert exc_info.value.summary == "cmoc config が不正です。"
