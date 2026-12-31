# [SPC-000337] 編集 run の共通仕様

## [SPC-000338] 対象

編集 run を開始する workload と終了方法を次に示す。

| workload 固有コマンド | `run.kind` | 正常時の終了方法 |
|---|---|---|
| `cmoc decision apply` | `decision_apply` | 形式検証・修正、spec 同期、realization 追従の完了後、同一 invocation 内で自動 join |
| `cmoc realization refactor` | `realization_refactor` | 正常なユーザー中断の整合化後、同一 invocation 内で自動 join |
| `cmoc feedback report` | `feedback_report` | 同一 invocation 内の自動 join |

feedback report の自然完了と正常なユーザー中断は、いずれも自動 join の対象とする。publication の違いは、feedback の自動 join と確定 [SPC-000392]、feedback のユーザー中断 [SPC-000400] に従う。

異常時に `cmoc run join` [DEC-000041] で確定済みの成果を取り込めるか、`cmoc run abandon` [DEC-000042] で run を破棄できるかは、run の join 失敗と復旧 [SPC-000355] に従って判断する。封印済み report cut を持つ自動 join 済み feedback run の復旧は、join 後の公開失敗 [SPC-000399] に従う。

汎用の `cmoc run fork` は提供しない。`cmoc session fork`、`cmoc session join`、および `cmoc session abandon` は維持し、外側の session lifecycle として扱う。

`cmoc decision assist`（編集を任された場合を含む）、`cmoc tui`、run を作らない cmoc 自身の機械的更新、および session join の conflict 解消は、この editing run lifecycle の対象ではない。

`cmoc feedback close` も編集 run を作らない。未終了の feedback run との排他は、`feedback close` の事前条件 [SPC-000371] に従う。

run の隔離資源と一般 lifecycle は、run の作業隔離 [SPC-000286] を正本とする。session と run の永続 state は、状態ファイル `{{cmoc-session-state-file}}` [SPC-000292] を正本とする。

## [SPC-000339] 公開コマンド名

決定の相談・編集には `cmoc decision assist` [DEC-000002]、反映には `cmoc decision apply` [DEC-000004]、実装とテストの改善には `cmoc realization refactor` [DEC-000015] を公開する。このうち assist は編集 run を作らない [DEC-000121]。編集 run を開始するだけのコマンドは設けない [DEC-000129]。廃止したコマンド名を alias として受け付けず、help、自動補完、report、console、およびログには公開コマンド名を使う [DEC-000079]。

run の分岐を表す fork、`run.fork_commit`、各 commit の名称 [SPC-000547]、および作業ごとの builder・agent call 種別 [DEC-000022] と設定キー [DEC-000094] は、公開 CLI の階層とは区別する。

## [SPC-000340] 同時実行の境界

1 session に active な編集 run は高々 1 つとする。active run の state field は、run の状態項目 [SPC-000305] を正本とする。

`run.state` が `running`、`joinable`、または `error` の間は、新しい editing run を開始しない。`ready` の検査から `running` の保存または開始失敗時の回収までの間も、同じ session で別の run 開始や session 終了を並行して進めない [DEC-000083]。事前に読んだ `ready` を使い回さず、開始できる時点で共通事前条件 [SPC-000341] を確かめる。

`joinable` の run は、同じ invocation の自動 join と後処理でも active なままとする。自動・明示 join、abandon または workload 固有 recovery の開始から終了処理を終えるまでは、同じ session の別の run 開始・join・abandon・recovery、および session join・abandon を重ねて開始しない。cleanup に先立つ `ready` への遷移だけで、この実行中の処理との重複を許可しない。`ready` 初期化後に停止した invocation の未完了処理は、run の join 失敗と復旧 [SPC-000355] に従って識別し、新しい run の開始や session の終了に先立って扱いを確定する。

停止して残った `joinable` または `error` の run では、取り込み成立の有無に応じて復旧操作を選ぶ [SPC-000355]。`run.state` だけでは破棄の可否を判断できない。

## [SPC-000341] 共通事前条件

editing run を開始する workload 固有コマンドは、doctor の共通前処理 [SPC-000124] と workload が必要とする preflight の後に、session と編集 run の共通事前条件 [SPC-000296] を検査する。満たさない場合はエラー終了する。

session 側の worktree と staging area の両方を確認する [SPC-000298]。未コミット差分を自動 stash、commit、revert、または破棄して事前条件を満たしてはならない。

## [SPC-000342] 共通開始処理

`{{run-id}}` は、隔離して作業する 1 つの編集 run を識別する。書式と採番は、共通 ID の書式 [SPC-000249]、種類別のプレフィックス [SPC-000250]、採番と順序保証 [SPC-000251] に従う。同じ run の作業、workload が許可する再開、join、および abandon では、発行済みの run ID を保持する。

workload は、write 権限を持つ最初の本命 agent call の開始前に次の準備を完了する [DEC-000134]。`decision apply` では形式検証・修正 [DEC-000003] の開始前に済ませる。

1. 新しい編集 run の run ID を発行する。
2. run の branch [SPC-000289]、run の worktree [SPC-000290] に従って、`{{cmoc-run-fork-commit}}`、`{{cmoc-run-branch}}`、および `{{cmoc-run-worktree}}` を確定し、作成した worktree の初回利用に必要な配置先の準備を完了する。
3. session state の `run.state` を `running` にし、`kind`、`branch`、`fork_commit` を保存する。

成立前に準備や状態保存が失敗したら、今回作成したと確認できる worktree・branch だけを回収する [SPC-000290]。作成途中の登録、既存の資源や変更の帰属を判別できなければ削除せず、残存資源と対処を示す。存在しない run に対する join・abandon は案内しない。

準備後、workload の編集作業を `{{cmoc-run-worktree}}` 上で行う。

## [SPC-000343] 編集責務と想定内差分

- agent が編集してよい file と cmoc が機械的に更新してよい file は、workload 固有仕様で定義する。
- 確定する処理単位ごとに、開始時と確定前の両方で差分の区分を調べる。削除は旧パス、追加は新パス、移動は両方で検査する。編集を許された差分と cmoc 自身の管理更新を分けて検査し [DEC-000059]、その単位の成果だけを `{{cmoc-run-branch}}` に commit する。
- run worktree に未確定差分を残したまま、次の処理単位、join、publication、または cleanup へ進んではならない。
- ユーザー中断を正常系として扱う workload は、個別仕様が定める commit または rollback を終えてから `run.state` を `joinable` にする。realization refactor の停止と確定の境界は、refactor の不可分な確定区間 [SPC-000444]、refactor のユーザー中断 [SPC-000446] に従う。
- 続行不能な失敗では、成立済みの run を `error` にする。失敗した単位を確定せず、先に確定した成果を保つ。書き込み得るプロセスの停止と変更の帰属を確認して、その単位の未確定差分だけを戻す。安全に戻せなければ作業先を保ち、取り込みを止める。
- editing run と feedback data の境界は、既存の作業と feedback の境界 [SPC-000203] と session のスキーマ設計 [SPC-000294] を正本とする。

各 workload と join の call に提供する文書検索は、文書検索 MCP [SPC-000034] に従う。検索の管理物は、検索データの識別と保存先 [SPC-000154] に従って成果差分から分離し、cleanup 時は同節の回収責務を適用する。

## [SPC-000344] 正常終了時の自動 join

run を作る workload は、個別仕様に従って本命処理の成果を確定した後、`run.state=joinable` にして、同じ invocation 内で自動 join する。正常系として定義されたユーザー中断では、子 process の停止と未確定処理単位の整合化を終えてから、この境界へ進む。本命処理の続行不能な失敗では自動 join しない。

自動 join は、手動の `cmoc run join` [SPC-000346] と同じ事前条件、差分検査、merge、競合解消、post-join、および cleanup 条件を適用する。公開 CLI を再帰的に起動する必要はない。

`joinable` は確定済み成果を取り込める状態であり、invocation の正常終了ではない。自動 join と必要な後処理、結果保存、`ready` への初期化、および資源の cleanup の結果を確定してから、最外側の invocation を終了する。各処理の順序と失敗時の扱いは、run の取り込みと後処理 [SPC-000350]、run の join 失敗と復旧 [SPC-000355]、使用済み branch と worktree の削除 [SPC-000357] に従う。

realization refactor では、全対象の調査完了や改善の収束を join の条件にしない。確定済み成果物と、次の新しい refactor run の選択順序に使う refactor state を取り込む。実行途中の同じ run を再開する操作は設けない。

feedback の自然完了では、`incomplete` を含む publication と workload 固有 cleanup まで必要とする。その境界は、案件一覧の公開 [SPC-000396] に従う。ユーザー中断では公開を伴わない feedback の取り込み [SPC-000401] に従う。

run 成立前に終了した場合は、共通開始処理 [SPC-000342] と個別の中断規則に従って作成途中の資源を回収し、存在しない run、`joinable` state、または join を作らない。中断後に許す処理と自動 join 自体の取消・失敗の区別は、中断時の共通動作 [SPC-000507] に従う。

## [SPC-000345] join と abandon の共通事前条件

自動 join、`cmoc run join`、および `cmoc run abandon` は、次の条件を共通して検査する。

- 現在の branch が `{{cmoc-session-branch}}` または active な `{{cmoc-run-branch}}` のいずれかである。
- 対応する `session.state` は、`session.state` の定義 [SPC-000301] が定める `active` である。

手動の join・abandon では、どちらの branch から実行しても同じ session と run を特定する [DEC-000083]。現在の branch 名の session ID から状態ファイル [SPC-000293] を選び、保存された `run.branch` [SPC-000308] の session ID と照合する。run branch から実行した場合は branch 名全体も一致することを確認する。`ready` への初期化後に停止した join では、先に join の復旧手順 [SPC-000355] に従って未完了処理の有無と状態の復元の要否を確認する。

## [SPC-000346] `cmoc run join`

### [SPC-000347] active workload の解決と引数

- join 対象の workload と branch は session state の `run.kind` と `run.branch` から解決する。
- 位置引数やサブコマンド固有の option は受け取らない。廃止した `--force-resolve` [DEC-000059] は不明な option として join 開始前に拒否し、help・自動補完 [SPC-000000]・復旧案内に出さない。

### [SPC-000348] 事前条件

取り込み前の join では、次の場合はエラー終了する。

- `run.state` が `joinable` または `error` ではない。
- `run.kind`、`run.branch`、`run.fork_commit` のいずれかを state から特定できない。
- run の作業先と branch の対応 [SPC-000290] を確認できない。
- session と run のいずれかの worktree または staging area に未コミット差分がある。

自動 join でも、開始時点でこれらを再検査する。前回の join が停止している場合は、先に run の join 失敗と復旧 [SPC-000355] に従って対象 run と取り込み成立の有無を確認する。未取り込みなら残存処理と差分を整合させてから、clean な状態を要求する検査へ進む。取り込み済みなら、同節の後処理の復旧条件を用いる。session 側の既存の未コミット差分を自動 stash、commit、revert、または破棄して取り込みを強行してはならない。doctor preprocess が自身の仕様に従って作成する commit は、この禁止によって変更しない。

workload または join の停止失敗後は、書き込み得る process の停止と未確定処理単位の整合化を確認してから join する。realization refactor 固有の停止確認は、refactor のエラー処理 [SPC-000447] に従う。

### [SPC-000349] 差分検査

- 自動・明示 join ともに、`run.fork_commit`（`{{cmoc-run-fork-commit}}`）から、run の取り込みと後処理 [SPC-000350] が定める統合前 run HEAD までを検査する [DEC-000059]。active workload の想定内差分だけを許可する。
- 想定外差分があれば、該当パスごとにどの変更がなぜ許されないかを報告し、session の統合に進まずエラー終了する。想定外差分を含む run の確定済み成果をそのまま保持する。差分を取り消して続行する手段は設けない。すでに加えた準備変更の扱いは、失敗時の復旧 [SPC-000258] に従う。
- run 開始後の session branch の commit 済み変更は、decision・reference・spec・realization の区分で制限せず統合対象とする [DEC-000127]。session 由来の変更を workload の想定外差分として拒否・revert してはいけない。

この検査は元の workload の成果物に対する検査である。再試行でも保存した統合前 run HEAD を用い、session の統合、競合解消、または refactor state 同期を含む準備後の HEAD を終点にしない。取り込み済みの復旧では、この検査を再適用しない。

競合解消の付随編集は、競合解消の受理と報告 [SPC-000261] に従って検査し、元の workload の変更 path 集合へ限定しない。cmoc の管理更新は各管理物の規則で検証する。`feedback_report` の issue 単位差分検査など、本命作業の受理条件をこれらの処理で省略・緩和しない。

### [SPC-000350] merge と post-join

自動 join と明示 join は、全 workload で「run 側での準備 → session への取り込み → 後処理」の順とする。統合と同期の変更を run 側の履歴に残し、準備済みの tree を session へ取り込む。同期 commit を取り込み後の session branch に直接追加する処理は行わない。merge 後の到達可能履歴から同期 commit を除くことは目的にしない。

この lifecycle では次の基準を区別する。

| 名称 | 意味 |
|---|---|
| 統合前 run HEAD | join 準備による変更を加える前の、元の workload の確定済み成果。差分検査の終点と、取り込み前の rollback の基準。 |
| 基準 session HEAD | その回の準備で run へ統合する、commit 済みの session HEAD。最終取り込みの前提。 |
| 準備完了 run HEAD | session の統合、競合解消後の機械検査、および refactor state 同期を完了して確定した run HEAD。session へ取り込む成果。 |

基準と処理結果の永続化は、join の復旧情報 [SPC-000295] に従う。`run.fork_commit` はこれらの HEAD で置き換えない。

#### [SPC-000351] run 側での準備

準備・取り込み・復旧の共通処理は、join の準備・取り込み・復旧 [SPC-000255] に従う。run join は取り込み元を run、取り込み先を session とする。

1. 既存の復旧情報を照合し、取り込み済みなら準備を繰り返さず後処理へ進む。未取り込みなら残る準備を安全に復旧する。
2. 元の確定済み成果を統合前 run HEAD として記録する。join 前の doctor が run に管理更新を加える場合も、その更新より先に記録し、再試行では前回の統合前 run HEAD を保持する。
3. doctor の共通前処理 [SPC-000124] と事前条件を検査し、対象 run と今回の開始時の state を確定する。基準 session HEAD を記録し、run の差分検査 [SPC-000349] に合格した場合だけ次に進む。doctor の同期境界は、編集 run の join 時の同期 [SPC-000145] に従う。
4. 共通処理で session を run へ統合し、競合の有無を問わず統合結果の検査・再検査 [SPC-000647] と refactor state の同期を完了する。準備完了 run HEAD とその検査結果を保存する。

#### [SPC-000352] session への取り込み

共通の取り込み条件を満たす場合だけ、準備完了 run HEAD を session へ取り込む。その取り込み commit を `{{cmoc-run-join-commit}}` とし、no-op の場合は `null` とする。session の更新を検出した場合は同じ試行で取り込み直さず、共通の復旧と再試行に従う。

#### [SPC-000353] 後処理

1. active workload が定める join 後 hook を実行する。apply の比較始点は、apply の join 後の処理 [SPC-000320] に従う。
2. workload 固有の取り込み後処理を完了する。feedback の自然完了では join 後検査・publication・入力と work artifact の cleanup、中断後または明示 join では publication 未実施の記録を行う。
3. 準備、取り込み、hook、および workload 固有処理の結果と、run identity を含む report を保存する。その後 `run.state=ready` とし、active run 情報を初期化する。
4. 使用済み branch と worktree の削除 [SPC-000357] に従い隔離資源を回収する。state 更新と cleanup の実際の結果を同じ invocation の primary report の機械生成版に反映する。その後、重要事項の確認用呼び出し [SPC-000104] に従って確認結果と確認自身の記録を加え、primary report を保存してから terminal result を確定する。report に後続処理の成功を先取りして記載しない。

refactor state の同期保証は、取り込み成立時の tree に対するものとする。その後の人間編集への追従は次の通常同期で行い、この後処理や取り込み済みの復旧では再同期しない。

自然完了した feedback の publication artifact は immutable のまま保ち、最外側の実行結果は起動ごとの invocation report [SPC-000409] に保存する。

### [SPC-000354] 競合解消

判断基準、agent と cmoc の責務、受理、および報告は、join の競合解消 [SPC-000253] に従う。

自動・明示 join ともに、session を source、run を target とする準備中の run worktree で、Git の競合や統合結果の検査で見つかった不整合を解消する。decision・reference の確定済み変更を含む編集範囲は、統合の判断基準 [SPC-000259] に従う。元の workload の commit や feedback の issue commit を書き換えず、統合結果へ調整を加える。refactor state の競合解消と同期は cmoc が担当する。

run 固有の入力には `build_run_join_conflict_resolution_request` [DEC-000022] を使う。検査結果を含む共通 request builder への入力と呼び出し [SPC-000262] は全 workload で共通とする。feedback の封印後の入力・調整範囲は、封印後のマージ調整 [SPC-000393] に従う。

### [SPC-000355] join の失敗と復旧

本節の失敗・取消による state と終了結果の扱いに対し、primary report の重要事項確認の未完了には、確認結果と終了結果の分離 [SPC-000110] の例外を適用する。

join の事前検査で停止した場合は、取り込みを開始せず、既存の差分と run を保持する。その invocation の対象となる停止済み run を特定できる場合は `run.state=error` とする。対象がない場合は存在しない run や state を作らず、別の実行中 invocation を妨げる state 変更も行わない。失敗・取消を本命処理の正常終了や正常なユーザー中断へ変換しない。

取り込み前の取消、変更の帰属確認、取り込み成立の照合、および取り込み後に rollback しない境界は、共通の join 失敗時の復旧と再試行 [SPC-000258] に従う。未取り込みのまま停止した run は、準備の取消を完了した場合も `run.state=error` とし、元の成果を持つ run branch と run worktree を保持する。

取り込み成立後の失敗も `run.state=error` として、未完了の hook、report、publication、state 更新、または cleanup を記録する。状態保存自体に失敗した場合は成功と表示せず、確認できた state と復旧に必要な記録を残す。

この確認は、`ready` 初期化後の失敗・取消・停止で active run 情報が消えている場合にも行う。復旧情報から未完了の必須処理を特定したら、保存した run identity に対応する active run 情報を復元して `error` とする。結果を保存して cleanup の保留を確定した正常終了と、処理途中の停止を区別する。後処理だけの復旧では、必要な記録を検証して削除済み資源と残存資源を区別し、削除済みの run 資源の再作成や取り込み前の事前条件の再成立を要求しない。session 状態に関する workload 固有の再開条件は維持する。

未取り込みの再試行では、元の成果に対して差分検査をやり直す。取り込み済みの場合は共通処理で元の取り込み結果を確認し、未完了の後処理だけを進める。apply の join 後 hook [SPC-000320] は、取り込みが成立した join の開始時 state に基づく。取り込み前に失敗した試行の state や後処理再開時の state と混同しない。

復旧情報 [SPC-000295] と Git の状態を照合し、次の条件で操作を選ぶ [DEC-000045]。取り込みの成否や変更の帰属が不明な場合には、共通の停止条件 [SPC-000258] を優先する。案内には復旧の範囲と操作 [SPC-000516] を適用する。

- 未取り込みで必要な資源と確定済みの成果が残っていれば、本命処理の途中までの成果も、事前条件 [SPC-000348] と差分検査 [SPC-000349] を満たして取り込める。想定外差分で停止した場合は `cmoc run join` を案内しない。手動で再実行されても、同じ範囲の検査を省略しない。
- 未取り込みの run 全体の破棄には、想定外差分で停止した場合も `cmoc run abandon` の事前条件 [SPC-000360] と破棄手順 [SPC-000361] を適用する。成果を取り出すための操作として破棄を案内しない。
- 取り込み済みなら、merge commit を作らずに成立した場合も含め、`cmoc run abandon` を拒否する。未完了の後処理は原則として `cmoc run join` で再開する。

封印済み report cut を持つ自動 join 済み feedback run の後処理だけは `cmoc feedback report` で再開し、join 後の公開失敗 [SPC-000399] に従う。

### [SPC-000356] feedback run の取り込み後処理

自然完了時の自動 join は、feedback の自動 join と確定 [SPC-000392]、案件一覧の公開 [SPC-000396] に従う。ユーザー中断後の自動 join と、停止 run の明示 join は、公開を伴わない feedback の取り込み [SPC-000401] に従う。

### [SPC-000357] 使用済み branch と worktree の cleanup

次の条件をすべて確認できた場合だけ、`{{cmoc-run-branch}}` と `{{cmoc-run-worktree}}` を削除してよい [DEC-000085]。

- `run.state` が `ready` である。
- 残存資源の帰属 [SPC-000290] を確認できる。
- 取り込み成立を確認でき、記録された準備完了 run HEAD が `{{cmoc-session-branch}}` から到達可能である。残存する run branch・worktree はその成果を指し、新しい未確定差分を持たない。
- 必要な後処理の結果と report が保存済みであり、隔離資源を削除しても取り込みと未完了処理を判別できる復旧情報が保持される。

確認に失敗した場合は削除せず、warning として report する。取り込みの成否や変更の帰属が不明なら共通の停止条件 [SPC-000258] を適用する。cleanup の保留と、削除操作自体の失敗を区別し、後者は run の join 失敗と復旧 [SPC-000355] に従う。`ready` であることだけで、資源削除まで完了したとは表示しない。

## [SPC-000358] `cmoc run abandon`

### [SPC-000359] active workload の解決と引数

- abandon 対象の workload と branch は session state から解決する。
- worktree は branch に含まれる session ID と run ID から、`{{cmoc-run-worktree}}` の配置 [SPC-000553] に従って決定する。
- 引数は受け取らない。

### [SPC-000360] 事前条件

次の場合はエラー終了する。

- `run.state` が `ready` である。
- join または後処理が実行中である。
- 対象 run の未取り込みを確認できないか、join に伴う変更の帰属が不明である [SPC-000355]。
- active run の kind・branch・所定の worktree を特定できない、または残存資源の帰属 [SPC-000290] を確認できない。
- `{{cmoc-session-branch}}` 側の worktree または staging area に未コミット差分がある。

### [SPC-000361] 破棄と cleanup

- session branch、その commit、session home branch、保存済み report、session state file 自体を破棄してはいけない。
- `run.state` が `running` の場合は対象を照合して対応する process を停止し、停止を確認してから cleanup する [SPC-000506]。停止失敗後の run も、`error` であることを理由に停止確認を省略しない。realization refactor 固有の停止確認は、refactor のエラー処理 [SPC-000447] に従う。
- 停止確認後、破棄に入る前に、対象が同じ run で未取り込みのままであること [DEC-000042] と破棄の事前条件 [SPC-000360] を再確認する。途中で自動 join に移った場合は破棄しない。
- 削除対象の外から、対象を再確認して run worktree、run branch の順で取り除く [DEC-000105]。未 merge の成果や対象 run の未確定差分は破棄してよい。
- cleanup 後に `run.state` を `ready` にして active run 情報を初期化する。
- 破棄作業そのものに agent call を使わない。primary report の重要事項確認 [DEC-000077] は共通規則に従う。
- 対象 run の資源がすでに削除済みと確認できた場合は warning を記録し、再作成せずに残りの cleanup を進めてよい。帰属を確認できない資源は削除しない [SPC-000290]。cleanup または `ready` への初期化に失敗したらエラー終了し、復旧に必要な記録を残す。

active workload が `feedback_report` の場合は、abandon する commit に依存する `fixed` result を publication 可能な state から除外する。raw observation と直前の current pointer を保持し、破棄済み修正を適用済みとして扱ってはならない。

## [SPC-000362] report と terminal result

実行 ID と primary report の共通表示契約は、実行 ID の開始表示 [SPC-000089]、primary report の共通規則 [SPC-000095] に従う。

### [SPC-000363] 共通内容

workload、明示 join、および abandon の report から、run kind、branch、worktree、fork commit、実行前後の state、warning、および cleanup 結果を判別可能にする。同じ commit の記載をまとめても、apply の各段階で比較した始点・終点と分岐元の対応 [DEC-000118] を保つ。

### [SPC-000364] join の共通記録

自動 join を含む workload と明示 join の primary report は、次を判別可能にする。

- 事前条件の検査結果、統合前 run HEAD、基準 session HEAD、準備完了 run HEAD、および差分検査の範囲と結果。
- 差分検査 [SPC-000349] で見つかった想定外差分の箇所と理由、session → run の統合、競合解消 call、機械検査、run 側の refactor state 同期と commit の結果。
- session への取り込み成立の有無、`{{cmoc-run-join-commit}}` または no-op、および成立時の session commit と tree。no-op の join commit は `null` とする。
- 初回の準備・取り込みと、取り込み済みの復旧の区別。復旧で merge を省略しても、元の取り込み commit を `null` や新しい no-op に置き換えない。
- post-join hook、workload 固有の確定処理、state 初期化、および cleanup の実際の結果。
- 失敗段階、process の停止確認、rollback、残存資源・差分、未完了処理、および次の操作。停止した場合は共通の停止時の報告 [SPC-000258] と run の復旧条件 [SPC-000355] に従う。

元の workload の成果と準備による変更を区別する。確定できない値は `null` とし、未実行・失敗・完了・以前の完了結果の再利用を区別する。複数の役割を持つ同じ commit は一度掲載して役割を対応付ける。記録の具体的な field 名や保存形式は固定しない。

各回の回答原文、付随編集、検査結果、未解消事項と差分案の所在を含む解消の記録は、競合解消の受理と報告 [SPC-000261] に従う。競合解消を行わなかった場合は、その旨を示す。

### [SPC-000365] workload の report

workload の report の実行情報には、少なくとも次の項目を含める。

- workload：`run_kind`
- branch：`session_branch`、`run_branch`
- fork commit：`session_fork_commit`、`run_fork_commit`
- worktree：`run_worktree`
- 実行前後の state：`state_before`、`state_after`

確定できない項目は `null` とし、存在しない branch、commit、worktree、または state を作ってはならない。変更 path と完了理由も含める。保存先と workload 固有項目は、workload 固有仕様で定める。

最外側の invocation の primary report は、上記に加えて join の共通記録 [SPC-000364] を含む。

重要事項の確認入力は、これらを掲載した機械生成版とする。run の取り込みと後処理 [SPC-000350] の state 初期化前の保存 report を最終版とみなしたり、内部 join で確認用 call を追加したりしない。失敗経路では、その時点で確定できた結果と未完了処理を含める。

自動 join は親の実行 ID と command を引き継ぐ内部処理とし、独立した primary report、terminal result、完了時のエディタ表示、または完了通知を追加しない。正常終了後の追加の手動 join は案内しない。

feedback の publication または cleanup の再開では、再開時の報告と実行記録 [SPC-000406] に従って、引き継ぐ report と再開した実行の記録を対応付ける。

### [SPC-000366] join と abandon の report

明示 join と abandon は、`natural_completion` と `error` のすべての終了経路で report を保存する。共通事前条件に違反して開始できなかった場合も対象とする。両 report の実行情報には、少なくとも次の項目を含める。

- 実行情報：command、生成日時、repo root、terminal result の共通分類、終了コード
- workload：`run_kind`
- branch：`session_branch`、`run_branch`
- fork commit と worktree：`run_fork_commit`、`run_worktree`
- 実行前後の state：`state_before`、`state_after`

join report には join の共通記録 [SPC-000364] を含める。確定できない項目は `null` とする。

| report | 保存先と役割 | 詳細結果に含める内容 |
|---|---|---|
| join report | `{{repo-root}}/.cmoc/gu/report/run/join/{{execution-id}}.md` に保存し、`cmoc run join` の primary report とする。 | join の共通記録、事前条件違反、エラー、および関連ログ。 |
| abandon report | `{{repo-root}}/.cmoc/gu/report/run/abandon/{{execution-id}}.md` に保存し、`cmoc run abandon` の primary report とする。 | 停止した process、破棄対象、state 遷移、cleanup、残存資源、エラー、および関連ログ。 |

join または abandon を開始できなかった場合は、確定できた active workload と state、事前条件違反、および未実行の処理を report する。実行していない merge、hook、破棄、または cleanup の結果を作ってはならない。

### [SPC-000367] terminal result

terminal result の出力先、共通 field、および表示順序は、端末表示とファイル出力・ログの規則 [SPC-000086] を正本とする。各 lifecycle 操作では、次の内容を示す。

- workload の terminal result では、自動 join を含む終了結果を示す。run 成立前に終了した場合は、その段階を示し、存在しない run の操作を案内しない。
- 成立済み run の異常時は、workload・明示 join・abandon とも、state と残存資源・差分に応じて手動 join・abandon または workload 固有 recovery の実行可否を示す。停止理由と次の操作は run の復旧条件 [SPC-000355] に従って案内する。
- 明示 join と自動 join を含む workload の terminal result では、run 側の準備と refactor state 同期、session への取り込みと `{{cmoc-run-join-commit}}`、post-join hook、および cleanup の結果をサブコマンド固有結果として判別可能にする。取り込み済みの復旧では、今回再開した処理を示す。
- apply の比較始点を保持した join を、report や terminal result で「比較始点を更新した」と表示してはならない。
- abandon の terminal result では、破棄対象と cleanup の結果をサブコマンド固有結果として判別可能にする。
