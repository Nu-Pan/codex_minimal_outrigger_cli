# [SPC-000001] Codex CLI 共通呼び出し規約

## [SPC-000002] 適用範囲と正本の分担

cmoc からの Codex CLI 呼び出しは、原則として `codex exec` で行う。本書は、非対話の exec と対話型の TUI に共通する契約を、各節の対象条件に従って適用する。実行形式に固有の契約は次の文書を正本とする。

| 実行形式 | 正本と責務 |
|---|---|
| TUI | Codex TUI 呼び出し規約 [SPC-000073]。新規起動の二段階実行、対話 resume、および TUI process の管理。 |
| exec | `codex exec` 呼び出し規約 [SPC-000036]。非対話の入出力、Structured Output、成功・失敗判定、および回復。 |

## [SPC-000003] 呼び出し単位と ID

論理的な実行単位と個々の CLI 呼び出しを次のように区別する。

| 用語 | 実行単位 | cmoc が付与する識別情報 |
|---|---|---|
| agent call | 1 個の `AgentCallParameter` を入力とする論理的な実行。初回実行、Structured Output の補正、retry、および回復待ち後の再開を合わせて 1 回と数える。回復確認 probe は別の agent call とする。 | 呼び出し種別を表す安定した低カーディナリティの `agent_call_kind` と、一意な agent call ID |
| Codex call | 初回実行、補正、retry、回復待ち後の再開、および probe を含む個々の Codex CLI 呼び出し。 | 各 CLI 呼び出し、および TUI process ごとに一意な Codex call ID |

`AgentCallParameter` を構築する builder の関数名は、用途を中心とした `build_<用途>_request` とする。設定取得には、関数名との一致にかかわらず、作業ごとの builder [DEC-000022] が返す `agent_call_kind` を使う [SPC-000067]。

ログ・feedback の分類にも同じ `agent_call_kind` を使う。複数の builder が同じ種別を使う場合も、各実行は agent call ID で区別する。共有対象と設定取得の規則は、呼び出しごとの直接設定 [SPC-000067] に従う。

agent call ID と Codex call ID の書式と採番は、共通 ID の書式 [SPC-000249]、種類別のプレフィックス [SPC-000250]、採番と順序保証 [SPC-000251] に従う。cmoc は、論理 agent call の開始前に agent call ID を発行し、上表の同じ論理 call を通して保持する。Codex call ID は、個々の CLI 呼び出しまたは TUI process の開始前に発行する。

`{{execution-id}}` は、実行 ID の開始表示 [SPC-000089] を正本とする。`{{codex-call-id}}` は上表の Codex call ID を表す。

個別 agent call の責務と判断基準は、decision の要求と現行の spec に従う。AgentCallParameter builder は、作業ごとの委任 [DEC-000022] に従って、正確な prompt 文面と workload 固有の起動パラメータを構築する。ただし、model provider、Model、および Reasoning Effort は構築対象から除く。

`AgentCallParameter` の field 名、型、既定値、および初期 prompt と対話再開の排他条件は、呼び出しの共通部分 [DEC-000020] の `AgentCallParameter` と `TuiResumeTarget` に従う。

## [SPC-000004] Codex session ID

Codex session ID は、Codex が返す外部の識別子をそのまま使用する。cmoc の session ID、agent call ID、および Codex call ID とは区別する。

## [SPC-000005] agent call の path context

agent call の path context は、その call に設定する cwd を起点に決める。

| 識別子 | 意味 |
|---|---|
| `agent_call_cwd` | 子 agent call に設定する cwd |
| `work_root` | `agent_call_cwd` を含む最寄りの Git worktree root |
| `repo_root` | `work_root` が属する Git repository の main worktree root |

`AgentCallParameter.agent_call_cwd` は絶対パスを必須とする。相対パスは解決前に拒否し、cmoc process の cwd から補完しない。`work_root` と `repo_root` は、linked worktree、submodule、および separate git directory を含め、Git が保持する repository metadata から導出する。名前が `.git` であるだけの通常の file または directory を、Git repository metadata として扱ってはならない。

各 root の導出、placeholder の受け渡しと完全 prompt への組み込みは、作業先と呼び出しの共通部分 [DEC-000020] に従う。

cmoc 自身を開発するときも、文書 ID [DEC-000001] は対象 worktree の原文で解決する。起動中の cmoc の配置先や別の worktree にある同名ファイル・同じ ID で代用しない。commit 間の比較では各時点の原文 [SPC-000314] を使う。

### [SPC-000006] `{{work-root}}` に対する仮定

cmoc による操作対象 worktree である `{{work-root}}` は、次の要件を満たすものと仮定する。

- git で管理されている
- ファイルを四区分 [DEC-000030] で扱い、人間の要求は decision とその委任先 [DEC-000031] から読み取る。作業用の配置先 [SPC-000129] は空でもよい
- `{{work-root}}` 固有の作業のノウハウと、言語、framework、tool 固有の手順は、Codex CLI が参照可能な追跡対象の文書、設定、script、または skill として対象リポジトリが用意する。配置先は `.agents/skills` に限定しない

### [SPC-000007] cmoc process の cwd との関係

- cmoc process は、対象 Git repository のいずれかの worktree root をカレントディレクトリとして実行する
- cmoc process の cwd と `AgentCallParameter.agent_call_cwd` は、異なる値を許容する
- cmoc process の cwd が `{{repo-root}}` であっても、run 用 `AgentCallParameter.agent_call_cwd` は `{{run-root}}` とする

call-scoped path context の適用範囲を次に示す。

- 同じ agent call の cwd、file access、routing、file 分類、および path placeholder は、同一の call-scoped path context と整合させる
- cmoc process の cwd だけを根拠として、子 agent call の path context を決定してはならない
- call-scoped path context の構築に process-global な `chdir` を使用してはならない
- 並列 agent call は call-scoped path context を共有または変更してはならない

### [SPC-000008] non-goal

- `{{repo-root}}`、`{{run-root}}`、および `{{cmoc-run-worktree}}` の既存の意味や配置は変更しない
- 全 agent call で `{{work-root}} != {{repo-root}}` とすることは目的としない
- agent call のためだけに新しい root placeholder を追加しない

## [SPC-000009] 環境変数 `$CODEX_HOME`

cmoc 呼び出し時点で `$CODEX_HOME` が設定済みなら、その値をそのまま Codex CLI に渡す。未設定なら、`CODEX_HOME=${HOME}/.codex` 相当の絶対パスを設定して渡す。

## [SPC-000010] preflight validation

cmoc は Codex CLI 呼び出し前に、Codex CLI が実際に参照する `$CODEX_HOME` がディレクトリとして存在することを検証する。この preflight validation に失敗した場合は、cmoc の実行を即時失敗させる。model provider 固有の認証要件を cmoc が一律に検証してはならない。

ただし、primary report の重要事項確認用 call の開始不能には、重要事項確認の停止・失敗と保存 [SPC-000109]、確認結果と終了結果の分離 [SPC-000110] を適用する。上記の即時失敗を最外側の終了結果へ適用する際は、この例外に従う。

## [SPC-000011] Codex CLI 引数による設定上書き

cmoc は `AgentCallParameter`、`CmocConfig` などから決めた設定を、呼び出しごとに Codex CLI の argv で明示的に上書きする。これらの設定は `$CODEX_HOME/config.toml` や project config の値に依存しない。実行環境に委ねる設定と、非対話でのみ許される例外は、sandbox と承認設定 [SPC-000013] に従う。

- すべての Codex CLI 呼び出しで、専用引数 `--no-daemon` を必ず指定する
- cmoc は Codex CLI 呼び出しに `--profile` (`-p`) を指定してはならない
- cmoc は Codex CLI 呼び出しのために `$CODEX_HOME/{{name}}.config.toml` を生成してはならない
- 上書き対象に専用引数が存在する場合は専用引数を使う
- 専用引数が存在しない設定は、`--config` (`-c`) と `key=value` 形式の設定値を使って上書きする
    - `--config` は設定項目ごとに繰り返してよい
    - `key=value` は 1 個の argv 要素として渡す
    - `value` は Codex CLI が解釈する TOML 値とする
- Codex CLI 呼び出しにおける Windows toast 通知の effective configuration、`codex exec` と TUI の境界、および callback の検証条件は、Windows toast 通知 [SPC-000519] を正本とする

## [SPC-000653] Codex CLI の更新確認

Codex CLI の更新に気づけるようにするため [DEC-000145]、cmoc は対話・非対話とも、最外側のサブコマンドの開始時に自動で更新を確認する。確認は実行 ID [SPC-000089] ごとに一度とし、agent への依頼や回復確認 probe [SPC-000057] に組み込まない。自動補完プローブ [SPC-000000] では確認も通知も行わない。

今回 cmoc が使う Codex CLI の版と、その環境で利用できる公式配布版を、配布元が定める版の順序で比較する。配布版の方が新しければ、端末で更新を案内する [SPC-000654]。同じ版や古い版の場合、いずれかの版が不明な場合、比較できない場合は案内しない。

人間が Codex CLI を単独で起動せず、cmoc の対話だけ、または非対話だけを使い続けても、新しい配布情報を取得できるようにする。保存済みの配布情報を再利用する場合は有効期間を定め、未保存・期限切れなら自動で取得を試みる。取得方法と有効期間は実装に委ねる。

更新するかどうかと時期は人間が決める。cmoc は更新を実行・予約せず、選択や確認の入力を求めない。Codex CLI 自身の更新表示と重複させず、更新の問いかけで起動を止めない。制御が必要な場合は、利用する版で効果を確認した呼び出し単位の設定上書き [SPC-000011] を使い、保存済みの設定を変更しない。

版情報の取得と端末への書き込みにはそれぞれ短い上限時間を設ける。具体的な時間と処理方式は、本命処理の開始・続行、中断や終了を待たせない範囲で実装に委ねる。通信の失敗、無応答、不正な応答、表示の失敗などがあれば、確認・通知だけを打ち切る。これらを理由に作業の retry や回復待ちを始めず、TUI への移行・再開、作業結果、終了コード、成果物や state を変えない。

## [SPC-000012] ファイルアクセス制限

### [SPC-000013] Codex CLI の sandbox と承認設定

ユーザーやリポジトリの sandbox と承認設定の適用は Codex CLI に委ねる [DEC-000148]。cmoc はその設定ファイルを書き換えない。`AgentCallParameter` を使わない動作確認も含め、個々の Codex call [SPC-000003] に次の規則を適用する。

- **sandbox**　対話・非対話とも、有効・無効、mode、permission profile、一時作業領域 [SPC-000018] を含む書き込み先、ネットワークアクセスなどを上書きしない。`--sandbox` や `--dangerously-bypass-approvals-and-sandbox` は指定せず、`--config` での `sandbox_mode` や `sandbox_workspace_write.exclude_slash_tmp` の指定など、別の経路でも変更しない。
- **呼び出しの区別**　`codex exec` と `codex exec resume` は、`cmoc decision assist` と `cmoc tui` の初回 exec、出力補正、再試行、回復確認、復旧後の再開を含めて非対話とする。初回成功直後の自動移行と後日の `cmoc resume` で開く TUI は対話とし、非対話用の上書きを持ち込まない。
- **承認**　承認を求める条件（`approval_policy`）や承認者（`approvals_reviewer`）は原則として上書きしない。作業を成功させるために承認条件を緩めたり、自動審査を強制したりしない。
- **非対話の例外**　利用する版の CLI が承認のために人間の入力を待ち、終了できなくなると確認できた場合に限り、その呼び出しの引数による上書き [SPC-000011] を許す。対象は入力待ちを避けるのに必要な最小限の承認設定に限る。CLI が承認要求を却下するなど、人間の入力なしで終了できる場合は上書きしない。

cmoc は sandbox の有効性を検査・保証しない [DEC-000144]。設定内容、未設定、無効であること自体を理由に、起動の拒否、警告、設定の補正を行わない。

作業ごとの読み書きの上限 [DEC-000006] や調査範囲はプロンプトで伝える [DEC-000011]。アクセスモードに応じた指示の選択 [SPC-000020] と、cmoc が提供する MCP tool の利用条件 [SPC-000021] は引き続き cmoc が管理する。報告用 tool 固有の承認設定 [SPC-000032] もこれに含む。

実行環境の制限で作業を完了できなかった場合は、未完了の内容と理由を報告する。非対話サブコマンドでは実行結果の要約 [SPC-000099] に含める。対話では回答で伝え、対話へ移れない場合や異常終了時には TUI のエラー表示 [SPC-000122] に従う。

### [SPC-000014] command 単位の sandbox 外実行

実行環境で最初から sandbox が無効なら、通常のコマンド実行に sandbox 外実行の申請は不要である [DEC-000055]。

有効な sandbox の外での実行を申請する前に、agent はその作業で参照を許された範囲で根拠を確認する。適用される decision の要求に対象コマンドの sandbox 外実行が必須と明記されている場合に限り、対象コマンドと理由を明示して申請できる。reference を根拠にできるのは明示された委任の範囲 [DEC-000031] に限る。

この申請に基づいて sandbox 外で実行できるのは、承認されたコマンドとその子孫プロセスだけである。sandbox の有無や承認の結果にかかわらず、作業範囲、file access mode に応じた読み書きの制限 [SPC-000017]、個別の禁止事項を守る。

cmoc はこの申請のために呼び出し全体の設定 [SPC-000013] や `AgentCallParameter.file_access_mode` を変更しない。コマンド単位の sandbox 外実行のための Codex exec rule を生成せず、永続的な prefix allow rule に依存しない。

### [SPC-000015] model provider transport と Codex sandbox のネットワークアクセス

- Codex CLI と model provider の間の transport は、Codex agent が sandbox 内で実行する command のネットワークアクセスとは別のものとして扱う
- model provider の選択または provider-local 設定を理由に、Codex sandbox のネットワークアクセス設定を追加または変更してはならない
- agent が実行する command にネットワークアクセスが必要な場合は、model provider 設定とは独立して扱う

### [SPC-000016] 詳細なファイルアクセス制限

作業ごとに判断材料と権限を限定するため [DEC-000026]、詳細なファイルアクセス制限は、agent が直接行うファイルアクセスに適用する deny-list とする。共通制限または各 mode の追加制限で禁止されていない読み書きは許可する。個別 agent call の file access mode は作業別の読み書きの上限 [DEC-000006] に合わせ、AgentCallParameter builder が選択する。書き込みが許された区分でも、その作業の目的と範囲を越えて編集しない。

#### [SPC-000017] 共通制限と mode 別の追加制限

すべての mode に作業先の保護対象 [DEC-000010] と一時作業領域の制限 [SPC-000018] を適用する。削除や移動でも各パスで書き込みの可否を確認する [DEC-000006]。例えば実装だけを編集できる作業では、spec のファイルを realization に移すこともできない。

作業別の読み書きの上限 [DEC-000006] と `FileAccessMode` [DEC-000020] の対応を次に示す。作業ごとの builder [DEC-000022] が選んだ値を使い、設定の共有やサブコマンド名から権限を推測しない。

| 作業 | mode |
|---|---|
| apply の形式検証・修正 [DEC-000003] | `DECISION_WRITE` |
| assist の初回処理・対話・再開（依頼に応じた編集範囲 [SPC-000329]） | `DECISION_ASSIST` |
| `cmoc tui` の初回処理・対話・再開（区分をまたぐ調査・修正 [SPC-000501]） | `TUI_WRITE` |
| apply の spec 同期 | `SPEC_WRITE` |
| apply の realization 追従 | `REALIZATION_WRITE` |
| run・session の join での競合・不整合の解消（統合の判断基準 [SPC-000259]） | `JOIN_CONFLICT_RESOLUTION` |
| refactor、feedback の修正 | `SPEC_AND_REALIZATION_WRITE` |
| feedback の同一性判定、報告の重要事項確認、回復確認 | `READONLY` |

対話を再開するときも元の mode を維持する [DEC-000039]。制限の文面と例外には共通の構築処理 [SPC-000020] を使う。

#### [SPC-000018] 一時作業領域

file access policy は、読み取り専用の作業を含め、`/tmp` と `$TMPDIR` の一時作業への利用を許す。実行環境での書き込み可否は保証しない。作業先がその下にある場合も、保護対象と区分別の制限は維持する。

一時作業領域を、禁止・制限事項の迂回に使ってはならない。

#### [SPC-000019] 読み取りの範囲

agent が直接読む場合、`{{work-root}}` ツリー外であることだけを理由に読み取りを禁止しない。外部ログ、設定、ライブラリ、Git metadata も読める。対象リポジトリのファイルは、別の worktree や Git の履歴・差分を含め、取得経路を問わず参照先のツリー上での区分に従って読み取り可否を判定する [DEC-000006]。

共通制限と mode 別の制限 [SPC-000017] で読み取りを禁じたファイルは、判断材料に使う意図がなくても閲覧しない。外部の読み取りによって、workload 固有の閲覧・判断材料の制限、追従対象 revision、作業範囲や編集対象を変えない。MCP tool 自身の読み取りは、読み書きの責任分界 [SPC-000021] に従う。

#### [SPC-000020] prompt の構築と sandbox との関係

呼び出し引数とプロンプトの組み立て [DEC-000020] に従い、`AgentCallParameter.file_access_mode` でファイルアクセス制限 [SPC-000017] を選ぶ。未知の mode は起動前に拒否する。すべての mode で、直接アクセスの制限と例外 [DEC-000021] を構築する `reference/src/reference/prompt_builder/policy/file_access.py` の `build_file_access_policy` が返す共通制限、作業別の禁止・許容と例外を完全 prompt に組み込む。

- `TUI_WRITE` では区分別の禁止を追加せず、共通の禁止事項を守り、依頼の範囲で四区分すべてを読み書きできることを「許容」に明記する。保護対象や一時作業領域の制限を解除する例外にはしない。
- `READONLY` では四区分への書き込みを禁じ、一時作業領域の利用条件 [SPC-000018] を保つ。

例えば、apply の形式検証・修正から spec 同期へ進むと、プロンプトで示す読み書きの範囲が変わる。いずれの mode でも sandbox の設定は実行環境に委ね [SPC-000013]、パスごとの制限を permission profile や sandbox 設定に変換しない [SPC-000022]。

### [SPC-000021] 読み書きの責任分界

MCP tool によるファイルの読み取りと書き込みには、agent の file access policy を適用しない。agent による操作の代行に当たるかどうかは判定しない [DEC-000007]。

- cmoc が提供する MCP tool は、各段階で使用できる tool と、各 tool の利用条件・読み書きの範囲を cmoc が定めて管理する。
- ユーザーやプロジェクトが追加した第三者の MCP tool の読み書き先を cmoc は検査・制限しない。第三者の tool による制限の迂回の検査・防止は cmoc の責任範囲外とする。
- tool の利用によって agent が直接読み書きできる範囲を広げない。ほかの policy、各機能の利用条件、workload の目的と作業範囲は引き続き適用する。

Structured Output の受け取り側による保存・更新と、cmoc 自身のログ保存、report 保存などの管理処理にも agent の file access policy を適用しない。各機能が定める出力契約と受理条件に従う。Structured Output 自体がファイルを書き込むわけではない。

`{{work-root}}/.cmoc` は cmoc の管理領域とする。agent から必要な更新を依頼する場合は、各機能が提供する MCP を使用する。cmoc 自身の管理処理を MCP 経由へ変更する必要はない。

cmoc の管理データは `.cmoc/gt` または `.cmoc/gu` 配下に配置する。所有 root、保存先、Git 追跡・非追跡の責務、および保存記録と作業ファイルの用途・信頼性・lifecycle は、各機能の仕様に従う。アクセス区分を表す `ar`・`aw` の中間階層、それを含む旧配置への互換機構、および旧配置からの自動移行は設けない。

この責任分界を理由に、sandbox、permission profile、network access、または承認設定を拡張してはならない。必要性が確定していない MCP、汎用ファイル操作 MCP、または将来用の管理機構を追加しない。

### [SPC-000022] permission profile の不使用と動的生成禁止

- cmoc は、入力の種類や伝達経路を問わず、permission profile の生成（動的生成を含む）、更新、選択、Codex CLI への注入、および事前作成された permission profile への依存を行ってはならない
- decision の要求や現行の spec が特定の path に対するアクセス制限を求める場合も、その制限はプロンプトへ反映し、permission profile や path 単位の sandbox 設定へ変換してはならない
- agent-facing な分類文面で伝える Git ignore 判定は、分類結果 [SPC-000275] が定める境界だけを表す
- `git check-ignore` の判定結果はファイル分類や対象ファイルの選別に使える。判定結果を Codex CLI の sandbox や permission profile の構築には使わない [DEC-000111]

## [SPC-000023] agent call の差分検証

仕様にない検証の追加によって、正常な作業が停止することを防ぐ。

- cmoc が agent call の差分を機械的に検証するのは、各処理が明示的に求める条件に限る [DEC-000054]。
- 読み書きや作業範囲の指示だけを根拠とする違反判定・受理拒否・自動復旧と、そのための設定は設けない [DEC-000110]。編集 run の処理単位ごとの検査 [SPC-000343] は行う。

本節は、agent 自身が守るファイルアクセス制限を緩和せず、通常の実装修正やテスト実行一般を新たに禁止しない。

## [SPC-000024] Model provider、Model、Reasoning Effort

- agent call ごとの直接設定、値の意味、検証境界、および provider に対する cmoc の責務境界は、モデル提供元と呼び出し設定 [SPC-000065] を正本とする
- cmoc は各 agent call に使用する設定を、呼び出しごとの直接設定 [SPC-000067] が定める設定取得キーの選択規則と、回復確認時の設定の例外 [SPC-000069] に従って取得する
- `cmoc decision assist` と汎用 TUI での初回 exec と移行先 TUI の設定の共用は、TUI 起動での設定の確定 [SPC-000068] に従う
- 取得した model provider、Model、Reasoning Effort、および provider-local 設定は、初回、Structured Output の補正、retry、および回復待ち後の再開を含む同一 agent call 内の全 Codex call で変更せず使用する
- Codex CLI に対する Model と Reasoning Effort は、すべての呼び出しで次の argv により明示的に上書きする
    - Model: `--model`, `{{model-name}}`
    - Reasoning Effort: `--config`, `model_reasoning_effort="{{reasoning-effort}}"`
- model provider ID は、次と同じ形の argv により呼び出し単位で明示的に上書きする
    ```text
    --config 'model_provider={{provider ID の TOML value}}'
    ```
- 選択した provider の provider-local 設定は、各 key/value を次と同じ形の argv により呼び出し単位で明示的に上書きする
    ```text
    --config 'model_providers.{{provider ID の TOML key segment}}.{{provider-local key の TOML key segment}}={{provider-local setting の TOML value}}'
    ```
- model provider ID、provider-local key、および provider-local setting は、意味を変えず Codex CLI が解釈できる TOML key/value として符号化する
- 選択していない provider の設定を argv に渡してはならない
- 実経路統合テストで使用する `CmocConfig` の要件は、実経路統合テスト [SPC-000637] を正本とする
- cmoc は Model provider、Model、Reasoning Effort の設定情報を Codex CLI プロンプトに注入しない

## [SPC-000025] prompt の共通原則

cmoc は作業の段階と入力に合わせて初期プロンプトを組み立てる [DEC-000046]。呼び出しごとの指示と権限 [DEC-000049] は同じ作業先・対象・段階に対応させる。

指示文の要件 [DEC-000011] は、作業先、入力、各 policy を組み込んだ最終 prompt で確認する。受け手がその prompt だけで作業の目的・入力・範囲・権限・完了条件を理解できるようにする。例えば feedback の同一性判定 [SPC-000384] では、問題を報告したエージェントの申告と、受け手が今回判定する事項を区別できるようにする。

指示文に含める内容の制限 [SPC-000026] と、委任先で構築した prompt の受け渡し [SPC-000031] に従う。指示文の表現を整えるためにユーザーの入力や引用を書き換えない。

- エディタ入力では、人間向けの案内 [SPC-000281]、入力欄の説明 [DEC-000020]、確定した依頼本文 [SPC-000285] を区別する。handoff ガイド [SPC-000176] に従って作成された自由記述は、引き渡す本文 [SPC-000181] の各項目にそのまま収める。
- Structured Output の補正 [SPC-000044] では、再提出を求める指示と検証エラーに引用する値を区別する。

spec の見直しを許す指示 [SPC-000270] は、仕様の内容を編集できる作業にだけ含める。assist には参照の整合性を確認する指示 [DEC-000021] を含め、仕様の見直しを許す指示は含めない。realization を編集する作業では、エージェントが補った条件も含め現行の spec に従うことを伝える [SPC-000269]。

### [SPC-000026] prompt literal の役割と制限

prompt literal は、受信 agent がその agent call を実行するために必要な情報を伝える agent-facing な表現とする。含めてよい内容は、次の範囲に限定する。

- 呼び出し固有の背景・依頼・目標や作業範囲を伝える `objective` [SPC-000027] の内容と、作業に必要な入力
- runtime の path および対象
- 受信 agent が実行時に知る必要がある制約
- 作業に適用する要求や判断基準を、受信 agent が単独で理解できる形にした指示

prompt literal には cmoc 自身の仕様を定義する文を含めない。次の記述も含めない。

- 受信 agent の判断に不要な cmoc の内部仕様、内部 algorithm、状態遷移、または設計理由
- decision の要求や現行の spec に根拠のない制約や優先関係
- 正本を prompt literal 側へ移すことを目的とする詳細説明
- prompt literal を根拠に人間の決定や現行の spec を上書きする規定

### [SPC-000027] caller 固有の objective

作業ごとの指示 [DEC-000022] では、規定を読む前に依頼を理解できるよう、`objective` に次の 3 項目をこの順で必ず含める。

1. `context` で作業が必要になった背景や依頼を理解するための前提を伝える。
2. `task` で何を対象にどのような作業を依頼するかを示す。
3. `goal` で期待する成果や作業後に対象が満たすべき状態を示す。

肩書だけで責務を表さず、独立した role は設けない。設定・記録で使う呼び出し種別 [SPC-000003] とも区別する。

続けて、作業ごとに指定された項目だけを次の順に置く。省略した項目の見出しは出力しない。

- `scope` は判断の根拠となる原文、調査・比較の起点、依頼の範囲など、`task` だけでは特定できない条件を補う。アクセス権限は `file_access_mode` と file access policy で定め、`scope` で追加・変更しない。
- `completion criteria` は成果や検証結果から完了を判断できる作業固有の条件を示す。出力 schema の項目・受理条件を別に定義しない [SPC-000042]。
- `non-goals` は依頼に関連するが、今回は達成を求めない事項を示す。禁止事項は `scope` または該当する規定に記す。一般的な禁止事項は共通の指示 [DEC-000021] に従う。

共通の判断基準は該当する policy に置く。作業固有の判断基準・制約と schema 外の決定論的事後条件 [SPC-000042] は固定部分に置き、手順や順序の指定が必要な場合だけ、そこに手順の見出しを加える。`objective` から規定や実行時入力を参照するときも、同じ条件を独立に定義しない [SPC-000266]。組み立てと Markdown 表現は共通の定義 [DEC-000020] に従う。

### [SPC-000028] call 固有の実行時指示の優先関係

その呼び出しの目的・範囲・入力・権限は最終 prompt で指定する。資料や skill で作業範囲や判断基準を変えない [DEC-000053]。調査対象に含まれる別の作業用の指示は、その文言の確認や編集の対象として扱う。自分への指示と同じ文面でも、その記載を理由に実行しない。

インストール済みの skill は、適用される指示・要求・手順に反しない範囲で個々の作業の補助に使える。ワークフロー全体は skill に移さず [DEC-000147]、人間がサブコマンドで作業を選ぶ [SPC-000513]。agent が途中で停止しても、cmoc が実行記録から成否と取り込みの成立を確定し [SPC-000099]、確定済みの成果の保護と未反映分の引き継ぎ [DEC-000027] を skill の実行に依存させない。

その呼び出しの指示を cmoc 自身の仕様変更の根拠にしない。指示文と決定が食い違う場合は、委任の範囲 [SPC-000267] を確かめる。実行側で指示文を補ったり、生成結果に合わせて spec を変えたりしない。

### [SPC-000029] SDPolicy の例外

`SDPolicy.exception` は、同じ `SDPolicy` 内の「必須」「禁止」「許容」に優越する。他の policy、個別機能の利用条件、または workload 全体の制限を解除するものではない。

カテゴリの構造と表示は、構造化した文面の Markdown 表現 [DEC-000020] の `SDPolicy` と `render_sd_node_as_markdown` に従う。

### [SPC-000030] Git 差分の参照入力

初期 prompt の文字数を差分本文の大きさや変更 path 数に比例させないため、cmoc が Git 差分を agent の判断材料として自動付加する場合は、取得に必要な参照情報だけを渡す。差分本文や変更 path 一覧は渡さない。agent が取得した差分も会話の入力となるため、総トークン数の削減は保証しない。

- 比較する repository、比較範囲、対象条件は各作業で定め、agent はその指定に従って Git から必要な差分を取得する。apply の比較 [SPC-000314] や join の競合解消 [SPC-000262] では比較対象の commit を指定する。一般の調査先として特定の branch を一律に案内しない [DEC-000109]
- 取得失敗を正常に取得できた空差分として扱ってはならない。取得できない場合は個別 workload の既存の失敗処理に従い、独立した状態や追加の agent call を設けない
- cmoc 自身が行う差分検査、変更 path の検証、空差分判定、および commit・rollback の責務は廃止・緩和しない
- ユーザー自身が入力する文章に差分を含めることは禁止しない
- Git command の具体的な組み合わせ、差分を読む回数・分割方法、および表示形式は固定しない。新しい汎用の差分入力 schema、永続 state、差分保存ファイル、root placeholder の追加は目的としない

### [SPC-000031] prompt の構築と受け渡し

初期入力を伴う呼び出しでは、`AgentCallParameter.prompt` に完全 prompt 本文を設定する。cmoc は、builder が生成して確定した値を変更せず、初回 Codex call に渡す。realization implementation は、prompt 本文に独自の指示、注意書き、説明、整形、要約、補完、翻訳、補助文脈、モデル・reasoning effort 情報、その他の意味変更を加えてはならない。

作業ごとの builder [DEC-000022] は、共通の組み立てと Markdown 表現 [DEC-000020] に従い、`build_complete_prompt` で各部分を統合し、`render_sd_node_as_markdown` で Markdown に変換する。`include_*` の各引数は対応する規定の文面を独立に選択する。`enable_feedback_reporting` には feedback reporter の提供状態を渡す。

作業の基本規定には、共通の指示文の委任先 [DEC-000021] である `reference/src/reference/prompt_builder/policy/fundamental.py` の `build_fundamental_policy` を使う。資料や skill の扱い [SPC-000028] とコマンド単位の sandbox 外実行の申請条件 [SPC-000014] を、実行環境の設定にかかわらず組み込む。

「依頼の目的と手段の確認」を基礎規定に含めるかは `include_request_review_policy` で指定し、既定値は `False` とする。`decision assist` の相談・編集 [SPC-000329] と汎用 TUI [SPC-000501] の builder だけが、handoff ガイド用の雛形と初回 exec 用の完全 prompt [SPC-000281] の構築時に `True` を指定する。自動移行と後日の再開では、対話 resume の規則 [SPC-000078] に従い、初期 prompt を再送せずに同じ会話の規定を引き継ぐ。

各 root、作業固有の追加分 `additional_placeholders`、各規定のプレースホルダ定義は、共通の型 `PlaceholderMap` [DEC-000020] で受け渡す。同名の定義は置換値の文字列表現が一致する場合だけ統合し、異なれば起動前に止める。

作業先と入力を組み込んだ最終 prompt で、次の順序と参照先を確認する。

1. 先頭に依頼を示す `objective` [SPC-000027] があり、「この依頼に適用する規定」から、その依頼と直後の基礎規定 `fundamental_policy` の両方を参照できる。
2. 基礎規定の順序は、feedback の報告 [SPC-000210]、依頼の引き渡し [SPC-000033]、ファイルアクセス制限 [SPC-000020]、作業の基本規定、依頼の目的と手段の確認 [SPC-000649]、文書の探索・分類・読み方・参照形式 [SPC-000650] とする。ファイルアクセス制限と作業の基本規定は必ず含め、ほかは選択したものだけを置く。
3. 基礎規定の後には、参照整合性、spec、realization の各 policy のうち選択したものだけがこの順に並ぶ。
4. 規定の後には、指定があれば作業固有の固定部分 `static_sections`、実行時入力 `dynamic_sections` がこの順に続く。冒頭では依頼本文や比較対象などの変動する入力を参照で示し、固定部分に値を埋め込まない。
5. 統合したプレースホルダ定義は末尾にまとめる。

prompt の確定前後に行う処理は、次のように区別する。

- editor input handoff の本文生成と送信元情報の注入は、引き渡す本文の生成 [SPC-000181] に従い、受信側の editor input 確定前に完結させる。
- Codex CLI の実行形式に必要な保存、stdin 入力、末尾改行などの機械的処理は、プロンプトの意味内容を変更しない範囲に限って許可する。

プロンプト本文を argv に載せてはならない。argv に載せてよいのは、フラグ、モデル名、設定上書き値、Codex session ID、短い固定文字列、短いファイルパスのみとする。

### [SPC-000650] 文書の探索・分類・読み方・参照に関する指示

調査に必要な説明と成果物に求める書式を分けて、共通の文面 [DEC-000021] を選ぶ。`build_complete_prompt` [DEC-000020] は、次の 5 種類のうち選択したものだけを、この順に基礎規定の末尾に置く。

- **検索と原文の確認**（`include_routing_policy`）は、関連箇所の探し方と原文の確認方法 [SPC-000150] を伝える。
- **分類**（`include_cmoc_basic_instruction`）は、本文を読む前にファイル種別と作業先からの相対パスで四区分を判別するために使う。分類結果 [SPC-000275] は読み書きの許可を意味しない。
- **文書の読み方**（`include_document_reading_policy`）は、人間の要求とエージェントが補った仕様の区別 [SPC-000265]、委任の範囲 [SPC-000267]、見出し・ID・参照の読み方 [DEC-000001] を伝える。読めない原文や特定できない参照先を推測で補わず、確認した事実と判断できない点を分ける。
- **回答・成果物の参照形式**（`include_reference_policy`）は、出典の示し方と、ID を使えない場合や問題箇所を一意に示せない場合の報告用の例外を伝える。例外は同じ規定の書式に限る [SPC-000029]。
- **decision・spec に残す参照**（`include_document_reference_policy`）には報告時の例外を適用しない。表題中の参照にも本文と同じ形式を使い、見出しの ID もインラインコードやコードブロックの外に置く。

**参照整合性**（`include_reference_integrity_policy`）は参照形式とは独立に選び、基礎規定の後に置く。編集や変更への追従で影響を受ける参照について、作業ごとに調査を許された参照元に限って変更前後の意図と修正の可否を確認する。

作業ごとの builder [DEC-000022] が選んだ組み合わせを、初期 prompt で次のように確認する。○ はその共通規定を含み、― は含まないことを示す。規定の有無で依頼の範囲や編集権限 [DEC-000006] を変えない。

| 作業 | 検索と原文の確認 | 分類 | 文書の読み方 | 回答・成果物の参照形式 | decision・spec に残す参照 | 参照整合性 |
|---|---|---|---|---|---|---|
| apply の形式検証・修正 [DEC-000003] | ― | ○ | ― | ― | ― | ― |
| feedback の同一性判定 [SPC-000384] | ○ | ○ | ○ | ― | ― | ― |
| assist の相談・編集 [SPC-000329]、apply の spec 同期 [SPC-000315] | ○ | ○ | ○ | ○ | ○ | ○ |
| apply の realization 追従 [SPC-000315] | ○ | ○ | ○ | ○ | ― | ○ |
| refactor の調査・改善 [SPC-000429] | ○ | ○ | ○ | ○ | ○ | ○ |
| 汎用 TUI [SPC-000501]、両 join の競合解消 [SPC-000262]、feedback の修正・再確認 [SPC-000387] | ○ | ○ | ○ | ○ | ○ | ○ |
| primary report の重要事項確認 [SPC-000106]、回復確認 probe [SPC-000057] | ― | ― | ― | ― | ― | ― |

形式検証・修正では、GitHub Flavored Markdown の見出し一つを一項目とし、ID で決定を参照する前提を `context` で伝える。ID と関連する参照の修正には decision 固有の規定を使う。

## [SPC-000032] feedback reporter と collector context

- reporting の意味は agent による報告 [SPC-000207] に従う。agent 向け文面は feedback の判定基準と提出手順 [DEC-000021]、完全 prompt への配置はプロンプトの組み立て [DEC-000020] に従う
- `AgentCallParameter` [DEC-000020] は、reporter の提供を有効にするかを agent call 単位で保持する
- 完全 prompt の構築 [DEC-000020] には、作業ごとの builder [DEC-000022] が選んだ reporter の有効状態を渡す。有効な call にだけ報告規定を組み込む
- 提供を無効にする call は、案件処理中の追加報告の制限 [SPC-000380] と、重要事項を確認するエージェントの責務 [SPC-000106] に従う。対象外の builder は、reporter と報告規定をともに有効にする既定の契約を維持する
- 初回、Structured Output の補正、retry、および回復待ち後の再開を含む同一 agent call の全 Codex call で、この提供判断を維持する
- 提供が有効な場合、cmoc は Codex call の開始前に、報告の収集と転送 [SPC-000214] が定める call context と capability を登録し、call-scoped な local stdio MCP reporter/client を利用可能にする。無効な場合は、その call 用の reporter/client を起動せず、reporter context と capability を登録しない
- cmoc は call-scoped な Codex CLI の argv override により提供判断を反映する。有効な場合の MCP server namespace `cmoc_feedback`、公開 tool `submit_observation`、同 tool の approval behavior、および MCP process に必要な起動情報の設定には、Codex CLI 引数による設定の上書き [SPC-000011] を適用する。上書きする設定値にも報告用の認証情報の制限 [SPC-000216] が及ぶ
- cmoc は、提供の有効・無効のどちらでも `cmoc_feedback` の effective configuration 全体を呼び出し単位で管理する。user config、`$CODEX_HOME/config.toml`、または project config にある次の情報には依存してはならない。また、これらの設定によって、別 tool の公開または reporter の置換を許してはならない
    - server 定義
    - tool 設定
    - approval behavior
    - 起動情報
- 無効な call では、同名の外部 server 設定を含めて `cmoc_feedback` を無効にし、その namespace の tool を提供しない。cmoc による有効化の省略だけで済ませてはならない。永続的な user/project 設定を書き換えず、呼び出し単位の実効設定でこの非提供を成立させる
- 通常の `cmoc_feedback.submit_observation` は、human approval、auto-review、または command sandbox escalation を要求せずに実行できるよう設定する
- reporter と collector の残りの lifecycle、および意図的な非提供と利用不能な障害の扱いは、エージェントによる問題の報告 [SPC-000207]、報告の収集と転送 [SPC-000214]、ログの機械検出規則 [SPC-000220] を正本とする

## [SPC-000645] feedback 修正用 MCP の接続

作業ごとの builder [DEC-000022] が選ぶ `AgentCallParameter.enable_feedback_remediation_mcp` [DEC-000020] は既定で `False` とし、issue の修正・再確認 [SPC-000387] だけで有効にする。新しい observation の報告 [SPC-000032] とは独立した指定である。`development_edit` の設定の共有 [SPC-000067] や、同じ `feedback report` 内の処理であることを理由に他の call へ提供しない。

- 起動管理側は、修正用 MCP の公開定義 [DEC-000023] にある `reference/src/reference/mcp/feedback/remediation.py` の `REMEDIATION_MCP_SERVER`、`RemediationTool`、`build_remediation_tools` を直接使う。`cmoc_feedback_remediation` の `tools/list` に同関数が返す 6 操作だけを公開し、説明・引数の検査・結果の意味をこの定義に合わせる。prompt の操作名と同じ定義を使う。
- Codex process ごとに起動引数で設定を上書きし [SPC-000011]、有効な場合だけ専用のローカル stdio MCP を接続する。同名の外部設定による接続先・作業先・公開 tool の差し替えや、無効な call での提供を防ぐ。読み書きの責任分界 [SPC-000021] を保つ。
- cmoc は論理 agent call [SPC-000003] に担当 issue、判定用の固定入力、run worktree と差分の起点を結び付ける。接続には起動管理側からその対応を渡し、tool 引数や agent の申告で切り替えさせない。対象を特定できない接続には照会・検査・提出を許さない。
- 各 process の終了時にその接続の受付を止め、処理中の提出の受付有無を確定して接続を閉じる。retry・回復後の再開では新しい接続から同じ論理 call の入力・検査済みの案・受付記録 [SPC-000646] を使う。終了した接続からの操作や別の論理 call への引継ぎは許さない。

## [SPC-000033] editor input handoff MCP

editor input handoff の提供対象、利用条件、および agent の責務は、依頼の引き渡しの概要 [SPC-000168]、引き渡し時のエージェントの責務と権限 [SPC-000182] を正本とする。

- `AgentCallParameter.enable_editor_input_handoff_mcp` [DEC-000020] は、`cmoc_editor_input` MCP server の有効化を呼び出し単位で指定する
- 提供対象外の builder は `enable_editor_input_handoff_mcp` の既定値を使用する
- 有効な各 call には `cmoc_editor_input` MCP server を提供する。handoff ガイド取得と上書きの公開 tool は、引き渡し用 MCP の操作 [SPC-000177] に従う。MCP の提供によって、sandbox、network access、file access mode、または agent call の成功条件を変更してはならない
- 初期 prompt に含める handoff instruction は、MCP の有効化とは別に、`build_complete_prompt` [DEC-000020] の `include_editor_input_handoff_policy` で選択する。初回 exec と対話再開での扱いは引き渡し用 MCP の準備 [SPC-000080] に従う
- handoff instruction の文面は依頼の引き渡し [DEC-000021] に従う
- 有効な各 Codex process について、cmoc の起動・呼び出し管理経路が、実際の送信元情報を MCP の呼び出し元コンテキストへ供給する。情報の意味と process 間の分離 [SPC-000186]、送信元情報の構造 [DEC-000023] に従う
- 各 process の起動前に、その process の Codex call ID の確保、MCP への送信元情報の供給、および引き渡しの送信元情報の記録 [SPC-000120] に従う記録と flush を完了する。ログの対応付けと MCP への供給には同じ実際の値を使い、別の call の ID を代用せず、当該 process の起動時に別の ID を再発行しない

## [SPC-000411] decision の形式検証 MCP

作業ごとの builder [DEC-000022] が `AgentCallParameter.enable_decision_validation_mcp` [DEC-000020] を有効にするのは以下の呼び出しに限る。起動管理側は検証 tool の公開定義 [DEC-000023] に従い、検証を有効にした各 Codex process に local stdio MCP で `cmoc_decision_validation.validate` を提供する。同名の外部設定や tool の入力で検証先を変更させず、無効な呼び出しでは外部設定による提供も防ぐ。

検証 MCP は固定した作業先に保存された最新の decision 全体を読み、ファイルを変更しない。項目の ID と表題中の参照 [DEC-000001] を区別し、ID を正規化して異なる表記を一致させない。表題の参照切れと項目 ID の重複はどちらも違反とする。検証 MCP は spec を読まず、SPC 参照や外部リンクを検査しない。形式の合格だけでは決定内容の妥当性や参照意図の保存を保証できない。

- **`cmoc decision assist` と `cmoc tui`**　初回 exec・自動移行先の対話・後日の再開で、検証先を対話と同じ main worktree に固定する。decision を編集したら、エージェントは最後の保存後に全件を検証し、結果と残った問題を示す。依頼外の違反は修正せず報告し、検証できなければ理由を示す。参照の意図や decision と spec の参照関係は、assist の相談・編集の範囲 [SPC-000329] または tui の依頼の範囲 [SPC-000501] で原文から確かめる。cmoc は検証合格を初回処理の成功、対話への移行・継続・再開の条件にしない。
- **apply の形式検証・修正** [DEC-000003]　回復後も同じ run worktree に固定する。エージェントは最初に検証し、検査が正常に終了して違反が報告された場合に限って修正を行う。修正では決定内容、参照の意図、形式が正しく一意な既存 ID を保つ。推測が必要な箇所は変更せず、場所と理由を報告する。修正したら最後の保存後に再検証する。
    - cmoc はこの呼び出しに属する最後の結果を検証対象全体のパスと内容に対応付ける。保存済みの最終状態と一致し、検証 tool の出力 schema [DEC-000023] に適合し、形式検証の指示 [DEC-000022] が定める合格条件（`status == "ok"` かつ `problems == []`）を満たす場合だけ spec 同期へ進む。
    - 未実行、通信・検査の失敗、違反の残存、検証後の追加・削除・変更、結果と対象の対応が不明な場合はいずれも未完了とする。assist や tui を含む別の呼び出しの結果、以前の合格、CLI の正常終了やエージェントの申告で代用しない。
    - 未完了の理由と判明した問題箇所を記録して人間に示す。失敗した単位の取り消し規則 [SPC-000343] に従う。

## [SPC-000035] Codex CLI 呼び出し情報の保存

- Codex CLI 呼び出しに関する情報は `{{repo-root}}/.cmoc/gu/log/codex/{{execution-id}}/{{codex-call-id}}_call.json` に保存すること
- 呼び出し記録から、親の実行 ID、agent call ID、個々の Codex call ID と、Codex が発行した会話 ID [SPC-000004] の対応をたどれるようにする。非対話 call で取得した会話 ID [SPC-000040] と、再開先に指定した ID を区別する。対話への移行と公開 resume では、TUI 再開のための実行記録 [SPC-000121] に従う
- プロセスの生成に失敗した場合も、確保した ID に失敗段階・原因・取得済みの記録を対応付ける。実際には得ていない戻り値・会話 ID・出力を補わない
- 後続の Codex call は、先行する Codex call の log または出力を上書きしてはならない
