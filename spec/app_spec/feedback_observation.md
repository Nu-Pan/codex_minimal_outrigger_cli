# [SPC-000206] feedback observation の収集

本書は、observation の報告基準、収集経路、受け入れ検査、機械的検出、および raw 保存を定める。収集時には、issue identity、remediation の可否、および問題の現在状態を判断しない。

## [SPC-000207] agent による報告

### [SPC-000208] 報告の適用範囲

本節の報告義務は、reporter の提供を有効にした agent call に適用する。意図的な非提供は、提供が有効な call で reporter を利用できない障害とは区別する。

提供判断、無効化対象への参照、prompt 注入の整合、および実効設定の管理は、feedback の報告と収集 [SPC-000032] に従う。意図的に無効にした call に、報告義務や代替の報告経路を要求しない。

### [SPC-000209] 報告基準

新規報告と既存 issue の修正・再確認では、観測時点の根拠と作業範囲に共通の判定基準 [DEC-000021] を適用する。修正・再確認では、現在も問題が残っているかを別に判断する [SPC-000387]。仕様の具体化 [SPC-000270] や実装方法の選択 [SPC-000271] に裁量があるだけでは問題としない。

realization の作業中に見つかった仕様自体の問題に限り、共通条件に加えて追加条件のいずれかを満たす必要がある。例えば、汎用 TUI で spec だけの変更を依頼された場合 [SPC-000501] は、指示文に追加条件があっても共通条件だけで判定する。エージェントの報告を再確認するときも、観測元の作業・段階と当時の権限 [SPC-000215] を申告された制約と照らし合わせる。

参照切れや委任先の欠落で従うべき条件が分からない場合は、観測元で確認した参照元、欠けた参照先、判断できない条件を根拠に含める。例えば spec から削除済みの決定へ参照が残っている場合には、参照元の項目と本文に書かれた ID を示す。検索の成功ゼロ件や権限による未確認だけで欠落と判定しない [DEC-000012]。

観測元では報告対象を発見した時点で reporter を使用し、その後も可能な限り本命 workload を継続する。報告対象がなければ、feedback 用の出力や reporter call を行わない。

報告の成功・失敗を、セッションの中断・続行の判断根拠にしてはならない。reporter の利用不能または submission の拒否は、本命 workload の成功条件を変更しない。

### [SPC-000210] prompt instruction

報告基準 [SPC-000209] の文面には、共通の指示文の委任先 [DEC-000021] である `reference/src/reference/prompt_builder/policy/feedback_reporting.py` の `build_feedback_criteria` を使う。作業ごとの builder [DEC-000022] に従い、次のように組み込む。

- reporter を提供する場合は、同ファイルの `build_feedback_reporting_policy` で判定基準と提出手順を組み立て、基礎規定に置く。プロンプトを組み立てる `build_complete_prompt` [DEC-000020] から、`include_realization_feedback_criteria` の値を報告規定の引数 `include_realization_criteria` に渡す。
    - apply の realization 追従、refactor、汎用 TUI、run・session join の競合解消では、共通条件と追加条件を示す。
    - assist、apply の形式検証・修正と spec 同期、回復確認 probe では、共通条件だけを示す。
- 既存 issue の修正・再確認 [SPC-000387] では、どの観測元にも対応できるよう、`build_feedback_criteria(include_realization_criteria=True)` の結果を作業固有の固定部分の先頭に置く。新規報告の手順は含めず、reporter も提供しない [SPC-000032]。
- 同一性判定 [SPC-000384] と primary report の重要事項確認 [SPC-000106] には、observation の報告基準も提出手順も含めない。

### [SPC-000211] MCP interface

reporter の提供が有効な call の agent-facing interface は、Codex call ごとに起動する local stdio MCP reporter/client とする。MCP namespace は `cmoc_feedback` とし、`submit_observation` だけを公開する。MCP resource、prompt、任意の file access、command execution、または collector 管理機能を公開してはならない。

新しい submission の input は、feedback の報告入力の schema [DEC-000023] に適合する JSON object とする。同 schema を tool discovery と受け入れ検査の両方に使用する。repository、call ID、保存先、または capability を agent input に追加してはならない。

同 schema の version は 2 とする。version 2 の `workload_limitation` は、現在の workload の規定範囲内で問題を解消できない理由を表し、`human_required` の判定を表さない。

### [SPC-000212] tool result

tool result は、次のいずれかの形式とする。`status` 以外の値は例示である。

```json
{"status":"accepted","observation_id":"fbo_...","redaction_count":0}
```

```json
{"status":"rejected","code":"...","message":"...","retryable":false}
```

`accepted` は、受け入れ検査と durable な保存が完了したことを表す。入力または context を拒否する場合は、MCP protocol error ではなく `rejected` を返す。

rejection code は、次の値に限定する。

- `schema_invalid`
- `payload_too_large`
- `path_outside_repo`
- `evidence_empty`
- `rate_limited`
- `suspected_secret`
- `context_invalid`
- `collector_unavailable`
- `protocol_mismatch`
- `transport_unavailable`

`retryable=true` を許容するのは、`rate_limited`、`collector_unavailable`、`transport_unavailable` だけとする。retryable は、本命 workload の retry を要求する意味ではない。

### [SPC-000213] 受け入れ検査

reporter と collector は、安全に保存できるかだけを検査する。次の事項は判断しない。

- 原因
- 重要度
- automatic remediation の可否
- 人間対応の必要性
- 既存 issue との同一性

受け入れには、次の条件をすべて要求する。

- input schema に適合する。
- payload 全体が UTF-8 で 32 KiB 以下である。
- `file | log` evidence の path が、当該 call の capability で確定した `{{work-root}}` または `{{repo-root}}` の配下に収まる。
- evidence が空ではない。
- accepted observation は 1 Codex call あたり 8 件以下である。
- accepted observation は同じ Codex call から 60 秒以内に 3 件以下である。
- 申告本文全体の秘密情報を安全にマスキングし、問題を再確認するための根拠を残せる [DEC-000143]。

相対パスは観測時の `{{work-root}}` を基準とし、ファイルがなくても `{{repo-root}}` から探し直さない。絶対パス・相対パスとも、存在する親の symlink を含め、リンクと `..` を出現順に解決する。存在しない部分だけを字句的に扱い、`..` で既存部分に戻ったら再び実体を照合する。範囲内と確認できなければ `path_outside_repo` で拒否し、参照先の内容を取得しない。

private key block、Authorization header、既知 credential prefix を持つ値などの秘密情報は `[REDACTED:{{kind}}]` に置換する。置換後も evidence の意味が残り、ほかの受理条件も満たせば、その内容で受理する。安全に部分置換できない場合や、置換によって根拠を失う場合は `suspected_secret` で拒否する。必須の evidence が空になる場合や、置換記号しか残らない場合も拒否する。entropy だけを根拠とする広範な secret 判定は行わない。

## [SPC-000214] collector と transport

### [SPC-000215] context の確定

collector は、call-scoped capability から次の context を確定する。agent には実行 context を入力させない。

- observation、session、run、subcommand、agent call、および Codex call の識別情報
- 観測元の作業とその段階、当時の調査・編集権限の上限 [DEC-000006]
- `{{repo-root}}`、`{{work-root}}`、観測時の HEAD commit
- subcommand log と Codex call log
- reporter、protocol、observation schema、および detector rule の version
- evidence path の基準と正規化結果、fingerprint、および fingerprint を取得できなかった理由

subcommand の識別情報には、サブコマンド名と、実行 ID の開始表示 [SPC-000089] で定める `{{execution-id}}` を使用する。他の識別情報と log は、その観測を受理した実行 ID に対応付ける。

cmoc が指定した作業と権限を、agent が申告した制約 `workload_limitation` [DEC-000023] と分けて記録する。例えば `decision assist` の相談・編集と `decision apply` の形式修正を区別する。`development_edit` を共有する apply の realization 追従と refactor も、作業別のアクセスモード [SPC-000017] を区別して記録する。権限の上限だけから対話中の依頼範囲を推測したり、依頼やプロンプトの全文を context に複製したりしない。

reporter の提供が有効な call では、同一 agent call の初回 call と Structured Output の correction call は、同じ agent call ID を使用する。Codex call ID と capability は、初回 call、correction call、および TUI process ごとに分ける。

TUI 起動用の初回 exec と自動移行先 TUI の ID は、TUI 起動・再開時の呼び出し ID [SPC-000075] に従う。collector の context と capability は各 process の call に登録し、最外側のサブコマンド名と実行 ID の共用を、agent call・Codex call の共用と混同しない。

`cmoc resume` では、新しい実行 ID・agent call ID・Codex call ID に context と capability を登録し、サブコマンド名を `resume` とする。`agent_call_kind` は解決した TUI workload の種別を表し、呼び出し元のサブコマンド名とは区別する。Codex session ID や再開元の ID を、新しい観測の帰属に代用しない。再開前に受理済みの observation は、元の context に対応したまま保持する。

### [SPC-000216] 保存経路

agent が報告した observation は、次の経路だけで raw observation として保存する。

```text
Codex MCP tool
  -> call-scoped local stdio MCP reporter/client
  -> invocation-scoped collector IPC
  -> cmoc collector
  -> repository-local raw observation
```

この収集経路では、collector だけが raw observation を `.cmoc/gu` へ書き込む。reporter/client と agent は feedback file を直接操作しない。machine observation は reporter/client を経由せず、detector から collector へ渡す。

capability は Codex call ごとに一意とし、対象 repository、work-root、agent call、および Codex call へ拘束する。agent や agent が実行する command から collector IPC へ直接接続させてはならない。

capability の値を含む feedback 報告用の認証情報は、プロンプト、起動引数、ログ、申告本文に含めない [DEC-000143]。この制限は Codex CLI や reporter/client の起動引数、診断用サブコマンドログや Codex call log、拒否・失敗時の記録にも適用する。申告本文には受け入れ検査 [SPC-000213] でのマスキング前から適用する。

この transport のために sandbox、permission profile、または network access の境界を広げてはならない。IPC framing、内部 module、capability の受け渡し方法、および環境変数名は、上記の境界を満たす限り実装裁量とする。

### [SPC-000217] call の終了

Codex call の終了時は、その call の作成済み reporter context について次の順序で処理する。reporter context がない call では、この終了処理は不要である。

1. 新しい request の受付を止める。
2. 受付済み request を処理し、accepted observation の保存を完了する。
3. capability と MCP context を無効化する。

feedback remediation の intake wave を閉じる際の終了処理と high-watermark 確定の順序は、報告の取り込みの反復 [SPC-000391] に従う。

parallel call の lifecycle は互いに分離する。TUI では、1 process の全 turn で同じ Codex call context を使用し、process 終了時に無効化する。

内部の自動移行を含む対話 resume は、新しい process として報告の保存経路 [SPC-000216] を準備し、終了済み process の capability や collector 接続を再使用・再有効化しない。初回 exec の失敗・取消と TUI 起動失敗でも、作成済みの context に本節の終了処理を適用する。初回に受理した observation の帰属を後続 TUI へ移さない。

reporter の提供が有効な call における reporter または collector の起動失敗、transport failure、および `rejected` result は、feedback の degradation として warning または構造化 event に記録する。本命 Codex workload を失敗または中断させない。意図的な非提供は、この degradation に含めない。

## [SPC-000218] 機械的な log 検出

### [SPC-000219] detector の境界

detector は、allowlist 済み rule と安定した構造化 log event から machine observation を作る。自由文の message、stderr、または command 全文を判定や issue key に使用してはならない。

`cmoc feedback report` 自身の invocation error は、同 invocation の feedback issue または後続 invocation の machine observation へ変換してはならない。

rule の評価は event の flush 後に行う。rule に一致した occurrence は、recurrence threshold 未満でも raw observation として保存する。集約と threshold 判定は `cmoc feedback report` が行う。

検出または保存に失敗した場合は、warning と構造化 log event への記録にとどめる。本命 subcommand の結果、run state、retry、または recovery を変更しない。

### [SPC-000220] rule registry

detector rule は、次の情報を固定する。

- version を含む安定した `rule_id`
- 入力 event type、schema version、および参照する型付き field
- category、summary、impact、現在の workload で解消できない理由、および後続で確認すべき対応
- recurrence threshold、window、および distinct scope
- 除外する期待動作
- 低カーディナリティの `subject_type` と `normalized_subject_id` の構築方法

machine issue key は、次の canonical UTF-8 byte 列とする。

```text
{{rule_id}}\0{{subject_type}}\0{{normalized_subject_id}}
```

timestamp、session ID、run ID、call ID、自由文、一時 path、および random ID を issue key に含めてはならない。

再発を数える単位（recurrence scope）は、観測元が cmoc session に属すればその session ID、属さなければサブコマンドの実行 ID とする。異なる種類の ID は区別する。同じ session での再試行や、同じ agent call 内の出力補正だけで再発としない。

初期 allowlist は、次の 2 rule に限定する。

| `rule_id` | 対象 | threshold | 除外する状態 |
|---|---|---|---|
| `feedback.reporter_unavailable.v1` | reporter、collector、または transport の利用不能 | 30 日以内に異なる recurrence scope で 2 回 | 意図的な非提供、payload 拒否、rate limit、agent が reporter を呼ばなかった場合、`cmoc feedback report` invocation 内の失敗 |
| `codex.structured_output_validation_exhausted.v1` | 同じ呼び出し種別・同じ用途での Structured Output 受理失敗 | 30 日以内に異なる agent call かつ異なる recurrence scope で 2 回 | 補正成功、受理済みの未完了・失敗報告、Structured Output を使わない call、ユーザー中断、`cmoc feedback report` invocation 内の失敗 |

最初の rule は、`component` と `failure_code` を subject に使用する。

2 番目の rule は、受理失敗の event [SPC-000046] と観測元の実行情報から subject を決める。`agent_call_kind` は設定・ログと共通の値 [SPC-000003] を保つ。

- 通常は `subject_type` を `agent_call_kind`、`normalized_subject_id` をその種別の値とする。同じ出力を求める呼び出しは、呼び出し元のサブコマンドが異なっても分けない。
- `development_edit` では `subject_type` を `agent_call_kind_and_task` とし、`normalized_subject_id` は `decision apply` の realization 追従なら `development_edit/decision_apply`、`refactor` なら `development_edit/refactor` とする。用途を確定できない記録を推測でどちらかに合算しない。
- schema hash と最後の failure stage は調査用の evidence として保持し、issue key に含めない。

sandbox escalation は、期待動作との区別と安定した subject を既存 event から決定できないため、初期 rule に含めない。必要な型付き field を producer が正本仕様化した後にだけ追加してよい。

## [SPC-000221] raw observation の保存

### [SPC-000222] 保存単位

raw observation は、1 observation 1 file で次へ保存する。

```text
{{repo-root}}/.cmoc/gu/feedback/observation/v1/YYYY/MM/DD/{{observation-id}}.json
```

cmoc は、新しい agent submission の observation ID を、共通 ID の書式 [SPC-000249]、種類別のプレフィックス [SPC-000250]、採番と順序保証 [SPC-000251] に従って発行する。同じ observation の再送では発行済み ID を保持する。machine observation の ID は `rule_id` と event ID から決定論的に生成し、同じ event の再検出で同じ ID にする。

同じ ID と同じ canonical hash の再送は idempotent とする。同じ ID で内容が異なる場合は corruption として拒否する。

raw record には、次の情報だけを保持する。

- schema version、observation ID、source、および観測日時
- collector が確定した call context と version
- secret masking 後の submission または detector payload
- evidence fingerprint
- machine observation の場合だけ、元の構造化 event の識別情報と hash

### [SPC-000223] durability と retention

accepted を返す前に、次の保存処理を完了する。

1. sibling temporary file への write
2. file flush
3. atomic rename
4. parent directory の flush

accepted は local filesystem 上の保存だけを保証する。別 clone、別 machine、または hardware failure に対する backup は保証しない。

raw observation は、入力の消費と後始末 [SPC-000244]、最新状態の一括公開 [SPC-000246] に従って消費が確定するまで pending として保持する。`incomplete` の publication も対象とする。intake wave、report cut、checkpoint、run commit、merge、staged report、または close の作業記録を作成しただけでは削除しない。

publication 後の raw cleanup と、未取り込み・後着・不適合入力の保持範囲も、入力の消費と後始末 [SPC-000244] に従う。消費の確定と raw file の削除は区別し、cleanup 待ちの消費済み file を pending 件数や新しい intake に含めない。未解決案件の再確認に必要な内容は active record から引き継ぐ。

通常の非対話サブコマンドの terminal result には、pending observation 数だけを表示する。次のいずれかを満たす場合は、`cmoc feedback report` の実行を促す warning を加える。

- pending observation が 100 件以上ある
- 最古の pending observation が 7 日以上前である

件数を算出できない場合も warning とする。件数、算出失敗、または warning によって、サブコマンド固有の `result`、終了コード、run state、retry、または成功判定を変更してはならない。
