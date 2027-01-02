"""cmoc 設定の検証、JSON 変換、読み書き、同期を担う。"""

import json
import math
import re
from collections.abc import Container
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, NoReturn

from reference.other.cmoc_config import (
    CodexCallConfig,
    CodexModelProviderConfig,
    JsonTomlValue,
)

from config.cmoc_config import (
    CmocConfig,
    CmocConfigCodex,
)

from .runtime_errors import CmocError
from .runtime_paths import config_path
from .runtime_secrets import contains_secret

# 固定の項目集合だけを正本から導出し、入力ごとの検証では再構築しない。
_CONFIG_RECORD_FIELDS = {
    config_type: frozenset(field.name for field in fields(config_type))
    for config_type in (
        CmocConfig,
        CmocConfigCodex,
        CodexCallConfig,
        CodexModelProviderConfig,
    )
}
_AGENT_CALL_KINDS = frozenset(CmocConfigCodex().agent_calls)


class _OversizedInteger:
    """JSON 整数のうち Python の十進変換上限を超えたものを区別する。"""


def _parse_integer(literal: str) -> int | _OversizedInteger:
    # JSON としては正しい。旧キーの値を無視できるよう、拒否は項目の検証時に行う。
    try:
        return int(literal)
    except ValueError:
        return _OversizedInteger()


def _member_suffix(key: str | int) -> str:
    # 空のキー、ドットや制御文字などを含むキーは一つの名前として示す。
    if isinstance(key, str) and key.isidentifier():
        return f".{key}"
    return f"[{json.dumps(key)}]"


def _check_unicode(value: str) -> None:
    # 診断には不正なコード単位だけを示し、文字列全体は転記しない。
    if not value.isascii():
        for character in value:
            if 0xD800 <= ord(character) <= 0xDFFF:
                raise TypeError(
                    f"単独のサロゲート {ascii(character)} を含まない文字列が必要です"
                )


def _check_name(value: object, field: str) -> None:
    # 空白だけの名前は拒否し、受理した文字列は加工せず渡す。
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"{field}: 空白以外の文字を含む文字列が必要です")
    if not value.isascii():
        validate_json_toml_value(value, field=field)


def _provider_path(provider_id: str) -> str:
    # 定義のキーには、参照する側と同じ名前の制約を適用する。
    if not isinstance(provider_id, str):
        raise TypeError("codex.model_providers: ID には文字列が必要です")
    field = "codex.model_providers" + _member_suffix(provider_id)
    _check_name(provider_id, field)
    return field


def _check_call(kind: str, call: CodexCallConfig, providers: Container[str]) -> None:
    # 読み込みと保存のどちらでも呼び出し種別と項目名を示す。
    field = f"codex.agent_calls.{kind}"
    _check_name(call.model_provider, f"{field}.model_provider")
    _check_name(call.model, f"{field}.model")
    _check_name(call.reasoning_effort, f"{field}.reasoning_effort")
    # model だけは --model の argv に直接渡す。
    if "\x00" in call.model:
        raise TypeError(f"{field}.model: NUL を含まない文字列が必要です")
    if call.model_provider not in providers:
        raise TypeError(
            f"{field}.model_provider: codex.model_providers に定義した ID が必要です"
        )


def _config_object(
    value: object, field: str, names: frozenset[str] | None = None
) -> dict[str, Any]:
    """設定の object を検証し、固定項目があれば正本と照合する。"""
    # 正常な設定では差分集合を作らず、不一致のときだけ項目を診断する。
    if not isinstance(value, dict):
        raise TypeError(f"{field}: object が必要です")
    keys = value.keys()
    if names is not None and keys != names:
        # キーを取り違えた場合は、追加と除去の両方を一度に案内する。
        problems = [
            f"{field}.{key}: 必須項目がありません。手動で追加してください"
            for key in sorted(names - keys)
        ]
        for key in sorted(keys - names, key=str):
            if not isinstance(key, str):
                raise TypeError(f"{field}: object のキーには文字列が必要です")
            path = field + _member_suffix(key)
            problems.append(f"{path}: 未知の項目です。手動で除去してください")
        raise TypeError("\n".join(problems))
    return value


def _num_parallel(value: object) -> int:
    # 桁数超過は型違いと区別し、bool は整数として扱わない。
    if isinstance(value, _OversizedInteger):
        raise TypeError("config.num_parallel: Python の十進変換上限内の整数が必要です")
    if type(value) is not int:
        raise TypeError("config.num_parallel: 整数が必要です")
    return value


@dataclass(frozen=True)
class ConfigSyncResult:
    """doctor が検証した設定と、ファイルを新規生成したかどうか。"""

    config: CmocConfig
    generated: bool


def _record_to_dict(
    record: CmocConfig | CmocConfigCodex | CodexModelProviderConfig | CodexCallConfig,
) -> dict[str, Any]:
    # 検証で復元する provider 設定を再帰的に複製せず、正本の一階層だけを変換する。
    return {field.name: getattr(record, field.name) for field in fields(record)}


def config_to_dict(config: CmocConfig) -> dict[str, Any]:
    """正本 config 型を、永続化 JSON の object 境界へ変換する。"""
    # 各階層のキーとメンバー順を正本から取得し、入れ子は検証済みの辞書に置き換える。
    _num_parallel(config.num_parallel)
    _config_object(config.codex.agent_calls, "codex.agent_calls", _AGENT_CALL_KINDS)
    _config_object(config.codex.model_providers, "codex.model_providers")
    providers = {}
    for provider_id, provider_config in config.codex.model_providers.items():
        field = _provider_path(provider_id)
        if not isinstance(provider_config, CodexModelProviderConfig):
            raise TypeError(f"{field}: CodexModelProviderConfig が必要です")
        provider = _record_to_dict(provider_config)
        provider["settings"] = _provider_settings(provider_config.settings, field)
        providers[provider_id] = provider

    # 出力する provider と各 call の参照整合性を確認する。
    calls = {}
    for kind, call in config.codex.agent_calls.items():
        if not isinstance(call, CodexCallConfig):
            raise TypeError(f"codex.agent_calls.{kind}: CodexCallConfig が必要です")
        _check_call(kind, call, providers)
        calls[kind] = _record_to_dict(call)

    # メンバーの位置を変えずに、各階層の変換結果を組み込む。
    codex = _record_to_dict(config.codex)
    codex["model_providers"] = providers
    codex["agent_calls"] = calls
    data = _record_to_dict(config)
    data["codex"] = codex
    return data


def _validate_json_toml_value(
    item: object, path: list[str | int], active_containers: set[int] | None
) -> JsonTomlValue:
    """呼び出しごとの巡回状態を使い、循環 container も拒否する。"""
    # 関数は共有し、設定の各文字列を検証するたびに自己参照 closure を作らない。
    if isinstance(item, str):
        _check_unicode(item)
        return item
    if isinstance(item, bool):
        return item
    # 十進変換上限を超えた整数も TOML の範囲外として診断する。
    if type(item) is int and -(2**63) <= item < 2**63:
        return item
    if type(item) is int or isinstance(item, _OversizedInteger):
        raise TypeError("符号付き 64 bit の範囲内の整数が必要です")
    if isinstance(item, float):
        # NaN と infinity は JSON value ではない。
        if not math.isfinite(item):
            raise TypeError("有限の数値が必要です")
        return item
    if isinstance(item, (list, dict)):
        # scalar の検証には巡回状態を用意せず、最初の container だけで作る。
        if active_containers is None:
            active_containers = set()
        identity = id(item)
        if identity in active_containers:
            raise TypeError("循環参照を含まない値が必要です")
        active_containers.add(identity)
        try:
            # 正常に戻った要素だけ経路から外し、例外時には問題箇所を残す。
            if isinstance(item, list):
                items = []
                for i, element in enumerate(item):
                    path.append(i)
                    items.append(
                        _validate_json_toml_value(element, path, active_containers)
                    )
                    path.pop()
                return items
            restored: dict[str, JsonTomlValue] = {}
            for key, element in item.items():
                if not isinstance(key, str):
                    raise TypeError("object のキーには文字列が必要です")
                path.append(key)
                _check_unicode(key)
                restored[key] = _validate_json_toml_value(
                    element, path, active_containers
                )
                path.pop()
            return restored
        finally:
            active_containers.remove(identity)
    raise TypeError("null 以外の JSON/TOML 共通値が必要です")


def validate_json_toml_value(value: object, *, field: str = "value") -> JsonTomlValue:
    """JSON と TOML の共通値を復元し、不正な場合は field からの位置を示す。"""
    # 深い値でも、各階層でパス全体を複製せず失敗時にだけ組み立てる。
    path: list[str | int] = []
    try:
        return _validate_json_toml_value(value, path, None)
    except TypeError as exc:
        location = field + "".join(map(_member_suffix, path))
        raise TypeError(f"{location}: {exc}") from exc
    except RecursionError as exc:
        # 深すぎる経路は先頭の設定名までに絞る。
        location = field + (_member_suffix(path[0]) if path else "")
        raise TypeError(f"{location}: 値の入れ子を浅くしてください") from exc


def _provider_settings(data: object, provider: str) -> dict[str, JsonTomlValue]:
    # 設定の直下と入れ子で、キーと値に同じ制約を適用する。
    field = f"{provider}.settings"
    settings = validate_json_toml_value(_config_object(data, field), field=field)
    assert isinstance(settings, dict)
    return settings


def _model_provider_map_from_dict(
    data: object,
) -> dict[str, CodexModelProviderConfig]:
    """provider-local 設定を型検証済みの正本設定型へ戻す。"""
    # 任意の provider ID と、その直下の固定項目を区別する。
    providers = _config_object(data, "codex.model_providers")
    restored = {}
    for provider_id, value in providers.items():
        field = _provider_path(provider_id)
        value = _config_object(
            value, field, _CONFIG_RECORD_FIELDS[CodexModelProviderConfig]
        )
        restored[provider_id] = CodexModelProviderConfig(
            _provider_settings(value["settings"], field)
        )
    return restored


def _agent_call_map_from_dict(
    data: object, providers: Container[str]
) -> dict[str, CodexCallConfig]:
    """正本の種別集合と各 call の必須文字列を補完せず復元する。"""
    # 正本とキーが一致した場合だけ、そのままコンストラクターへ渡す。
    calls = _config_object(data, "codex.agent_calls", _AGENT_CALL_KINDS)
    restored = {}
    for kind, value in calls.items():
        value = _config_object(
            value, f"codex.agent_calls.{kind}", _CONFIG_RECORD_FIELDS[CodexCallConfig]
        )
        call = CodexCallConfig(**value)
        _check_call(kind, call, providers)
        restored[kind] = call
    return restored


def _current_settings(data: dict[str, Any]) -> dict[str, Any]:
    # 旧キーはファイル直下だけで無視し、元の JSON と呼び出し元の辞書は保つ。
    if isinstance(data, dict) and "document_search" in data:
        data = data.copy()
        del data["document_search"]
    return data


def config_from_dict(data: dict[str, Any]) -> CmocConfig:
    """現行の設定構造と参照整合性を検証し、補完せず復元する。"""
    # 検証とエラー表示の対象を現行設定に限る。
    data = _current_settings(data)
    try:
        data = _config_object(data, "config", _CONFIG_RECORD_FIELDS[CmocConfig])
        codex_data = _config_object(
            data["codex"], "codex", _CONFIG_RECORD_FIELDS[CmocConfigCodex]
        )
        model_providers = _model_provider_map_from_dict(codex_data["model_providers"])
        agent_calls = _agent_call_map_from_dict(
            codex_data["agent_calls"], model_providers
        )

        return CmocConfig(
            num_parallel=_num_parallel(data["num_parallel"]),
            codex=CmocConfigCodex(
                model_providers=model_providers,
                agent_calls=agent_calls,
            ),
        )
    except (RecursionError, TypeError, ValueError) as exc:
        # 設定全体を再走査・表示せず、検証時に特定した箇所と条件だけを伝える。
        raise CmocError(
            "cmoc config が不正です。",
            ["{{work-root}}/.cmoc/gt/config.json を手動で修正してください。"],
            f"reason: {exc}",
        ) from exc


def _reject_symlinked_config_path(path: Path) -> None:
    """config path の symlink 経由アクセスを拒否する。"""
    # {{work-root}}/reference/src/reference/other/cmoc_config.py
    # config は work-root 内の tracked file なので、link 先の設定を読み書きしない。
    current = path.absolute()
    while (parent := current.parent) != current:
        if current.is_symlink():
            raise CmocError(
                "cmoc config path は symlink 経由で扱えません。",
                [
                    "config.json と親 directory を通常の file/directory に戻してから再実行してください。"
                ],
                str(current),
            )
        current = parent


_CREDENTIAL_FIELDS = frozenset(
    {
        "api_key",
        "apikey",
        "x_api_key",
        "authorization",
        "access_token",
        "refresh_token",
        "bearer_token",
        "experimental_bearer_token",
        "token",
        "secret",
        "client_secret",
        "password",
        "private_key",
    }
)


class _TrackedObject(dict[str, Any]):
    """追跡前の検査が済むまで、後の同名キーで隠れた値も親の下に保つ。"""

    def __init__(self, pairs: list[tuple[str, Any]]) -> None:
        # 設定としては最後の値を使い、Git へ渡す原文の検査には全項目を使う。
        super().__init__(pairs)
        self.pairs = pairs


type _FieldPath = tuple[str | int, ...]


def _is_env_http_headers(path: _FieldPath) -> bool:
    # provider 設定直下の一つのキーだけが、ヘッダー値を環境変数名で指定する。
    match path:
        case ("codex", "model_providers", str(), "settings", "env_http_headers"):
            return True
        case _:
            return False


def _secret_field(data: dict[str, Any]) -> _FieldPath | None:
    """秘密情報が疑われる項目の位置を返す。"""
    # 表示用に連結すると、ドットを含むキーと入れ子の区別がつかなくなる。
    pending: list[tuple[_FieldPath, object]] = [((), data)]
    while pending:
        field, value = pending.pop()
        if isinstance(value, dict):
            items = value.pairs if isinstance(value, _TrackedObject) else value.items()
            for key, child in items:
                # キー自体が秘密情報ならその親までに表示を限定する。
                if contains_secret(key):
                    return field
                child_field = (*field, key)
                # 環境変数で渡すヘッダーの値は変数名。実際の値には展開しない。
                if (
                    isinstance(child, str)
                    and child.strip()
                    and key.lower().replace("-", "_") in _CREDENTIAL_FIELDS
                    and not _is_env_http_headers(field)
                ):
                    return child_field
                pending.append((child_field, child))
        elif isinstance(value, list):
            pending.extend(((*field, i), item) for i, item in enumerate(value))
        elif isinstance(value, str) and contains_secret(value):
            return field
    return None


def _check_shared_config(path: Path, data: dict[str, Any]) -> None:
    """保存や追跡の前に設定全体を調べ、秘密情報の位置だけを伝える。"""
    # 修正箇所を示し、設定の値や元の JSON は診断に含めない。
    location = _secret_field(data)
    if location is not None:
        field = "config" + "".join(map(_member_suffix, location))
        raise CmocError(
            "Git で共有する設定に秘密情報を検出しました。",
            [f"{path} の {field} から秘密情報を取り除き、手動で修正してください。"],
            f"path: {path}\nitem: {field}",
        )


def write_config(path: Path, config: CmocConfig) -> None:
    """config JSON を人間が確認しやすい安定した表現で保存する。"""
    _reject_symlinked_config_path(path)
    # {{work-root}}/spec/app_spec/error_handling.md
    # FIFO などを open して command が停止しないよう、既存 path は regular file に限る。
    if path.exists() and not path.is_file():
        raise CmocError(
            "cmoc config path は通常ファイルではありません。",
            [
                "config.json を通常の file に戻してから再実行してください。",
            ],
            str(path),
        )
    # 既定値でも書き出し前に共有可能な設定かを検証する。
    data = config_to_dict(config)
    _check_shared_config(path, data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def read_config_text(path: Path) -> str:
    """通常ファイルの設定を読み、Git との照合に使う改行を保持する。"""
    # 設定の読み込みと Git に渡す内容の検査で同じ境界を使う。
    _reject_symlinked_config_path(path)
    # {{work-root}}/spec/app_spec/error_handling.md
    # 特殊 file を read_text する前に拒否し、設定読み込みを即時に失敗させる。
    if not path.is_file():
        if not path.exists():
            raise CmocError(
                "cmoc の設定ファイルが存在しません。",
                [
                    f"対象 work-root ({path.parents[2]}) で cmoc doctor を実行してください。"
                ],
                f"path: {path}",
            )
        raise CmocError(
            "cmoc config JSON を読み込めません。",
            ["{{work-root}}/.cmoc/gt/config.json を通常の file に修正してください。"],
            str(path),
        )

    # 元ファイルを再保存せず、追跡済みの CRLF もそのまま照合する。
    try:
        return path.read_text(encoding="utf-8", newline="")
    except (OSError, UnicodeError) as exc:
        raise CmocError(
            "cmoc config JSON を読み込めません。",
            [f"{path} の読み取り権限と文字エンコーディングを手動で確認してください。"],
            f"path: {path}\nreason: {exc}",
        ) from exc


def parse_config_json(
    path: Path, content: str, *, for_tracking: bool
) -> dict[str, Any]:
    """利用時は現行設定、Git への追加時は原文全体の秘密情報を検査する。"""

    def reject_non_json_constant(value: str) -> NoReturn:
        # parse_constant には位置が渡らない。違反時だけ引用文字列を飛ばして位置を補う。
        tokens = re.finditer(r'"(?:[^"\\]++|\\.)*+"|NaN|-?Infinity', content)
        position = next(token.start() for token in tokens if token[0] == value)
        raise json.JSONDecodeError(
            f"{value} は JSON の数値ではありません。数値は有限の値で指定してください",
            content,
            position,
        )

    # 追跡前には、重複キーも含めて設定全体での位置が確定してから検査する。
    try:
        data = json.loads(
            content,
            parse_constant=reject_non_json_constant,
            parse_int=_parse_integer,
            object_pairs_hook=_TrackedObject if for_tracking else None,
        )
    except (ValueError, RecursionError) as exc:
        raise CmocError(
            "cmoc config JSON を読み込めません。",
            [f"{path} の JSON 構文と文字エンコーディングを手動で修正してください。"],
            f"path: {path}\nreason: {exc}",
        ) from exc
    if not isinstance(data, dict):
        raise CmocError(
            "cmoc config の top-level は object である必要があります。",
            [f"{path} の top-level を object に手動で修正してください。"],
            f"path: {path}\nitem: <file>\nreason: top-level が object ではありません",
        )
    # 旧キーは設定として解釈せず、Git に新たに保存する場合だけ保護対象とする。
    _check_shared_config(path, data if for_tracking else _current_settings(data))
    return data


def load_config(root: Path) -> CmocConfig:
    """保存済み JSON を検証して config に復元する。"""
    # agent call と provider の参照も通常の復元処理で検証する。
    path = config_path(root)
    data = parse_config_json(path, read_config_text(path), for_tracking=False)
    try:
        return config_from_dict(data)
    except CmocError as exc:
        raise CmocError(
            exc.summary,
            [f"{path} の設定を手動で修正してください。"],
            f"path: {path}\n{exc.detail}",
        ) from exc


def sync_config(
    root: Path,
    *,
    repair_missing: bool = False,
) -> ConfigSyncResult:
    """既存設定を検証し、明示 doctor でファイルがないときだけ生成する。"""
    # 空ファイルや不正な設定は既存の入力として扱い、補完しない。
    path = config_path(root)
    if repair_missing and not path.exists():
        config = CmocConfig()
        write_config(path, config)
        return ConfigSyncResult(config, True)
    return ConfigSyncResult(load_config(root), False)
