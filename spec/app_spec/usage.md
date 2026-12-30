# [SPC-000512] cmoc 使用方法

## [SPC-000513] 呼び出し方法

- `{{cmoc-root}}/bin` を環境変数 `PATH` に追加し、`cmoc` コマンドで呼び出す [DEC-000079]。目的に応じてサブコマンドを選び [DEC-000033]、依頼を入力する操作と、保存済みの変更や記録を使う操作を区別する [DEC-000048]。

## [SPC-000514] 準備・修復と索引更新

処理対象の work-root で `cmoc doctor` を呼び出す。通常起動で準備不足を案内された場合も、診断に従って修復する。処理内容、正常終了の意味、および結果の確認先は doctor の実行手順 [SPC-000330] に従う。

## [SPC-000515] 想定 workflow

以下では main worktree で session を開始し、同じ場所で提案・編集内容と成果を確認する [DEC-000043]。`cmoc decision assist` と `cmoc tui` の新規起動先は、別の worktree から呼び出しても main worktree となる [DEC-000124]。

1. 人間が作業対象の `{{local-branch}}` へ移動する。
2. 人間が `cmoc session fork` で作業を始める [DEC-000035]。
    - cmoc は現在の branch を `{{cmoc-session-home-branch}}` として記録する。
    - cmoc は `{{cmoc-session-branch}}` を作成して checkout する。
3. 人間が決定と成果を照らし合わせ、必要に応じて次の作業を繰り返す [DEC-000025]。
    - 人間の判断が必要なときは、エージェントの推奨案 [SPC-000649] で実現できることと主な影響を確かめ、採否を決める。意図を尋ねられた場合は、案を選ぶために必要な点を伝える。
    - 必要に応じて `cmoc decision assist` で、人間が固定した要求と、エージェントが spec で補った仕様を区別して編集案を検討する。相談だけで終えても、最初から、または相談の途中から編集を任せてもよい [DEC-000002]。人間が直接編集することもできる。
    - 今後も守りたい条件を decision に残し、必要なら reference に詳細を委ねる [DEC-000031]。人間は元からの変更と assist による編集 [DEC-000121] を区別して差分を確かめ、関連する参照の修正も含めて採用分を `{{cmoc-session-branch}}` 上で `git commit` する。次の編集 run や session 終了の前に未コミットの変更を整理する [DEC-000008]。
    - 要求の変更を反映するときは `cmoc decision apply` を実行する。差分の影響が及ぶ範囲で spec を見直し、同期後の spec に realization を追従させる。人間は報告と session branch へ自動で取り込まれた成果を確認する。変更を破棄した場合は必要に応じて相談に戻る。
    - 要求を変えずにエージェントが補った仕様を見直す場合は、`cmoc tui` で個別に依頼できる [DEC-000038]。人間が変更を確かめ、採用する成果を session branch で commit する [DEC-000043]。その都度 decision を追加する必要はない [DEC-000082]。spec だけを変更した場合も、同じ session で `cmoc decision apply` を実行すれば、実装追従の比較にその変更が含まれる [SPC-000314]。
    - 現行の仕様と実際の動作に違いがあれば、`cmoc tui` に調査や修正を依頼できる。採用する修正は人間が session branch で commit する。assist では実装を調べず [SPC-000329]、apply では今回の差分と無関係な修正を扱わない [SPC-000272]。
4. 成果を確認した後、必要に応じて改善を進める [DEC-000044]。仕様への適合と必要な回帰検出能力を保ち、テストと実装のムダを網羅的に削減する。
    1. 人間が `cmoc realization refactor` を呼び出す。
    2. 巡回の進捗、確定済み変更、測定済みのテスト時間を見て、人間が適当な時点で `Ctrl+C` を押す。変更なしの巡も反復し、全件処理や数値目標の達成では自動終了しない。
    3. cmoc は子 process の停止と未確定作業の rollback を終え、確定済み成果物と refactor state を自動 join して正常中断を完了する。
    4. 続ける場合は、新しい `cmoc realization refactor` を開始する。調査対象の選択順序 [SPC-000438] に従い、同じ run の実行途中は復元しない。
5. 必要に応じて、人間が `cmoc feedback report` を呼び出す。
    - session worktree と staging area は clean にする。
    - cmoc は run 上で spec・realization の安全な修正を issue ごとに commit し、処理中の新しい issue も intake wave で可能な限り処理する。
    - 自然完了では、自動 join 後の session で全判定の根拠が有効なことを確かめてから最新状態と publication report を確定する [DEC-000065]。競合がなくても、判定の前提が変わり有効性を確認できなければ、修正を取り込んだまま一覧の公開と入力の消費を保留する。再確認待ち [SPC-000395] では新しい `cmoc feedback report` で確認し直す。
    - 今回の primary report には最終 state と cleanup の結果も載せる。現在の案件一覧には `human_required` と `inconclusive` を区別して示し、過去の経緯は history から確認する。
    - `Ctrl+C` による正常中断では、実行中の処理を停止・整合化し、確定済み issue commit を成果として自動 join する。publication は行わず、保持した observation と最新の active record を次回 report で再確認する。
    - 公開した結果に `inconclusive` があれば要約は `incomplete` となるが、案件 ID と判定根拠は active に保存される。以後の確認・操作には最新状態の案件 ID を使う。
    - 人間が外部で解決を確認した `inconclusive` 案件は、`cmoc feedback close <案件ID> --reason "外部で修正し、人間が解決を確認した"` で閉じる。成功直後の最新一覧から対象が除かれ、理由と経緯は history に残る。
    - 後から同じ問題が観測された場合も、通常の検出・判定を経て新しい案件として現れる。以前の案件 ID に対する close の再実行は再発分へ作用しない。
6. 人間が `{{cmoc-session-branch}}` 上で成果を確認し、取り込みか破棄を選ぶ。
    - 採用する場合は `cmoc session join` [DEC-000036] で分岐元へ取り込む。
    - session ごと取りやめる場合は `cmoc session abandon` [DEC-000037] で session にしかない変更を破棄する。

run・session の join で人間の判断が必要になったら、解消結果の報告 [SPC-000261] から両案の違いと決めるべき点を確かめる。未解消時の差分案 [SPC-000648] があれば、対象の両 commit と照らして独立に解消できた部分を再利用できる。差分案の保存だけでは取り込みは成立しない。

## [SPC-000516] 復旧の範囲と取り込みが止まったときの操作

cmoc が中断・失敗からの復旧を支援するのは、各機能で定めた手順の範囲に限る。作業の前提が崩れ、その手順で安全に復旧できない場合は、人間が Codex CLI を直接起動して対処する [DEC-000142]。cmoc は専用の修復機能を設けず、人間の復旧作業を管理しない。対処後に元の作業を再開できる保証はない。

正常終了した編集 run に手動 join は不要である。取り込みや後処理が止まったら、primary report で取り込みの成否、停止理由、残る処理を確認する。取り込みの成否や変更の帰属が不明な場合は、両 join の停止条件 [SPC-000258] に従う。

取り込みの復旧手順 [DEC-000045] に沿って、対象に応じて run の復旧条件 [SPC-000355] または session の復旧条件 [SPC-000491] を確認し、次の操作を選ぶ。

| 目的 | 操作 |
|---|---|
| 未取り込みの run の確定分を取り込む | 差分検査 [SPC-000349] で想定外差分が見つかった場合を除き、`cmoc run join` を使う。 |
| 想定外差分で停止した run から成果を取り出す | 人間が Codex CLI を直接起動して対処する。 |
| 未取り込みの run を丸ごと破棄する | 破棄の事前条件 [SPC-000360] と停止確認 [SPC-000361] を満たす場合に限り `cmoc run abandon` を使う。 |
| session への取り込み後に未完了の後処理だけを再開する | feedback の自然完了時に自動 join が成立した場合は `cmoc feedback report` [SPC-000399]、それ以外は `cmoc run join` を使う。 |
| session から分岐元への取り込みを再試行する、または成立後の後処理だけを再開する | 同じ worktree で `cmoc session join` を使う。 |

失敗した apply の途中成果を取り込んだ場合も、次の apply で未反映分を確認する [DEC-000132]。

cmoc は primary report と端末で、現在の状態に応じて実際に選べる操作だけを案内する。そのままでは同じ理由で止まると分かっている場合、join の再実行を案内しない。先に解消できる原因があればその対処を、安全に復旧できる手順がなければ人間が Codex CLI を直接起動して対処する旨を示す。他のコマンドが未完了の join を検出したときも同じ基準を使う。

## [SPC-000517] workload の使い分け

人間が決めた変更の反映と継続的な改善を分ける [DEC-000028]。

- 決定の相談や編集の依頼には `cmoc decision assist` [SPC-000322]、決定を spec と実装に反映するには `cmoc decision apply` [SPC-000312] を使う。
- 依頼の範囲で spec や実装を編集するには `cmoc tui` [SPC-000501]、現行の仕様を保って実装やテストを改善するには `cmoc realization refactor` [SPC-000428] を使う。
- 報告された問題の修正・確認には `cmoc feedback report` [SPC-000376]、人間が解決を確認した判定不能の案件を閉じるには `cmoc feedback close` [SPC-000368] を使う。

改善の起点は作業中の報告またはファイルの巡回 [DEC-000051] とする。編集 run を作る作業には共通手順 [SPC-000337] を適用する。

## [SPC-000518] TUI の会話を続ける

例えば、終了済みの `cmoc tui` または `cmoc decision assist` の実行 ID が `exec_000010_2026-09-29_15-04` なら、同じ repository で次のように再開する。

```bash
cmoc resume exec_000010_2026-09-29_15-04
```

元の TUI 種別は実行ログから自動判定される。入力エディタを経由せず、追加指示は再開した TUI で入力する。今回表示される新しい実行 ID も、終了後に次の `cmoc resume` に指定できる。

初回 exec で確定した会話 ID [SPC-000083] を引き継ぐ。初回 exec の成功後に TUI の準備・起動が失敗した場合や、TUI が異常終了した場合も、下記の適格性を満たせば同じ入口で再開できる。元の prompt は再送せず、初回作業を繰り返さない。初回 exec 自体の失敗・取消は再開対象外とする。

`cmoc decision apply` など非 TUI の実行 ID は拒否される。ログからの種別解決 [SPC-000458]、再開の適格性と会話選択 [SPC-000459] に従い、ログ不足や未終了の場合も再開しない。ID は共通の書式 [SPC-000249] と採番規則 [SPC-000251] を使う。
