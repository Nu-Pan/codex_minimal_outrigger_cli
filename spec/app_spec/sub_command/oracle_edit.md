# [SPC-000411] `cmoc oracle edit`

## [SPC-000412] 目的

`cmoc oracle edit` は、oracle file の最終状態に関するユーザー指示を受け取り、その指示から導かれる目標状態への編集を行う。同じ目的・入力・設定の agent call を、固定で 2 回、直列に実行する。

この方式は、各回を新しい Codex session で開始して現在のリポジトリ状態と目標状態を照合し直すことで、残った不足を解消できるという仮説に基づく。汎用の反復回数設定や編集結果を再審査する追加のレビュー工程は設けない。primary report の重要事項確認は、`{{cmoc-root}}/spec/app_spec/console_and_file_log.md` の「重要事項確認用 call」に従う共通生成工程とし、2 回の編集とは分ける。

人間が、最終的な差分の確認、追加修正、commit、および破棄に責任を持つ。差分の扱いは、本書の「終了と差分」で定める。

このサブコマンドは編集 run ではないため、fork、join、abandon lifecycle、run branch、linked worktree、および session state の `run` section は使用しない。

## [SPC-000413] 引数

- 引数なし。

## [SPC-000414] ユーザー指示と prompt の構築

### [SPC-000415] 入力の確定と構築時点

editor input handoff を含むエディタ入力は、`{{cmoc-root}}/spec/app_spec/prompt_editor_input.md` の「プロンプトのエディタ入力」が定める共通 lifecycle を使用する。editor 終了後に抽出して確定したオリジナルのユーザー指示から、両回で使用する完全 prompt と `AgentCallParameter` を一度だけ構築する。

正確な prompt part、文面、workload 固有の起動パラメータ、およびその選択理由は、`{{cmoc-root}}/reference/src/reference/request_builder/oracle/edit/launch_exec.py` の `build_oracle_edit_request` へ委譲する。構築済み prompt の受け渡しは、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「prompt の構築と受け渡し」、非対話 call への保存・入力は、`{{cmoc-root}}/spec/app_spec/codex_exec_rule.md` の「prompt の保存と stdin 入力」を正本とする。

handoff を受けた場合も、入力確定後は本書の「実行順序」に従って編集へ進む。送信元 Codex process の終了や最終結果の確定を開始条件にしない。

### [SPC-000416] 両回で共用する設定

完全 prompt と `AgentCallParameter` の構築時に、`{{cmoc-root}}/spec/app_spec/codex_model_provider.md` の「agent call ごとの直接設定」に従って、model provider、Model、Reasoning Effort、および使用する provider-local 設定の値を取得して確定する。設定キーと既定値を含む正確な定義は、`{{cmoc-root}}/reference/src/reference/other/cmoc_config.py` の `CmocConfigCodex.agent_calls` と `CmocConfigCodex.model_providers` を参照する。

`AgentCallParameter` の全内容と、人間が調整した値を含む確定済みの設定値は、変更せず両回で使用する。そのため、1 回目が cmoc 自身の builder や設定定義を編集しても、再構築・再取得しない。

### [SPC-000417] agent へ渡す指示

prompt は両回に共通とし、実行回に依存する役割や前提を設けない。agent 向け文面に 2 回実行の内部制御や設計仮説を含めない。

両回の編集に対して cmoc が自動構築する方針・指示文は、過去の agent の会話、最終回答、および実行ログへの参照について言及しない。ただし、この構築上の規則を、人間が入力した作業指示の内容を削除する処理として適用しない。

## [SPC-000418] agent call 前の条件

- 本書の「実行順序」で定める時点で次の条件を検査し、満たさない場合は agent call を開始せずエラー終了する。
    - 呼び出し元の worktree が main worktree であり、`{{work-root}}` と `{{repo-root}}` が一致する。
    - `{{cmoc-root}}/spec/app_spec/session_state.md` の「active session context」の条件を満たす。
- git working tree または staging area に未コミット差分が存在しても、起動を拒否しない。
- 起動前に、既存差分を commit、stash、rollback、または退避して worktree を clean にしない。
- doctor preprocess による変更と commit は、`{{cmoc-root}}/spec/app_spec/doctor_preprocess.md` の「実行手順」に従う。
- 起動可否の判定では、session state の `run` section を読み書きしない。`run.state` を排他条件にしない。

## [SPC-000419] agent call の構成

- 各回は、別の新しい Codex session に対する `codex exec` の初回 call とする。2 回目を、1 回目の session に対する `codex exec resume` として起動してはならない。
- 2 回の agent call は、`{{cmoc-root}}/spec/app_spec/console_and_file_log.md` の「実行 ID の開始表示」に従い、同じ親の実行 ID に対応付ける。各回を独立して識別・管理するため、agent call ID、Codex call ID、session ID、ログ保存先、および call-scoped な管理情報を分ける。識別とログの共通規約は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「呼び出し単位と ID」「Codex CLI 呼び出し情報の保存」「Codex session ID」を参照する。
- 各 agent call 内の retry、quota または一時障害の回復待ち後の再開、および失敗処理には、`{{cmoc-root}}/spec/app_spec/codex_exec_rule.md` の「`codex exec` が失敗した場合」を適用し、正常系の 2 回実行とは区別する。
- 実行パラメータを決めるための追加 agent call は行わない。

## [SPC-000420] 編集目的と判断材料

- 各 agent は、ユーザー指示、現在の関連 oracle file、および oracle file に関する現在の Git 未コミット差分を照合し、目標状態との差を判断する。
- 作業範囲は目標状態の達成に必要な関連仕様のまとまりとし、指示に明記された箇所や既に差分がある箇所だけに限定せず、必要な追加・削除・統合・再構成を選べるようにする。ユーザー指示が要求する人間意図と実装差を許容しない境界を満たし、対象外の既存仕様の意味を維持する。
- 未コミット差分は起動前からの変更も含み得る判断材料であり、完成済みの成果や今回の呼び出しだけに由来する成果とはみなさない。
- 各 agent は、`{{work-root}}` の Git worktree で、staging area、working tree、および Git 未追跡の新規 oracle file の状態を含めて、現在の oracle file と未コミットの変更を取得する。参照入力の渡し方と取得失敗の扱いは、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「Git 差分の参照入力」に従う。
- 完了条件は、関連する oracle file が目標状態を満たしていることとする。既に満たしていれば不必要に変更せず完了することを目指す。2 回目の追加変更、文字数の削減、または品質の向上は完了条件にしない。
- oracle file と installed skill の共通判断基準は、`{{cmoc-root}}/spec/app_spec/cmoc_basic_instruction.md` の「oracle file を扱う判断基準」に従う。file access、oracle、routing などの共通 policy は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「caller 固有の objective」が定める責務分担に従って組み込む。

## [SPC-000421] 実行順序

1. doctor preprocess を呼び出す。
2. prompt editor input の共通 lifecycle に従って、oracle file の最終状態に関するオリジナルのユーザー指示を確定する。
3. 本書の「ユーザー指示と prompt の構築」に従って、両回で共用する入力と設定を確定する。
4. agent call 前の条件を検査する。
5. 1 回目の編集 agent call を実行する。
6. 1 回目が成功した場合は、追加変更の有無にかかわらず 2 回目の編集 agent call を実行する。2 回目は、1 回目の編集結果が残った同じ worktree の現在状態を読む。1 回目が失敗した場合は、2 回目を開始しない。
7. 最外側の `cmoc oracle edit` の primary report を保存して終了状態を確定し、共通の terminal result と Windows toast をそれぞれ 1 回だけ通知する。

- 2 回の編集の間に、明示的な索引同期、自動 commit、または別の補完用 agent call を挟まない。各回の文書検索 MCP は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「文書検索 MCP」に従う。

## [SPC-000422] agent の編集境界

- agent が編集する作業成果物は oracle file だけとする。realization file および `AGENTS.md` を編集させてはならない。
- 一時作業領域の利用は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「一時作業領域」に従う。
- agent には `git add`、`git commit`、`git stash`、branch 切替、および worktree 操作を禁止する。
- このサブコマンドの oracle file 編集権限によって、`cmoc oracle investigation` の file access 権限を拡張しない。

## [SPC-000423] 終了と差分

- 2 回の agent call が成功した場合だけ、`natural_completion` とする。いずれかが失敗した場合は `error` とする。
- 終了状態にかかわらず、それまでに filesystem 上へ残った差分を維持する。
- 起動前の既存未コミット差分と 2 回の agent call による変更を分離せず、report、console、およびログでも、差分、変更 path、または意味的な変更内容を invocation 固有の成果として認定しない。
- primary report の重要事項確認は、共通契約に従って機械生成版の全文から注意点を抽出する。掲載された各回の申告を、差分の帰属や成果を再認定する根拠にしない。
- 終了後に自動 commit、rollback、stash、差分修正、branch または worktree の作成、変更 path の成果物認定、および明示的な索引同期を行わない。
- oracle edit 固有の `result` または `completion_reason` を新設しない。

## [SPC-000424] primary report

実行 ID と primary report の共通表示契約は、`{{cmoc-root}}/spec/app_spec/console_and_file_log.md` の「実行 ID の開始表示」「primary report」に従う。

- agent call 開始前を含むすべての終了経路で、oracle edit 実行要約を primary report として保存する。
- report は `{{repo-root}}/.cmoc/gu/report/oracle_edit/{{execution-id}}.md` に保存する。
- 実行情報には、次の項目を含める。
    - command
    - 生成日時
    - repo root
    - terminal result の共通分類
    - 終了コード
    - 1 回目・2 回目の agent call の実行状況。それぞれについて、未開始、開始済み、成功、および失敗を判別可能にする。
- 詳細結果には、各 agent call の実行状況と確定結果、warning またはエラー、および実行した agent call に対応する Codex call log を含める。差分と成果の帰属は、本書の「終了と差分」に従う。

## [SPC-000425] console、ログ、および Windows toast

- console、サブコマンドログ、および terminal result は、`{{cmoc-root}}/spec/app_spec/console_and_file_log.md` の「コンソール・ファイル、ログ出力規則」を正本とする。
- console とログで編集の実行状況を示す場合は、共通の agent call 種別とは別に、1 回目と 2 回目を識別できるようにする。
- Windows toast の通知境界と内容は、`{{cmoc-root}}/spec/app_spec/windows_toast_notification.md` の「Windows toast 通知」を正本とする。
- 共通 reporter が受理した feedback observation は oracle edit の差分または成果物ではない。`{{cmoc-root}}/spec/app_spec/feedback.md` の「既存 workload との境界」に従う独立した実行記録とする。

## [SPC-000426] 中断と排他制御

- このサブコマンドは中断可能サブコマンドに含めない。
- 編集 workload 全体に対する lock file、process 重複検出、active または running 状態の永続化、および editor input file の排他的 writer 管理を導入しない。文書検索の索引操作と資源調停は、`{{cmoc-root}}/spec/app_spec/document_search.md` の「排他、期限、終了」に従う。
- 他の cmoc process またはエディタとの並行操作から生じる競合や不整合は、人間が管理する。
