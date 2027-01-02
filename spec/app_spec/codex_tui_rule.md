# [SPC-000073] Codex TUI 呼び出し規約

本書は、汎用 TUI（`cmoc tui`）と `cmoc decision assist` で行う初回 exec と自動移行先の TUI、および後日の `cmoc resume` の対話起動を対象とする。各段階には共通呼び出し規約 [SPC-000001] を適用する。

公開 resume の入口 [SPC-000457]、適格性 [SPC-000459]、workload の保持 [SPC-000460] に従う。各 workload の目的と権限は、汎用 TUI の共通規定 [SPC-000501]、assist の起動パラメータ [SPC-000327] と相談・編集の範囲 [SPC-000329] に従う。

## [SPC-000074] TUI の新規起動と対話 resume

汎用 TUI と assist では、初回の 1 ターンを `codex exec` で実行し、その会話を TUI で続ける。長い完全 prompt を argv に載せず、入力確定後の貼り付けや送信操作を人間に要求しないことを目的とする。初回 exec は元の依頼を実行する本命ターンであり、準備や要約だけを行う call ではない。

### [SPC-000075] TUI 起動と再開の call ID

新規起動では、初回 exec と自動移行先の TUI を別々の agent call・Codex call とする。両段階は同じ既存 workload の `agent_call_kind` を使い、agent call ID と Codex call ID はそれぞれ新たに発行する。最外側の実行 ID と実際のサブコマンド名は共通とし、内部移行を新しい `cmoc resume` invocation として扱わない。

後日の公開入口 `cmoc resume` は、新しい最外側の実行・agent call・Codex call とする。元の workload と同じ `agent_call_kind` を使い、Codex session ID の引継ぎを cmoc の各 ID の再利用と混同しない。

同じ TUI process の各 turn では同じ Codex call ID を使う。

### [SPC-000076] 新規起動の二段階実行

新規起動では、所属リポジトリの登録から確定した main worktree を保持する。ガイドの雛形と初回 exec の両方で、builder が返した作業先と照合してから使う。不一致ならガイドの提示やその呼び出しを止め、作業先や prompt を書き換えて続行しない。

1. editor input を確定し、各 workload の builder [SPC-000281] で初回 exec 用の完全 prompt を構築する。両 workload とも decision の形式検証 MCP の扱い [SPC-000411] に従い、形式違反が残っていても対話を開始できるようにする。
2. 完全プロンプトの保存と標準入力 [SPC-000037] に従って初回 Codex call 用の完全 prompt を保存し、その保存本文を stdin 入力として初回 exec を開始する。
3. 非対話呼び出しの会話 ID [SPC-000040] に従って ID を取得し、最終的な成否の判定 [SPC-000052] に従って CLI の正常終了と当該 call の最終成功を確認する。ID の取得だけでは初回完了としない。
4. 初回 process の終了と必要な記録の保存を確認し、以下の検査済み再開入力を構築する。新しい TUI process 用の設定・MCP・通知を準備する。
5. 初回に取得した同じ Codex session UUID を明示し、初期 prompt のない対話 resume へ自動移行する。初回回答は再開した TUI で確認できるようにする。

初回 exec の出力と記録の保存は、非対話 call の記録 [SPC-000038]、標準出力と標準エラー出力の扱い [SPC-000039]、`--output-last-message` の保存先 [SPC-000041] に従う。Structured Output は要求しない。初回の進行表示は、TUI と自動補完の境界 [SPC-000122]、初回処理完了の通知は、TUI の通知条件 [SPC-000523] に従う。

初回失敗には TUI 初回処理の回復例外 [SPC-000050]、初回実行中の取消には TUI 起動途中の取消 [SPC-000509] を適用する。初回成功後に TUI 起動が失敗した場合も、初回作業と TUI 起動のどちらも自動 retry せず、記録を保存して終了処理へ移る。後日の公開再開の適格性は、再開対象の適格性と会話選択 [SPC-000459] に従う。

### [SPC-000077] 検査済みの再開入力

起動管理側は、対話 resume の前に次の検査を完了する。入力構造と新規入力との排他条件は、再開入力 `TuiResumeTarget` [DEC-000020] と workload ごとの builder [DEC-000022] に従う。

- 内部の自動移行では、初回 exec の成功・終了、保存済み UUID と必要なログを確認する。最外側の cmoc 実行は継続中であり、公開 resume の適格性 [SPC-000459] のうち、最外側の実行の終了条件は適用しない。
- 後日の公開 resume では、ログによる対話種別の判定 [SPC-000458]、再開対象の適格性と会話選択 [SPC-000459] を満たす。
- 両経路とも、再開時の作業種別と起動環境の保持 [SPC-000460] に従って、元の workload、file access mode、MCP tool の利用条件、保存 cwd とそこから導出した path context、および実際の `$CODEX_HOME` の場所を照合する。二段階で共用するモデル設定値と、後日の公開 resume の設定取得時点は、TUI 起動時の設定の確定 [SPC-000068] に従う。
- `cmoc tui` の権限を保てない場合は、再開を拒否して新規起動の案内 [SPC-000462] を行う。

### [SPC-000078] 対話 resume の process

TUI process は対話型の Codex を起動し、端末の入出力を使用する。`--json` による stdout 収集、`--output-last-message`、Structured Output とその補正、および非対話 call の回復待ちを TUI process に適用しない。

起動管理側は、TUI process の生成後はその終了を待つ。実際に会話を開いたか、入力可能になったか、終了時にどの会話を開いていたかという TUI の内部状態を監視・確認しない。管理する会話の識別は、TUI の固定 session ID [SPC-000083] に従う。

- 検査済みの Codex session ID を明示して同じ会話を開く。初期 prompt は不在とし、過去の prompt、再構築した prompt、skeleton、空文字列、または再開を促す補助指示を送らない。prompt ファイルを捏造せず、prompt 用の stdin リダイレクトも行わない。
- 再開パラメータは、元の workload の `agent_call_kind` と file access mode を維持し、MCP はその workload の builder [DEC-000022] が指定するものを提供する。保存された会話内の workload の規定を継続し、cmoc が規定を再送して新しい turn を開始する方式にしない。

対話 resume の具体的な argv 配列・入力経路を、未検証の Codex interface に基づいて固定しない。必要な検証は、TUI 実装前の外部契約の確認 [SPC-000085] に従う。内部の起動制御や設計理由を agent 向け prompt に追加しない。

### [SPC-000079] process ごとの資源準備

共用するモデル設定値と、process ごとに準備する資源を区別する。起動管理側は、初回 exec、自動移行先の TUI、後日の公開 resume で、各 process 用の argv override、MCP の接続・capability・診断 context、および通知設定を準備する。sandbox と承認設定 [SPC-000013] には、初回 exec では非対話、両方の TUI では対話の規則を適用する。終了済み process の資源は再使用せず、初回失敗・取消・TUI 起動失敗でも作成済み資源を回収する。

- 両 workload で feedback の報告と収集 [SPC-000032]、依頼の引き渡し用 MCP [SPC-000033]、対話と同じ作業先を検証する decision の形式検証 MCP [SPC-000411] を毎回新しく準備する。
- 通知の準備・終了処理は、通知の発火と Codex CLI の設定 [SPC-000530]、Windows 通知の送信処理 [SPC-000533] に従う。

#### [SPC-000080] editor input handoff MCP の準備

汎用 TUI と assist の builder [DEC-000022] は、TUI 起動用の初回 exec と対話 resume の両方で MCP を有効にし、初回 exec の完全 prompt に handoff instruction を含める。

接続と送信元情報の供給・記録・flush は、依頼の引き渡し用 MCP [SPC-000033] に従う。この準備を skeleton 構築の前提にはしない。送信元情報は、skeleton と入力確定後の完全 prompt のいずれの builder 引数にも含めず、転記用の情報を prompt へ注入しない。

### [SPC-000082] 会話の使用と排他

排他対象は、TUI の固定 session ID [SPC-000083] で定める Codex session ID とする。cmoc 管理下で、同じ `$CODEX_HOME` の同じ ID を複数の process が同時使用しないようにする。その ID を指定する process の起動前に使用を確保し、初回 exec で取得した ID の使用の確保を TUI への移行中も引き継ぐ。公開 resume の対象検査と起動の間に、別の実行が同じ ID を使用する競合も防ぐ。TUI 内でユーザーが切り替えた先の会話に対する排他は要求しない。

会話の使用は、その process の停止を確認するまで解放しない。終了が不明な process の使用状態を推測で解除しない。具体的な排他手法は実装に委ねる。

## [SPC-000083] TUI の固定 session ID

cmoc は、ユーザーが TUI 内でセッションを切り替えない前提で振る舞う。TUI の管理対象は、起動時に指定する Codex session ID に固定する。新規起動では、成功した初回 exec で取得した ID を使う。後日の公開 resume では、再開対象の適格性と会話選択 [SPC-000459] に従い、再開元の記録から解決した同じ ID を使う。

セッション切り替えの検出・追跡・禁止も、切り替えなかったことの確認も行わない。この前提を TUI の操作監視や agent 向け prompt による強制へ置き換えない。実際にユーザーが切り替えても管理対象の ID は変えず、切り替え先や終了時に画面に表示されていた会話を `cmoc resume` で再開できる保証は持たない。

## [SPC-000084] TUI の呼び出し記録

TUI の call 記録には、Codex CLI の呼び出し記録 [SPC-000035] が定める ID と保存先の対応を使う。記録対象は対話再開時のプロセス [SPC-000078] に従い、初期入力のない対話 resume の prompt ファイルや、非対話専用の stdout JSONL・最終出力ファイルを要求しない。再開判断に必要な情報は、TUI 再開のための実行記録 [SPC-000121] に従い、サブコマンドログから取得可能にする。

## [SPC-000085] 実装前に検証する TUI の外部契約

次の外部契約は実装前に利用する版の Codex CLI のソースで確認し、実行を明示的に指示された場合の実測と区別する。本書は特定の API、event 名、payload、または対話 resume の具体的な引数形式を確定しない。

- 保存本文の stdin 入力、初回 call の最終成功を識別する終端情報、process 終了と会話保存の成立時点、および取得した UUID による対話 resume がつながること。初回回答が TUI に表示され、prompt 再送や追加 turn の自動開始なしに会話を続けられること。
- TUI process の生成・終了と終了コードを確認でき、初回 exec から TUI への移行中と公開 resume の検査から起動までを含め、固定した session ID の同時使用を防げること。
- 明示した会話を初期 prompt の再送なしで対話再開でき、存在しない会話を新規会話や最新会話で代替しないこと。
- 対話 resume で保存された cwd と `$CODEX_HOME` の使用場所を使い、起動時の model provider・Model・Reasoning Effort・provider-local 設定の上書きを適用し、元の workload の規定を保てること。
- 初回 exec で承認要求が生じたときの扱いと、CLI が会話再開時に適用する設定を確認する。非対話での例外 [SPC-000013] を使う場合も、保存された会話を通じてその上書きが自動移行先や後日の対話に残らないこと。
- 自動移行と公開 resume で Codex CLI 自身が更新を案内する条件を確認し、cmoc の更新確認 [SPC-000653] と併用しても案内の重複や更新の選択待ちを避けられること。
- 再開した process がその作業に提供する MCP（両 workload の decision の形式検証を含む）の新しい設定と context を使用し、初回 exec を含む終了済み process の接続へ戻らないこと。失敗・取消時も含め、接続・capability・子 process を回収できること。

通知専用処理との連携の検証項目は、通知の実装前に確認する外部契約 [SPC-000531] に従う。必要な契約を確認できない場合は未検証事項として残し、推測や Fake の挙動を確定済みの外部契約に置き換えない。
