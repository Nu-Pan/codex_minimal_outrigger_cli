# [SPC-000311] `cmoc decision apply`

## [SPC-000312] 目的

Git の差分による反映 [DEC-000047] では、decision と委任先の変更を spec に同期し、同期後の spec と要求の両方に realization を追従させる [DEC-000004]。同じ session で比較の始点以降に spec だけを変更して commit した場合も、その差分を realization 追従の比較対象に含める [SPC-000314]。正常終了時は同じ invocation で session branch に取り込む。途中で止まった run の確定分を取り込んでも、未反映の変更を次回の比較範囲から外さない [DEC-000005]。

ファイルを巡回して要求に照らし仕様・実装・テストを継続的に改善する作業は `cmoc refactor` [SPC-000428] が担う。fork、join、abandon には編集 run の共通仕様 [SPC-000337] を適用する。

## [SPC-000313] CLI 契約

- 引数なし。
- 公開入口と help・補完・command 表記は、公開コマンド名 [SPC-000339] に従う。

## [SPC-000314] 追従対象差分

- 各段階の比較対象は、決定の反映手順 [DEC-000004] に従う。形式修正後の commit を spec 同期の終点、spec 同期後の commit を realization 追従の終点とする。
- 両段階で同じ始点 [DEC-000005] を使う。
    - `session.last_joined_apply_fork_commit` が `null` でない場合は、その commit。
    - `null` の場合は `session.session_fork_commit`。
- cmoc は各段階で始点と終点の commit ID を渡す。assist の提案や対話履歴は入力にしない [DEC-000004]。agent は作業先の `{{work-root}}` で指定された両 commit 間の差分を Git から取得する [SPC-000030]。
- 本文の取得前に各 commit のパスとファイル種別で分類する [SPC-000275]。現在の作業先で存在しない、無視されている、または検索に出ないことを理由に、その commit で追跡された対象を除外しない。
- 追加・削除・移動を拾い、区分をまたぐ移動は対象側で追加または削除として扱う。読み取り禁止の側の本文は取得しない。例えば `decision/a.md` が `decision/a.txt` に変わった場合、spec 同期では decision の削除を確認し、realization に移った本文は取得しない。
- 始点と終点それぞれの decision から委任範囲を特定し、委任の変更と委任された内容の変更を反映する [SPC-000267]。
- 各段階の比較対象について、区間内で変更後に元に戻った箇所も履歴から拾い、取り込み済みの途中成果に影響が残っていないか確認する。各時点の区分で読み取りを制限する。途中の要求を再適用せず、終点で有効な条件に合わせる。
- 影響を受ける箇所は差分にないファイルも調べる。各段階の読み書きの上限 [DEC-000006] は越えない。
- apply 中に session branch に加わった変更は、join 準備で統合されても次回の比較範囲に残す。準備完了時の run HEAD で比較の終点や次回の基点を置き換えない。

例えば、要求を A から B に変え、B に合わせた spec までを手動で取り込んだ後、要求を A に戻したとする。次回の spec 同期で両端の要求が同じでも、B のままの仕様を A に合わせる。realization 追従では、実装も B に変わっていれば同様に確認する。変更の影響が残っていなければ修正は不要である。

## [SPC-000315] agent call と file access

形式検証・修正、spec 同期、realization 追従には、`{{cmoc-run-worktree}}` を cwd とする独立した非対話の agent call [SPC-000003] を一回ずつ使う。指示文と起動パラメータは作業ごとの呼び出し [DEC-000022] に従う。

- 形式検証・修正では `build_decision_format_request` に run worktree の root だけを引数として渡す。decision だけを読み書きし、決定内容を変えずに指摘された形式違反と関連する参照を修正する [DEC-000003]。今回の検証 MCP の合格 [SPC-000411] を確認してから spec 同期へ進む。
- spec 同期では decision・reference・spec を読み、今回の差分を反映するために spec だけを編集する。影響の及ぶ範囲では、エージェントが補った仕様を見直せる [SPC-000270]。この段階では realization を読み書きしない。
- realization 追従では、decision の要求と同期後の spec に照らして適合性を判断し [SPC-000272]、realization だけを編集する。今回変更されていない仕様も遵守する。spec に問題が残っていれば、影響と未完了の範囲を示す [SPC-000268]。

spec 同期での検証は読み取り可能な範囲で行う。realization の参照や実行を要する検証は追従段階で行い、比較した入力の変更と今回の編集の両方から検証対象を決める。例えば直接利用する委任先のコードだけが変わった場合も、必要な検証を終えるまで変更不要を理由に `completed` としない。

TUI の起動、各段階の分割、収束のための反復、別の call による補完を行わない。join の競合解消 [SPC-000354] と報告のための要約・確認 [SPC-000104] は別に扱い、未完了だった作業を完了に変えない。skill の有無で判断基準を変えず、一時作業領域の制約 [SPC-000018] を守る。

## [SPC-000316] 想定内差分

形式検証・修正では decision の形式だけ、spec 同期では spec だけ、realization 追従では realization だけを agent の想定内差分とする。各処理の差分を個別に検査し [SPC-000343]、join でも統合前の成果を検査する [SPC-000349]。session 由来の変更と競合解消の付随編集には同節の責務別の検査を適用し、join に伴う refactor state 同期は cmoc の共通管理処理として扱う。本命 agent の編集範囲は広げない。

## [SPC-000317] 実行手順

1. doctor の共通前処理 [SPC-000124] と編集 run の共通開始処理 [SPC-000342] を行う。
2. 形式検証・修正 [DEC-000003] に合格してから、その変更を確定する。
3. spec 同期の両端の commit を確定し、`build_decision_apply_spec_request` が返したパラメータをそのまま使って同期する。
4. spec 同期の変更を確定する。差分がなくても realization 追従の比較を行う。
5. realization 追従の両端の commit を確定し、`build_decision_apply_realization_request` が返したパラメータをそのまま使って追従する。
6. realization 追従の変更を確定する。差分がなくても `run.state=joinable` にして自動 join [SPC-000344] の準備を進める。join 後 hook [SPC-000320] も適用する。
7. 共通 join の post-join、結果保存、state 初期化、および cleanup の結果を含めて今回の実行を報告し [SPC-000319]、最外側の invocation の終了を確定する。

手順 3 と 5 では共通の出力 schema [DEC-000022] で結果を受け取る。呼び出しの成功 [SPC-000052] と、機械的検証 [SPC-000043] に合格した `status` が `completed` であることを確かめて次へ進む。比較に成功し変更不要と確認できた場合も含む。本文の表現から成否を推測しない。

各処理の確定時に差分を検査し、変更があれば run branch に commit する。変更がなければ空 commit を作らず、直前の commit を使う。

## [SPC-000318] エラー

先行処理の失敗時は次に進まない。差分取得の失敗を空差分と扱わない。失敗した処理の取り消しと、先に確定した成果の取り込みには編集 run での未確定差分の取り消し [SPC-000343] と手動 join の条件 [SPC-000355] を適用する。

- 次のいずれかに該当する場合は、成立済み run の `run.state` を `error` にする。run 成立前の失敗では、存在しない run を作らない。
    - 本命 agent call を正常に開始または終了できない。
    - 形式検証の合格を確認できない、または各段階の出力を受理できない。
    - `incomplete` を受理した。これは作業の未完了であり、出力補正 [SPC-000044] を求めない。
    - 差分を整合した単位として commit または rollback できない。
    - 自動 join または必要な後処理に失敗した。
- 本命処理が失敗した run は自動 join しない。エラー後の手動 join・abandon、取り込み前後の復旧、および残存資源の扱いは join 失敗時の復旧手順 [SPC-000355] に従う。

## [SPC-000319] report と終了コード

実行 ID の開始表示 [SPC-000089] と primary report の共通規則 [SPC-000095] に従う。

- `natural_completion` と `error` のすべての終了経路で、primary report と詳細記録を保存する。共通開始条件違反など、run branch、run worktree、または本命 agent call の開始前に確定したエラーも対象とする。
- primary report では、要求のうち spec に反映した範囲、realization が追従した範囲と未反映分を示す。形式検証・修正、各段階の達成と検証、session への取り込みを区別する。変更不要ならその理由、途中停止なら確定した成果と未完了・未実行の作業、次回の比較に残る範囲 [SPC-000320] を示す。
- 詳細記録には、共通 run 項目に加え、terminal result の共通分類、各段階の比較に使った両端の commit、Codex CLI の終了結果、各段階で受理した完了状態と報告、変更 path、検証結果、エラー、および関連ログを含める。
- 詳細記録の実行情報には、この invocation で reporter が受理した feedback の情報を含める。
    - `feedback_observation_count` は件数を表す。0 件の場合も 0 を含める。
    - `feedback_observations` は、`observation_id` と raw observation file の full `path` を持つ object の配列とする。0 件の場合は空配列とする。
- 比較の終点と `{{cmoc-run-fork-commit}}` が同じ場合も、それぞれの役割を明示する。
- 各段階の最終回答の原文は詳細記録に残し、成果と影響の要約は重要事項の確認と同じ呼び出し [SPC-000104] で得る。追従成果の再認定は行わせない。
- primary report は `{{repo-root}}/.cmoc/gu/report/decision/apply/{{execution-id}}.md` に保存する。自動 join と後処理の掲載内容は workload の報告規則 [SPC-000365] に従う。
- 詳細記録の作成時点で確定していない共通 run 項目、比較の両端の commit、Codex CLI の終了結果、または変更 path は、`null` または未実行として記録する。
- 自動 join と必要な終了処理を終えて `ready` に戻った `natural_completion` は終了コード 0、`error` は非 0 とする。`joinable` への遷移だけでは正常終了しない。

自動 join の競合解消 call を含め、feedback の収集には reporter と collector の共通規則 [SPC-000032] を適用する。既存の作業との境界 [SPC-000203] と feedback の対象外の事項 [SPC-000205] に従い、feedback 収集用の Structured Output field、終了後の発見用 agent call、または feedback 件数による終了コード変更を追加しない。

## [SPC-000320] join 後 hook

`session.last_joined_apply_fork_commit` は、次の条件をすべて満たす自動 join または `cmoc run join` で、session への取り込み成立後に、対象 run の元の `run.fork_commit`（`{{cmoc-run-fork-commit}}`）に更新する。それ以外では値を保持する。

- `run.kind` が `decision_apply` である。
- その join が事前条件を検証して対象 run を確定する時点で、`run.state` が `joinable` である。最外側の workload の起動時点の state で代用しない。
- 共通 join が定める session への merge または no-op join が成立している。run 側の準備や同期の完了だけでは更新しない。

join 失敗で `run.state=error` になり比較始点を更新できなかった場合は、次の apply が以前の比較範囲を再確認することを許容する。失敗した apply の部分成果を `error` から手動 join しても比較始点は更新しない。過去の追従作業の成功を記録・復元して更新資格を判定する処理や、そのための永続 field、成功 flag、状態値を追加してはならない。

取り込み済みの後処理を再開する場合は、取り込みが成立した join の記録で開始時の状態を確認する。更新資格を確認できなければ基点を進めず、理由を報告する。CLI の終了コードだけで join の成立や比較始点の更新を判定してはならない。資格を満たして更新済みの値は、その後の report 保存や cleanup の失敗だけを理由に戻さない。取り込み確定後の扱いは join の復旧手順 [SPC-000355] と report・終了結果の規則 [SPC-000362] に従う。
