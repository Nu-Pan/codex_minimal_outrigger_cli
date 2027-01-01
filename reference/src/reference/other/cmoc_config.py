"""
# cmoc config

- cmoc の挙動設定のうち、開発対象リポジトリごとに変わりうる事柄は `CmocConfig` に集約する
- `CmocConfig` は `{{work-root}}/.cmoc/gt/config.json` として永続化される
- `CmocConfig` を json にシリアライズする際、メンバーの順序は保持される
- 設定の構造・キー・既定値の委任元は [DEC-000020]
- 設定ファイルの新規生成は [SPC-000139]、保存済み設定の検証は [SPC-000127] を参照
- 呼び出し種別ごとの Codex 設定の選択と検証は [SPC-000067] を参照
- `{{work-root}}/.cmoc/gt/config.json` は人間によって編集・調整される
"""

# std
from dataclasses import dataclass, field

# JSON と TOML の両方で表現できる設定値
type JsonTomlValue = (
    str | int | float | bool | list[JsonTomlValue] | dict[str, JsonTomlValue]
)


@dataclass(frozen=True)
class CodexModelProviderConfig:
    """単一 model provider の provider-local Codex config。"""

    # provider-local key --> JSON/TOML 共通の設定値
    settings: dict[str, JsonTomlValue] = field(default_factory=dict)


@dataclass(frozen=True)
class CodexCallConfig:
    """各 Codex call へ直接渡す model provider・Model・Reasoning Effort の一組。"""

    # model provider ID
    model_provider: str

    # Model 名
    model: str

    # Reasoning Effort 名
    reasoning_effort: str


@dataclass(frozen=True)
class CmocConfig:
    """
    cmoc の設定 (config) を集約したクラス
    """

    # AI エージェント呼び出しの最大並列数
    num_parallel: int = field(default=8)

    # Codex CLI 関係の設定
    codex: "CmocConfigCodex" = field(default_factory=lambda: CmocConfigCodex())


@dataclass(frozen=True)
class CmocConfigCodex:
    """
    cmoc の設定 (config) のうち Codex CLI 向けの設定を集約したクラス
    """

    # model provider ID --> provider-local な Codex config
    model_providers: dict[str, CodexModelProviderConfig] = field(
        default_factory=lambda: {"openai": CodexModelProviderConfig()}
    )

    # agent_call_kind --> 直接設定
    # NOTE
    #   同じ呼び出し種別には一つの設定を使う [SPC-000067]。
    #   定額の利用枠に余裕がある前提で、判断の精度を優先し、作業ごとに推論量を調整する。
    agent_calls: dict[str, CodexCallConfig] = field(
        default_factory=lambda: {
            # decision apply の spec 同期は、実装を読まずに一度の呼び出しで判断するため品質を優先する。
            "spec_edit": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.3-astra",
                reasoning_effort="max",
            ),
            # realization 追従・refactor・feedback の修正で共有する [SPC-000067]。
            # 調査から検証までの精度と巡回の処理時間を考慮する。編集範囲は各リクエストで指定する。
            "development_edit": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.3-astra",
                reasoning_effort="xhigh",
            ),
            # 競合解消では両ブランチの変更意図を保つため、推論量を最大にする。
            "build_merge_conflict_resolution_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.3-astra",
                reasoning_effort="max",
            ),
            # 決定の相談・編集では、要求の照合と参照の整合性を重視する。
            "build_decision_assist_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.3-astra",
                reasoning_effort="max",
            ),
            # apply の形式修正では、機械検証だけでは確認できない参照の意図を保つ。
            "build_decision_format_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.3-astra",
                reasoning_effort="high",
            ),
            # feedback の同一性判定では、機械的な完全一致で判別できない報告の根拠を照合する。
            "build_feedback_issue_normalization_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.3-astra",
                reasoning_effort="xhigh",
            ),
            # 汎用 TUI では複雑な依頼への対応力と対話の応答性を両立する。
            "build_tui_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.3-astra",
                reasoning_effort="xhigh",
            ),
            # 重要事項の確認では、固定された report 全文の途中経過と最終結果を照合する。
            "build_primary_report_review_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.3-astra",
                reasoning_effort="high",
            ),
            # quota だけの回復確認では、指定された短い応答を求めるため推論量を抑える。
            "build_quota_availability_probe_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6-luna",
                reasoning_effort="low",
            ),
        }
    )
