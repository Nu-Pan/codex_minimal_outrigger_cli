# [SPC-000065] Codex model provider

## [SPC-000066] goal

- 呼び出し種別に対応する設定を使う [SPC-000067]。実装の編集方針の揺れと修正コストを抑えるために設定を共有する場合も、編集範囲や出力の条件は作業ごとの定義 [DEC-000022] で決まる
- Codex CLI が受理する名前を意味を変えずに渡し、cmoc 固有の論理分類や変換を介在させない

## [SPC-000067] agent call ごとの直接設定

通常の agent call は、builder が指定した `AgentCallParameter.agent_call_kind` をそのまま設定取得キーとし、`CmocConfigCodex.agent_calls` の対応する一つの entry から設定を直接取得する。設定キーを builder 関数名から推測しない。設定取得の例外は、回復確認時の設定の例外 [SPC-000069] に限定する。取得した設定を二つの agent call で共用する TUI の経路は、TUI 起動時の設定の確定 [SPC-000068] に従う。

- `decision apply` の realization 追従、`realization refactor` の調査・改善、feedback の issue remediation は `realization_edit` の設定を共有する。`decision apply` の spec 同期には独立した `spec_edit` を使う [DEC-000022]
- run join と session join の競合解消 call は、共通 request builder が指定する一つの `agent_call_kind` で設定を共有する。run join は workload の自動 join と明示的な `cmoc run join` の両方を含む。共通 builder と各 join の入力は競合解消の呼び出し [DEC-000022] に従う
- `decision assist` は `build_decision_assist_request`、`decision apply` の形式検証・修正は `build_decision_format_request` の設定を使う。汎用 TUI、feedback normalization、primary report の重要事項確認、および quota availability probe は、それぞれ独立した個別設定を持つ
- `agent_calls` のキー集合は作業ごとの builder [DEC-000022] が返す `agent_call_kind` の集合と一致させる。共有設定を使う作業ごとに別の entry や上書きを設けない
- 共有設定と各個別設定は、model provider ID、Model 名、および Reasoning Effort 名を必須の直接文字列として持つ
- 共有設定、必要な個別設定、または provider 定義が欠落しているか、定められた構造・型・値の制約・参照整合性を満たさない場合は、値を推測せず Codex CLI の起動前にエラーとする。`agent_calls` に旧キーが残る場合も含め、キーの過不足や provider 定義の欠落には手動修正を案内する。`agent_call_kind` と異なるキーや既定値で代用しない
- primary report の重要事項確認には、確認対象に含まれる本命 call の設定を流用しない。call の責務と builder は、重要事項の確認用呼び出し [SPC-000104] に従う
- cmoc は、三つの直接文字列について、別名への解決、近い値への丸め、または fallback を行ってはならない
- cmoc は、Model、Reasoning Effort、および model provider の組み合わせに対する互換性検査や allowlist を持たない
- Codex CLI が設定を拒否した場合、非対話 call は `codex exec` 失敗時の処理 [SPC-000048] に従う。TUI process は対話再開時のプロセス [SPC-000078] に従う
- Structured Output の補正、retry、および回復待ち後の再開を個別の設定単位にしてはならない
- 読み書きの指示に基づく自動復旧の試行回数 [DEC-000110] は設定に含めない。`codex` 直下に `CmocConfigCodex` が定義しない項目があれば、通常の構造検証で起動前に拒否する。該当キーを示して手動での除去を案内し、保存された設定は書き換えない。
- 設定構造、field 名、型と既定値は保存設定の定義 [DEC-000020] に従う。受理する設定キーと各 entry の既定値は `CmocConfigCodex.agent_calls` を使う
- 取得した設定を Codex CLI の argv へ反映し、同じ agent call で維持する規則は、provider・モデル・推論設定の指定 [SPC-000024] を正本とする

### [SPC-000068] TUI 起動での設定の確定

汎用 TUI と `decision assist` では、初回 exec の開始時に、元の workload の `agent_call_kind` に対応する model provider・Model・Reasoning Effort・provider-local 設定を取得して確定する。初回 exec と自動移行先 TUI は別の agent call だが、その確定値を共用し、移行時には再取得しない。一回の起動操作の途中で設定が変わることを避けるためである。

後日の公開 `cmoc resume` は、再開時点の同じ workload の設定を取得する。`resume` 専用の agent call 種別や設定 entry は設けない。

共用するのは設定値であり、process の接続や実行 context ではない。各 process への設定適用と MCP・通知の準備は、プロセスごとの資源準備 [SPC-000079] に従う。

### [SPC-000069] 回復確認 probe の設定例外

一時障害の回復確認では、異なる条件での成功を、停止した呼び出しの復旧と誤認しないことを目的とする。対象の probe は独立した agent call のまま、probe 自身の設定 entry から取得する規則の例外として、停止した呼び出しで確定済みの model provider、Model、Reasoning Effort、および provider-local 設定を使用し、同じ認証適用先を確認する。

この例外は、一時障害による待機と、quota 待機から一時障害の確認へ切り替えた場合に適用する。一時障害の確認を始めた後に理由が quota へ変わっても、停止した呼び出しを再開するまで同じ確認条件を維持する。異なる条件での probe 成功を、その呼び出しの一時障害の復旧確認として使ってはならない。

一時障害の確認を含まない quota 待機では、quota availability probe 自身の `agent_call_kind` に対応する設定を使用する。待機理由の変更と確認結果の共有には回復待ちと再開の規則 [SPC-000058] を適用し、異なる確認条件の結果を混同しない。

この例外は、通常の作業呼び出しの設定取得・固定、probe の読み取り専用という境界、または provider に対する責務を変更しない。認証の解釈・更新は Codex CLI に委ね、cmoc が認証情報を解釈して複製・更新することは要求しない。

## [SPC-000070] provider 定義

- provider 定義 mapping は、model provider ID を単一 provider の provider-local 設定へ対応付ける
- 各 provider-local 設定は、provider-local key を null 以外の値へ対応付ける。値は JSON と TOML の双方へ一意に符号化できなければならない
- `model_provider="openai"` は Codex CLI の組み込み既定 provider を選択する直接の provider ID とする
- `openai` を cmoc 固有の論理名または sentinel として扱わず、別の provider ID へ変換してはならない
- Codex CLI の組み込み model provider を明示的に選択する場合を含め、provider-local 設定が不要な provider は空の provider-local 設定を持ってよい
- cmoc は model provider ID の allowlist または provider 固有 schema を持たず、Codex CLI が受理する model provider ID と provider-local key を許容する
- provider-local key は選択した provider の定義直下に属する key だけを表し、完全な Codex config path や provider 外の設定を含めてはならない
- provider-local 設定にも、Git で共有する設定の秘密情報に関する制限 [SPC-000138] を適用する。例えば認証用の環境変数を名前で指定する場合、設定には変数名を保存し、変数の値に展開しない

## [SPC-000071] cmoc の責務境界

- cmoc は、設定された直接文字列と provider-local 設定を Codex CLI へ渡すところまでを責務とする
- cmoc は model provider の取得、配置、起動、停止、診断、修復、直接の疎通確認、model pull、cache 管理、または GPU 推論確認を行わない。Codex CLI を介した回復確認は、回復確認 probe [SPC-000057] の範囲に限定する
- model provider の稼働、応答品質、provider-local 設定の意味、および認証要件は cmoc の保証対象外とし、Codex CLI と選択した model provider に委ねる

## [SPC-000072] non-goal

- model provider の設定や設定の共有を理由に、各 workload の意味・権限・prompt・call 数、sandbox、file access policy、network access、または通知設定を変更することは目的としない
- 編集できる区分から設定キーを推測しない。例えば、feedback の修正と join の競合解消は spec と realization を編集できるが、異なる設定を使う [SPC-000067]
- 汎用 profile 機構は設けない
- `codex` 配下では旧設定との互換対応、移行、旧形式の読み込み、または旧 key 専用の検出・診断・案内は行わず、現行の設定構造だけを生成・検証する。ファイル直下の旧検索設定の扱いは保存済み設定の検証 [SPC-000127] に従う
