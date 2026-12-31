# [SPC-000286] run 作業隔離規則

## [SPC-000287] 用語

run は、workload が branch と worktree を分岐させて開始し、join または abandon で終了する隔離作業の 1 instance である [DEC-000050]。workload は、その run が行う作業の種類を表す。fork、join、abandon は run の lifecycle 操作を指し、公開 CLI のサブコマンド名と一致するとは限らない。

run が使用する branch、commit、および worktree の定義と命名は、`{{cmoc-run-branch}}` の定義 [SPC-000546]、Git commit の役割 [SPC-000547]、`{{cmoc-run-worktree}}` の配置 [SPC-000553] を正本とする。run ID の識別単位・発行・保持は、編集 run の共通開始処理 [SPC-000342]、永続化する run state は、run の状態項目 [SPC-000305] を正本とする。

## [SPC-000288] lifecycle

編集 run は、正常終了前に同じ invocation 内で自動 join する。対象 workload、正常中断、失敗時の明示 join・abandon、および workload 固有 recovery の境界は、編集 run の対象 [SPC-000338]、正常終了時の自動 join [SPC-000344]、run の join 失敗と復旧 [SPC-000355] に従う。復旧が別 invocation になるため、run とサブコマンド呼び出しを 1:1 の概念として扱ってはいけない。

`cmoc decision apply` は、形式検証・修正から spec 同期、realization 追従までを一つの編集 run で扱う [DEC-000004]。`cmoc decision assist` の相談・編集、汎用 TUI、run を作らない cmoc 自身の機械的更新、および session join の conflict 解消は、編集 run に含めない [SPC-000338]。

## [SPC-000289] git branch

- fork は、run の分岐元 commit [SPC-000550] から `{{cmoc-run-branch}}` を作成する。
- run の成果物は `{{cmoc-run-branch}}` 上の commit として記録する。
- join の統合順序は、run の取り込みと後処理 [SPC-000350] に従う。
- abandon は `{{cmoc-session-branch}}` へ merge せず、run の隔離資源を破棄する。

## [SPC-000290] git worktree

- run の作業は、専用の `{{cmoc-run-worktree}}` [SPC-000553] 上で行う。作成・利用・回収時に対象を照合する。
- 作成前に session・run の ID から branch と配置先を決める。既存の branch・配置先・Git 登録を新しい run に流用しない。main worktree から配置先までの管理パスにシンボリックリンクを許さない。
- 作成後は、所定の実パスにその repository の linked worktree が一意に登録され、実体からも同じ Git 管理情報・run branch を確認できることを求める。復旧時は保存した対象と照合し、削除直前にも確かめる。
- 登録だけ残った場所に別のディレクトリがある場合や、登録・実体・保存情報が食い違う場合は、作業や削除を行わない。欠落を確認できた資源と、帰属不明の資源を区別し、パスと理由を報告する。
- 作成した run worktree の初回利用に先立つ配置先の準備は、作業用ディレクトリの準備 [SPC-000129] に従う。
- agent call の cwd は、個別仕様に別の定めがない限り `{{cmoc-run-worktree}}` とする。
- run join の準備と競合解消は、session の変更を統合する run worktree で行う。編集範囲と復旧は、run の競合解消 [SPC-000354]、run の join 失敗と復旧 [SPC-000355] を正本とし、そのために別の run は作らない。
- run 上の agent call の各 root は、call の path context [SPC-000005] と worktree の導出処理 [DEC-000020] に従って求める。
- cmoc process の cwd が `{{repo-root}}` であっても、run 上の agent call の path context は `{{cmoc-run-worktree}}` から解決する。
- 人間が `{{cmoc-run-worktree}}` を直接編集することは想定しない。

## [SPC-000291] run のアクセス境界と cmoc の管理処理

- run 上の agent の直接アクセスにはファイルアクセス制限 [SPC-000016]、MCP tool と cmoc 自身の管理処理には読み書きの責任分界 [SPC-000021] を適用する。
- 個別仕様が明示する cmoc 管理データは、cmoc が `{{repo-root}}` 側へ書き込んでよい。
- 実行ログの保存先はサブコマンドログファイル [SPC-000115]、session state の保存先は session の状態管理 [SPC-000293] を正本とする。
- feedback observation と feedback state の保存先および lifecycle は、未加工の報告の保存 [SPC-000221] とリポジトリごとの feedback の状態 [SPC-000224] を正本とする。
- run の join または abandon と feedback state の境界は、session のスキーマ設計 [SPC-000294] に従う。
- run worktree の削除に伴って旧版の検索データ [SPC-000154] まで削除される場合は、worktree と branch の削除を保留し、対象パスと手動削除の手順を案内する。ほかの worktree や共有領域に保存物があるだけで run の後処理を止めない。
