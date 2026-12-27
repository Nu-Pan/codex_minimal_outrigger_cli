# [SPC-000474] `cmoc session fork`

## [SPC-000475] 概要

- `cmoc session fork` は、現在 checkout している `{{local-branch}}` を `{{cmoc-session-home-branch}}` とする。その HEAD から `{{cmoc-session-branch}}` を作成する。
- branch の役割、分岐関係、および `{{repository-default-branch}}` の扱いは、`{{cmoc-root}}/spec/branch_model.md` の「git branch」と「git commit」を正本とする。

## [SPC-000476] 引数

- 引数なし

## [SPC-000477] 事前条件

`cmoc session fork` は `{{local-branch}}` 上でのみ実行できる。

以下の場合はエラー終了する。

- detached HEAD 上で実行された
- `{{remote-tracking-branch}}` や commit hash など、`{{local-branch}}` ではない場所から実行された
- `cmoc/session/...` や `cmoc/run/...` など `{{cmoc-managed-branch}}` 上で実行された
- worktree または staging area に未コミット差分がある
- 同じ分岐元の active session が既にある。session branch が見当たらなくても、保存済みの状態 [SPC-000301] と分岐元 [SPC-000302] を確認する
- 状態ファイルの破損や分岐元の欠落などで、同じ分岐元の active session がないと確認できない

## [SPC-000478] 実行手順

1. 同じ worktree で未完了の session join があれば復旧を案内して止める [DEC-000135]。それ以外は doctor preprocess を呼び出す。
2. 事前条件 [SPC-000477] をすべて検査し、分岐元の branch 名とその時点の HEAD commit を確定する。
3. 命名規則 [SPC-000479] に従って session ID を発行する。確定した commit を明示して session branch を新規作成し、checkout する。分岐元の先端がその後進んでも、実際の分岐点と記録する `{{cmoc-session-fork-commit}}` を一致させる。
4. 新しい session の状態ファイル [SPC-000299] を作成し、初期状態の保存をもって開始成立とする。
5. terminal result のサブコマンド固有結果に、作成した session branch 名と分岐元の branch 名を含める。

同じ分岐元について、事前条件の検査から開始成立または失敗時の復旧までを、他の fork や session 終了処理と重ねない [DEC-000083]。別の worktree からの操作も含め、待機した場合は待機後の状態で検査する。既存の branch や状態ファイルは、ID が衝突しても上書きしない。

成立前に失敗したら、安全に戻せる範囲で元の branch に戻り、今回作成したと確認できる未変更の資源だけを回収する。並行した変更や帰属不明の資源は保ち、残存箇所と対処を報告する。成立後の報告失敗を理由に session を取り消さない。

## [SPC-000479] `{{cmoc-session-branch}}` の命名規則

- branch 名は、`{{cmoc-root}}/spec/branch_model.md` の `{{cmoc-session-branch}}` を正本とする。
- `{{session-id}}` の書式と採番は、`{{cmoc-root}}/spec/app_spec/id.md` の「ID のフォーマット」「プレフィックス」「採番と順序保証」に従う。
- session fork で発行した ID を、同じ session の存続期間を通して保持する。その session 上で別のサブコマンドや編集 run を開始しても、session ID を新規発行しない。

## [SPC-000480] 任意 start point の扱い

- `cmoc session fork` は任意の start point を受け取らない
- 分岐元を変えたい場合は、ユーザーが事前に目的の `{{local-branch}}` へ移動してから `cmoc session fork` を実行する

## [SPC-000481] primary report

実行 ID と primary report の共通表示契約は、`{{cmoc-root}}/spec/app_spec/console_and_file_log.md` の「実行 ID の開始表示」「primary report」に従う。

- `natural_completion` と `error` のすべての終了経路で、session fork 実行要約を primary report として保存する。doctor preprocess または事前条件で終了した場合も対象とする。
- report は `{{repo-root}}/.cmoc/gu/report/session/fork/{{execution-id}}.md` に保存する。
- 実行情報には、command、生成日時、repo root、terminal result の共通分類、終了コード、session ID、home branch、session branch、session fork commit、および session state の実行前後の値を含める。確定できなかった値は `null` とする。
- 詳細結果には、branch の作成と checkout、session state file の作成と状態遷移、失敗時の rollback または残存資源、warning またはエラーを含める。
