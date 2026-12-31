"""cmoc 設定の検証、JSON 変換、読み書き、同期を担う。"""

import json
import math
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


def _reject_non_json_constant(value: str) -> NoReturn:
    """JSON 仕様外の非有限数リテラルを設定 JSON から拒否する。"""
    raise ValueError(f"non-standard JSON constant: {value}")


def _model_name(value: Any) -> str:
    """Codex の専用 argv へ渡せる非空モデル名へ検証する。"""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise TypeError
    # {{work-root}}/spec/app_spec/codex_common_rule.md
    # model は TOML string ではなく --model の argv へそのまま渡すため、NUL と
    # Unicode surrogate を設定読み込み時に拒否して subprocess 起動失敗を防ぐ。
    validate_json_toml_value(value)
    return value


def _reasoning_effort_name(value: Any) -> str:
    """Codex の TOML override へ渡せる非空 reasoning effort 名へ検証する。"""
    if not isinstance(value, str) or not value.strip():
        raise TypeError
    validate_json_toml_value(value)
    return value


def _model_provider_id(value: Any) -> str:
    """Codex CLI へ直接渡せる必須の model provider ID を検証する。"""
    if not isinstance(value, str) or not value.strip():
        raise TypeError
    validate_json_toml_value(value)
    return value


def _config_object(value: Any, names: frozenset[str], field: str) -> dict[str, Any]:
    """正本で定義した項目集合と一致する object だけを受理する。"""
    # 正常な設定では差分集合を作らず、不一致のときだけ項目を診断する。
    if not isinstance(value, dict):
        raise TypeError(f"{field}: object が必要です")
    keys = value.keys()
    if keys != names:
        missing = names - keys
        if missing:
            raise TypeError(f"{field}.{sorted(missing)[0]}: 必須項目がありません")
        unknown = keys - names
        raise TypeError(
            f"{field}.{sorted(unknown, key=str)[0]}: 未知の項目です。手動で除去してください"
        )
    return value


def _config_int(value: Any) -> int:
    """永続化対象の int field が bool や別型に置き換わっていないか検証する。"""
    if type(value) is not int:
        raise TypeError
    return value


@dataclass(frozen=True)
class ConfigSyncResult:
    """doctor が検証した設定と、ファイルを新規生成したかどうか。"""

    config: CmocConfig
    generated: bool


def config_to_dict(config: CmocConfig) -> dict[str, Any]:
    """正本 config 型を、永続化 JSON の object 境界へ変換する。"""
    # 設定キーを正本から取得し、共有対象の個別上書きも通常の構造検証で拒否する。
    _config_object(config.codex.agent_calls, _AGENT_CALL_KINDS, "codex.agent_calls")
    model_providers: dict[str, dict[str, dict[str, JsonTomlValue]]] = {}
    for provider_id, provider_config in config.codex.model_providers.items():
        if not isinstance(provider_config, CodexModelProviderConfig):
            raise TypeError("invalid Codex model provider definition")
        normalized_provider_id = _model_provider_id(provider_id)
        settings: dict[str, JsonTomlValue] = {}
        for key, setting_value in provider_config.settings.items():
            if not isinstance(key, str):
                raise TypeError("invalid Codex model provider setting key")
            validate_json_toml_value(key)
            settings[key] = validate_json_toml_value(setting_value)
        model_providers[normalized_provider_id] = {"settings": settings}
    agent_calls: dict[str, dict[str, str]] = {}
    for agent_call_kind, call_config in config.codex.agent_calls.items():
        if not isinstance(call_config, CodexCallConfig):
            raise TypeError("invalid Codex agent call definition")
        if call_config.model_provider not in model_providers:
            raise TypeError(
                f"codex.agent_calls.{agent_call_kind}.model_provider: provider 定義がありません"
            )
        agent_calls[agent_call_kind] = {
            "model_provider": _model_provider_id(call_config.model_provider),
            "model": _model_name(call_config.model),
            "reasoning_effort": _reasoning_effort_name(call_config.reasoning_effort),
        }

    return {
        "num_parallel": _config_int(config.num_parallel),
        "codex": {
            "model_providers": model_providers,
            "agent_calls": agent_calls,
        },
    }


def _validate_json_toml_value(
    item: Any, active_containers: set[int] | None
) -> JsonTomlValue:
    """呼び出しごとの巡回状態を使い、循環 container も拒否する。"""
    # 関数は共有し、設定の各文字列を検証するたびに自己参照 closure を作らない。
    if isinstance(item, str):
        # TOML string は Unicode scalar value だけを受理する。
        # ASCII には surrogate がないので、文字単位の走査を省ける。
        if not item.isascii() and any(
            0xD800 <= ord(character) <= 0xDFFF for character in item
        ):
            raise TypeError
        return item
    if isinstance(item, bool):
        return item
    if type(item) is int:
        # TOML 1.0 の integer は signed 64 bit に限定される。
        if not -(2**63) <= item < 2**63:
            raise TypeError
        return item
    if isinstance(item, float):
        # NaN と infinity は JSON value ではない。
        if not math.isfinite(item):
            raise TypeError
        return item
    if isinstance(item, (list, dict)):
        # scalar の検証には巡回状態を用意せず、最初の container だけで作る。
        if active_containers is None:
            active_containers = set()
        identity = id(item)
        if identity in active_containers:
            raise TypeError
        active_containers.add(identity)
        try:
            if isinstance(item, list):
                return [
                    _validate_json_toml_value(element, active_containers)
                    for element in item
                ]
            restored: dict[str, JsonTomlValue] = {}
            for key, element in item.items():
                if not isinstance(key, str):
                    raise TypeError
                _validate_json_toml_value(key, active_containers)
                restored[key] = _validate_json_toml_value(element, active_containers)
            return restored
        finally:
            active_containers.remove(identity)
    raise TypeError


def validate_json_toml_value(value: Any) -> JsonTomlValue:
    """JSON と TOML の双方へ意味を変えず保存できる値を検証する。"""

    # 巡回状態は値ごとに隔離し、深さエラーは設定エラーへ変換する。
    try:
        return _validate_json_toml_value(value, None)
    except RecursionError as exc:
        # {{work-root}}/spec/app_spec/error_handling.md
        # 深すぎる provider-local container も設定エラーとして上位へ返す。
        raise TypeError("JSON/TOML value is too deeply nested") from exc


def _model_provider_map_from_dict(
    data: Any,
) -> dict[str, CodexModelProviderConfig]:
    """provider-local 設定を型検証済みの正本設定型へ戻す。"""
    if not isinstance(data, dict):
        raise TypeError
    restored = {}
    for provider_id, value in data.items():
        normalized_provider_id = _model_provider_id(provider_id)
        value = _config_object(
            value,
            _CONFIG_RECORD_FIELDS[CodexModelProviderConfig],
            f"codex.model_providers.{normalized_provider_id}",
        )
        settings = value["settings"]
        if not isinstance(settings, dict):
            raise TypeError
        restored_settings: dict[str, JsonTomlValue] = {}
        for key, setting in settings.items():
            if not isinstance(key, str):
                raise TypeError
            validate_json_toml_value(key)
            restored_settings[key] = validate_json_toml_value(setting)
        restored[normalized_provider_id] = CodexModelProviderConfig(restored_settings)
    return restored


def _agent_call_map_from_dict(
    data: Any,
) -> dict[str, CodexCallConfig]:
    """正本の種別集合と各 call の必須文字列を補完せず復元する。"""
    data = _config_object(data, _AGENT_CALL_KINDS, "codex.agent_calls")
    restored = {}
    for agent_call_kind, value in data.items():
        value = _config_object(
            value,
            _CONFIG_RECORD_FIELDS[CodexCallConfig],
            f"codex.agent_calls.{agent_call_kind}",
        )
        restored[agent_call_kind] = CodexCallConfig(
            model_provider=_model_provider_id(value["model_provider"]),
            model=_model_name(value["model"]),
            reasoning_effort=_reasoning_effort_name(value["reasoning_effort"]),
        )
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
        data = _config_object(data, _CONFIG_RECORD_FIELDS[CmocConfig], "config")
        codex_data = _config_object(
            data["codex"],
            _CONFIG_RECORD_FIELDS[CmocConfigCodex],
            "codex",
        )
        model_providers = _model_provider_map_from_dict(codex_data["model_providers"])
        agent_calls = _agent_call_map_from_dict(codex_data["agent_calls"])
        for kind, call in agent_calls.items():
            if call.model_provider not in model_providers:
                raise TypeError(
                    f"codex.agent_calls.{kind}.model_provider: provider 定義がありません"
                )

        return CmocConfig(
            num_parallel=_config_int(data["num_parallel"]),
            codex=CmocConfigCodex(
                model_providers=model_providers,
                agent_calls=agent_calls,
            ),
        )
    except (RecursionError, TypeError, ValueError) as exc:
        try:
            # {{work-root}}/spec/app_spec/error_handling.md
            # 不正 JSON には surrogate も含まれうるため、error report を UTF-8 で出力
            # できる ASCII escape へ変換する。
            if isinstance(exc, RecursionError) or isinstance(
                exc.__cause__, RecursionError
            ):
                # JSON 診断も再帰処理なので、深さエラー後の再走査を省く。
                detail = repr(data)
            else:
                detail = json.dumps(data, ensure_ascii=True, indent=2, default=repr)
        except RecursionError, TypeError, ValueError:
            detail = repr(data)
        detail = detail.encode("utf-8", "backslashreplace").decode("utf-8")
        raise CmocError(
            "cmoc config が不正です。",
            ["{{work-root}}/.cmoc/gt/config.json を確認してから再実行してください。"],
            f"reason: {exc}\n{detail}",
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


def _secret_field(data: dict[str, Any]) -> str | None:
    """秘密情報が疑われる項目の位置を返す。"""
    # 検証エラーの詳細に値が入る前に、任意の入れ子も調べる。
    pending: list[tuple[str, object]] = [("config", data)]
    while pending:
        field, value = pending.pop()
        if isinstance(value, dict):
            for key, child in value.items():
                # キー自体が秘密情報ならその親までに表示を限定する。
                if contains_secret(key):
                    return field
                child_field = f"{field}.{key}"
                # 環境変数で渡すヘッダーの値は変数名。実際の値には展開しない。
                if (
                    isinstance(child, str)
                    and child.strip()
                    and not field.endswith(".env_http_headers")
                    and key.lower().replace("-", "_") in _CREDENTIAL_FIELDS
                ):
                    return child_field
                pending.append((child_field, child))
        elif isinstance(value, list):
            pending.extend((f"{field}[{i}]", item) for i, item in enumerate(value))
        elif isinstance(value, str) and contains_secret(value):
            return field
    return None


def _check_shared_config(path: Path, data: dict[str, Any]) -> None:
    """保存や追跡の前に設定全体を調べ、秘密情報の位置だけを伝える。"""
    # 修正箇所を示し、設定の値や元の JSON は診断に含めない。
    field = _secret_field(data)
    if field is not None:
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

    def checked_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        # 重複キーで隠れた値も、原文のまま Git に追加され得る。
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                _check_shared_config(path, {key: result[key]})
            result[key] = value
        return result

    try:
        data = json.loads(
            content,
            parse_constant=_reject_non_json_constant,
            object_pairs_hook=checked_object if for_tracking else None,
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
