# [SPC-000321] `cmoc decision plan`

## [SPC-000322] 概要

人間がエディタに入力した目的に沿って、decision・reference の編集の要否と spec への影響を調べる [DEC-000002]。調査・提案の初回 exec が成功したら、同じ会話の Codex CLI の TUI を起動し、初回の回答を読んで提案を練り直せるようにする。

後日の会話の再開は、`{{cmoc-root}}/spec/app_spec/sub_command/resume.md` の「目的と公開入口」「対象の適格性と会話選択」「workload と起動環境の保持」に従う。

## [SPC-000323] 引数

- なし

## [SPC-000324] 事前条件

- session の開始前や main worktree に未コミットの変更があるときも利用できる [DEC-000075]。このサブコマンド固有の事前条件はない

## [SPC-000325] 実行手順

1. doctor preprocess を呼び出す
2. prompt editor input の lifecycle に従って、ユーザーの依頼を受け取る
3. main worktree で独立した非対話の形式検証・修正 [DEC-000003] を行う。依頼本文を渡さず、decision だけを読み書きする。検証 MCP の合格 [SPC-000411] を確認できなければ調査へ進まない。会話の再開時には繰り返さない
4. `build_decision_plan_request` で完全 prompt と調査・提案の初回 exec 用のパラメータを構築する
5. 下記の「Codex CLI の起動」に従い、初回 exec の成功・終了を確認して同じ会話の TUI へ自動移行する

## [SPC-000326] ユーザー指示の入力

- エディタ入力の仕組みは、`{{cmoc-root}}/spec/app_spec/prompt_editor_input.md` の「プロンプトのエディタ入力」を正本とする

## [SPC-000327] TUI 起動パラメータ

- 調査・提案の指示文と新規起動・再開のパラメータは、作業ごとの呼び出し [DEC-000022] に従う
- 初回 exec と TUI の両方で editor input handoff を提供する。共通の意味は、`{{cmoc-root}}/spec/app_spec/editor_input_handoff.md` の「editor input handoff」を正本とする
- 送信元情報の確定と MCP への供給は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「editor input handoff MCP」に従う
- `build_decision_plan_request` が返したパラメータを変更せずに使う。新規入力は初回 exec 用とし、成功後は同じ builder に検査済み再開入力を渡して、初期 prompt のない TUI 起動パラメータを構築する
- 実行パラメータ決定用の agent call は行わない

## [SPC-000328] Codex CLI の起動

- `{{cmoc-root}}/spec/app_spec/codex_tui_rule.md` の「新規起動の二段階実行」に従う
- 共通呼び出し規約は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「Codex CLI 共通呼び出し規約」に従う
- 管理対象の会話 ID は、`{{cmoc-root}}/spec/app_spec/codex_tui_rule.md` の「TUI の固定 session ID」に従う
- このサブコマンドの初回処理完了・応答完了と終了時の Windows toast 通知は、`{{cmoc-root}}/spec/app_spec/windows_toast_notification.md` の「TUI の通知境界」を正本とする

## [SPC-000329] 調査結果と変更の扱い

- 調査結果は Codex CLI の TUI でユーザーへ回答する。指摘を受けて編集の要否や案を見直す場合も、対話中の要望・提案と、原文から特定した要求を区別する [DEC-000002]。対話の内容を apply の入力にしない [DEC-000004]
- 人間が editor input handoff を要求した場合の本文と回答の責務は、`{{cmoc-root}}/spec/app_spec/editor_input_handoff.md` の「agent の責務と権限」に従う
- 根拠とした decision・reference・spec の原文を特定し、人間が固定した要求とエージェントが補った仕様を区別する [SPC-000265]
- エージェントが補った仕様の見直し [SPC-000270] だけで目的を達成できる場合は、人間による変更が不要な理由と影響を示す。人間がその条件を今後も固定したい場合は decision への追加と必要な委任を提案する
- 初回の指示文で、調査結果と編集案の自然言語部分は原則として日本語で回答するよう指定する [DEC-000130]。識別子、パス、コマンド、ログ原文、引用は元の表記を保ってよい
- 調査・提案の初回 exec と TUI はいずれも読み取り専用とし、realization は読まない。提案した変更を実行しない [DEC-000006]
- 一時作業領域の利用は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「一時作業領域」に従う
- 人間の変更の退避や巻き戻しは行わない。形式修正は自動 commit せず、失敗・取消の際も main worktree に残す。申告された修正ファイルと ID を記録し、未コミット差分全体を今回の成果に数えない [DEC-000121]
- 文書検索の提供は、`{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の「文書検索 MCP」に従う
