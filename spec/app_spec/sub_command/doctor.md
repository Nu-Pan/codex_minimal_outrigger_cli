# [SPC-000330] `cmoc doctor`

## [SPC-000331] 概要

`cmoc doctor` は、各サブコマンドに必要な共通実行環境と設定を準備・修復・検証する公開入口とする [DEC-000034]。処理内容と正常終了で保証する範囲は、doctor 前処理の成功条件と保証範囲 [SPC-000126]、共通実行環境の検証 [SPC-000127]、doctor 前処理の実行手順 [SPC-000128] を正本とする。

## [SPC-000332] 引数

- 引数なし。`cmoc doctor --help` では通常の使い方と、旧版の検索データの手動削除手順 [SPC-000154] を案内する。

## [SPC-000333] 事前条件

- `cmoc doctor` 固有の branch や clean 状態の事前条件はない。起動基盤の境界は、共通実行環境の検証 [SPC-000127] に従う。

## [SPC-000334] 実行手順

1. doctor preprocess を明示 doctor の準備・修復経路で呼び出す。
2. 準備・修復・検証の結果と保証範囲を primary report に保存し、終了結果を確定する。

## [SPC-000335] 終了結果

doctor preprocess の成功条件を満たし、終了処理を完了した場合に限り、`natural_completion`・終了コード 0 とする。未解決または未検証の必須条件が残る場合は、`error`・非ゼロの終了コードとし、完了した一部の準備だけを根拠に正常終了してはならない。

失敗の診断・終了処理は、エラー終了の確定 [SPC-000192]、`handled failure` の表示 [SPC-000193]、`internal failure` の表示 [SPC-000194] に従う。primary report の保存を確認できない場合も、この共通規則を適用する。

## [SPC-000336] primary report

実行 ID と primary report の共通表示契約は、実行 ID の開始表示 [SPC-000089]、primary report の共通規則 [SPC-000095] に従う。

- `natural_completion` と `error` のすべての終了経路で、doctor 実行要約を primary report として保存する。doctor preprocess の開始前または途中で確定したエラーも対象とする。
- report は `{{repo-root}}/.cmoc/gu/report/doctor/{{execution-id}}.md` に保存する。
- 実行情報には、command、生成日時、repo root、cmoc root、対象 work root、terminal result の共通分類、および終了コードを含める。確定できなかった root は未確定と分かるようにする。
- 詳細結果には、共通実行環境・設定・管理領域の検査と修復の実行有無および結果、残った warning またはエラーを含める。設定ファイルは対象パスと新規生成・保存・検証の結果を示し、既存ファイルを使用した場合と区別する。
- 成功時は、検査した root・設定条件と保証範囲が分かるようにする。未解決または未検証の必須条件があれば、その内容と必要な対処を示す。非必須機能の warning は必須条件の検証結果と区別する。
