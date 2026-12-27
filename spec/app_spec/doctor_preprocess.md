# [SPC-000124] Doctor Preprocess

## [SPC-000125] 概要

doctor preprocess は、各サブコマンドに共通する実行環境・設定・管理状態・必須の検索用コンポーネントの検証と文書検索索引の同期を担い、本命処理・agent 起動前に必ず実行する。明示的な `cmoc doctor` は、この共通処理を準備・修復の入口として使用する。CLI 自動補完用プローブには、`{{cmoc-root}}/spec/app_spec/cli_auto_completion.md` の「CLI 自動補完規則」が定める境界を適用する。

## [SPC-000126] 成功条件と保証範囲

正常終了は、対象の repo-root・work-root で使用する共通実行環境・保存設定・管理状態と、使用する cmoc-root の必須のコンポーネントが、本書の検証をすべて満たし、検査時点で利用可能であることを表す。本書の「作業用配置先の存在保証」の成立と「検索索引の同期」の完了も含む。必須の依存・コンポーネントが不足、不一致、未検証、または利用不能のまま、正常終了してはならない。

各サブコマンド固有の branch、session/run state、git working tree・staging area の clean 状態などの操作条件は、この保証に含めず、doctor preprocess の正常終了後に個別仕様に従って検証する。任意の入力での推論成功や、検査後の文書・設定・環境変化に対する成功も保証しない。model provider の稼働・認証などの保証範囲は、`{{cmoc-root}}/spec/app_spec/codex_model_provider.md` の「cmoc の責務境界」を維持する。

検証・必要な修復・索引同期を完了できない場合は、本命処理・agent 起動へ進まずエラー終了する。診断には、問題のある依存・設定・作業用配置先・コンポーネントまたは索引同期の処理、対象 root または path、理由、および実際に取り得る修復方法を含める。ただし、本書の「feedback MCP reporter/client の事前検証」が定める degraded warning と、`{{cmoc-root}}/spec/app_spec/windows_toast_notification.md` の「通知処理と Windows toast transport」が定める非必須機能の失敗契約は維持する。これらの例外を作業用配置先の存在保証、必須の検索用コンポーネント、または索引同期へ適用してはならない。

中断可能な workload の開始前処理をユーザー中断で打ち切る場合は、`{{cmoc-root}}/spec/app_spec/sub_command/realization_refactor.md` または `{{cmoc-root}}/spec/app_spec/sub_command/feedback_report.md` の「ユーザー中断」に従い、前処理の未完了だけを理由にエラー終了させない。未検証の前処理を成功扱いにして本命処理へ進むのではなく、未完了の段階を記録して中断処理へ移る。

## [SPC-000127] 共通実行環境の検証

cmoc の Python 実行環境と必須依存、Git、および Codex CLI が利用できることを検証する。検索用コンポーネントとして準備する依存は、本書の「検索用コンポーネントの準備と検査」の経路で扱う。Python 環境の前提は、`{{cmoc-root}}/spec/dev_rule/development_environment.md` の「Python 実行環境」「仮想環境の管理」に従う。Codex CLI に渡す環境については、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「環境変数 `$CODEX_HOME`」「preflight validation」に従う。

cmoc 本体と doctor を起動するための Python 環境・起動用依存は事前導入の範囲とする。検索用 runtime・モデル等の未準備を、doctor 自身を起動できない理由にしてはならない。doctor は OS、Git、Codex CLI、または model provider の導入・修復を担わず、自動修復しない必須依存の不足も診断してエラーとする。

保存設定は、検索設定に加え、`agent_calls` のキー集合、そこに置く共有設定と個別設定、および provider 定義の存在・構造と参照整合性を検証する。設定の構造は保存設定の定義 [DEC-000020]、検証の範囲は agent call ごとの直接設定 [SPC-000067] と provider 定義 [SPC-000070] に従う。

検索以外の保存済み設定を自動で補完・置換せず、不備には手動修正を案内する。設定ファイル自体がない場合の生成は、本書の「検索設定の検証と補完」に従う。provider 固有の認証・疎通や Model の互換性検査を追加しない。

## [SPC-000128] 実行手順

通常のサブコマンドと明示的な `cmoc doctor` は、検索設定・検索用コンポーネントに対して異なる経路を使う。設定は本書の「検索設定の検証と補完」、コンポーネントは「検索用コンポーネントの準備と検査」に従う。明示 doctor の入口で通常起動用の不足検査を先に行い、準備・修復へ到達する前に停止させてはならない。

1. 起動基盤と検索用コンポーネント以外の共通依存を検証し、コンポーネントを所有する cmoc-root と、処理対象の repo-root・各 work-root を確定する
2. 本書の「作業用配置先の存在保証」に従って、処理に使用する各 work-root の配置先を補完・検証する
3. 本書の「管理領域の非追跡保証」に従って、それぞれの root の `.cmoc/gu` が git 追跡対象外であることを保証する
4. `{{work-root}}/.agents` が git 追跡対象であることを保証する
5. 処理に使用する各 work-root の `{{work-root}}/.cmoc/gt/config.json` に対し、入口に応じた検索設定の検証・補完、共通設定の検証、および追跡保証を行う
6. `{{work-root}}/.cmoc/gt/realization/refactor/state.json` の追跡状態・schema を検証し、entry 集合を同期する。join とその復旧では、本書の「editing run の join での同期時点」を適用する
7. 入口に応じた検索用コンポーネントの準備・検査を行う
8. 本書の「検索索引の同期」に従って、処理対象の各 work-root の索引を同期する
9. cmoc が管理する local stdio MCP reporter/client の利用可能性と collector との protocol compatibility を事前検証する
10. ここまでの作業で発生した tracked 差分を、それぞれの修復対象 root の owning repository・worktree で git commit する。検索設定の補完差分も含め、差分がなければ commit を作らない

追跡状態の修復から commit まで、人間のステージ済み・未ステージ・未追跡の変更を保つ [DEC-000068]。各 worktree の index と作業ツリーを区別し、doctor 自身の変更だけを commit する。修復対象と既存の差分を安全に分離できない場合は変更前に停止する。途中で失敗しても人間の staging を解除せず、doctor が加えた未確定の index 更新だけを安全に取り消す。帰属が不明なら上書きせず、残存差分を報告する。

通常起動でも、検索設定・検索用コンポーネント以外の既存の管理ファイルの修復・同期と、それに伴う commit は本書の各規則に従って行う。検索用コンポーネントの準備を明示 doctor に集約することを理由に、これらの管理責務を省略しない。

## [SPC-000129] 作業用配置先の存在保証

四区分の配置 [DEC-000030] に従い、各 worktree で次の三つのディレクトリを空でも利用できるようにする [DEC-000068]。作成・確認の時点は [DEC-000120] に従う。

- `{{work-root}}/decision`
- `{{work-root}}/reference`
- `{{work-root}}/spec`

reference 内の構成と realization の配置は対象リポジトリに委ねる。この保証のために reference 配下の特定のサブディレクトリや実装・テスト用のディレクトリを要求・作成しない。prompt やコマンドに現れる path をこの保証の対象に加えない。

### [SPC-000130] 対象 root と成立時点

処理に使用する各 `{{work-root}}` に適用する。agent call では、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「agent call の path context」が定める cwd 起点の worktree root を対象とし、repo-root や cmoc-root で代替しない。管理領域のためだけに扱う cmoc-root や、処理に使用しない worktree へ適用範囲を広げない。

通常サブコマンドと明示的な `cmoc doctor` の双方で、不足する対象と必要な親ディレクトリを作成し、正常終了を判定する検証時点で対象のすべてがディレクトリとして存在することを保証する。作成・検証は、その work-root の前処理で対象を使うファイル列挙・索引同期より前に完了する。

doctor preprocess の後に作成する run worktree にも、その worktree の初回利用・agent 起動前に同じ保証を成立させる。main worktree での前処理成功だけで代替しない。この適用のために doctor preprocess 全体を再実行する方式は要求しない。

検証後の checkout・merge 等による変化への継続保証は、本節では定めない。merge 中の doctor 修復・commit の制限は、本書の「管理領域の非追跡保証」「editing run の join での同期時点」に従う。

### [SPC-000131] 補完・検証と失敗時の扱い

空のディレクトリも保証を満たす。既存のディレクトリと内容を保持し、同じ状態への再実行で不要な変更を生じさせない。この保証のために `.gitkeep` 等のファイルを追加したり、Git 追跡を要求したりしない。本書が別に定める `.agents`・設定・refactor state の追跡保証、`.cmoc/gu` の非追跡保証、および tracked 差分の commit 責務は維持する。

対象または必要な親ディレクトリに同名ファイルその他の衝突がある場合、自動で置換・削除しない。必要な作成・検証を完了できなければ、対象 work-root と path、理由、および実際に取り得る修復方法を示し、本書の「成功条件と保証範囲」の失敗契約に従う。

ディレクトリの存在とファイル列挙の成功は別に判定し、内部のファイル件数・検索ヒット件数や、任意の検索コマンドの終了コード 0 は保証しない。正常に列挙・確認できた空集合と検索失敗の扱いは、`{{cmoc-root}}/spec/app_spec/document_search.md` の「検索と routing」「同期と cache」に従う。

## [SPC-000132] 管理領域の非追跡保証

doctor は repo-root と処理対象 work-root に適用する。加えて、共有コンポーネントを所有する cmoc-root の管理領域にも、コンポーネントの初回書込みより前に同じ非追跡保証を適用する。共有コンポーネントのためだけに扱う cmoc-root の不足は明示 doctor が修復し、通常起動で検出した場合は `cmoc doctor` による修復を案内してエラー終了する。

同じ root は重複処理しない。linked worktree も、それ自身の owning repository・index・ignore source で検証し、main worktree の検証成功だけで代替しない。後から作成する run worktree も、管理領域の初回使用前に確認する。merge 中へ doctor の修復・commit を割り込ませず、検証を満たさなければ当該管理処理を失敗させる。

以下の `<対象root>` は、検証・修復する root を表す。共有コンポーネントのために cmoc-root を扱う場合、repo-root・work-root の設定や refactor state の修復まで cmoc-root へ適用範囲を広げない。cmoc-root 自身が処理対象 work-root でもある場合は、その役割に従う。

### [SPC-000133] 検証

非追跡保証は、`<対象root>/.cmoc/gu` ツリー全体と、将来作成される全 descendant に適用する。feedback の pending observation、active、history、report と close の作業記録、checkpoint、Markdown report、および検索の管理物も含む。

完了判定では、次の両方を満たすことを確認する。

- `git -C <対象root> ls-files -- .cmoc/gu` が成功し、出力が空である。
- `.cmoc/gu` ディレクトリ自体が Git の無視対象である [DEC-000139]。実在するディレクトリに対し、末尾に `/` を付けず `git -C <対象root> check-ignore -q -- .cmoc/gu` で確認する。未作成なら空のディレクトリを用意してよい。管理ファイルは確認後に書き込む。

実行 ID の発行 [SPC-000089] は前処理より先に行う。採番状態の保存 [SPC-000251] や診断ログの作成 [SPC-000116] でも、確認前の `.cmoc/gu` に書き込まない。

個別の probe path や末尾に `/` を付けた path だけでは、`/.cmoc/gu/*` で子だけを無視し、`!/.cmoc/gu/report/` で一部を再び追跡可能にした状態も通り得る。この状態を合格にしない。

### [SPC-000134] 修復

- `<対象root>/.gitignore` が存在しなければ作成する
- `<対象root>/.gitignore` に `/.cmoc/gu/` が無ければ追加する
- `<対象root>/.cmoc/gu` ツリー内に tracked file があれば、working tree 上の実ファイルを残したまま対応する git index から除外する
- 修復後も完了判定を満たさない場合はエラー終了する

## [SPC-000135] `{{work-root}}/.agents` の追跡保証

agent が書き込めない `.agents` は、doctor preprocess があらかじめ用意する。

### [SPC-000136] 検証

- `{{work-root}}/.agents` が存在すること
- `{{work-root}}/.agents` ツリー内に git 追跡対象 file が 1 件以上あること

### [SPC-000137] 修復

- `{{work-root}}/.agents` が存在しなければ作成する
- ツリー内に tracked file がなく、`.agents/.gitkeep` を安全に新規作成できるときだけ、空のファイルを作成して git index に追加する。`.agents` や `.gitkeep` がリンクなら、たどって作成・追跡しない
- 既存の `.gitkeep` の内容・モードを空ファイルのもので置き換えない。未追跡の同名ファイルを取り込んだり、ステージ済みの削除を元に戻したりせず、修復を分離できなければ変更前に停止し、該当パスと対処を示す [DEC-000068]
- 修復後も `{{work-root}}/.agents` ツリー内に tracked file がない場合はエラー終了する

## [SPC-000138] `{{work-root}}/.cmoc/gt/config.json` の追跡保証

本書の「検索設定の検証と補完」に従って検証・必要時の保存を終えた設定ファイルが、git 追跡対象であることを保証する。未追跡なら git 追跡対象に追加し、追跡を保証できなければエラー終了する。

## [SPC-000139] 検索設定の検証と補完

検索設定は、処理対象 work-root の `.cmoc/gt/config.json` の `document_search` に保存する。設定構造と暫定既定値は、検索設定の定義 [DEC-000020]に従う。

通常起動では保存内容そのものを検証し、不足・不正があれば本命処理・agent 起動へ進まない。正しい JSON の object と必要な項目、型・値域・項目間制約を確認し、暗黙の補完・型変換・丸め・置換によって不備を受理しない。

明示的な `cmoc doctor` は、確認入力を求めず、次の不足だけを補う。

- 設定ファイルがなければ、`CmocConfig` [DEC-000020] が定める既定状態から生成する。
- `document_search` 全体の欠落には検索設定の暫定既定値を補う。
- 検索設定の object 内で項目が欠落していれば、その項目の暫定既定値を補う。

既存の明示値と検索以外の設定は保持し、不正な構造や値を不足として扱わない。`document_search` 全体または個々の項目の `null` と、廃止項目 `reranker_context_tokens` も不正とする。補完候補全体が検証に成功した場合だけ保存し、部分的な補完や既存値に合わせた補完値の調整はしない。補完が不要なら書き換えない。保存した差分の追跡・commit は本書の「実行手順」に従う。

不備の診断には、設定ファイル、該当項目または問題の位置、理由、修復方法を示す。不足には対象 work-root での `cmoc doctor`、不正な明示値には許容条件と手動修正、廃止項目には手動除去を案内する。補完値と既存値が衝突する場合は、その組合せを示す。失敗時の終了・表示は、`{{cmoc-root}}/spec/app_spec/error_handling.md` の「エラー終了の確定」「handled failure の表示」に従う。

## [SPC-000140] 検索用コンポーネントの準備と検査

コンポーネントの定義・共有範囲・利用可能性は、`{{cmoc-root}}/spec/app_spec/document_search.md` の「初期方式と推論の失敗」「検索用コンポーネントの検証契約」「identity と保存先」に従う。

明示 doctor は正常な準備済みコンポーネントを優先して再利用し、不足・破損・不一致・利用不能なものを構築・修復する。準備に使う資材の選択・取得は、`{{cmoc-root}}/spec/app_spec/download_asset_cache.md` の「有効性と再利用」「取得と公開」に従う。

準備済みコンポーネントには、今回使用する検索設定で実モデルの検証を行う。同じ適合条件の検証は共有してよい。

通常起動では保存済み設定とコンポーネントを変更せず、現在の環境・設定でも明示 doctor の検証結果を適用できることを確認する。取得・構築・置換や実モデルの検証を通常起動の修復として行わない。未準備・不一致・未検証なら、理由と対象 work-root での `cmoc doctor` を案内し、本命処理の前にエラー終了する。

明示 doctor も準備・検証を完了できなければエラーとし、失敗箇所と修復方法を示す。手動対処が必要なら、その内容と再実行方法を案内する。コンポーネントの準備途中の非公開化、使用中の資源の保護、停止・回収は、`{{cmoc-root}}/spec/app_spec/document_search.md` の「排他、期限、終了」に従う。

資材の再利用・取得の実績とキャッシュを使えなかった理由は、`{{cmoc-root}}/spec/app_spec/console_and_file_log.md` の「ダウンロードアセットの診断記録」に従って記録する。

## [SPC-000141] 検索索引の同期

通常起動・明示 doctor のどちらも、設定とコンポーネントの検証後に、処理対象の各 work-root の索引を同期する。対象、保存と再利用、共有範囲、期限と回収は、`{{cmoc-root}}/spec/app_spec/document_search.md` の「対象と信頼境界」「同期と cache」「identity と保存先」「排他、期限、終了」に従う。

doctor preprocess の後に作成する run worktree の初回同期にも、同じ再利用規則を適用する。同期に先立つ配置先の準備と管理領域の確認は、本書の「作業用配置先の存在保証」「管理領域の非追跡保証」に従う。

同期結果と処理実績は、`{{cmoc-root}}/spec/app_spec/console_and_file_log.md` の「索引同期の診断記録」に従って記録する。

## [SPC-000142] refactor state の追跡保証と同期

### [SPC-000143] 検証

- `{{work-root}}/.cmoc/gt/realization/refactor/state.json` が存在していること
- 同 file が git 追跡対象であること
- 同 file が `{{cmoc-root}}/spec/app_spec/sub_command/realization_refactor.md` の「保存先と JSON schema」を満たすこと
- entry 集合が、`{{cmoc-root}}/spec/app_spec/sub_command/realization_refactor.md` の「entry 集合の同期」が定める同期完了時点の条件を満たすこと

### [SPC-000144] 修復

- file が存在しなければ、空の object `{}` を保存する
- file を git 追跡対象に追加する
- 同文書の「entry 集合の同期」に従って entry 集合を同期する
- file が存在するものの schema を満たさない場合は、既存の永続情報を破棄せずエラー終了する

永続する選択順序のための情報と一巡内の調査実績の区別は、`{{cmoc-root}}/spec/app_spec/sub_command/realization_refactor.md` の「永続情報と巡回管理の区別」に従う。

### [SPC-000145] editing run の join での同期時点

本節は、全編集 workload の同一 invocation 内の自動 join、明示的な `cmoc run join`、および取り込み済み run の後処理の復旧に適用する。run 開始前や通常の doctor による同期は維持する。開始前の doctor preprocess が成功したことだけで、join 時点の検証を省略しない。

`cmoc session join` にも同じ同期境界を適用し、entry 集合の同期は home を session 側で統合した後に行う。取り込み済みの session join の再開では doctor・同期を繰り返さない。未完了の session join がある worktree の通常の doctor は、保存した準備や確定済み成果を上書きせず、先に session join の復旧を求める。

join 前の doctor preprocess は、refactor state の追跡状態と schema を検証し、entry 集合の同期は取り込み元での統合後に一度だけ行う。`decision_apply` を含む編集 run の join では run 側、session join では session 側で同期する。

同期・commit の順序、初回 no-op、および取り込み済みの復旧で再同期しない境界は、`{{cmoc-root}}/spec/app_spec/merge_conflict_resolution.md` の「共通の準備・取り込み・復旧」を正本とする。後処理だけを復旧する起動を通常同期の経路と誤認しないよう、同期に先立って対象 join の復旧情報を確認する。

準備途中の停止による merge や未確定差分は、同文書の復旧処理で整合させてから追跡状態と schema を検証する。merge 進行中に doctor preprocess 全体を再実行して修復・同期・commit を割り込ませない。競合中の管理物の扱いは、`{{cmoc-root}}/spec/app_spec/merge_conflict_resolution.md` の「agent と cmoc の責務」に従う。

## [SPC-000146] feedback MCP reporter/client の事前検証

- reporter の agent-facing interface と期待する protocol は、`{{cmoc-root}}/spec/app_spec/feedback_observation.md` の「MCP interface」と「collector と transport」を正本とする。
- doctor preprocess の検査は、次の事前判定に必要な範囲に限る。
    - cmoc が管理する local stdio MCP reporter/client を call 開始時に起動できること
    - 同 reporter/client と collector の protocol に互換性があること
- doctor preprocess は repo-local reporter executable を作成、copy、配置、修復、または version command で検証してはならない。
- reporter の利用不能または protocol 不一致を検出した場合は、`feedback.reporter_unavailable` の構造化 event と warning を記録する。その invocation の agent 自己申告を degraded として、本命処理を続ける。
- reporter の利用不能を理由に sandbox、file access mode、Structured Output schema、個別 agent call の完了条件、または Codex workload の retry 判定を変更してはならない。
