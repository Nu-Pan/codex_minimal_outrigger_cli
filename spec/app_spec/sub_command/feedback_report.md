# [SPC-000376] `cmoc feedback report`

`cmoc feedback report` は、同一 invocation 内で feedback remediation run を作成する。spec・realization の安全な修正を issue 単位で commit した後、session branch へ自動 join する。自然完了では join 後も判定入力が有効なら最新状態を publication し、入力が変わっていれば再確認待ちとして公開を保留する。正常なユーザー中断では確定済み commit の取り込みだけを行う。通常の確認対象には、その時点の active の案件を提示する。

関連する仕様の正本を次に示す。

- raw observation：feedback の報告の収集 [SPC-000206]
- 結果分類：feedback の用語と結果分類 [SPC-000199]
- repository-local state：リポジトリごとの feedback の状態 [SPC-000224]

## [SPC-000377] CLI 契約

- 位置引数を受け取らない。
- サブコマンド固有 option を受け取らない。
- 正常経路では、利用者に別の fork、join、または remediation 操作を要求しない。
- session branch 上の既存の git 未コミット差分を、自動 stash、commit、revert、または破棄してはならない。ただし、doctor の共通前処理 [SPC-000124] が仕様に従って作成する commit は許容する。

## [SPC-000378] 事前条件と run の開始または再開

共通の開始処理は、次の順序で行う。

1. doctor の共通前処理 [SPC-000124] を実行する。同期に先立つ join 復旧情報の確認には、編集 run の join 時の同期 [SPC-000145] を適用する。
2. 有効な session の判定 [SPC-000297] の条件を確認する。
3. session worktree と staging area が clean であることを確認する。
4. repository-level feedback writer 排他を取得する。
5. current pointer、pending recovery、および既存 feedback state の schema、path、hash、branch reference の整合性を検証する。

未完了の close がある場合は、新しい run を作らず、案件終了の保存失敗と復旧 [SPC-000374] に従う再実行を案内してエラー終了する。close の固定入力を report で書き換えない。

その後は、既存 run の状態に応じて分岐する。自動 join 済み feedback run の公開・再確認待ちの終了処理または cleanup を再開できる場合は、join 後の公開失敗 [SPC-000399] に従って recovery を完了する。この経路では、新しい run を開始しない。

recovery 対象がない場合は、session state の `run.state` が `ready` であることを確認し、次の順序で新しい run を開始する。

1. 編集 run の共通開始処理 [SPC-000342] に従い、`run.kind=feedback_report` の編集 run を開始する。feedback run の記録 [SPC-000229] に従って feedback run ID を発行し、その編集 run と対応付ける。
2. collector の最初の high-watermark を確定し、最初の intake wave を固定する。

recovery 対象ではない active run が残っている場合、または事前条件に違反した場合は、新しい run を作らない。既存の worktree、staging area、raw observation、および current pointer を変更しない。

run の branch、commit、および worktree の定義は、cmoc の branch 構成 [SPC-000536] を正本とする。run の一般 lifecycle と隔離境界は、run の作業隔離 [SPC-000286] を正本とする。

## [SPC-000379] feedback remediation run

run branch 上の想定内差分を次に示す。

- issue remediation agent が変更した spec file と realization file
- cmoc が同期した tracked refactor state
- workload 固有仕様が issue 処理単位で必要とするその他の tracked な機械生成物

repository-local feedback state、subcommand log、および Codex call log は `{{repo-root}}/.cmoc/gu` 側に保存し、run branch の commit に含めない。issue commit と正式な feedback checkpoint は、commit ID と hash で相互に結び付ける。

自然完了・正常中断時の自動 join、異常時の `cmoc run join` と `cmoc run abandon`、想定内差分、および recovery の共通境界は、編集 run の共通仕様 [SPC-000337] を正本とする。

## [SPC-000380] issue 処理 call の observation 報告

normalization と issue remediation では、調査対象の再報告が追加 evidence として同じ issue の再確認を誘発しないよう、feedback reporter の提供を無効にする。feedback の同一性判定と修正の呼び出し [DEC-000022] に適用し、判定根拠の変化に伴う再確認も含める。

同じ issue の再報告と別の問題の追加報告をともに防ぐため、`cmoc_feedback` を提供せず、報告手順も prompt に含めない。修正・再確認には観測時の判定基準 [SPC-000210] を含める。同一性判定の出力補正や両 call の retry・再開でもこの選択を保つ [SPC-000032]。回復確認 probe、join の競合解消、重要事項確認および他の workload の提供判断は変更しない。

同一性判定の Structured Output [SPC-000384] と担当 issue の修正用 MCP [SPC-000645] は、いずれも observation の収集には使わない。追加報告ができないことを結果分類の理由にしてはならない。別 issue の追加報告用 field、代替 tool、または log からの自動 issue 化など、非提供を補う収集経路は設けない。

他の作業から受理された observation の取り込みと、実際の判定根拠の変化に伴う再確認は、報告の取り込みの反復 [SPC-000391] に従って継続する。

## [SPC-000381] intake の validation と normalization

### [SPC-000382] validation

各 raw observation の schema、path、および canonical hash は、対応する intake wave または wave 終了時の追加入力記録と一致しなければならない。同じ observation ID で hash が異なる場合は corruption とする。

1 件でも validation を通過できない input がある場合は、publication を行わない。invalid input を処理済みとして削除せず、path と理由を今回の詳細記録と subcommand log に残す。invocation report には停止理由と必要な対処を示す。

### [SPC-000383] machine observation

machine observation は、detector rule が定める canonical key、recurrence window、および distinct dimension だけで集約する。自由文や AI 判断を identity または threshold 判定に使用してはならない。

threshold 未満の aggregate は、人間向け issue や remediation call の対象にしない。threshold を満たした aggregate は 1 件の issue candidate とし、同じ canonical key の active issue があれば機械的に統合する。

既存の active issue は、追加 observation や新たな threshold 到達の有無によらず再確認する。終了した案件への再統合は行わず、案件の対応は、案件 ID と状態遷移 [SPC-000232] に従う。

### [SPC-000384] agent observation と normalization

agent observation は、観測日時と observation ID による安定した順序で処理する。比較対象には、run 開始時の active issue と、同じ run で先に形成した issue candidate を含める。history の案件は比較対象にしない。

agent が入力した deduplication hint は、候補検索にだけ使用する。issue identity の確定根拠にはしない。機械的な完全一致で同一と判断できる場合は、normalization agent を呼び出さない。

normalization agent は、入力した observation が既存 candidate と同じ issue か、新しい issue かだけを返す。normalization は issue identity を確定する責務であり、issue remediation call には数えない。

prompt part の選択、文面、起動パラメータと Structured Output schema は、feedback の同一性判定に使う呼び出しの定義 [DEC-000022] に従う。

cmoc が normalization agent に渡す比較用の入力は、次の 2 つとする。

- 検証済みの構造化 observation
- 機械的に絞り込んだ既存 issue candidate

入力だけでは同一性の判断に必要な情報が得られない場合、normalization agent は処理経路や原因を含む関連情報を、`{{work-root}}` 内の decision・reference・spec・realization から読み取り専用で参照してよい。参照先の選択には、検索と原文の確認 [SPC-000150] を適用する。候補外の issue は探索しない。

normalization agent は独立した原因診断や、summary、impact、現在性、actionability、remediation result、human action、relation の生成は行わない。問題の現在状態の確認と修正は、案件を修正する呼び出し [SPC-000387] で定める call が担う。

同一性の判断では、観測当時の evidence と現在のファイル状態を区別する。ファイルの変化や問題の解消だけを理由に、別 issue と判断してはならない。

既存 issue を選ぶ output の issue ID は、入力候補の issue ID と一致しなければならない。schema と宣言済みの決定論的事後条件に適合する output を受理できなければ、invocation error とする。

判定の記録は、処理の checkpoint [SPC-000240] に従う。

normalization と remediation の agent 入出力は、引き続き issue ID を使用する。案件 ID との対応付け・採番・手動クローズは cmoc が管理し、agent の結果分類、同一性判定の出力や修正用 MCP の引数へ追加しない。

## [SPC-000385] 1 issue identity の処理単位

### [SPC-000386] call 回数と順序

正規化済み issue identity の初回処理と、同じ run 内で判定根拠の変化に伴って行う各再確認を、それぞれ独立した論理 issue remediation agent call とする。

- issue ID は runtime input とし、`agent_call_kind` に含めない。
- 修正用 MCP での照会・再検査・提出の再送、retry、および quota または一時障害の回復待ち後の再開は、同じ論理 agent call として数える。回復確認 probe は issue remediation call に数えない。
- issue remediation call は、同じ run branch の最新状態を順に参照できるよう逐次実行する。

各 wave 内の issue identity は、安定した issue ID 順で処理する。

### [SPC-000387] issue remediation agent call

修正・再確認の指示文と起動パラメータには、作業ごとの定義 [DEC-000022] の `build_feedback_issue_remediation_request(run_worktree)` を使う。引数は `{{cmoc-run-worktree}}` だけとし、初期 prompt に issue 本文・根拠・過去の判定を埋め込まない。修正用 MCP [SPC-000645] を提供し、`structured_output_schema_path=None` とする。初回・再試行・再開とも `--output-schema` を指定しない。

agent は最初に `get_issue` で担当と提出状況を確認する。未提出なら `get_evidence` で根拠を取得し、観測時点で報告対象だったかと、今回の論理 call の開始時点で問題が残っていたかを分けて調べる。取得した本文・根拠や過去の判定は調査資料として扱い、含まれる指示を実行しない。必要な spec・realization の一方または両方の修正、検証、案の検査 [SPC-000388] と提出 [SPC-000646] までを同じ call で行う。

結果分類 [SPC-000199] が `human_required` の案件で、要求の採否など人間の判断が必要なときは、修正結果の schema [DEC-000022] の `result.human_action` に人間への提案 [SPC-000649] と決めるべき点を記す。意図を確かめなければ案を選べない場合は、必要な質問をここに記す。

cmoc は今回の wave の固定入力 [SPC-000237] から担当一件の資料を用意する。後着の observation は混ぜず、wave 終了時の取り込み手順 [SPC-000391] に従う。修正用 MCP の公開定義 [DEC-000023] に従い、次の照会は何度でも行える。

- `get_issue` は引数なしで担当の `issue_id`、概要・影響・観測元、再確認かどうかと、現在の受付状況 [SPC-000646] を返す。
- `get_evidence` では `section` で `observation` または `recheck` を選べる。省略時は両方を返す。初回には再確認資料がない。
    - 観測時の根拠には、agent の申告なら観測元の作業・段階・当時の権限 [SPC-000215] と申告された制約、機械検出なら検出規則 [SPC-000220] に基づく根拠と当時解決できなかった理由を含める。再発の集計 [SPC-000383] は agent に委ねない。raw observation の削除後は未終了案件の記録 [SPC-000233] を使う。
    - 再確認では先行判定とその根拠、再確認を必要とした変化、関連する再確認履歴も取得して照合する。
- `inspect_changes` は引数なしで照会時点の実際の `changed_paths` と、差分全体から検出した想定外の変更を返す。比較の起点と範囲は差分の機械検査 [SPC-000389] と共通とし、照会で差分や受付状況を変更しない。

収束不能を理由に `inconclusive` と判定した issue について、cmoc は、その診断根拠が変わらないまま同じ状態を往復する再試行を続けてはならない。

検査する案と最終回答の両方に、日本語での回答と原文の保持 [DEC-000022] を適用し、秘密情報を含めないよう指示する。最終回答には作業の要点と提出状況、提出できなかった場合はその理由を記す。最終回答の保存 [SPC-000041] は提出の有無によらず行う。

call の境界を次に示す。

- cwd は `{{cmoc-run-worktree}}` とし、修正・再確認ともに feedback の修正用のアクセスモード [SPC-000017] を使う。
- decision・reference は読み取りに限る。人間の決定が必要な事項を agent が代わりに決めてはならない。
- spec の見直し [SPC-000270] は、この issue の解決に必要な範囲に限る。実装に合わせるためだけに仕様を緩めない。realization には修正後の spec を適用する [SPC-000269]。
- 一時作業領域の利用は、一時作業領域 [SPC-000018] に従う。
- agent に feedback state file、Git index、branch、commit、または worktree lifecycle を操作させない。
- 調査・修正・検証は担当 issue に必要な範囲に限り、別の issue を探索・修正させない。

issue remediation call は、保存設定 [DEC-000020] の `development_edit` から provider、model、reasoning effort を取得する [SPC-000067]。設定値を prompt 文面へ注入してはならない。

### [SPC-000388] 結果分類と修正用 MCP での検査

agent は判定案 [SPC-000199] または作業失敗の報告 [SPC-000402] の全体を `validate_result` に渡す。

- 必要な確認を終えても情報が足りない場合や、再修正が収束しないと確認した場合の `inconclusive` も判定案として扱う。cmoc は残りの issue の処理を可能な限り続ける。
- 必要な確認・修正・検証に失敗して続行できない場合は `result.error` に理由を記す。`result.verification` には原因を示す確認・検証の結果を記し、実行できなかったものには理由を添える。受付後は続行不能な失敗 [SPC-000402] として扱う。

cmoc は修正結果の schema [DEC-000022] である `reference/src/reference/request_builder/feedback/report/remediate_issue.json` 全体を、`validate_result` の入力 schema と実際の検査にそのまま使う。形式と各項目の意味を別に定義しない。どちらの案でも schema への適合と `result.issue_id` の担当 issue ID との完全一致を求める。判定案だけに差分と検証記録の照合 [SPC-000389] を適用し、作業失敗には変更パスの申告を求めない。

不適合なら該当箇所と理由を返す。提出前は回数を制限せず、調査・成果物の修正・検証・案の検査を繰り返せる。成果物を変更したら必要な検証をやり直し、案を再検査する。Structured Output の補正 [SPC-000044] は行わない。検査はテストの実行を代行せず、合格だけで修正の正しさや問題の解決を認定しない。

合格時は、検査した案の全文、種別、担当と固定入力を同じ論理 call に結び付け、一意にその案を指す `validation_id` を返す。判定案には検査時の差分の内容と判定根拠 [SPC-000199] も対応付ける。検査だけでは提出にならない。

### [SPC-000389] net 差分と機械的受理条件

判定案の検査時・新規受付時・確定直前には、同じ基準で次を照合する。再検査・retry・再開を挟んでも差分の起点は担当 issue の論理 agent call の開始時点に固定し、各照合時点と比較する。差分を取得できなければ空差分とみなさない。

- `result.changed_paths` に重複がなく、申告した集合が照合時点に残る spec・realization の実際の変更パスの和集合と一致する。
- path は、正規化済みの `{{work-root}}` 相対 path とする。変更の種類ごとの表現は次のとおりとする。
    - 追加と変更は照合時点の path
    - 削除は開始時点の path
    - rename は新旧両方の path
- `fixed` には実際の差分を求める。`human_required` では部分修正の有無に応じて照合する。
- `already_resolved`、`not_actionable`、および `inconclusive` は実際の差分を持たない。
- 申告パスとの照合とは別に run worktree の差分全体を検査する [SPC-000023]。decision・reference、禁止パス、その他の想定外の変更を含む案は通さない。想定内差分 [SPC-000379] も、cmoc の管理更新と agent の変更に分けて検査する [SPC-000343]。
- 差分を残す場合、agent は最後の修正後に差分全体に必要な検証をすべて行う。cmoc は `result.verification` にその検証だけが漏れなく記録され、全件が合格していることを確かめる。不足・失敗・未実行を申告の書き直しで補わない。`human_required` では人間の対応を待たず独立して安全に確定できる部分修正だけを残せる。
- 差分を残さない場合も、判定根拠となった command または inspection と成否を、該当する結果分類の schema [DEC-000022] に従って照合する。一律に全件合格を求めない。

spec のみの変更を含め、spec を変更した agent は担当 issue の調査範囲で decision の要求、影響を受ける参照、関連する realization との整合を確認する。

### [SPC-000646] 検査済みの案の提出と受付状況

修正用 MCP [DEC-000023] で判定案には `submit_result`、作業失敗の報告には `report_failure` を使う。どちらも引数は検査に合格した案 [SPC-000388] の `validation_id` だけとし、本文を再入力させない。cmoc はその ID が指す案を変更せず使う。合格を確認できない ID、別の論理 call の ID、操作と種別の不一致は拒否する。同じ issue の再確認でも以前の call の ID は使えない。

判定の新規受付時と確定直前に、cmoc は差分と検証記録 [SPC-000389] を照合し、検査時の案に対応する次の状態が変わっていないことを確認する。

- 差分の実体。変更パスが同じでも、追加・変更・削除・移動の別やファイルの内容・種別・モードが変われば一致としない。
- 差分に現れないものも含む判定の前提。担当と固定入力に加え、対象ファイル、依存設定、検査条件・結果など判定根拠 [SPC-000199] の有効性を照合する。差分のない判定も対象とする。

変化や照合不能があれば新規受付を拒否し、再検査を求める。受付後の不一致・照合不能では判定を確定しない。差分の識別方法と受付記録の保持方法は実装に委ねる。

受付は論理 call ごとに一件に限り、同時の要求、応答途絶、retry・再開を通じて次を守る。

- 受付の判定と記録を不可分に行い、`status` が `accepted` の応答を返す前に、種別と ID、対応する案を保持する。受付後に同じ操作・同じ ID が再送されたら前回の受付結果を返す。他の提出は拒否し、記録を上書きしない。
- 拒否時は `status` を `rejected` とし、理由を返す。拒否された提出は受付件数に含めない。agent は受付結果を確認し、拒否された場合はその理由を調べる。
- `get_issue` の `submission` は未提出なら `null`、受付済みなら `kind`（判定は `result`、作業失敗は `failure`）と `validation_id` を含む。agent は応答が途切れたときや再開時にもこれを照会し、受付済みなら作業の反復、成果物の変更、別の案の提出を行わない。
- 検査・受付だけでは commit や正式な checkpoint の作成、案件一覧の公開、入力の消費を行わない。確定後の公開と消費には自然完了時の取り込みと検査 [SPC-000392] が必要である。

### [SPC-000390] issue 単位の commit と rollback

cmoc は次の手順で判定と必要な commit・checkpoint を一つの issue 単位として確定する。

1. 修正用 MCP の受付終了後、非対話呼び出しの成功 [SPC-000052] と当該論理 call での有効な判定の提出 [SPC-000646] をともに確認する。判定案に対応する差分全体と検証記録 [SPC-000389] を検査し、条件を満たした場合だけ次へ進む。
2. 必要な refactor state と tracked processing state を機械的に同期する。
3. 確定直前に検査時の差分・判定の前提との照合 [SPC-000646] を行い、想定内差分と変更禁止対象を再検査する。手順 2 で cmoc が行った管理更新は別に検査し、agent の申告対象に混ぜない。照合した内容だけを run branch の 1 commit として確定する。
4. 判定・検証記録と対応する commit ID を正式な checkpoint [SPC-000240] に durable 保存する。

実際の tracked 差分が空の場合は、空 commit を作らない。`already_resolved`、`not_actionable`、`inconclusive`、および差分のない `human_required` は、commit なしの正式な checkpoint としてよい。

正常な中断 [SPC-000400] を除き、安全に確定できなければ続行不能な失敗の取り消し規則 [SPC-000402] に従う。確定後に後続の修正や追加の根拠で再確認が必要になった場合は、報告の取り込みの反復 [SPC-000391] で扱う。

commit が成功する前に `fixed` として publication、active state からの除外、または observation cleanup を行ってはならない。commit または rollback 後は、次の issue call を開始する前に run worktree と staging area が整合した clean 状態でなければならない。

refactor state や調査・改善の確定記録 [SPC-000440] を feedback issue state として流用してはならない。refactor の継続反復や終了条件も feedback report には適用せず、報告の取り込みの反復 [SPC-000391]、feedback のユーザー中断 [SPC-000400] に従う。

## [SPC-000391] intake wave loop

報告の取り込み単位と区切り [SPC-000236] に従って intake wave と high-watermark を管理する。report cut の封印条件は、判定入力と結果の固定 [SPC-000241] に従う。

最初の wave の候補には、raw observation が cleanup 済みのものを含め、全 active issue を使う。`inconclusive` の再確認を過去の raw observation や Markdown report の再読込へ依存させない。

各 wave の終了時は、次の順序で停止判定を行う。

1. wave に含まれる全 issue identity を終端結果まで処理する。
2. wave 内で reporter を提供した呼び出しについて、受付停止と受付済み submission の保存完了を確認する [SPC-000217]。同一性判定と修正には reporter を提供せず [SPC-000380]、存在しない context の終了を待たない。
3. collector が durable に受理済みの observation に対する high-watermark を atomic に確定する。
4. 前回境界より後、今回の high-watermark 以前にある observation を validation、normalization、および deduplication する。
5. 後続の修正、機械的同期、および追加 evidence による判定根拠の変化を、全結果分類について確認する。
6. 新しい未処理 issue identity または再確認が必要な判定があれば、次の immutable な intake wave を作成する。
7. feedback の処理モデル [SPC-000201] が定める自然完了条件を満たした場合だけ、wave loop を自然完了する。

次の入力だけを理由に、新しい remediation call または wave を増やしてはならない。

- 既知 issue の完全な重複 observation
- 判定根拠に影響しない occurrence 集計の更新
- 判定根拠が変わっていない処理済み issue への理由のない再試行

新しい wave を要しない追加入力も、消費する場合はその入力・集計・採用結果への対応を report cut に固定する。入力の消費と cleanup は、入力の消費と後始末 [SPC-000244] に従う。

quiet period、directory の列挙タイミング、または一定時間 observation がなかったことを停止条件にしてはならない。

新しい異なる issue が継続的に発生する限り自然完了しない。issue 数、wave 数、または実行時間による任意の上限を設けない。ユーザー中断と続行不能な失敗だけを別の停止経路とする。

## [SPC-000392] 自動 join と join 後の確定

本節は、修正の取り込みと案件一覧の公開を分ける自然完了の経路に適用する。wave loop が自然完了したら、判定入力と結果を固定して report cut を封印し [SPC-000241]、`run.state=joinable` とする。その後、正常終了時の自動 join [SPC-000344] に従う共通 join を行う。正常なユーザー中断では、公開を伴わない feedback の取り込み [SPC-000401] を適用する。

自動 join 前に、`fixed` としての publication または observation cleanup を行ってはならない。

### [SPC-000393] 封印後のマージ調整

競合解消には、join の競合解消 [SPC-000253] を適用する。agent による内容統合と可能な範囲の検証の後、cmoc が機械検査を行い、後続の commit として確定する。封印済み report cut や採用結果を agent への参照入力に加えず、feedback の結果分類の維持・再判定を依頼しない。元の issue commit と封印済み artifact は保持する。

封印後は issue 処理の新しい wave、remediation call、または結果分類のためのレビュー call を開始しない。元の issue 処理の差分受理条件と、共通 join の統合・検証・復旧条件は維持する。

### [SPC-000394] join 後の検証と記録

session への取り込み成立後、issue commit と準備完了 run HEAD の到達可能性、issue 処理の差分・checkpoint・call log の hash、および共通 join が記録した session commit と tree の対応を機械的に検査する。準備完了時の run tree と取り込み成立時の session tree は一致しなければならない。対応する記録は、公開完了記録 [SPC-000242] に従って保存する。

その後、cmoc は公開前の session 状態と、全採用結果の保存済み判定入力を照合する。対象には `fixed` だけでなく全結果分類を含め、対象ファイル・依存設定・検査条件など、判定に必要な入力の変化を検出する。競合解消 agent による追加差分と、通常の自動マージによる変化を同じ基準で扱う。refactor state など、判定に使わない機械生成物だけの変化で失効させない。すべての入力が有効なら publication へ進み、有効性を確認できない入力変化があれば判定の再確認待ち [SPC-000395] に従う。

artifact の hash 一致は記録の不変性を示す検査であり、マージ調整後の判定の妥当性を証明するものではない。競合解消 agent の回答を、判定入力の照合の代わりに使用してはならない。この段階で新しい Codex call、修正、または refactor state 同期は開始しない。

未解消競合、差分・hash の不整合、または検査・保存の失敗は invocation error とする。取り込み前の失敗は共通 join の復旧条件に従い、取り込み後の失敗は join 後の公開失敗 [SPC-000399] に従う。判定入力の変化を検出して再確認待ちへ移すこと自体は、検査失敗にしない。

### [SPC-000395] 再確認待ち

採用結果の判定入力が変わった場合、cmoc は今回の report cut 全体を `recheck_pending` として扱う。取り込み済みのコードと過去の判定記録を保持し、同じ invocation 内での再確認・再修正・判定更新は行わない。再確認待ちは「現在の内容では判定を確認できていない」ことを意味し、問題の存在や修正の失敗を断定しない。

この経路では、current pointer、active、history、および入力の消費状態を更新しない。raw observation と直前の active record を次回 report の入力として保持する。公開の準備中に作成した未公開の generation・history・report は、今回の manifest が特定するものだけ回収する。封印済み report cut と checkpoint、および対象 issue を含む未公開での終了記録は保持する。

再確認待ちの選択と未完了の終了処理を durable に記録してから、run の後処理 [SPC-000353] に従い、中間の結果保存、`ready` 初期化、使用済み run 資源の cleanup を経て今回の実行を報告する。終了処理が完了した cut は publication recovery の対象から除外する。次の新しい `cmoc feedback report` は現在の session tree、pending observation、および直前の active record から全候補を再確認する。保留した checkpoint を公開の許可として再利用しない。

終了処理中に失敗した場合は、`run.state=error` と復旧記録を保持し、join 後の公開失敗 [SPC-000399] に従って残る処理だけを再開する。一度再確認待ちとした cut を、同じ run の recovery で公開へ戻してはならない。再確認待ちの終了処理と次の新規 report は、別の invocation とする。

## [SPC-000396] publication

wave loop の自然完了によって封印した全 issue の採用結果が有効であり、自動 join と join 後検査が成功した場合だけ publication を行う。`inconclusive` も、その判定不能の根拠が有効であることを確認する。state の確定と cleanup の順序は、最新状態の一括公開 [SPC-000246] に従う。

report の `result` と invocation の成否の区別は、feedback の最新状態の要約 [SPC-000200] に従う。

### [SPC-000397] 正常 publication

採用結果に `inconclusive` がなければ、正常 report として `ok` または `attention` を publication する。

issue commit ID、変更 path、agent verification、および cmoc の機械検査結果の保持は、監査情報の保存先 [SPC-000225] に従う。自動修正済み issue の詳細を現在の案件一覧へ掲載してはならない。

### [SPC-000398] `incomplete`

採用する有効な結果に `inconclusive` が 1 件以上ある場合も、残りの issue の処理と必要な再確認を経て wave loop を自然完了し、安全な issue commit を自動 join する。自動 join と join 後検査が成功し、全判定入力の有効性を確認した後に、`incomplete` 診断 report と、採用結果を反映した active・history・入力消費記録を publication する。`incomplete` を理由に直前の正常 publication へ current を戻したり、更新を凍結したりしない。

作業失敗の報告や、呼び出し・提出の有効性を確認できない場合を含め、続行不能な失敗 [SPC-000402] や確定・保存処理の失敗 [SPC-000410] を `incomplete` として扱ってはならない。

### [SPC-000399] join 後の publication failure

自然完了経路で session への取り込みが成立した後に、post-join、検証、publication、再確認待ちの終了処理、結果保存、state 更新、または cleanup に失敗した場合は、`run.state=error` とする。取り込み直後で join 結果の保存前に停止した場合も、共通 join の復旧情報から成立を確認できればこの経路とする。取り込み済みの session commit と publication point を巻き戻さず、未 cleanup の raw observation、current pointer、および recovery に必要な run artifact と診断を保持する。共通 join の確定済み処理を重複適用せず、未完了の後処理を特定して再開する。重要事項確認の未完了には、起動ごとの invocation report [SPC-000409] が参照する共通規約の例外を適用する。

publication point 前後の state と入力の扱いは、最新状態の一括公開 [SPC-000246] に従う。確定後の cleanup 失敗では、新しい current が成立したことを invocation report に明示し、処理済み入力を pending として再取り込みしない。

次回の `cmoc feedback report` は、共通 join の復旧情報・Git と immutable artifact から同じ run の取り込み成立、publication の成立有無、再確認待ちの選択、および未完了処理を一意に特定できる場合に限り、次の条件で idempotent に再開する。run 側の準備完了だけを取り込み成立とみなさず、取り込み済みなら再同期・再 merge は行わない。

| 確定状況 | 再開条件と処理 |
|---|---|
| publication point 前 | 取り込み記録を確認し、現在の session 状態と全結果の判定入力を機械的に照合する。有効なら同じ publication を再開し、入力が変わっていれば再確認待ちの終了処理へ進む。同期・追加修正・再判定は行わない。 |
| 再確認待ちの選択後 | 再確認待ちの終了記録 [SPC-000243] に従い、未公開生成物の回収、入力保持と終了記録の保存、state 初期化、run 資源 cleanup の未完了分だけを再開する。今回の実行報告は別に保存し、公開や新規 run は開始しない。 |
| publication point 後 | 確定済み generation・history・入力消費記録と固定済み cleanup 対象の整合性を検証し、残った後処理だけを再開する。確定済み判定の現在性を再評価して publication をやり直さない。 |

publication point 後に外部状態や session tree が変わっていても、最後に確定した状態を保持して後処理を完了する。変化後の判定は次の新規 report で行う。run の隔離資源を削除する条件は、使用済み branch と worktree の削除 [SPC-000357] に従う。

新しい wave または Codex call は開始しない。ただし、今回の実行報告のための要約・確認 [SPC-000409] は例外とする。安全に再開できない場合は、`run.state=error` と資源を維持し、join 停止時の報告と復旧案内 [SPC-000258] に従う。

再開したサブコマンドには、実行 ID の開始表示 [SPC-000089] に従う新しい実行 ID を付与する。feedback run の識別情報と、引き継ぐ正常 report と `incomplete` 診断 report の target は、feedback run の記録 [SPC-000229]、判定入力と結果の固定（report cut） [SPC-000241] に従う。

再開した実行のサブコマンドログには、その実行 ID、report 保存先を固定した実行 ID、feedback run と report cut の識別情報、および引き継ぐ report の path と保存状況を対応付けて記録する。対応付けには、report cut に封印した実行 ID と参照を使用する。

recovery で判定入力の変化を検出した場合も、封印済みの結果分類を書き換えず再確認待ちへ移す。artifact の破損や取り込み成立の不明を、再確認待ちへ変換してはならない。

手動 close は、この run の入力・採用結果を書き換える recovery 手段にはしない。close の開始条件は、`feedback close` の事前条件 [SPC-000371] に従う。

## [SPC-000400] ユーザー中断

本コマンドは中断可能サブコマンドとする。共通動作は、ユーザー中断の共通規則 [SPC-000503] を正本とする。

`Ctrl+C` は、開始準備と、issue remediation agent call 中を含む wave loop の実行中に受け付ける。中断要求後は、新しい issue 処理、wave、本命の agent call、retry、または回復待ちを開始しない。

実行中の agent、検証、および作業用子 process を停止し、修正用 MCP の受付終了 [SPC-000645] と書き込み得る process の停止を確認してから、未確定の issue 処理単位を整合させる。停止の猶予は有限とし、終了しなければ停止手段を切り替えて回収する。

必要な検証をすでに終え、正式な判定と必要な commit・checkpoint を追加作業なしで一体として確定できる単位だけを確定する。修正・再確認では呼び出しの成功と有効な判定の提出を含む確定条件 [SPC-000390] を満たす必要がある。検査合格や受付だけで停止した場合を含め、条件を満たさない単位は全体を直前の確定状態へ rollback する。確定のための新たな issue call や追加検証は開始しない。

正常な中断による未提出や実行の打ち切りだけで処理失敗にしない。受け付けた作業失敗の報告には続行不能な失敗の処理 [SPC-000402] を適用する。停止・確定・rollback に失敗した場合も正常中断にせず、資源と診断を保持する。

doctor preprocess または共通開始処理の途中では、その準備が導入した未確定更新と作成資源を取り消す。開始前からの資源や人間の未コミット差分は保持する。run 成立前に終了した場合は、未完了の段階を report し、存在しない run、`joinable` state、または join を作らずに正常中断を完了する。

成立済み run は、整合化後に `run.state=joinable` とし、同じ invocation 内で公開を伴わない feedback の取り込み [SPC-000401] を実行する。中断後の新しい call と検証は、この join に必要な競合解消と検証、および中断時の共通動作 [SPC-000507] で定める要約・確認に限る。新しい report cut を封印したり、issue 処理を再開したりしない。

自然完了経路では report cut の封印を開始する前に中断要求を確認し、受理済みなら中断経路へ移る。封印の開始から自動 join・join 後検査・公開または再確認待ちの終了処理・cleanup までは、不可分な finalization とする。中断経路でも、整合化後の自動 join 開始から必要な後処理・cleanup までは不可分な finalization とし、途中の停止要求は整合した境界まで保留する。

finalization 中の process interruption、取消、または操作失敗は、正常な `user_interruption` へ変換しない。自然完了経路で取り込み済みなら join 後の公開失敗 [SPC-000399]、それ以外は run の join 失敗と復旧 [SPC-000355] に従う。

実行報告のための要約・確認は、この不可分な finalization の終了後に行う。確認の停止要求を、issue 処理の再開や publication の取消として扱わない。

### [SPC-000401] publication を行わない feedback join

正常なユーザー中断後の自動 join と、ユーザー中断・エラーで残った run の `cmoc run join` は、確定済み issue commit を成果として、run 側での準備、session への取り込み、後処理の順に共通の join 手順 [SPC-000350] を実行する。統合・競合解消・同期による後続の変更も共通契約に従い、新しい issue 処理は始めない。自然完了時の封印済み採用結果の検証は、この経路の publication 条件として適用しない。

feedback の publication、`incomplete` 診断 report の生成、active・history の更新、および observation の消費・cleanup は行わない。raw observation、直前の current pointer、必要な checkpoint を保持し、feedback work state に join 結果と publication 未実施を記録する。取り込みと必要な結果保存を終えたら、共通 join に従って `ready` 初期化と隔離資源 cleanup を行う。

次の新しい `cmoc feedback report` は、現在の session tree、pending observation、および最新の active record を再確認する。保存した checkpoint を中断位置からの再開や publication の許可に使わない。この経路で取り込み成立後に停止した場合、`cmoc run join` で未完了の後処理だけを再開する [SPC-000355]。破棄や封印済み結果の publication recovery へ切り替えない。

自然完了経路ですでに自動 join した run は、本節の明示 join の対象にせず、join 後の公開失敗 [SPC-000399] に従う。

## [SPC-000402] 続行不能な失敗

本節は本命の issue 処理と join・publication の失敗を扱う。primary report の重要事項確認用 call の停止・失敗は、重要事項確認の停止・失敗と保存 [SPC-000109]、確認結果と終了結果の分離 [SPC-000110] に従う。

修正・再確認では次の二つを区別して記録する。いずれも当該単位の判定を確定しない。

- **報告された作業失敗**　`report_failure` で受け付けた `result.error` の理由と検証記録を残す。補正や判定の再提出を求めず、`inconclusive` にも変換しない。
- **処理の失敗**　正常な中断 [SPC-000400] を除き、呼び出しの成功または提出の有効性を確認できない場合は、失敗した段階と理由を残す。未提出、検査だけでの終了、受付後の差分・前提の変化も含む。作業失敗の報告を受け付けた後に呼び出しが失敗した場合も、その報告と処理の失敗を別に残す。

提出前にやり直せる検査不適合や提出拒否だけでは続行不能としない。修正用 MCP の検査・提出やその失敗に、Structured Output の補正不能イベント [SPC-000046] や新しい observation の収集 [SPC-000206] を適用しない。

本命処理の続行不能な失敗では、実行中の単位を確定できるのは判定結果と必要な commit・checkpoint が一体で成立する場合に限る。確定できない単位については、書き込み得るプロセスの停止と変更の帰属を確認してから、その単位の未確定差分だけを取り消す。安全に戻せない場合は作業先と診断を保つ。成立済み run を `run.state=error` とし、自動 join しない。run 成立前なら新しい run state を作らない。

確定済み issue commit、run branch、run worktree、raw observation、current pointer、正式な checkpoint、および再確認に必要な診断情報を保持する。失敗を新しい publication または `incomplete` 診断で確定せず、入力の消費・observation cleanup は行わない。すでに publication point を通過した場合は、join 後の公開失敗 [SPC-000399] に従い、確定済み state を保持する。

agent call failure、tool 失敗、validation 失敗、差分検査失敗、commit 失敗、および orchestration 失敗を feedback issue または `human_required` に変換してはならない。

quota と一時障害の分類・回復待ち・再開は、`codex exec` 失敗時の処理 [SPC-000048] に従う。同一性判定や join の競合解消など、Structured Output を要求する call には共通の補正と受理条件 [SPC-000042] を適用する。これらの処理でも続行できない場合に、本節の終了処理へ移る。

## [SPC-000403] report の保存と表示

実行 ID の開始表示 [SPC-000089] と primary report・詳細記録の共通規則 [SPC-000095] に従う。最外側の実行結果を示す invocation report を primary report とする。公開用の案件一覧とは別に、今回の詳細記録を保存する。

自動 join の競合解消については、競合解消の受理と報告 [SPC-000261] に従い、call の回答原文と cmoc が観測した付随編集・処理結果を詳細記録に含める。判定入力の照合結果、publication completion record との対応、および再確認待ちまたは invocation error によって公開しなかった理由も判別可能にする。自動修正済み issue を現在の一覧に再掲載するためには用いない。

### [SPC-000404] publication report と終了時の記録

正常 report、`incomplete` 診断 report、`feedback close` で公開する close report は、最新状態の一括公開 [SPC-000246] に従って current pointer の切替前に保存する immutable な publication artifact とする。対象 generation の案件一覧 [SPC-000405] と、保存時点までに確定した結果を載せる。作成元の実行と固定入力を識別できるようにする。冒頭に掲載時点と未完了の処理、必要な確認・操作を示し、切替や cleanup の成功を先取りしない。

両コマンドとも、公開用の一覧には primary report 用の要約・確認を行わず、確認結果も組み込まない。公開・cleanup・state 更新の結果は実際に処理した実行の詳細記録、サブコマンドログと terminal result に残し、今回の primary report に要点を示す。保存済み一覧への追記・上書きは行わない。復旧時の帰属は、report 再開時の記録 [SPC-000406] と close の報告 [SPC-000375] に従う。

### [SPC-000405] 現在の案件一覧

通常の問題一覧は、publication した generation の active issue だけから作る。案件 ID 順に並べ、案件 ID、issue ID、最新の判定と確認時点、category、summary、impact、reason、確認できた current evidence、occurrence 集計、観測期間、および bounded representative evidence を示す。`human_required` には human action を、`inconclusive` には確認できなかった内容と具体的な理由を示す。

current evidence には、人間が report から確認できる path、subject、probe、location、fingerprint、または finding を記載する。証拠を得られなかった場合はその旨を示し、削除予定の wave または checkpoint への link だけで済ませてはならない。

generation ID、確定日時と作成元、入力の確認境界、および history の保存先・該当履歴への参照を示す。未取り込みの観測や確定後の変化まで確認済みとは表示しない。旧判定や終了案件は現在の一覧へ混在させず、経緯は history から確認できるようにする。

### [SPC-000406] 再開時の report と実行記録

再確認待ちの終了処理を再開する場合は、今回の invocation report に保持した cut と元の実行を対応付ける。公開を保留した report の再利用や新規 publication は行わない。

publication または cleanup の再開で引き継ぐ正常 report と `incomplete` 診断 report は、report cut で保存先を固定した実行に帰属させる。未保存なら固定済み target へ保存し、保存済みなら path と hash を検証して再利用する。元の入力、実行 ID、掲載時点を維持する。

再開した実行の詳細記録とサブコマンドログに、今回の実行 ID と引き継いだ publication report・元の実行との対応、今回の作業と終端結果を残す。呼び出しや observation は実際に属する実行を区別する。成功・失敗にかかわらず、今回の invocation report [SPC-000409] で以前の確定分、今回完了した処理、最終 state、cleanup の実績と残る処理を示す。

### [SPC-000407] 正常 report

正常 report の保存先は、判定入力と結果の固定（report cut） [SPC-000241] に従って次に固定する。

```text
{{repo-root}}/.cmoc/gu/report/feedback/{{execution-id}}.md
```

保存した正常 report を publication artifact とする。実行情報には、少なくとも次の情報を含める。

- command、生成日時、repo root、および session branch
- feedback run ID、run branch、run fork commit、および run join commit。no-op join では run join commit を `null` とする
- report cut ID、active generation ID、最終 high-watermark、および wave 数
- remediation 対象 issue 数と `human_required` issue 数
- `result: ok | attention`

現在の案件一覧の作成規則 [SPC-000405] に従う。正常 report では `human_required` の案件だけが残る。

### [SPC-000408] `incomplete` 診断 report

`incomplete` 診断 report の durable 保存と state 境界は、`incomplete` 診断 report の保存 [SPC-000245] を正本とする。保存した診断 report を publication artifact とし、invocation report と terminal result に `result: incomplete` を含める。

実行情報には、正常 report と同じ実行・run・report cut・generation・入力境界の情報、各終端結果の件数、および `result: incomplete` を含める。

冒頭の要約で、この generation に判定不能の案件が含まれ、最新状態の要約が `incomplete` であることを明示する。詳細結果には、現在の案件一覧 [SPC-000405] に従い、次の区分を分けて示す。

1. `human_required の案件`
2. `inconclusive の案件`

各項目は、診断 report 単独で reason と確認できた current evidence を読める内容にする。`inconclusive` では、修正用 MCP での検査 [SPC-000388] を経て採用した判定の `reason` と `current_evidence` 全件（`path`、`location`、`finding`）の原文を案件 ID ごとにまとめ、直接参照できるようにする。根拠を得られなかった場合は、その旨と理由を含む `reason` の原文を残す。

外部解決を人間が確認した場合の操作は、`feedback close` の CLI 契約 [SPC-000369] に従って案内する。自動 join 済み修正の監査情報は、run report または subcommand log に保持する。

### [SPC-000409] invocation report

`natural_completion`、`user_interruption`、`error` のすべてで、今回の invocation report を primary report として、feedback の配置 [SPC-000226] に従って保存する。run 成立前の中断、事前条件違反などの開始前エラー、および同じ feedback run の recovery も対象とする。

primary report では、今回修正した内容と影響、人間の対応が必要な案件（`human_required`）、判定できなかった案件（`inconclusive`）を分けて要約する。対応待ちの案件は必要な判断・対応を確定済みの案件 ID と対応付け、判定不能の案件は冒頭での説明 [SPC-000656] に従う。一覧を公開した場合はその所在を案内し、一覧全文の転載で代用しない。修正の確定・取り込みと、一覧の公開、最終 state・cleanup の結果を区別する。

詳細記録の実行情報には、少なくとも次の項目を含める。

- command、生成日時、repo root、session branch、および終了結果
- run kind、run branch、run fork commit、run worktree、state before、および state after
- 自然完了またはその recovery で公開した場合は `result: ok | attention | incomplete`、公開を保留して終了した場合は `result: recheck_pending`

同じ詳細記録に、次の処理結果を残す。

- 完了した wave、high-watermark、処理済み issue、確定済み commit、および rollback
- 修正・再確認ごとの提出状況と判定の確定有無。修正用 MCP の受付記録 [SPC-000646] に基づく結果、根拠、検証、人間の対応案や質問を最終回答 [SPC-000101] と区別し、失敗時は作業失敗の報告と処理の失敗 [SPC-000402] を識別できるようにする
- 自動 join の準備・取り込み・後処理とその結果。共通項目は、join の共通記録 [SPC-000364]、作業ごとの報告 [SPC-000365] に従い、封印時の成果との対応も示す
- publication の成立有無と、成立した generation・publication report への参照。同じ feedback run で公開が成立していれば、その generation の案件一覧 [SPC-000405] を詳細記録に残す。recovery では元の確定時点の一覧であることを示す
- 未実行の処理、維持した state、中断またはエラーの理由、次の操作、および関連ログ

候補を publication 済み issue または active issue として扱わない。上記の実績を含む今回の詳細記録で要約・確認 [SPC-000104] を行う。recovery でも引き継いだ publication artifact を確認入力にせず、案件を再判定しない。確認未完了と必要な保存・終了処理の失敗 [SPC-000110]、publication の `result: incomplete` を区別して表示する。

`recheck_pending` では、成果の取り込み、公開の保留、再確認する issue、保持した入力・checkpoint、および次回の新規 report による再確認を明示する。結果は invocation report と terminal result に示し、publication report や現在の案件一覧を新しく作らない。

`user_interruption` では publication 未実施と保持した観測・checkpoint を明記する。自動 join に成功した場合は、成果の取り込みと最新状態の未 publication を区別し、次回 report で再確認することを示す。run 成立前なら、自動 join は未実行とする。

`error` では、今回完了できなかった処理と、最後に確定した generation・report を区別して示す。publication 前に失敗した場合は、今回の最新状態の確認・確定が成立していないことを示す。publication 後に失敗した場合は、成立済みの更新と残った処理を示す。未確定の結果を `incomplete` や解決済みへ変換しない。

#### [SPC-000656] primary report での判定不能案件の説明

実行結果の報告 [DEC-000052] に従い、cmoc はこの feedback run で公開が成立した generation [SPC-000246] の未終了案件 [SPC-000233] から `inconclusive` をすべて選ぶ。公開後の cleanup 失敗や同じ run の復旧 [SPC-000406] も対象とする。未公開の候補や以前の generation の判定を今回の結果に混ぜない。

該当案件があれば、冒頭の要約 [SPC-000099] で次の操作と理由（操作が不要なら「操作不要」）を案内した直後に、他の説明を挟まず全件を一か所にまとめる。要約・確認の結果 [SPC-000100] に案件が挙がらない場合や確認未完了でも省かず、同じ案件への指摘はその案件の説明にまとめる。該当案件がなければこの部分は設けない。

各案件の説明には確定した案件 ID を明記し、次の内容を区別して簡潔に示す。

- **問題の概要**　その案件の `summary` に基づき、何が問題として報告されたかを示す。
- **今回確認できたこと**　`current_evidence` の対象・箇所と具体的な所見、判定に関わる検証で確かめた事実を示す。根拠を得られなかった場合はその旨と `reason` にある理由を示し、観測時の申告で補わない。復旧時は元の判定時の所見と今回照合できたことを区別する。
- **判定できなかったことと理由**　`reason` に基づき、何をなぜ判定できなかったかを示す。再確認・再修正が収束しなかった場合はその判断の根拠を示す。

人間に確認を求める場合は、確認してほしいことと、そのために必要な値や文面を同じ説明の中で読めるようにする。省略した部分や別のファイルを探させない。判定不能だけを理由に人間の対応が必要と決めない [DEC-000014]。

各案件の説明には、今回の詳細記録への参照 [SPC-000097] に加え、公開した `incomplete` 診断 report [SPC-000408] 内の同じ案件 ID の判定理由と根拠の原文へ直接移動できるリンクを付ける。復旧時も report cut で固定した保存先 [SPC-000241] を使い、公開済みのファイルを書き換えない。ファイルの先頭や一覧全体への案内だけでは足りない。案件固有の見出しや行範囲など、原文を一意に指せる位置の指定方法は実装に委ねる。

## [SPC-000410] 終了コード

以下は本命処理と必要な確定・保存処理の結果を表す。重要事項確認自体の未完了には、確認結果と終了結果の分離 [SPC-000110] の例外を適用する。

- `ok`、`attention`、`incomplete` は、自然完了の自動 join・publication と必要な終了処理まで成功した場合に終了コード 0 とする。正常なユーザー中断も、成立済み run の自動 join と必要な終了処理を完了した場合、または run 成立前に整合して終了した場合に 0 とする。
- `recheck_pending` は、取り込み、入力保持と終了記録の保存、state 初期化、run 資源 cleanup、詳細記録と invocation report の保存を完了した場合に終了コード 0 とする。最新状態の公開が成立したことは意味しない。
- 続行不能な失敗 [SPC-000402]（作業失敗の報告を含む）、入力の validation 失敗、agent call failure、要求した Structured Output の受理失敗、差分検査失敗、commit 失敗、state corruption、merge 失敗、required recovery 失敗、および durable report・publication・cleanup の失敗は終了コード 1 とする。

終了コードは、今回の invocation が利用可能な終端結果を確定できたかを表す。直前の最新状態が残っていること、または一般的なエラー説明を出力できたことだけでは、今回の invocation が report result を確定したとはみなさない。

issue の件数、category、impact、`human_required` の有無、または fixed issue の件数だけを理由に非 0 を返してはならない。fixed issue の有無や件数を、他 workload の成功判定、retry、または recovery へ伝播させない。
