# [SPC-000465] `cmoc session abandon`

## [SPC-000466] 概要

- `cmoc session abandon` は、現在の `{{cmoc-session-branch}}` を `{{cmoc-session-home-branch}}` に merge せず破棄する。
- `cmoc session join` 済みの結果を取り消す rollback コマンドではない。
- cmoc 管理下の session を破棄する正規の手段であり、ユーザーが手作業で `{{cmoc-session-branch}}` を削除する代わりに使う。

## [SPC-000467] 引数

- 引数なし

## [SPC-000468] 事前条件

`{{cmoc-root}}/spec/app_spec/session_state.md` の「active session context と編集 run 開始・session 終了の共通事前条件」を満たす。

`{{cmoc-session-home-branch}}` が存在しない場合は、エラー終了する。

未完了の編集 run が残っていれば session の破棄を始めない。取り込み状況を確認し、復旧手順 [DEC-000045] に従って先にその run に対処する。

## [SPC-000469] 破棄対象

`cmoc session abandon` は以下を破棄してよい。

- `{{cmoc-session-branch}}`
- `{{cmoc-session-branch}}` 上にだけ存在する commit。session 内での decision・reference の改訂や、取り込んだ spec・realization の変更を含む。

`cmoc session abandon` は以下を破棄してはいけない。

- `{{cmoc-session-home-branch}}`
- `{{cmoc-session-home-branch}}` 上の commit
- `{{cmoc-session-state-file}}` 自体
- 保存済みの report
- 未 join の編集 run

## [SPC-000470] 実行手順

1. doctor preprocess を呼び出す。
2. 事前条件を満たしていることを確認する。
3. クリーンアップとして、次の操作を順に行う。
    1. `git switch {{cmoc-session-home-branch}}` を実行する。
    2. `{{cmoc-session-state-file}}` の `session.state` を `abandoned` に更新する。
    3. `{{cmoc-session-branch}}` を強制削除する。
4. 破棄と cleanup の結果を terminal result のサブコマンド固有結果として表示する。

## [SPC-000471] 状態遷移

`cmoc session abandon` が正常終了した場合、`session.state` は `abandoned` となり、active session ではなくなる。そのため、同じ `{{cmoc-session-home-branch}}` から新しい `cmoc session fork` を実行してよい。

## [SPC-000472] クリーンアップの途中で失敗した場合

- クリーンアップで行った操作をロールバックし、再実行可能な状態にする
- 問題を手動で解決したうえで `cmoc session abandon` を再実行するよう、ユーザーに促す

## [SPC-000473] primary report

実行 ID と primary report の共通表示契約は、`{{cmoc-root}}/spec/app_spec/console_and_file_log.md` の「実行 ID の開始表示」「primary report」に従う。

- `natural_completion` と `error` のすべての終了経路で、session abandon 実行要約を primary report として保存する。doctor preprocess または事前条件で終了した場合も対象とする。
- report は `{{repo-root}}/.cmoc/gu/report/session/abandon/{{execution-id}}.md` に保存する。
- 実行情報には、command、生成日時、repo root、terminal result の共通分類、終了コード、session branch、home branch、破棄対象 branch の開始時 HEAD commit、および session state の実行前後の値を含める。確定できなかった値は `null` とする。
- 詳細結果には、破棄対象、branch 切替、state 遷移、branch 削除と cleanup、失敗時の rollback または残存資源、warning またはエラーを含める。
