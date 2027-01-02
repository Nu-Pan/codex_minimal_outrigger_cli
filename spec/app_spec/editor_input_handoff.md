# [SPC-000167] editor input handoff

## [SPC-000168] 概要

editor input handoff は、人間が指定した別の対話の入力待ちファイルへ agent が依頼を渡す機能である。同じ会話の再開とは区別する [DEC-000032]。汎用 TUI と `decision assist` では、初回 exec から対話・再開まで利用できる。agent は handoff 用 local MCP から受信先のガイドを取得し、それを踏まえた項目別の依頼内容を渡す。MCP は送信元情報と合成して対象 file 全体を上書きする。

## [SPC-000169] goal

- 人間が指定した active target だけへ内容を渡す。
- 初回の handoff 後や人間による編集後も、独立して保持した handoff ガイドを参照して受信先に適した依頼を作成できるようにする。
- agent が自由記述の内容を担い、MCP が本文の形式と機械的な情報の注入を担う。
- 受信側が送信元の実行中でも依頼を理解して作業を開始できるよう、必要なコンテキストと送信元情報を本文で渡す。
- handoff の有無にかかわらず、file access mode、Codex sandbox、および prompt editor input の最終確定方法を維持する。

## [SPC-000170] 正本の分担

### [SPC-000171] 共通仕様

- 本文ファイルへの書き込みは段階ごとの役割 [SPC-000282]、最終読み取りは入力確定手順 [SPC-000285] に従う。
- agent は editor input file を直接編集しない [SPC-000016]。handoff MCP によるガイドの取得と本文の上書きには、読み書きの責任分界 [SPC-000021] と本書の利用条件を適用する。
- 初回 exec と TUI での提供判断と初回 prompt への指示の組み込みは引き渡し用 MCP の準備 [SPC-000080]、接続は共通契約 [SPC-000033] に従う。
- 送信元情報と保存済みログの対応を記録する [SPC-000120]。

### [SPC-000172] ガイドと instruction

handoff ガイドの文面と完全 prompt skeleton の配置は、ガイドの生成 [DEC-000023] に従う。依頼の引き渡し [DEC-000013] では、送り元の会話にしかない前提を説明し、受け手の調査範囲 [DEC-000006] を保つ。例えば assist に渡す依頼では、実装の抜粋を要求の根拠として持ち込まない。

handoff instruction は、利用条件、ガイド取得から送信までの手順、成果責務、および項目別入力から受信先の完全 prompt までの関係を伝える。文面は依頼の引き渡し [DEC-000021] に従う。

入力項目の説明は引き渡し用 MCP の入出力 [SPC-000173] で定める input schema、記入の目安と受信側の作業範囲・制約・入力位置の確認方法は handoff ガイド、直接ファイルアクセスの制限は共通 file access policy に委ねる。

### [SPC-000173] MCP の入出力

`cmoc_editor_input.get_handoff_guide` の入力 field 名、型と受理条件、成功・失敗時の tool result の JSON 形式は、それぞれガイド取得の入力と結果の schema [DEC-000023] に従う。

`cmoc_editor_input.overwrite` の field 名、型、必須・非空条件、参照の指定形式、および各項目の意味と記入条件を伝える説明は、依頼の上書き入力の schema [DEC-000023] に従う。該当なし・未確認の扱いと、参照内容・参照理由の記載先も同じ schema を使う。

`decisions` に書かれたことや受け手が依頼本文を確定したことだけでは、人間が維持を求める条件は増えない [SPC-000265]。受け手は今回の依頼と、decision とその委任先で固定された要求を区別する。

### [SPC-000174] 本文と参照の構築

- 送信元情報のデータ構造と値の検査には `EditorInputHandoffSource` [DEC-000023] を使う。
- handoff 本文の見出し、順序、項目の表記、空項目の扱い、送信元情報の配置は `build_editor_input_handoff_body` [DEC-000023] に従う。
- 文書参照のデータ構造と値の検査、単一参照のインライン表記と複数参照の一覧表記は、文書参照の定義 [DEC-000020] に従う。意味は引き渡す参照情報 [SPC-000185] で定める。

## [SPC-000175] handoff target

- prompt editor input は、editor input file と handoff ガイドファイルの生成後かつ editor の起動前に、新しい target ID を発行して target を登録し、その ID を人間へ表示する。共通 ID の書式 [SPC-000249]、プレフィックス [SPC-000250]、採番規則 [SPC-000251] に従う。
- target は登録から無効化まで同じ target ID を保持して active とし、受信先の実行 ID [SPC-000089]、editor input file、ガイドファイル [SPC-000176] を対応付けて保持する。
- target は editor の起動に成功し、終了を待っている間だけ submission を受け付ける。登録だけでは上書きを受け付けない。
- 待機終了時は以下を順に行う。登録後に起動できなかった場合や異常終了・待機の取消時も手順 3 まで行う。
    1. submission の新規受付を停止する。
    2. 受付済みの submission を完了させる。
    3. target を無効にし、今回作成した handoff ガイドファイルを削除する。
    4. 正常終了と手順 3 までの完了を確認した場合だけ、入力確定手順 [SPC-000285] に従って本文を検証し、最終読み取りする。
- 手順 3 では削除前に作成時と同じファイルかを確認し、同名の別ファイルや symlink は削除しない。今回のガイドが既に削除されていれば後始末を続ける。移動やハードリンクにより別名で残る場合は、その名前を探して削除せず、後始末の失敗とする。
- target の登録、routing、および handoff ガイドの保持は一時的な runtime state とする。target 一覧、handoff 履歴、永続的な active state、および排他的 editor lock は設けない。

## [SPC-000176] handoff ガイド

handoff ガイドは、受信先へ依頼を作成するための Markdown 文書とする。使い方、記入の目安、およびその受信先の完全 prompt の雛形を含め、受信側の作業範囲・制約・入力位置を確認できるようにする。雛形の構築 [SPC-000281] 後、ガイドは新規作成する。既存のガイドと衝突した場合はそれを変更・削除せず、target の登録前に停止する。

cmoc は、受信先の完全 prompt skeleton を `build_editor_input_handoff_guide` へ渡し、生成結果を editor input file と独立した handoff ガイドファイルへ保存する。ガイドを editor input file の初期値へ埋め込まず、送信元の設定から別の雛形を再構築しない。ガイドファイルの文面は、handoff による上書きや人間による editor input file の編集に伴って変更せず、target の有効期間中に取得可能とする。

## [SPC-000177] MCP interface

agent-facing MCP interface は `cmoc_editor_input.get_handoff_guide` と `cmoc_editor_input.overwrite` とする。いずれも人間が提示した target ID で対象を指定し、editor input file のパスを利用者から受け取らない。

両 tool は、target が active であり、呼び出し元と同じ repository に属することを検証する。存在しない target、入力確定後を含む無効な target、および別 repository の target への要求は拒否する。

target の探索・一覧、現在編集中の本文の読み取り、汎用 file read・file write、command 実行、MCP resource、および MCP prompt は提供しない。

### [SPC-000178] handoff ガイドの取得

- `get_handoff_guide` は target ID だけを入力として、引き渡しガイド [SPC-000176] で定めるガイドファイルの文面を加工せず返す。
- 取得のたびにガイドファイルを読み、target の登録前に保存した文面と改行も含めて一致することを確認する。ファイルを読めない場合や文面が異なる場合は取得失敗とする。
- 入力・target の検証または handoff ガイドの取得に失敗した場合は、失敗を返す。editor input file の現在内容を代わりに返さない。

### [SPC-000179] 上書き

- tool input には、人間が提示した target ID と、input schema に従った項目別の内容を指定する。送信元情報と完成済み Markdown 全文は入力項目に含めない。
- cmoc は、入力確定手順でのファイル検証 [SPC-000285] を上書きのたびにも行う。本文とガイドの独立性 [SPC-000176] を保つため、書き込み先が今回作成したガイドと同じファイルでないことも確認する。ガイドへのハードリンクなど、条件を満たさない場合は上書きせず、失敗を返す。
- MCP は input schema に適合する入力と、呼び出し元の送信元情報を使い、引き渡す本文の生成 [SPC-000181] に従って本文を構築する。参照情報は引き渡し時の変換規則 [SPC-000185] に従って型付きの値へ変換する。入力・参照情報・target・送信元情報の検証または本文生成に失敗した場合は上書きせず、失敗を返す。
- accepted submission は生成した本文で editor input file 全体を置換する。同じ target への accepted submission は直列化し、最後に適用した内容を残す。
- `overwrite` は上書きが完了した場合だけ成功を返す。この成功は、受信先の入力確定を意味しない。

append、merge、patch、差分適用、既存内容との conflict 判定、および optimistic concurrency は行わない。handoff ガイドの事前取得は agent の手順とし、取得済み token、revision 照合、または取得履歴による機械的な上書き受付条件を設けない。

### [SPC-000180] tool result と log

handoff の自由記述入力や生成した handoff 本文を、tool result、handoff 処理の log、および検証エラーのいずれにも複製しない。handoff ガイド取得の成功結果として保持済みガイドの文面を返すことは、この制限の対象外とする。

## [SPC-000181] 本文の生成

- MCP は handoff 本文の builder [DEC-000023] を使用し、同じ項目別入力と送信元情報から同じ本文を生成する。realization 側で固定文面を独自に構築しない。
- 項目別の自由記述、参照情報、および送信元情報を区分する。
- 本文は Markdown として生成する。
- builder は自由記述の意味を補完・要約せず、送信元情報を推定しない。

本文の生成と機械的な注入は、editor input file の上書き時に完結させる。その後、受信先の cmoc は、共通の editor input 確定手順で得たオリジナルプロンプトを完全 prompt へ組み込む。組み込む位置は、handoff ガイドに含まれる完全 prompt の雛形の `{{original-prompt-here}}` で示す。確定した `AgentCallParameter.prompt` は加工しない。

## [SPC-000182] agent の責務と権限

agent は、人間が active target への handoff を明示的に要求し、target ID を提示した場合だけ両 tool を使用する。handoff のために sandbox、network access、permission profile、または file access mode を変更してはならない。

### [SPC-000183] 依頼の作成と送信

agent は引き渡しの手順 [DEC-000021] に従い、指定された target の handoff ガイドを取得する。ガイドに沿って項目別の依頼を作成し、同じ target ID に `overwrite` で送信する。

取得したガイドは受信側への依頼を作るための資料であり、送信元自身に適用する作業指示や権限として扱わない。handoff を根拠に送信元の作業範囲を拡大しない。

agent は、依頼と必要なコンテキストを、送信元の会話や最終回答を読まなくても理解できる内容として作成する。存在しない経緯や決定を補わない。関連する参照先の選定と短い説明の作成も agent が担い、引き渡す参照情報 [SPC-000185] に従って渡す。

推測した意図や未採用の推奨案 [SPC-000649]、エージェントが補った仕様は、人間の決定を記す `decisions` に含めない [DEC-000013]。引き渡す場合は、上書き入力の各項目 [SPC-000173] に従い、`background` または `open_questions` にその旨を明記する。

本文全体の見出し・配置・参照表記は本文 builder が担うため、agent が完成させる必要はない。agent は送信元情報の取得や転記も行わない。自由記述内部の文章量や表現の細部は固定しない。

### [SPC-000184] 失敗時と結果報告

handoff ガイドを取得できない場合は、その handoff の overwrite を行わない。また、tool を利用できない場合、ガイドの取得に失敗した場合、または submission が拒否された場合に、handoff の代替として sandbox escalation を要求してはならない。

agent は各 tool の結果を正確に報告し、ガイド取得と handoff の成否にかかわらず、正式な回答または成果物に関する agent call の要求を満たす。失敗時は、必要なら agent が作成した依頼・コンテキスト部分を手動利用できる形で回答へ残す。MCP が注入する送信元情報を含めた同一の完成済み全文の再構築は求めない。

## [SPC-000185] 参照情報

文書参照は、参照先の短い説明と、ファイルパスまたは decision・spec の ID を組み合わせて表す。ファイル参照には分類・配置による制限を設けず、リポジトリ外も指定できる。実際の読み取りは受信側セッションのアクセス規定に従う [DEC-000006]。入力形式と agent 向けの記入条件は、依頼の上書き入力の schema [DEC-000023] に従う。

MCP はファイルパスが指定された場合だけ文字列を `Path` に変換し、説明・ファイルパス・ID から `DocRef` [DEC-000020] を構築して値を検証する。検証済みの参照を本文 builder に渡し、ファイル参照と ID 参照を同じ参照情報の一覧へまとめる。

## [SPC-000186] 送信元情報

送信元情報は、handoff を行う Codex process と、それを起動した cmoc の実行を識別する次の値とする。対象は、依頼の引き渡しの概要 [SPC-000168] で定める初回 exec と対話 TUI に限る。

- 送信元のサブコマンド名
- 送信元の実行 ID [SPC-000089]
- 送信元 Codex process に対応する既存の Codex call ID
- 対応する診断用サブコマンドログのフルパス

cmoc は実際の呼び出しに付与・保持する値を、送信元 Codex process に結び付いた MCP の呼び出し元コンテキストへ供給する。MCP はこの情報を本文 builder に渡す。送信元情報を転記用 prompt または tool input として agent に渡さず、handoff 専用の ID 体系は作らない。

初回 exec の送信元には、その exec の Codex call ID を使用し、後続 TUI の ID で代用しない。内部の自動移行では、実行 ID と実際の最外側のサブコマンド名を維持し、TUI の送信元を新しい TUI process の Codex call ID に結び付ける。

`cmoc resume` で起動した process の送信元サブコマンド名は `resume` とし、その新しい実行 ID・Codex call ID・診断用サブコマンドログを使う。解決した TUI 種別や再開元の送信元情報で置き換えない。Codex session ID を引き継いでも、handoff の context は今回の process に結び付け直す。

並行する Codex process 間でコンテキストを取り違えず、同じ送信元 TUI process の各 turn では、その process に対応する実行情報を使用する。受信先 target の情報から送信元を推定せず、target ID と送信元の識別子を相互に代用しない。必要な送信元情報を取得できない場合は、推測・捏造で補わず handoff の失敗を返す。

起動・呼び出し管理経路からの供給と準備順序は、引き渡し用 MCP の共通契約 [SPC-000033] に従う。内部 transport や module の分割は、本書の責務と lifecycle を満たす範囲で実装に委ねる。

## [SPC-000187] non-goal

- target の自動発見または自動選択
- 現在編集中の本文の確認・引き継ぎ
- editor の自動保存、終了、または排他的 writer 管理
- TUI 起動用の初回 exec 以外の非対話 workload への handoff MCP または handoff instruction の注入
