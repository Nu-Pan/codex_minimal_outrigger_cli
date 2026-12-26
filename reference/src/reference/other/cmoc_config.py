"""
# cmoc config

- cmoc の挙動設定のうち、開発対象リポジトリごとに変わりうる事柄は `CmocConfig` に集約する
- `CmocConfig` は `{{work-root}}/.cmoc/gt/config.json` として永続化される
- `CmocConfig` を json にシリアライズする際、メンバーの順序は保持される
- 検索設定の既定値と制約は [DEC-000020]、候補数の範囲は [DEC-000023] の委任先を参照
- 設定の生成・検索設定の補完と保存済み設定の検証は [DEC-000067] に従う
- 呼び出し種別ごとの Codex 設定の選択と検証は [DEC-000094] に従う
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
    #   同じ呼び出し種別には一つの設定を使う [DEC-000094]。
    agent_calls: dict[str, CodexCallConfig] = field(
        default_factory=lambda: {
            # decision apply の spec 同期は、実装を読まずに一度の呼び出しで判断するため品質を優先する。
            "spec_edit": CodexCallConfig(
                model_provider="openai",
                model="gpt-6-astra",
                reasoning_effort="max",
            ),
            # realization 追従・refactor・feedback の修正で共有する [DEC-000126]。
            # 編集方針の揺れを抑え、反復時の費用も考慮する。編集範囲は各リクエストで指定する。
            "realization_edit": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.1-sol",
                reasoning_effort="xhigh",
            ),
            # NOTE
            #   ここでミスるとブランチ上の作業結果がぶち壊しになる
            #   リスクを鑑みて、品質が至上命題
            "build_merge_conflict_resolution_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6-astra",
                reasoning_effort="max",
            ),
            # NOTE
            #   人間が直接読む文章を出すので、品質が至上命題
            "build_decision_plan_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6-astra",
                reasoning_effort="max",
            ),
            # NOTE
            #   plan と apply に共通する decision の形式検証・修正用。
            #   decision の形式修正は、半分機械的な修正なので、性能は妥協可能
            "build_decision_format_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.1-sol",
                reasoning_effort="max",
            ),
            # feedback の同一性判定。修正とは別の呼び出し種別を使う。
            "build_feedback_issue_normalization_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.1-sol",
                reasoning_effort="max",
            ),
            # NOTE TUI で人間とターンを回すので品質が至上命題
            "build_tui_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6-astra",
                reasoning_effort="max",
            ),
            # NOTE report 全文の重要事項確認を独立した call 種別として調整する。
            "build_primary_report_review_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6.1-sol",
                reasoning_effort="max",
            ),
            # NOTE 終了結果だけを使う probe なので、一番安いモデルなら何でも良い
            "build_quota_availability_probe_request": CodexCallConfig(
                model_provider="openai",
                model="gpt-6-luna",
                reasoning_effort="low",
            ),
        }
    )
