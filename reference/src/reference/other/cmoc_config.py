"""
# cmoc config

- cmoc の挙動設定のうち、開発対象リポジトリごとに変わりうる事柄は `CmocConfig` に集約する
- `CmocConfig` は `{{work-root}}/.cmoc/gt/config.json` として永続化される
- `CmocConfig` を json にシリアライズする際、メンバーの順序は保持される
- 検索設定の既定値と制約は [DEC-000020]、候補数の範囲は [DEC-000023] の委任先を参照
- 設定の生成・検索設定の補完は [SPC-000139]、保存済み設定の検証は [SPC-000127] を参照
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
class DocumentSearchConfig:
    """検索 tuning の型・制約と、生成・補完に使う暫定既定値。

    NOTE
        int の項目は JSON 整数、float の項目は有限の JSON 数値とする。
        bool を数値として受理しない。chunk_overlap_tokens 以外は正数、
        chunk_overlap_tokens は 0 以上 chunk_tokens 未満。
        candidate_count は `{{cmoc-root}}/reference/src/reference/mcp/document_search.py` の
        SEARCH_CANDIDATE_COUNT_MIN 以上 SEARCH_CANDIDATE_COUNT_MAX 以下。
        chunk_tokens は embedding_context_tokens より小さくし、
        本文以外の入力の余地を残す。この大小関係だけで入力全体の収容を保証せず、
        文書・query それぞれに入力整形・特殊 token を加えた実入力が
        embedding tokenizer の context 上限内に収まることも検証する。
    """

    chunk_tokens: int = 512
    chunk_overlap_tokens: int = 64
    candidate_count: int = 50
    embedding_context_tokens: int = 2048
    batch_tokens: int = 512
    threads: int = 4
    startup_timeout_seconds: float = 120.0
    request_timeout_seconds: float = 600.0
    shutdown_grace_seconds: float = 5.0
    resource_wait_timeout_seconds: float = 600.0
    sync_no_progress_timeout_seconds: float = 60.0
    post_sync_search_timeout_seconds: float = 300.0
    search_request_timeout_seconds: float = 3600.0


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

    # 新規生成用の既定状態。保存済み入力の検証規則はモジュール docstring の参照先に従う。
    document_search: DocumentSearchConfig = field(default_factory=DocumentSearchConfig)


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
            "realization_edit": CodexCallConfig(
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
