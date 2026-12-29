# [SPC-000197] repair-first feedback

## [SPC-000198] 目的

cmoc の作業中に見つかった問題を収集する [DEC-000063]。`cmoc feedback report` では、spec と realization の一方または両方の編集で安全に解決できる問題の自動修正と検証を先に終える [DEC-000014]。

利用者が通常の確認・操作対象とするのは、最新状態に残る未終了の案件である。人間対応が必要だと確認できた案件と、許可された情報では判定できない案件を区別して提示する。自動修正済みの問題や終了した案件の経緯は history に分離する。

人間が外部で解決した `inconclusive` 案件は、`cmoc feedback close` で明示的に終了できる。過去の終了を再発の抑止には使用しない。

feedback の有無や内容は、feedback 以外の workload の成功判定、state、retry、または recovery を変更しない。feedback コマンド自身の run、merge、publication、および終了結果は、各サブコマンドの成否として扱う。

観測源は、次の 2 種類に限定する。

- agent が `cmoc_feedback.submit_observation` で自己申告した observation
- cmoc が allowlist 済み rule で構造化 log event から生成した observation

観測時には raw observation だけを保存する。issue identity の確定、現在状態の確認、修正、および結果分類は、`cmoc feedback report` の実行時に行う。

## [SPC-000199] 用語と結果分類

feedback 全体で使用する用語と issue remediation の結果を次に示す。他の項目は、この表の意味を再定義せず参照する。

| 用語 | 意味 |
|---|---|
| observation | 1 回の作業で観測された事実または申告。publication で入力の消費が確定するまでは pending とする。 |
| issue candidate | observation と直前の active state から組み立てた、identity 確定前または remediation 前の候補。 |
| issue identity | normalization 後に同一 issue として扱う安定した識別単位。 |
| issue ID | issue identity を表す識別子。案件 ID とは区別する。 |
| 案件 | ある issue を未解決として登録してから終了するまでの対応単位。案件 ID で指定し、終了後の再発には別の案件 ID を使用する。 |
| active issue | 最新状態に残る未終了の案件。最新の agent 判定は `human_required` または `inconclusive` である。 |
| 最新状態 | 最後に publication で確定した active の集合とその判定・根拠。確定後の未確認の変化まで検証済みであることは表さない。 |
| history（履歴） | 更新前の判定と、問題の解決・案件終了の経緯を保持する記録。通常の問題一覧とは分離する。 |
| 手動クローズ | 外部解決を確認した人間が、理由を伴う宣言によって `inconclusive` 案件を終了する操作。agent の remediation result ではない。 |
| intake wave | 1 回の feedback remediation run 内で固定した、未処理または再確認対象の issue identity と根拠の immutable な入力集合。 |
| high-watermark | collector が durable に受理済みであることを atomic に確定した observation の上限境界。 |
| 判定根拠 | issue の結果分類が依存した状態。対象ファイルに加え、依存設定、検査の条件と結果など、判断に必要な根拠を含む。 |
| 有効な結果 | 現在の状態に対して判定根拠の有効性を確認でき、再確認を必要としない issue の結果。 |
| 再確認待ち（`recheck_pending`） | join 後または公開前の recovery で判定入力の変化を検出し、その report cut の公開を保留した invocation の結果。過去の issue result は保持し、次回の新しい report で再確認する。 |
| `fixed` | spec・realization の一方または両方の修正で解決し、必要な検証が完了した。現在の案件一覧へ掲載しない。 |
| `already_resolved` | 観測時点では報告対象だったが、今回の修正作業の開始時点ですでに解消していた。現在の案件一覧へ掲載しない。 |
| `not_actionable` | 観測時点で報告基準を満たしていなかった。現在の案件一覧へ掲載しない。 |
| `human_required` | 問題が現在も存在し、decision・reference の変更、人間の意図の確定、外部状態の変更など、許された修正範囲を超える具体的な対応が必要である。現在の案件一覧へ掲載する。 |
| `inconclusive` | 許可された情報では結果を判定できない、または再確認・再修正が同じ状態を往復して収束できないことが確認された。具体的な理由を持つ `incomplete` 診断として扱い、`human_required` へ変換しない。 |
| invocation error | 作業失敗の報告や呼び出し・提出に関する続行不能な失敗 [SPC-000402]、要求した Structured Output の受理失敗、差分検査・commit・merge・publication の失敗などによる実行エラー。issue の結果分類へ変換しない。 |

今回の agent call で修正できなかったことや、エージェントが補った仕様の見直し [SPC-000270] が必要なことだけを理由に `human_required` としない。人間の対応が必要だと確認できた場合に限る [DEC-000136]。

agent の判定は、その時点の判定根拠に対する結果である。`cmoc feedback report` の後続処理で判定根拠が変わった場合は、結果分類を問わず再確認を必要とする。report cut の封印前は同じ run で再確認し、封印後は cmoc が機械的に再確認待ちとして扱う。ファイル内容の変化だけで旧判定の誤りや問題の解消を断定してはならない。また、記載された 1 ファイルが不変であることだけを、判定全体の有効性の証明にしてはならない。

判定根拠の表現と変更検知の具体的なアルゴリズムは、これらの要求を満たす範囲で実装者へ委ねる。

### [SPC-000200] 最新状態の要約

最新状態の要約は、active に `inconclusive` があれば `incomplete`、それがなく `human_required` があれば `attention`、どちらもなければ `ok` とする [DEC-000091]。`incomplete` の確定は、判定不能という結果を保存できたことを表し、問題の解決や判定の成功へ読み替えない。

この要約と、状態を更新・確認しようとした invocation の成否は区別する。invocation error によって新たな issue result を作らない。確定点前後の失敗で保持する状態は、最新状態の一括公開 [SPC-000246] に従う。

`recheck_pending` は issue の結果分類や最新状態の要約ではない。今回の公開を保留したことを示し、直前の最新状態を維持する。問題が現在も存在することや、人間対応・判定不能が確認されたことを意味しない。

## [SPC-000201] 処理モデル

`cmoc feedback report` は、同一 invocation 内で自己完結する feedback remediation run を使用する。run branch 上で、issue ごとの remediation と commit を逐次実行する。処理中に受理された新しい issue も、immutable な intake wave として可能な限り処理する。

issue の結果分類を確定するための再確認と必要な再修正・判定更新は、同じ invocation 内で report cut の封印前に完了する。wave loop の自然完了の条件は、最終 high-watermark までに新しい未処理 issue identity がなく、run branch の最終状態に対して再確認が必要な判定も残っていないことである。

封印後の自動 join は、通常の内容統合と検証を行う。cmoc は join 後に判定入力を照合し、全結果が有効な場合だけ publication する。入力が変わった場合は取り込み済みの成果を保持し、公開を保留して次回 report で再確認する。判定入力の照合、入力保持、終了処理、および recovery は、feedback の自動 join と確定 [SPC-000392]、判定の再確認待ち [SPC-000395]、join 後の公開失敗 [SPC-000399] を正本とする。

自然完了し、自動 join と必要な検証が成功し、採用する全結果の判定入力が有効な report は、`inconclusive` を含む場合も最新状態を publication する。正常なユーザー中断では、公開を伴わない feedback の取り込み [SPC-000401] に従う。未終了の案件は次回の report で active の記録から再確認する。手動 close の CLI と対象判定は、`feedback close` の CLI 契約 [SPC-000369]、手動終了の対象と理由 [SPC-000370] を正本とする。

## [SPC-000202] 正本仕様の分担

feedback の仕様は、責務ごとに次の正本へ分ける。同じ schema、判断基準、または state transition を複数箇所で定義しない。

| 正本仕様 | 決めること |
|---|---|
| feedback の用語と結果分類 [SPC-000199]、feedback の最新状態の要約 [SPC-000200] | feedback 共通の用語、agent の結果分類、および最新状態の要約 |
| feedback の報告の収集 [SPC-000206] | observation の報告基準、収集経路、受け入れ検査、機械 detector、および raw 保存 |
| リポジトリごとの feedback の状態 [SPC-000224] | 最新状態と履歴の保存、identity と案件の対応・遷移、intake wave、high-watermark、checkpoint、publication、および入力の消費・cleanup |
| `cmoc feedback report` [SPC-000376] | CLI の事前条件、run、normalization、issue 処理単位、agent call、commit、merge、publication、表示、および終了結果 |
| `cmoc feedback close` [SPC-000368] | 手動クローズの CLI、対象・理由、事前条件、再実行・recovery、表示、および終了結果 |
| 共通 ID [SPC-000248] | 案件 ID を含む共通 ID の書式と採番 |

新しい observation の報告基準と手順は共通の指示文 [DEC-000021]、各作業の prompt・起動設定の選択、同一性判定の Structured Output と修正結果の形式は呼び出しの定義 [DEC-000022] に従う。修正用 MCP の提供と接続は共通呼び出し規約 [SPC-000645]、担当 issue の照会から判定の確定までは issue ごとの処理手順 [SPC-000385] に従う。

## [SPC-000203] 既存 workload との境界

既存 workload の成果物は、報告用 MCP への明示的な申告 [SPC-000211] または allowlist rule [SPC-000220] がない限り、observation や active issue へ自動変換しない。

自動変換しない成果物には、次のものが含まれる。

- realization refactor の finding、resolution、および unresolved target
- agent call 固有の Structured Output
- 修正用 MCP で検査・提出した案と、その呼び出しの最終回答
- run、session、および TUI の完了結果
- feedback remediation run 自身の agent、tool、validation、差分検査、commit、merge、publication、または orchestration の失敗

primary report の重要事項確認は、重要事項の確認用呼び出し [SPC-000104] に従い、掲載済み本文から注意点を抽出する。新しい問題の探索・報告とは区別し、その抽出結果や確認未完了を observation・issue・remediation result へ変換しない。既存の allowlist rule による call の機械的診断は、この抽出結果とは区別する。

realization の作業で見つけた仕様自体の問題にも、観測時点の報告基準 [SPC-000209] を適用する。例えば、実装が spec どおりでも spec が decision と矛盾し、観測元に spec の編集権限がないなら、その矛盾を報告できる。

参照が切れていた場合も、現在の要求を原文で確かめ、spec の修正で解決できるかを判断する。観測元で直せなかったことだけで人間の対応を求めない [DEC-000136]。要求を特定できない場合は参照先を推測せず、人間の対応が必要な根拠がある場合と判定材料が不足する場合を区別する [DEC-000014]。

accepted observation は、TUI の終了、ユーザー中断、または Codex process の異常終了にかかわらず保持する。本命成果物の commit または rollback と連動させない。

## [SPC-000204] 共通原則

- feedback の report、active issue、および history を、通常の後続 Codex call へ自動注入しない。
- エージェントの振り返りから得た改善案を後続の Codex CLI 呼び出しへ自動注入しない [DEC-000114]。
- 別 clone、別 machine、または Git remote への feedback data の複製は保証しない。
- decision apply と realization refactor の既存の意味を変更しない。refactor state を feedback issue queue として流用しない。

primary report の重要事項確認では、確認対象の report に実際に掲載された本文の全文を資料として渡す。上記の非注入規則に対するこの例外は、掲載済みの feedback 情報や改善案を後続作業の指示として採用するものではない。別の過去 report、active state、history、または改善案を追加投入する根拠にしてはならない。

## [SPC-000205] non-goal

feedback subsystem は、次の処理を行わない。

- 各 agent call の Structured Output へ共通 feedback field を追加すること
- raw call log を後から別 agent に読ませて新しい問題を探索すること
- 自由文の広範な正規表現など、不安定な根拠から machine observation を作ること
- spec・realization 以外の変更で issue を自動解決すること
- write 権限を持つ issue remediation agent を並列実行すること
- 過去の Markdown report を active state、deduplication、または最新 report の判定に使用すること
- `inconclusive` 以外への手動 close の拡張、reopen、恒久 suppression、または履歴管理用の追加 CLI
- 手動クローズを agent の自動判定へ混ぜるための Structured Output や修正用 MCP の拡張
