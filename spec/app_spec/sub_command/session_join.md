# [SPC-000482] `cmoc session join`

## [SPC-000483] 概要

`cmoc session join` は、`{{cmoc-session-branch}}` で home の変更を統合・検証し、その結果を `{{cmoc-session-home-branch}}` へ取り込んで session を完了するコマンドである。通常の実行は現在 checkout している session を対象とし、取り込み後の復旧は同じ worktree の home からも行える。通常の git branch 同士の汎用 merge wrapper としては使用しない。

merge source、merge target、および `{{repository-default-branch}}` の扱いは、Git branch の役割 [SPC-000538] と Git commit の役割 [SPC-000547] を正本とする。

## [SPC-000484] 引数

引数は受け取らず、merge source と merge target は session から決定する。

## [SPC-000485] 事前条件

新しい join は、session と編集 run の共通事前条件 [SPC-000296] を満たす。未完了の join がある場合は、同じ session と worktree の復旧情報を先に照合する。未取り込みなら安全に準備を戻してから条件を確認し、取り込み済みなら削除済み session branch や `active` state の再成立を要求しない。復旧対象が一意に定まらない場合は停止する。

対応する `{{cmoc-session-state-file}}` から `{{cmoc-session-home-branch}}` を特定できない場合、またはその local branch が存在しない場合は、エラー終了する。remote-tracking branch から推測して作成しない。session ごとの排他と復旧情報の再確認により、同じ join の同時実行を防ぐ。

## [SPC-000486] 実行手順

準備、取り込み、失敗時の取消、および再試行の共通処理は、join の準備・取り込み・復旧 [SPC-000255] に従う。

1. 対象 session と復旧情報を確認する。取り込み済みなら、doctor・準備・merge を繰り返さず後処理へ進む。
2. 事前条件を確認し、準備前の session HEAD を記録する。doctor の共通前処理 [SPC-000124] を呼び出し、refactor state の entry 同期は統合後まで遅延する。
3. session branch 上で基準 home HEAD を merge し、競合の有無を問わず統合結果の検査・再検査 [SPC-000647] と管理物の同期を完了する。
4. 同じ worktree を home branch へ切り替え、準備完了の session を取り込む。未取り込み commit がなければ共通の no-op 条件を適用する。
5. `{{cmoc-session-state-file}}` の `session.state` を `joined` にする。
6. 安全に削除できる場合のみ session branch を削除する。実際の state と cleanup 結果を含めて詳細記録と primary report [SPC-000493] を保存した後、join の完了を記録する。

## [SPC-000487] `{{cmoc-session-home-branch}}` が進んでいた場合

`{{cmoc-session-home-branch}}` が session 作成後に進んでいてもエラーにはせず、その回の基準 home HEAD として session 側で統合する。準備中に home がさらに更新された場合は、その回の取り込みを停止し、共通の復旧と再試行に従う。

## [SPC-000488] feedback state との境界

session join と repository-local feedback state の境界は、feedback の管理対象と配置 [SPC-000226] を正本とする。

## [SPC-000489] Git の競合と統合で生じた不整合

Git が競合を報告せず、統合結果の検査で問題が見つかった場合も、判断基準、agent と cmoc の責務、受理、および報告は、join の競合解消 [SPC-000253] に従う。準備 merge の source は基準 home HEAD、target は home 統合直前の session HEAD とする。

未解消で停止する場合や、呼び出し・検査自体に失敗した場合は、home への取り込み、`session.state=joined` への更新、および session branch の削除を行わない。取り込み前の復旧 [SPC-000258] を行い、`session join` の失敗時の処理 [SPC-000491] に従い停止する。

## [SPC-000490] 競合解消用の agent call

agent は、home を session branch へ統合中の worktree を cwd とする。decision・reference の確定済み変更を含む編集範囲は、統合の判断基準 [SPC-000259] に従う。session join のために新しい editing run は作らない。

session 固有の入力には `build_session_join_conflict_resolution_request` [DEC-000022] を使う。この builder は共通 request builder を呼び出す。共通 policy、指示文と起動条件の構築は、競合解消の入力 [SPC-000262] に従う。

## [SPC-000491] その他、コマンドが想定外に失敗した場合

取り込み前に安全な取消を完了できた場合は、session branch を準備前の成果へ戻し、`session.state=active` として保持する。未解消理由への対応や通常の編集を行った後、`cmoc session join` で新しい試行を開始できる。

復旧を完了できない場合は `session.state=error` として残存状態と復旧情報を保持する。取り込みの成否や変更の帰属が不明な場合は、共通の停止条件 [SPC-000258] を適用する。

home への取り込み成立後の失敗も `error` とし、確定した home commit を取り消さない。同じ worktree からの `cmoc session join` で復旧対象と未完了の後処理を特定できれば、session branch が削除済みでもその後処理だけを再開する。`joined` の保存後に停止した場合も、完了記録がなければ復旧対象とする。

未完了の join を通常の doctor、編集 run の開始、session fork、または session abandon で上書きしない。これらの操作で未完了の join を検出したときも、復旧の範囲と操作 [SPC-000516] に従って先に必要な対処を案内する。エラー分類とスタックトレースは、エラー処理の共通規則 [SPC-000188] に従い、停止理由と次の操作を terminal result に示す。重要事項確認の未完了は、確認結果と終了結果の分離 [SPC-000110] に従う。

## [SPC-000492] `{{cmoc-session-branch}}` 削除の条件

- 残存する session branch が準備完了 HEAD を指し、その成果が home から到達可能であると確認できた場合に限り、`{{cmoc-session-branch}}` を削除する
- 削除の安全を確認できない場合は、`{{cmoc-session-branch}}` を削除せず、warning としてユーザーに通知する。共通の停止条件 [SPC-000258] に該当しなければ、削除を保留して残る後処理を続行する。

## [SPC-000493] primary report

実行 ID と primary report の共通表示契約は、実行 ID の開始表示 [SPC-000089]、primary report の共通規則 [SPC-000095] に従う。

- doctor preprocess や事前条件での停止を含め、primary report には home への取り込みの成否と残る後処理を示す。取り込み前の停止、no-op による成立、取り込み後の失敗を区別し、復旧時は元の取り込みと今回完了した処理を分ける。
- primary report は `{{repo-root}}/.cmoc/gu/report/session/join/{{execution-id}}.md` に保存する。
- 詳細記録の実行情報には、command、生成日時、repo root、terminal result の共通分類、終了コード、session branch、home branch、準備前の session HEAD、基準 home HEAD、作成した merge commit、および session state の実行前後の値を含める。確定できなかった値は `null` とする。
- 詳細結果には、事前検証、準備完了 session HEAD、取り込み成立の commit と tree、branch 切替、merge 結果、準備の取消と復旧結果、conflict path、conflict 解消用 agent call の実行状態と機械検査後の merge の確定、state 遷移、session branch の cleanup、warning またはエラー、および Codex call log を含める。
- 停止した場合は両 join に共通の停止時の報告 [SPC-000258] と、session の復旧条件 [SPC-000491] に応じた次の操作を含める。
- 各回の回答原文、付随編集、検査結果、未解消事項と差分案の所在を含む解消の記録は、競合解消の受理と報告 [SPC-000261] に従う。
- 実行しなかった merge、conflict 解消、state 更新、または cleanup は未実行として扱う。確定していない解消結果を作ってはならない。
