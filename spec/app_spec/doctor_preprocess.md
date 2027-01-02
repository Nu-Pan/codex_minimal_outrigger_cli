# [SPC-000124] Doctor Preprocess

## [SPC-000125] 概要

doctor preprocess は、各サブコマンドに共通する実行環境・設定・管理状態を本命処理・agent 起動前に検証し、必要な準備・修復を行う。明示的な `cmoc doctor` は、この共通処理によって作業環境を整える [DEC-000034]。CLI 自動補完用プローブには、CLI 自動補完規則 [SPC-000000] が定める境界を適用する。

## [SPC-000126] 成功条件と保証範囲

正常終了は、対象の repo-root・work-root で使用する共通実行環境・保存設定・管理状態が本書の検証をすべて満たし、検査時点で利用可能であることを表す。作業用配置先の存在保証 [SPC-000129] も含む。必須の依存が不足、不一致、未検証、または利用不能のまま、正常終了してはならない。

各サブコマンド固有の branch、session/run state、git working tree・staging area の clean 状態などの操作条件は、この保証に含めず、doctor preprocess の正常終了後に個別仕様に従って検証する。検査後の設定・環境の変化に対する成功も保証しない。model provider の稼働・認証などの保証範囲は、モデル提供元に対する責務の範囲 [SPC-000071] を維持する。

検証・必要な修復を完了できない場合は、本命処理・agent 起動へ進まずエラー終了する。診断には、問題のある依存・設定・作業用配置先・管理状態、対象 root または path、理由、および実際に取り得る修復方法を含める。ただし、feedback の報告・収集機能の事前検証 [SPC-000146] が定める degraded warning と、Windows 通知の送信処理 [SPC-000533] が定める非必須機能の失敗契約は維持する。これらの例外を作業用配置先の存在保証に適用してはならない。

中断可能な workload の開始前処理をユーザー中断で打ち切る場合は、refactor のユーザー中断 [SPC-000446] または feedback のユーザー中断 [SPC-000400] に従い、前処理の未完了だけを理由にエラー終了させない。未検証の前処理を成功扱いにして本命処理へ進むのではなく、未完了の段階を記録して中断処理へ移る。

## [SPC-000127] 共通実行環境の検証

cmoc の Python 実行環境と必須依存、Git、および Codex CLI が利用できることを検証する。Python 環境の前提は、Python 実行環境 [SPC-000604]、仮想環境の管理 [SPC-000605] に従う。cmoc 自身の起動に使った Python が指定の系列に属することを確認し、処理対象の他のリポジトリに cmoc 用の `.venv` や `pyproject.toml` を求めない。

Codex CLI に渡す環境については、`$CODEX_HOME` の決定 [SPC-000009]、起動前の検査 [SPC-000010] に従う。

通常起動と明示的な `cmoc doctor` のどちらでも、実行環境に委ねる sandbox [SPC-000013] は検証・保証・修復の対象に含めない。設定内容、未設定、無効であることだけを理由に警告したり、CLI 自体が利用不能と判定したりしない [DEC-000144]。

Codex CLI の更新確認 [SPC-000653] は、ここで行う利用可否の検証から分ける。新版の有無や確認・通知の成否は doctor preprocess の合否に含めない。

cmoc 本体と doctor を起動するための Python 環境・起動用依存は事前導入の範囲とする。doctor は OS、Git、Codex CLI、または model provider の導入・修復を担わず、自動修復しない必須依存の不足も診断してエラーとする。

保存された `{{work-root}}/.cmoc/gt/config.json` は JSON object として読み、設定の構造・キー [DEC-000020] に従って検証する。`agent_calls` のキー集合、共有設定と個別設定、および provider 定義の存在・構造・参照整合性は、agent call ごとの直接設定 [SPC-000067] と provider 定義 [SPC-000070] に従う。provider 固有の認証・疎通や Model の互換性検査は追加しない。

通常起動と明示的な `cmoc doctor` のどちらでも、`config.json` 直下の旧キー `document_search` は旧設定の扱い [DEC-000020] に従って無視する。キーの有無、値の型・内容は検証・起動の条件にしない。欠落していても補わず、`null` や旧版で不正だった値もそのまま残す。このキーを理由に保存や commit を行わない。この扱いを `codex` 配下や他の項目へ広げない。

既存ファイルは自動で補完・変換・置換せず、保存内容のまま検証する。JSON の不正や必須設定の不備には、対象ファイル、該当項目または問題の位置、理由、許容条件と手動修正の方法を示す。ファイル自体がない場合は設定ファイルの新規生成 [SPC-000139] に従う。

## [SPC-000128] 実行手順

通常のサブコマンドと明示的な `cmoc doctor` で次の手順を共用する。設定ファイルがない場合の扱いは入口により異なる [SPC-000139]。文書の探索に関する責務 [SPC-000148] に従い、検索の準備・検査を前処理に含めない。

1. 起動基盤と共通依存を検証し、使用する cmoc-root と、処理対象の repo-root・各 work-root を確定する
2. 作業用ディレクトリの準備 [SPC-000129] に従って、処理に使用する各 work-root の配置先を補完・検証する
3. 管理領域の非追跡保証 [SPC-000132] に従って、repo-root と処理対象の各 work-root の `.cmoc/gu` が git 追跡対象外であることを保証する
4. `{{work-root}}/.agents` が git 追跡対象であることを保証する
5. 処理に使用する各 work-root で、設定ファイルがなければ新規生成の条件 [SPC-000139] に従う。既存・新規ともに保存済み設定の検証 [SPC-000127] と設定の追跡保証 [SPC-000138] を行う
6. `{{work-root}}/.cmoc/gt/realization/refactor/state.json` の追跡状態・schema を検証し、entry 集合を同期する。join とその復旧では、編集 run の join 時の同期 [SPC-000145] を適用する
7. feedback の事前検証 [SPC-000146] に従い、cmoc が管理する local stdio MCP reporter/client の利用可能性と collector との protocol compatibility を確認する
8. ここまでの作業で発生した tracked 差分を、それぞれの修復対象 root の owning repository・worktree で git commit する。差分がなければ commit を作らない

追跡状態の修復から commit まで、人間のステージ済み・未ステージ・未追跡の変更を保つ。各 worktree の index と作業ツリーを区別し、doctor 自身の変更だけを commit する。修復対象と既存の差分を安全に分離できない場合は変更前に停止する。途中で失敗しても人間の staging を解除せず、doctor が加えた未確定の index 更新だけを安全に取り消す。帰属が不明なら上書きせず、残存差分を報告する。

## [SPC-000129] 作業用配置先の存在保証

四区分の配置 [DEC-000030] に従い、各 worktree で次の三つのディレクトリを空でも利用できるようにする。作成・確認の時点は [SPC-000130] に従う。

- `{{work-root}}/decision`
- `{{work-root}}/reference`
- `{{work-root}}/spec`

reference 内の構成と realization の配置は対象リポジトリに委ねる。この保証のために reference 配下の特定のサブディレクトリや実装・テスト用のディレクトリを要求・作成しない。prompt やコマンドに現れる path をこの保証の対象に加えない。

### [SPC-000130] 対象 root と成立時点

処理に使用する各 `{{work-root}}` に適用する。agent call では、呼び出しごとの作業先 [SPC-000005] が定める cwd 起点の worktree root を対象とし、repo-root や cmoc-root で代替しない。処理に使用しない worktree へ適用範囲を広げない。

通常サブコマンドと明示的な `cmoc doctor` の双方で、不足する対象と必要な親ディレクトリを作成し、正常終了を判定する検証時点で対象のすべてがディレクトリとして存在することを保証する。作成・検証は、その work-root の前処理で対象を使うファイル列挙より前に完了する。

doctor preprocess の後に作成する run worktree にも、その worktree の初回利用・agent 起動前に同じ保証を成立させる。main worktree での前処理成功だけで代替しない。この適用のために doctor preprocess 全体を再実行する方式は要求しない。

検証後の checkout・merge 等による変化への継続保証は、本節では定めない。merge 中の doctor 修復・commit の制限は、管理領域の非追跡保証 [SPC-000132]、編集 run の join 時の同期 [SPC-000145] に従う。

### [SPC-000131] 補完・検証と失敗時の扱い

空のディレクトリも保証を満たす。既存のディレクトリと内容を保持し、同じ状態への再実行で不要な変更を生じさせない。この保証のために `.gitkeep` 等のファイルを追加したり、Git 追跡を要求したりしない。本書が別に定める `.agents`・設定・refactor state の追跡保証、`.cmoc/gu` の非追跡保証、および tracked 差分の commit 責務は維持する。

対象または必要な親ディレクトリに同名ファイルその他の衝突がある場合、自動で置換・削除しない。必要な作成・検証を完了できなければ、対象 work-root と path、理由、および実際に取り得る修復方法を示し、doctor 前処理の成功条件と保証範囲 [SPC-000126] の失敗契約に従う。

ディレクトリの存在とファイル列挙の成功は別に判定し、内部のファイル件数・検索ヒット件数や、任意の検索コマンドの終了コード 0 は保証しない。検索の成功ゼロ件と失敗の区別は、検索と原文の確認 [SPC-000150] に従う。

## [SPC-000132] 管理領域の非追跡保証

doctor は repo-root と処理対象 work-root に非追跡保証を適用する。cmoc-root は、それ自体が repo-root または処理対象 work-root の場合に限り、その役割に従って扱う。

同じ root は重複処理しない。linked worktree も、それ自身の owning repository・index・ignore source で検証し、main worktree の検証成功だけで代替しない。後から作成する run worktree も、管理領域の初回使用前に確認する。merge 中へ doctor の修復・commit を割り込ませず、検証を満たさなければ当該管理処理を失敗させる。

以下の `<対象root>` は、検証・修復する root を表す。

### [SPC-000133] 検証

非追跡保証は、`<対象root>/.cmoc/gu` ツリー全体と、将来作成される全 descendant に適用する。feedback の pending observation、active、history、report と close の作業記録、checkpoint、および Markdown report も含む。

完了判定では、次の両方を満たすことを確認する。

- `git -C <対象root> ls-files -- .cmoc/gu` が成功し、出力が空である。
- `.cmoc/gu` ディレクトリ自体が Git の無視対象である。実在するディレクトリに対し、末尾に `/` を付けず `git -C <対象root> check-ignore -q -- .cmoc/gu` で確認する。未作成なら空のディレクトリを用意してよい。管理ファイルは確認後に書き込む。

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
- 既存の `.gitkeep` の内容・モードを空ファイルのもので置き換えない。未追跡の同名ファイルを取り込んだり、ステージ済みの削除を元に戻したりせず、修復を分離できなければ変更前に停止し、該当パスと対処を示す
- 修復後も `{{work-root}}/.agents` ツリー内に tracked file がない場合はエラー終了する

## [SPC-000138] `{{work-root}}/.cmoc/gt/config.json` の追跡保証

Git で共有する設定には秘密情報を保存しない [DEC-000143]。この制限は `CmocConfig` [DEC-000020] の全項目に適用する。新規生成・追跡開始の対象に秘密情報を検出した場合は、その設定を書き込んだり Git に追加したりする前にエラー終了する。既存値を保ち、値を表示せずに該当項目の手動修正を案内する。検出方法は、モデル提供元に対する責務の範囲 [SPC-000071] 内で実装者に委ねる。

共通実行環境の検証 [SPC-000127] に合格した設定ファイルが git 追跡対象であることを保証する。未追跡なら git 追跡対象に追加し、追跡を保証できなければエラー終了する。

## [SPC-000139] 設定ファイルの新規生成

処理対象の `{{work-root}}/.cmoc/gt/config.json` が存在しない場合だけ、次のように扱う。空のファイルや不正な JSON は既存ファイルとして検証する [SPC-000127]。

- 通常起動では生成せず、対象パスと、その work-root で `cmoc doctor` を実行する手順を示してエラー終了する。
- 明示的な `cmoc doctor` は確認入力を求めず、設定の既定値 [DEC-000020] を定める `CmocConfig` から JSON object を生成する。メンバーの順序を保ち、旧キー `document_search` を加えない。設定全体の検証 [SPC-000127] と秘密情報の検査 [SPC-000138] に合格してから保存する。追跡と commit は doctor 前処理の実行手順 [SPC-000128] に従う。

失敗時の終了・表示は、エラー終了の確定 [SPC-000192]、`handled failure` の表示 [SPC-000193] に従う。

## [SPC-000142] refactor state の追跡保証と同期

### [SPC-000143] 検証

- `{{work-root}}/.cmoc/gt/realization/refactor/state.json` が存在していること
- 同 file が git 追跡対象であること
- 同 file が巡回記録の保存先と JSON スキーマ [SPC-000431] を満たすこと
- entry 集合が、巡回記録の対象ファイルとの同期 [SPC-000432] が定める同期完了時点の条件を満たすこと

### [SPC-000144] 修復

- file が存在しなければ、空の object `{}` を保存する
- file を git 追跡対象に追加する
- 巡回記録の対象ファイルとの同期 [SPC-000432] に従って entry 集合を同期する
- file が存在するものの schema を満たさない場合は、既存の永続情報を破棄せずエラー終了する

永続する選択順序のための情報と一巡内の調査実績の区別は、巡回記録と一巡内の管理の区別 [SPC-000434] に従う。

### [SPC-000145] editing run の join での同期時点

本節は、全編集 workload の同一 invocation 内の自動 join、明示的な `cmoc run join`、および取り込み済み run の後処理の復旧に適用する。run 開始前や通常の doctor による同期は維持する。開始前の doctor preprocess が成功したことだけで、join 時点の検証を省略しない。

`cmoc session join` にも同じ同期境界を適用し、entry 集合の同期は home を session 側で統合した後に行う。取り込み済みの session join の再開では doctor・同期を繰り返さない。未完了の session join がある worktree の通常の doctor は、保存した準備や確定済み成果を上書きせず、先に session join の復旧を求める。

join 前の doctor preprocess は、refactor state の追跡状態と schema を検証し、entry 集合の同期は取り込み元での統合後に一度だけ行う。`decision_apply` を含む編集 run の join では run 側、session join では session 側で同期する。

同期・commit の順序、初回 no-op、および取り込み済みの復旧で再同期しない境界は、join の準備・取り込み・復旧 [SPC-000255] を正本とする。後処理だけを復旧する起動を通常同期の経路と誤認しないよう、同期に先立って対象 join の復旧情報を確認する。

準備途中の停止による merge や未確定差分は、join 失敗時の復旧手順 [SPC-000258] で整合させてから追跡状態と schema を検証する。merge 進行中に doctor preprocess 全体を再実行して修復・同期・commit を割り込ませない。競合中の管理物の扱いは、競合解消時のエージェントと cmoc の分担 [SPC-000260] に従う。

## [SPC-000146] feedback MCP reporter/client の事前検証

- reporter の agent-facing interface と期待する protocol は、feedback 報告用 MCP の入出力 [SPC-000211] と報告の収集と転送 [SPC-000214] を正本とする。
- doctor preprocess の検査は、次の事前判定に必要な範囲に限る。
    - cmoc が管理する local stdio MCP reporter/client を call 開始時に起動できること
    - 同 reporter/client と collector の protocol に互換性があること
- doctor preprocess は repo-local reporter executable を作成、copy、配置、修復、または version command で検証してはならない。
- reporter の利用不能または protocol 不一致を検出した場合は、`feedback.reporter_unavailable` の構造化 event と warning を記録する。その invocation の agent 自己申告を degraded として、本命処理を続ける。
- reporter の利用不能を理由に sandbox、file access mode、Structured Output schema、個別 agent call の完了条件、または Codex workload の retry 判定を変更してはならない。
