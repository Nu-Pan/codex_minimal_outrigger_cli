# [SPC-000253] join の競合解消

## [SPC-000254] 目的と適用範囲

`cmoc run join`、編集 run を作る workload の自動 join、および `cmoc session join` は、取り込み元で統合と本書に定める機械検査を終えてから、その結果を取り込み先へ確定する。通常の Git merge を先に試み、編集可能と確認した内容の競合があれば追加フラグなしで agent に統合を委ねる。agent は両 branch の両立可能な変更を保持し、必要な付随修正を含め、可能な限り競合を解消して検証・テストに合格する状態を目指す。

本書は、join の準備・取り込み・復旧、および競合解消の共通判断基準と責務を所有する。両 join はこれらを一つの共通実装で扱い、コマンド側は対象の決定、固有の事前条件、state 更新、post-join、および資源回収を担当する。汎用 Git merge wrapper、新しい人間意図の決定、または元の workload の権限拡大を目的としない。コマンド固有の契約は次の正本に従う。

- run の自動 join [SPC-000344] と明示 join [SPC-000346] での差分検査、編集範囲、取り込み、失敗時の復旧、post-join、および cleanup。
- feedback の統合後の判定入力照合と公開 [SPC-000392]、公開失敗時の再確認待ちと復旧 [SPC-000399]。
- session の競合解消時の編集範囲 [SPC-000489] と想定外の失敗時の扱い [SPC-000491]。

## [SPC-000255] 共通の準備・取り込み・復旧

### [SPC-000256] 対象と基準

| join | 取り込み元と準備場所 | 取り込み先 |
|---|---|---|
| run join（自動・明示） | run branch と run worktree | session branch と session worktree |
| session join | session branch と現在の session worktree | session home branch。同じ worktree を取り込み時に切り替える |

取り込み元の準備前の HEAD を「元の成果」、その回に統合する取り込み先の HEAD を「基準 HEAD」、統合・機械検査・管理物の同期を終えた取り込み元の HEAD を「準備完了 HEAD」とする。join が加える管理更新より先に元の成果を記録し、再試行でも準備変更と混同しない。復旧情報は `{{cmoc-root}}/spec/app_spec/session_state.md` の「join の復旧情報」に従って保持する。

### [SPC-000257] 準備と取り込み

1. 対象と復旧情報を確認する。取り込み済みなら準備を繰り返さず、未完了の後処理へ進む。未取り込みなら残る準備を復旧し、コマンド固有の事前条件と差分検査を満たすことを確認する。
2. 取り込み元で基準 HEAD を merge する。競合があれば解消し、競合の有無を問わず統合結果を機械検査する [SPC-000260]。元の成果の commit は書き換えず、準備変更を後続の履歴として扱う。
3. 統合後の tree で refactor state の値を統合し、entry 集合を同期する。tracked 差分があれば取り込み元で commit する。同期内容は `{{cmoc-root}}/spec/app_spec/sub_command/realization_refactor.md` の「join での統合」「entry 集合の同期」に従う。
4. cmoc が担当する機械検査を完了し、取り込み元の worktree と staging area を clean にする。準備完了 HEAD と検査・同期結果を、取り込みを始める前に保存する。先行する検査記録を使う場合も、その tree に適用できることを確認する。
5. 取り込み元が準備完了 HEAD を指し、取り込み先が基準 HEAD を指し、両 worktree と staging area が clean であることを確認する。確認から取り込み成立までこの条件を保つ。取り込み先が途中で更新されていれば、その回は停止する。最新の取り込み先を統合し直すのは次の試行とする。
6. 未取り込み commit があれば取り込み先で `--no-ff` による merge commit を作成し、準備完了時と同じ tree であることを確認する。同期差分も未取り込み commit もなければ no-op とし、基準 HEAD と準備完了 HEAD の対応を記録する。この記録だけを目的とする空 commit や agent call は作らない。

merge commit の確定、または no-op 成立の記録が、取り込み前後の失敗境界である。元の成果が取り込み先から到達可能な場合も、初回は統合後の tree に対する同期要否を確認する。これを、取り込み済みの復旧で準備を省く場合と混同しない。同期保証は取り込み成立時の tree に対するものであり、その後の人間編集への追従は次の通常同期で行う。

### [SPC-000258] 失敗と再試行

取り込み前に競合解消 call・機械検査・準備・取り込み操作が失敗または取消になった場合は、書き込み得る process の停止と変更の帰属を確認してから、cmoc が進行中の merge を中止し、今回の準備が加えた commit と未確定差分だけを取り消す。doctor の準備更新、run の `--force-resolve` による取消、内容統合、付随編集、および refactor state 同期も対象とする。取り込み元の branch・worktree・staging area を元の成果の clean な状態へ戻し、元の確定済み成果と取り込み先の既存変更を保持する。取り込み先に操作途中の差分が残る場合も、その操作が加えたものだけを戻す。途中で加わった commit や人間の差分は取り消さない。

停止または変更の帰属を確認できない場合は rollback しない。復旧を完了できない場合も資源を削除せず、残存状態と必要な操作を報告する。report、ログ、復旧情報、および repository-local feedback state は作業差分の rollback 対象にしない。

取り込み成立後は確定済みの結果を取り消さない。後処理の失敗では、未完了の hook、report、publication、state 更新、または資源回収を記録する。結果保存前の停止も、保存済みの基準・準備完了 HEAD と、取り込み先の履歴・tree の対応から成立を確認する。到達可能性だけを過去の join 成功の証拠にしない。一意に確認できなければ rollback・再 merge・資源削除を行わない。

再試行では、未取り込みなら安全な復旧と事前条件の確認を終えた後、最新の取り込み先を基準に準備し直す。取り込み済みなら再同期・再 merge を行わず、未完了の後処理だけを進める。削除済み資源の再作成は要求しない。失敗時の session/run state と、コマンド固有の再開条件は各 join の仕様に従う。

## [SPC-000259] 統合の判断基準

agent は両 commit の共通祖先以降の変更と進行中の競合状態を基本的な根拠とし、解消の過程で必要と判断した変更・ファイルを追加の根拠にしてよい。両 branch の両立可能な変更をマージ結果に保持し、可能な限り多くの競合を解消する。

編集を許された競合について、妥当な解決方法が複数ある場合は一つを選ぶ。解消に必要なら、両 branch の元の内容をそのまま残さずに書き直してよい。関連ファイルの組み直し、rename・削除、テストの調整、および初期の競合一覧にないファイルの付随編集も、必要に応じて行ってよい。

spec の見直し [SPC-000270] は、両側の変更の統合に必要な範囲に限る。統合後の realization には、統合後の spec を適用する [SPC-000269]。

可能な限り検証・テストに合格する状態にし、衝突解決の過程で発生した事情を解消結果に残さない。適用される規定に違反する結果を解消完了として扱ってはならない。両 branch に解決不能な相反する変更がある場合は、未解消のまま返してよい。

編集と検証は、agent の直接アクセス制限 [SPC-000016]、MCP との責任分界 [SPC-000021] と各 join の編集範囲に従う。直接閲覧を禁じられた情報を Git 履歴経由で読んだり、禁止対象を付随編集したりしない。

## [SPC-000260] agent と cmoc の責務

agent は、調査、内容の統合、および可能な範囲での検証を担当し、作業結果を未コミット差分として残す。Git 操作は状態の参照に限る。未解消が残る場合は最終回答でそのことを報告し、その場合も可能な範囲で作業を尽くして部分成果を残す。

部分成果を残すのは agent が cmoc へ処理を返す時点の責務とする。その後に join が失敗した場合の準備差分は、本書の「失敗と再試行」に従って cmoc が取り消す。

cmoc は次の管理処理を担当する。

- 各 join の事前条件を検査し、merge 前の両 branch の HEAD と初期の競合状態を把握する。
- agent call や競合の staging に先立ち、共通祖先・両 branch・作業ツリーの対応を調べる。移動・削除前のパスと Git が生成した一時パスの元も含め、競合を構成する各ファイルを元の区分と編集先の両方で判定する [DEC-000060]。
- 自動統合されたパスも調べる。片側で spec・realization から decision・reference へ移動した場合は、移動先の内容・種別・モードを移動した側の確定済みのものと照合する。他方の移動元への編集が混入した場合や、移動先の変更の帰属を確認できない場合は、解消を委ねず、パスと理由を示して停止する。移動した側のまま取り込める場合は妨げない。
- cmoc が扱う refactor state を除き、競合に decision・reference などの編集禁止対象が含まれる場合や、元の対応・区分を特定できない場合は、その時点で準備を止める。片側の採用や一括 staging をせず、パスと理由を記録して復旧する [SPC-000258]。競合しない人間の変更は統合する [DEC-000127]。
- 内容の競合を解消する agent call を直列に実行し、終了状態と回答を保存し、解消状況 [SPC-000261] を確認する。文書検索の提供は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「文書検索 MCP」に従う。
- refactor state の競合を解消する。refactor state は agent の直接編集対象にせず、この管理物だけが競合した場合は内容解消用 agent call を必要としない。
- agent の編集前後を照合し、初期の競合と付随する追加・変更・rename・削除のすべてで編集範囲を検査する。許可外の変更があれば staging せず停止する。検査に合格した付随編集も含めて staging する。
- staging 後に unmerged entry と変更されたテキストの conflict marker が残っていないことを確認する [DEC-000084]。開始・共通祖先・終了のマーカーは一つだけ残った場合も検出する。Markdown の見出しにも使う `=======` の一行だけで競合とは判定しない。
- 統合前の両 HEAD と staging 後の tree で decision・spec の項目 ID と参照 [DEC-000001] を照合する。見出し先頭の定義と、表題・本文中の参照を区別し、コード例は除く。次のいずれかがあれば、採番や参照先の変更を行わず、取り込み前の復旧 [SPC-000258] に進む。
    - 両側でそれぞれ定義が一つ以下だった ID に、統合後に複数の定義がある。ID と各定義位置を示す。
    - 統合後の参照先に定義がなく、統合前のどちらにも同じ参照切れがなかった。参照元の項目 ID と参照先 ID の組で照合し、参照元の位置と欠けた ID を示す。参照元の移動や改題だけで既存の参照切れを新規扱いしない。
- 競合を解消した場合も自動統合だけの場合も、検査に合格した tree だけを取り込みに使う [SPC-000257]。競合解消の merge commit は検査後に作成する。
- 各 join の state 更新、生成物の同期、report、および cleanup を行う。

staging、commit、merge の開始・中止、branch・worktree 操作、および cmoc の管理 state の更新は cmoc が担当する。agent のファイル編集だけでは Git index の unmerged entry は解消されないため、内容の編集と cmoc による staging 後の確認を区別する。

refactor state の値の統合と同期内容は、`{{cmoc-root}}/spec/app_spec/sub_command/realization_refactor.md` の「join での統合」「entry 集合の同期」を正本とし、cmoc が管理する最終調査日時の扱いを競合解消 agent に委ねない。join の同期時点は、本書の「共通の準備・取り込み・復旧」、`{{cmoc-root}}/spec/app_spec/doctor_preprocess.md` の「editing run の join での同期時点」と、`{{cmoc-root}}/spec/app_spec/sub_command/editing_run.md` の「merge と post-join」に従う。

## [SPC-000261] 受理と報告

競合解消を委ねた場合は、staging 前に呼び出しの成功と共通の出力 schema [DEC-000022] による正式な結果 [SPC-000043] を確認する。

- `status` が `resolved` のときだけ管理物の統合と staging へ進む。編集範囲・未統合項目・マーカー・文書 ID と参照の検査 [SPC-000260] と各 join の事前条件を満たすまで確定しない。
- `unresolved` は正規の未解消報告として受け付け、出力補正を求めない。マーカーの有無を問わず staging 前に停止し、報告を残して取り込み前の復旧 [SPC-000258] を行う。
- 呼び出しの失敗や、空回答などで共通の補正手順 [SPC-000044] を経ても正式な結果が得られない場合も、取り込み前の失敗とする。自由文の解釈や検証・テストの成否で `status` を補ったり覆したりしない [DEC-000084]。

cmoc の差分検証は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「agent call の差分検証」に従う。マージ結果が片側の内容と一致すること、または編集 path が初期の競合 path 集合と一致することを受理条件にしない。元の workload の差分受理条件は維持し、マージ調整の受理条件と混同しない。機械検査に意味的な正しさの証明を要求せず、agent の判断と検証記録を、cmoc の機械検査結果と区別して扱う。

各 join を行った最外側の invocation の primary report から、次を読み取れるようにする。自動 join 用の primary report は別に作らない。

- 統合した両 commit と初期の競合。変更と削除が衝突するなど、作業ツリーにマーカーが現れず、内容を編集しなくても staging で未統合状態が消える場合も、当初の競合の種類と確定した内容または削除を追跡できるようにする。
- agent call の実行状態、解消状況、回答原文、および call log。未実行や出力がない場合はその状態。
- cmoc が観測した付随編集の対象。rename・削除と、初期の競合一覧外の編集を含む。
- cmoc の機械検査、commit、取り込み、state、復旧、および cleanup の結果と、失敗時に確認できた理由。

agent の判断、検証結果、および未解消事項は回答に含まれる範囲で記録し、述べられていない内容を補わない。call の正常終了と、機械検査後の merge の確定を区別して表示し、いずれも内容の意味的な解消を保証するものとして扱わない。

## [SPC-000262] 競合解消の入力と呼び出し

cmoc は merge を行っている worktree を call の cwd とし、merge 前に確定した source と target の commit ID を渡す。agent はその repository で共通祖先、両側の変更、および進行中の競合状態を必要な範囲で取得する。差分本文や競合 path 一覧を初期 prompt に埋め込まない。参照入力と取得失敗の扱いは、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「Git 差分の参照入力」に従う。

run join の source は基準 session HEAD、target は差分検査と必要な取消を終えた session 統合直前の run HEAD とする。cwd と path context は run worktree から決める。共通 lifecycle の基準と call 固有の入力は、`{{cmoc-root}}/spec/app_spec/sub_command/editing_run.md` の「merge と post-join」「競合解消」に従う。session join の source は基準 home HEAD、target は home 統合直前の session HEAD とし、cwd と path context は session worktree から決める。

受信 agent が cmoc の内部仕様を読まなくても作業できるよう、目的、入力、制約、判断基準、および未解消時の報告義務を指示に含める [DEC-000011]。

- run/session の各 request builder は、コマンド固有の入力を共通の `build_merge_conflict_resolution_request` [DEC-000022] に渡す。統合結果が満たすべき規定、共通の objective、source・target commit の placeholder 定義、Git 操作との境界、未解消時の作業・報告、prompt part の選択、および起動パラメータの構築にこの関数を使う。
- 完全 prompt への共通規定と追加文面の統合には `build_complete_prompt` [DEC-000020] を使う。

競合解消 call の provider、model、reasoning effort は、設定定義 [DEC-000020] に従い、両 join で共有する種別に対応する保存設定 [SPC-000067] から取得する。

両 join の競合解消 call は、同じ `agent_call_kind`、編集範囲、prompt 構築、および起動設定を共用する。正確な値は共通 request builder を正本とする。コマンドごとの commit と worktree の対応は各 join の仕様に従う。feedback の判定入力の照合と再確認待ちへの移行は cmoc の後処理が担当し、競合解消 call へ専用の入力・指示を追加しない。解消作業を再開するための独立した永続 state や、解消内容を再審査する追加レビュー call は設けない。共通 join の復旧情報と検証記録は、`{{cmoc-root}}/spec/app_spec/session_state.md` の「join の復旧情報」に従う。最外側の primary report の重要事項確認は、`{{cmoc-root}}/spec/app_spec/console_and_file_log.md` の「重要事項確認用 call」に従い、競合解消の検証・受理とは分ける。

## [SPC-000263] 確認ケース

以下は共通方針とコマンド固有契約を照合する代表例であり、実装方式を固定するものではない。

| 状況 | 確認する結果 |
|---|---|
| 通常の内容競合 | 追加フラグなしで agent が両立可能な変更を統合し、可能な範囲で検証する。cmoc は解消の申告と機械検査の両方を確認して確定する。 |
| 許可範囲の rename・削除を伴う競合 | agent は関連内容を含めて統合し、cmoc が rename・削除を含め staging する。 |
| 移動元が decision・reference または不明の競合 | 現在のパスが spec・realization でも、マーカーの有無や `--force-resolve` の指定にかかわらず、解消を委ねず取り込みを止める。 |
| 一方で spec を decision へ移し、他方で元の spec を編集した | Git が競合なしで編集を移動先に反映しても、両 join とも取り込まない。移動元・移動先と理由を報告し、両側の元の成果を保つ。他方に編集がなければ移動を取り込める。 |
| 両側が別ファイルに同じ ID の項目を新設した | 競合の有無を問わず、統合後に定義が二つ残れば停止する。同じ項目が一つにまとまった場合や有効な参照だけが増えた場合は止めない。 |
| 一方で項目を削除し、他方で別ファイルからその項目への参照を追加した | Git が自動統合できても、新たな参照切れを示して両 join とも停止する。見出しの表題からの参照も対象とし、コード例や既存の無関係な参照切れだけでは停止しない。 |
| 初期の競合一覧外に必要な修正がある | agent がアクセス境界内で付随編集し、cmoc が観測した対象を記録する。一覧外という理由だけで拒否しない。 |
| 内容の編集後に管理物の競合や staging 待ちの unmerged entry が残る | cmoc が管理物と staging を処理し、その後に残る unmerged entry と conflict marker を検査する。 |
| run 開始後に session 側で競合しない decision・reference・spec または realization の変更が commit 済みである | run 側で統合し、session 由来の変更を workload の想定外差分として拒否・revert しない。元の workload の禁止対象検査と、競合解消 agent のアクセス境界は維持する。 |
| feedback の判定入力が統合で変わる | 共通の内容統合と取り込みを完了する。cmoc が入力変化を検出し、当該 report cut の公開を保留する。判定記録と入力を保持して次回 report の再確認へ回す。 |
| 編集範囲内の変更と削除が衝突し、作業ツリーの内容が変わらずに staging された | マーカーや未統合項目が残らなくても、どちらの変更が結果に残ったかを報告から確認できる。機械検査の合格だけで agent が意図して選んだとは扱わない。 |
| 両 branch の相反する変更を解決できない | agent は未解消を最終回答で報告し、可能な範囲の部分成果を未コミットで残す。 |
| 変更と削除の競合でマーカーがなく、`unresolved` を受理した | 出力補正も staging もせず、取り込みを止める。 |
| `resolved` でもマーカーが残る | 機械検査で停止する。 |
| 回答が空のまま補正が尽きた | 解消済みとみなさず取り込みを止める。 |
| 解消を申告し、検証不足やテスト失敗も報告した | 検証の状況を記録する。それだけで join を拒否せず、元の作業の受理条件も緩めない。 |
| call、機械検査、または取り込み前の管理操作が失敗する | 両 join とも、安全な復旧を確認して準備変更だけを取り消し、元の成果と取り込み先の既存変更を保持する。取り込み確定後は結果を保持し、後処理だけを再開する。 |

仕様の照合や reference の prompt 構築確認だけを、realization の動作検証済みとして扱ってはならない。
