# [SPC-000000] CLI 自動補完規則

- 公開 command の候補は、各サブコマンドの CLI 契約に一致させる。apply/refactor の入口と旧入口の廃止は、`{{cmoc-root}}/spec/app_spec/sub_command/editing_run.md` の「公開コマンド名」に従う。
- 環境変数 `_CMOC_COMPLETE` が存在すれば、値が空や不正でも補完用プローブとして扱う [DEC-000079]。補完処理の失敗や終了後に通常コマンドへ移行しない
- 補完用プローブの全期間を通して、通常実行向けの前処理・検査・副作用を生じさせてはならない
    - 例：サブコマンド未指定判定、カレントディレクトリ変更、session/run 状態検査、検索設定・検索用コンポーネントの検証と準備・修復を含む doctor preprocess、`.cmoc` ログ作成、文書検索索引の同期、cmoc 形式のエラーレポート出力
- 自動補完用プローブでは、stdout/stderr への出力を、CLI ライブラリの補完処理に必要なものだけに限る
- Windows toast 通知に固有の自動補完プローブ境界は、`{{cmoc-root}}/spec/app_spec/windows_toast_notification.md` の「自動補完プローブ」を正本とする
