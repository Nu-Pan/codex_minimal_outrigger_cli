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
- git 未コミット差分が存在する
- 現在の `{{cmoc-session-home-branch}}` に active な `{{cmoc-session-branch}}` が既に存在する

## [SPC-000478] 実行手順

1. doctor preprocess を呼び出す
2. 現在 checkout している `{{local-branch}}` 名を `{{cmoc-session-home-branch}}` として取得する
3. 現在の HEAD commit を `{{cmoc-session-fork-commit}}` として取得する
4. 本書の「`{{cmoc-session-branch}}` の命名規則」に従って、新しい session の `{{session-id}}` を発行する
5. `{{cmoc-session-branch}}` を作成して checkout する
6. `{{cmoc-root}}/spec/app_spec/session_state.md` の「概要」「スキーマ定義」「session field」「run field」に従って、session 情報と初期状態を保存する
7. terminal result のサブコマンド固有結果に、作成した `{{cmoc-session-branch}}` 名と `{{cmoc-session-home-branch}}` 名を含める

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
