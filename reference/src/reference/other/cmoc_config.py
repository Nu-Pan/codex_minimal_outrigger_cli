"""
# cmoc config

- cmoc の挙動設定のうち、開発対象リポジトリごとに変わりうる事柄は `CmocConfig` に集約する
- `CmocConfig` は `{{work-root}}/.cmoc/gt/config.json` として永続化される
- `CmocConfig` を json にシリアライズする際、メンバーの順序は保持される
- 検索設定の既定値と制約は [DEC-000020]、候補数の範囲は [DEC-000023] の委任先を参照
- 検索設定の暫定値の扱いは `{{cmoc-root}}/spec/app_spec/document_search.md` の
  「設定と未確定事項」を参照
- 設定の生成・検索設定の補完と保存済み設定の検証は [DEC-000067] に従う
- 検索設定の不正値の判定は `{{cmoc-root}}/spec/app_spec/doctor_preprocess.md` の
  「検索設定の検証と補完」に従う
- 呼び出し種別ごとの Codex 設定の選択と検証は [DEC-000094] に従う
- provider 固有のキーと値の制約は `{{cmoc-root}}/spec/app_spec/codex_model_provider.md` の
  「provider 定義」に従う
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
    #   ベンチマークスコア上、GPT-5.6 Astra は xhigh, max に知能差はほとんど無いが、料金差はきっちりある
    #   なので、GPT-5.6 Astra xhigh にして料金をケチりたい所だった。
    #   現実には xhigh だと取りこぼしがきになるので max で運用している。
    agent_calls: dict[str, CodexCallConfig] = field(
        default_factory=lambda: {
            # NOTE
            #   spec 編集のエージェント呼び出しの範囲内では機械的検証ができないので、モデルの一発出しの品質が重要
            #   よって gpt-6-astra を使う
            "spec_edit": CodexCallConfig(
                model_provider="openai",
                model="gpt-6-astra",
                reasoning_effort="max",
            ),
            # NOTE
            #   realization file の編集を主目的とする agent call で使用する共有設定。
            #   realization file を編集する知能を単一にすることで、編集合戦の回避を狙う。
            # NOTE
            #   サブエージェント同士のコンディションレースが発生する危険性があるので ultra は使わない。
            #   実装失敗は後で人間が尻を拭くことになるので避けてほしい。
            #   一度 xhigh で様子見。
            # NOTE
            #   realization の編集結果はテストによる機械的検証が可能なので Astra は間違いなく不要
            #   長時間反復実行でも使われるので、コスパは気にしておきたい
            #   よって gpt-6.1-sol が一番良い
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
            # NOTE
            #   feedback report の整理作業が反復的かつ機械的検証不能なので、モデルがアホだと暴走しやすい
            #   怖すぎるので Astra しか選べない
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

    # ファイルアクセス規定違反時のリカバリ試行回数
    num_try_falv_recovery: int = field(default=1)
