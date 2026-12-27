# decision / reference / spec / realization への移行手順

各工程の **「簡潔にまとめた手順」** を順に進める。背景・注意点・例外は、折りたたんだ **「詳しい説明」** を必要に応じて開いて確認する。

**この手順書とスクリプトの追加だけでは、移行は実行されていない。** 全コマンドは repository root で実行する。`$cmoc_python` は工程 0 で設定する。

## 全体の流れ

| 工程 | 主な担当 |
|---|---|
| 0. 作業環境と基準の記録 | 人間 |
| 1. 初期材料と変更範囲の確認 | 人間とエージェント |
| 2. 配置の機械的な移設とパス更新 | 人間がスクリプト実行 |
| 3. reference の改訂 | 人間 |
| 4. decision・reference・spec の一体的な見直し | エージェントが起草・修正し、人間がレビューして確定 |
| 5. spec 全体の初回同期 | エージェント |
| 6. 製品コードの追従 | エージェント |
| 7. 検証・運用切替 | 人間とエージェント |
| 8. 後始末 | 人間 |

各工程の判断・未完了事項・検証結果は `transition/work/` に記録する。

## 採用済みの方針

<details>
<summary>共通方針と、この手順書の位置付け</summary>

この手順書は、cmoc 自身を新しい所有区分と開発フローへ移すための作業記録・実行手順である。製品仕様の正本にはしない。最終的な人間の決定は `decision`、人間が保守する資料・コードは `reference`、生成する仕様は `spec` に置く。

- 通常運用では [新仕様の入力](rethinking_oracle_and_realization.md) に従い、人間が決定内容と `reference` を編集し、エージェントが `spec`・`realization` を編集する。エージェントによる `decision` の自動修正は決定内容を変えない形式修正に限る。
- **`oracle/src` は全体を `reference/src` に移す。** プロンプトに埋め込む文言、その組合せを示すプログラム、schema、設定等を仕分けして realization へ移さない。
- 人間がプロンプト文言と構築方法を保守する。reference のコードを直接利用し、realization 側に同内容を複製しない。
- `cmoc decision plan` は調査・プラン提示、`cmoc decision apply` は spec 同期と realization 追従を担う。既存の `oracle investigation`、`oracle edit`、`realization apply` を置き換える。
- 移行専用のプログラム、検査、作業記録は `transition` に集める。cmoc 本体には移行サブコマンド、旧配置への fallback、移行中だけの分岐を追加しない。製品コードには新仕様の通常動作を実装する。
- **機械的な配置移設、reference の改訂、decision・reference・spec の一体的な見直し、spec 全体の初回同期、製品コードの追従の順に進める。** decision は開始時点で空でもよい。

**今回の移行の工程 4 に限り、** エージェントは decision を起草・修正する際に、関連する reference と spec もあわせて直接編集できる。人間が変更をまとめてレビューし、確定した時点でこの例外は終了する。この分担を移行後の cmoc の仕様やプロンプトに持ち込まない。

`reference/src/oracle` の `oracle` は、移設時点での Python package 名である。分類上の oracle を残す意味ではない。まず package の相対構成を維持し、人間が所有するコードの一括 rename・文言置換を移設と混ぜない。

`migrate.py` は配置移設・ファイル内のパス更新・ID 採番・文書参照検査を補助する。人間の意図の抽出、新しいプロンプトの作成、spec の意味上の改訂、新コマンドの実装を自動完了させるプログラムではない。

`transition/work/` は Git ignore 対象であり、履歴やバックアップの代わりにはならない。工程 4 で人間が確定した判断は decision に残し、共有する移行記録は `transition` 直下の別ファイル等に人間が保存する。

</details>

## 0. 作業環境と基準を記録する

### 簡潔にまとめた手順

1. 旧版の未完了 run・会話・TUI を整理し、移行中に使う作業環境を用意する。
2. 以下で構築済みの Python 環境を選び、移行専用テストを実行する。

    ```bash
    cmoc_work_root="$(git rev-parse --show-toplevel)"
    cmoc_common_git_dir="$(git rev-parse --path-format=absolute --git-common-dir)"
    cmoc_main_root="$(dirname "$cmoc_common_git_dir")"
    if [ -x "$cmoc_work_root/.venv/bin/python" ]; then
        cmoc_python="$cmoc_work_root/.venv/bin/python"
    elif [ -x "$cmoc_main_root/.venv/bin/python" ]; then
        cmoc_python="$cmoc_main_root/.venv/bin/python"
    else
        echo "構築済みの Python 環境が必要です" >&2
        exit 1
    fi
    cd "$cmoc_work_root"
    "$cmoc_python" -m pytest --version
    "$cmoc_python" -c 'import markdown_it; print("Markdown parser available")'
    ```

    ```bash
    PYTHONDEVMODE=1 PYTHONWARNINGS="error::ResourceWarning" \
        "$cmoc_python" -m pytest transition/test_migrate.py -ra
    ```

3. 既存の変更を確認して人間が移行前の状態を commit し、その commit と移設計画を記録する。

    ```bash
    git status --short
    mkdir -p transition/work
    git rev-parse HEAD > transition/work/before_commit.txt
    "$cmoc_python" transition/migrate.py plan
    ```

**次へ進む条件：** 未完了 run・会話と既存変更を整理し、戻る基準を記録した。

<details>
<summary>詳しい説明</summary>

Python は構築済みのプロジェクト環境を使う。linked worktree に環境がなければ main worktree の環境を使用できる。移行専用テストは一時ディレクトリ内の模擬 tree を使い、この repository の移設や Real Codex CLI の起動を行わない。

Git 操作は人間が行い、スクリプトは commit、stash、branch 切替を行わない。

移設前に旧版の編集 run、join/recovery、TUI 等を終了・整理する。人間の入力を待つ会話も、新版の編集に再利用しない。移行の途中で旧版 cmoc の apply/refactor/doctor 等を動かすと、旧分類で新しい配置を扱うことになる。

移行中の編集には、配置変更で動作を変えない作業環境を用意する。現在の checkout の `bin/cmoc` は現在のコードを直接使うので、旧版の固定環境とはみなさない。スクリプト自体は cmoc を import・起動せず、移設後も同じ Python から実行できる。

</details>

## 1. 引き継ぐ初期材料と変更範囲を確認する

### 簡潔にまとめた手順

1. [新仕様の入力](rethinking_oracle_and_realization.md) と上の「採用済みの方針」を読み、今回変える範囲が意図と合っていることを確認する。変更対象以外の既存要求は引き継ぐ。
2. 空の decision ディレクトリを用意する。決定の記述は工程 4 で行う。

    ```bash
    mkdir -p decision
    ```

3. 工程 3〜5 の作業依頼には、対象工程と、新仕様の入力・採用済みの方針を明示する。

**次へ進む条件：** 移行方針と変更範囲に意図とのずれがない。細部の判断は後続工程で順次行う。

<details>
<summary>詳しい説明</summary>

今回適用する新仕様の入力は [rethinking_oracle_and_realization.md](rethinking_oracle_and_realization.md) と、この手順書の「採用済みの方針」に記録した追加方針である。移行スクリプトによる自動注入は行わず、以下の工程で人間とエージェントが成果物へ反映する。

| 工程 | 新仕様の反映先 | 行うこと |
|---|---|---|
| 3. reference の改訂 | `reference/src` のプロンプト文言・builder・schema 等 | 新しい責務や読み書きの境界を、agent に渡す自己完結した指示とその構築処理へ反映する |
| 4. decision・reference・spec の一体的な見直し | `decision/**/*.md`、`reference`、`spec/**/*.md` | エージェントが決定を起草・整理し、関連する reference と spec も修正する。人間が変更をまとめてレビューし、確定する |
| 5. spec 全体の初回同期 | `spec/**/*.md` | 確定した decision と reference を根拠に、工程 4 で扱わなかった箇所も含めて spec 全体を同期する |
| 6. 製品コードの追従 | realization の実装・テスト等 | 同期した spec に従って新しい動作を実装する |

移設と reference の改訂では、この新仕様の入力を適用し、明示的に変更する事項以外の既存要求は引き継ぐ。decision が空であることを理由に既存要求を削除・弱化しない。これは移行中の作業基準であり、cmoc 本体に一時的な判定分岐を実装する指示ではない。開始時点でダミーの決定を用意する必要もない。

既存要求を引き継ぐことは、移行前から存在する不具合や仕様上の不備を、今回の移行作業ですべて解消することを意味しない。今回の移行に必要な変更と、新方式への移行後に取り組む改善を区別する。

機械的な移設では、配置と対応が明確なパス表記を更新し、旧 oracle 文書の仕様上の意味は保持する。移設した spec は工程 4 で decision を起草するための材料であり、移設しただけでその全内容を新たな人間の決定として採用したことにはならない。

次は作業中に順次確認する事項であり、開始前にすべてを決定する条件にはしない。後続工程で判断が必要になった時点で具体的な文書・変更案を示し、その工程に必要な範囲で解決する。この一覧だけで採用済み仕様にはしない。

- `reference` の読み取り範囲と、decision が参照した資料の拘束範囲。通常運用で reference 全体の編集者が人間であることは確定済み。
- `decision plan` と apply の各段階の読み書き範囲、および汎用 TUI・join・feedback 等の権限。
- spec 同期と realization 追従の入力 commit、初回適用、途中失敗、再実行、join、適用済み基点の更新条件。
- ID の書式・一意性・移動時の保持・削除時の参照の扱い。以下の採番器は移行用の補助であり、製品の ID 仕様の正本ではない。
- 旧 session・設定・保存データをどう扱うか。引き継いだ既存要求と、工程 4 で確定する decision に対する整合を確認する範囲、新しい差分追従の基点。

各工程の依頼には判断根拠を明記する。起草前に必要になった判断は移行記録に残し、工程 4 の草案に反映する。エージェントが補った判断はレビュー時に明示し、人間が確定するまで未承認の提案として扱う。

</details>

## 2. 配置を機械的に移設し、ファイル内のパスを更新する

### 簡潔にまとめた手順

1. 他の編集処理を止め、移設と内容一致の検査を行う。**`verify-move` はパス更新前に実行する。**

    ```bash
    "$cmoc_python" transition/migrate.py plan
    "$cmoc_python" transition/migrate.py move
    "$cmoc_python" transition/migrate.py verify-move
    ```

2. パス更新の差分を出し、`path-plan.txt` を読む。`REVIEW` は要確認箇所、`SKIP` は対象外になったファイルを示す。

    ```bash
    "$cmoc_python" transition/migrate.py plan-paths > transition/work/path-plan.txt
    ```

3. 差分を確認したら適用し、`path-result.txt` と `path-check.txt` で結果・残りの候補を確認する。

    ```bash
    "$cmoc_python" transition/migrate.py rewrite-paths > transition/work/path-result.txt
    "$cmoc_python" transition/migrate.py plan-paths > transition/work/path-check.txt
    git diff --stat
    git status --short
    ```

**次へ進む条件：** `verify-move` が成功し、パス更新の差分と確認候補を確認した。

<details>
<summary>詳しい説明</summary>

まず内容を変えずに配置を移し、移設前との一致を確認する。その後、同じ工程内でファイル中のパスを更新する。

| 移設元 | 移設先 | 本文のパス更新前の状態 |
|---|---|---|
| `oracle/doc/**` | `spec/**` | 内容・相対構成・permission を変えずに移設する。decision 抽出前の初期材料であり、新仕様への同期は後で行う |
| `oracle/src/**` | `reference/src/**` | 全体を内容・相対構成・permission を変えずに移設する |

`move` は directory の rename を行う。既存の移設先を上書き・merge せず、全組合せを確認してから開始する。移設前の fingerprint を `transition/work/move.json` に保存し、内容、path、permission、空 directory の一致を確認する。移設元に含まれる通常ファイルは ignored なものも保持する。

symlink、特殊ファイル、Git metadata 等の保護対象が tree にあれば停止する。移設元の `oracle/test` と移設先の `reference/test` は空の場合だけ除去できる。どちらかに内容がある場合や oracle 直下に他の材料がある場合は、人間が行き先を決め、スクリプトと手順を更新してから進める。

`move` は一つずつ rename するため、複数 tree 全体を一括で原子的に切り替える処理ではない。中断した場合はファイルを編集せず、同じ `move` を再実行する。receipt と一致する移設済み部分を認識し、残りだけ進める。receipt の破損、両側にファイルがある状態、移設開始後の内容変更は停止理由になる。receipt を削除して無理にやり直さない。

機械的なパス更新と、以後の正常な編集によって fingerprint は変わる。`verify-move` は後工程の完了判定には使用しない。

パス更新の対象は `spec`、`reference`、`decision`、`src`、`test`、`bin` の各 tree と、root の `README.md`、`pyproject.toml`、`.gitignore`、`codex_minimal_outrigger_cli.code-workspace` とする。存在する UTF-8 テキストだけを扱い、改行と permission を保持する。`transition`、`memo`、`AGENTS.md`、Git metadata・管理領域、仮想環境・依存物・キャッシュは走査対象から外す。バイナリと UTF-8 以外のファイルは変更せず報告する。

自動更新するのは次の範囲である。

- 独立したパス接頭辞として現れる `oracle/doc` → `spec`、`oracle/src` → `reference/src`。root 相対、`./`、`{{work-root}}`・`{{cmoc-root}}`・`{{repo-root}}`、この checkout の絶対 path に対応する。本文、コメント、文字列、設定、コード例も対象になる。
- Markdown の通常の inline link と参照定義にある相対 path。移設前の参照元から行き先を求め、移設後の参照元・先に合わせて書き換える。行き先を root 内で確認でき、現在の表記では別の既存対象へ到達しない場合に限る。query と anchor は保持する。

Python package 名の `oracle`、外部 URL、別 repository の絶対 path、行き先が決まっていない `reference/test` は一括 rename しない。`root / "oracle" / "src"` のような分割した表記、backslash 表記、解決できない相対リンクなどは確認候補として残す。動的なパス構築や特殊な Markdown 構文の全件検出は保証しない。

本文にある path が現在の参照なのか、意図的な旧入力・履歴なのかは、差分の内容確認で判断する。必要な旧表記はその確認で残し、仕様の意味や実行動作に関わる修正は工程 3 以降で行う。パス更新だけで新仕様への適合やリンク先の意味まで確認できたとは扱わない。

パス更新はファイルごとに原子的に置換する。途中で失敗した場合は人手による後続編集を始めず、同じ `rewrite-paths` を再実行する。更新済みのパスは重ねて変換しない。移設の receipt を書き換えたり、`verify-move` を通すために変更を戻したりしない。

`transition` 内の移設元 mapping、テストの移設前入力、手順書の旧パスは、移設後もそのまま保持する。エディタ等でこれらまで一括置換すると receipt の検証や旧パスの解釈が壊れるため、パス更新の対象に含めない。

この時点から工程 6 の完了までは、旧 import path 等により cmoc が動作しない期間があり得る。配置移設成功を、製品の新仕様対応完了として記録しない。

</details>

## 3. 人間が reference のコード・文言を改訂する

### 簡潔にまとめた手順

この工程の目的は、decision 方式への移行に伴って生じた reference の不整合を解消することである。新仕様への対応に必要な追加・変更と、移行によって成立しなくなった既存の動作の修正を行う。

1. 新仕様の入力に従い、人間が `reference/src` のプロンプト文言・builder・schema・設定を改訂する。
2. 工程 2 のパス更新で残った確認候補を扱う。
3. 最終的に生成されるプロンプトを読み、agent が内部仕様を読まずに目的・制限・入力・完了条件を理解できることを確認する。

**次へ進む条件：** decision 方式への移行に必要な reference の改訂が完了し、新仕様と引き継ぐ既存要求から自然に導ける通常系が、reference の定義上成立している。decision はまだ空でもよい。

[MCP tool の読み書きと責任範囲](rethinking_oracle_and_realization.md#mcp-tool-の読み書きと責任範囲) は採用済みの方針である。MCP tool による読み取りも例外とすることや、第三者の tool で制限を迂回できること自体は、工程 4 への移行を妨げない。

<details>
<summary>詳しい説明</summary>

人間が工程 1 で示した新仕様の入力に従って `reference/src` を編集し、新しい責務と引き継ぐ既存要求に対応する正確な定義を用意する。エージェントは変更候補や不整合を提示できるが、人間が保守する内容を独断で realization へ移したり複製したりしない。

次の両方を満たす問題に限り、工程 4 に進む前に修正する。

- decision 方式への移行に伴って対応が必要になった問題である。
- 仕様等から自然に導ける通常の利用において、意図した動作が成立しない、または agent が意図した動作を判断できない問題である。

通常の利用には、仕様上予定されている複数の利用方法や、通常の作業で発生する入力・状態の違い、失敗とその後の処理も含める。

以下は新方式への移行後に取り組む改善として扱う。

- 移行前から存在し、今回の変更とは独立して修正できる不具合
- 特殊な環境、管理情報の破損、人為的に作り出した異常状態への対応
- 通常の利用が成立している処理の堅牢性向上
- 仕様の網羅性向上や、将来の保守性を目的とした設計改善

問題の影響が大きいという理由だけで、工程 3 の修正対象へ追加しない。

工程 3 では reference の定義と最終的に生成されるプロンプトを確認する。工程 6 で追従する製品コードとの統合動作は、工程 3 の完了条件に含めない。

確認対象には次を含める。path は `reference/src` からの相対 path である。

- `oracle/prompt_builder/parts` と `policy`：四区分、権限、判断基準、検索、feedback、handoff の文言。
- `oracle/acp_builder/basic.py` と各 builder：file access mode、decision plan、apply の各段階、TUI、join、report 等への prompt part の組込み。
- `oracle/other/cmoc_config.py`：新しい call に対応する設定の定義。
- schema、文書参照の表現、機械的なパス更新で残った確認候補。

</details>

## 4. エージェントが decision・reference・spec を一体的に見直し、人間がレビューして確定する

### 簡潔にまとめた手順

1. 既存事項の出典を SPC ID で示せるよう、移設した spec の見出しを採番する。採番済みなら次へ進む。

    ```bash
    "$cmoc_python" transition/migrate.py number-specs
    ```

2. エージェントが新仕様と引き継ぐ要求に基づき、`decision/**/*.md` に DEC ID 付きの草案を書く。起草済みの決定も含めて旧仕様に依存した内容を見直し、関連する reference のコード・文言と spec の本文も必要に応じて直接修正する。候補ごとの採否を人間に求めない。
3. エージェントが不足する SPC ID を採番し、文書検査を行う。見直した論点ごとに decision・reference・spec の内容が整合することも確認し、レビューしてほしい箇所と根拠を添えて変更をまとめて人間に示す。

    ```bash
    "$cmoc_python" transition/migrate.py number-specs
    "$cmoc_python" transition/migrate.py check-docs
    ```

4. 人間は変更をレビューし、意図と異なる箇所、過不足や表現について指摘する。エージェントが指摘を decision・reference・spec の関連箇所に反映し、手順 3 に戻る。
5. 人間が変更をまとめて確定する。確定前は工程 4 に留まる。

**次へ進む条件：** 文書検査に合格し、見直した論点について decision・reference・spec が整合し、人間が変更を確定した。指摘がなければ初稿のまま確定できる。decision に既存事項を網羅する必要はない。spec 全体の同期は工程 5 で行う。

<details>
<summary>詳しい説明</summary>

工程 1 の[新仕様の入力](rethinking_oracle_and_realization.md)と「採用済みの方針」から、区分・編集者、ID と参照方式、`decision plan/apply` のワークフロー等を反映する。新しい決定は旧 spec に存在することを前提にしない。移設した spec からは、目的・非目的、実行権限、失敗時に守る条件など、今後も人間の意図として固定する価値のある事項を選ぶ。

旧仕様の区分や手順に依存した決定は、今後も守りたい意図に立ち返って書き直す。重複する決定は統合し、旧方式でしか意味を持たない決定は草案から削除してよい。統合・削除に伴う参照の更新も同時に行い、引き継ぐ要求への影響をレビュー時に示す。

工程 3 で改訂した reference も見直しの対象に含める。プロンプト文言や構築処理を変更した場合は、工程 3 と同様に最終的に生成されるプロンプトを確認する。

採番器は、現在の spec 全体で未使用の `[SPC-000000]` からの数値 ID を付け、既存 ID は保持する。decision と reference は編集しない。コード例の見出しは採番しない。ネストした見出しや複数行 setext 見出しは、無理に書き換えず停止するので手で ID を付ける。採番処理が中断した場合も既存 ID を保持して再実行できる。削除済み ID の履歴管理は行わない。

草案は確定後もそのまま使える短い決定文にする。各見出しの先頭に重複しない `[DEC-...]` を付ける。reference に詳細を委ねる場合は、対象ファイル、関数・定義等と委ねる範囲を特定する。指摘への対応では同じ決定の ID を保ち、人間が直接書き直した箇所も尊重する。

出典、提案理由、未確定の論点はレビュー用の回答で伝える。特にエージェントが補った判断や不整合は、該当する DEC ID、根拠となる旧 SPC ID・新仕様の見出し・reference の定義などを使い、影響と推奨する扱いを簡潔に示す。移行の経緯やレビュー待ちの断り書きは decision 本文に含めない。草案の保存や検査の成功だけで承認済みとみなさない。

spec の全文コピーや、スクリプトによる自動昇格は行わない。旧 oracle 文書の内容を、新仕様でもそのまま人間が固定したいとは限らない。抽出しなかった spec の記述は、それだけを理由に削除しない。すべての判断をここで確定する必要はなく、運用後も必要に応じて decision を追加できる。

</details>

## 5. decision・reference から spec 全体を初回同期する

### 簡潔にまとめた手順

1. 工程 4 で人間が確定した decision と reference を根拠に、エージェントに spec 全体の初回同期を依頼する。工程 4 で修正した spec を出発点に、未反映の変更を補い、今回の変更対象以外の既存要求は保持する。
2. 文書間の参照を「短い説明＋参照先 ID」に揃える。decision に抽出した内容は DEC ID で参照する。
3. 不足 ID の採番と文書検査を実行する。

    ```bash
    "$cmoc_python" transition/migrate.py number-specs
    "$cmoc_python" transition/migrate.py check-docs
    ```

**次へ進む条件：** decision・reference と spec が整合し、引き継ぐ要求、ID と参照を確認した。

<details>
<summary>詳しい説明</summary>

新しい区分・責務・ワークフローの決定を使って旧モデルの規定を更新する。仕様を実装から逆算する作業にしない。工程 4 の編集権限の例外はここには適用しない。

decision へ抽出しなかった詳細も含めて spec を整合させる。同期中に decision や reference の不整合が分かった場合は、人間が調整した結果を反映する。

仕様書の文章品質について旧 oracle と同じ細かな編集規定を自動継承しない。引き継いだ要求、今回明示された変更、エージェントが補った記述の根拠を追えるようにする。

採番器は旧 path・見出しから意味上の参照先を推測して変換しない。同期で見出しが増えた場合の不足 ID は、再実行で採番できる。

文書検査は、decision/spec の見出し先頭の ID、区分、重複、本文中の参照先の存在を確認する。移設直後にも使えるよう、検査自体は decision の未作成・空ディレクトリ・空白だけの Markdown 文書を許容する。spec 文書は必要であり、存在しない `[DEC-...]` への参照は decision が空でもエラーにする。コードブロック・inline code の例は対象外。ID suffix の最終的な文字種・桁数、reference 内の locator、仕様の意味上の整合性は別に確認する。

</details>

## 6. 製品コードを新仕様へ追従させる

### 簡潔にまとめた手順

1. エージェントに、同期済み spec に従って realization の実装・テスト・利用手順を更新させる。
2. reference の直接利用、新しい分類・検索、`decision plan/apply`、全 call の権限を確認する。
3. 旧前提の残りを検索し、ヒットごとに必要な修正を判断する。

    ```bash
    rg -n 'oracle/(doc|src|test)|PURE_ORACLE|oracle investigation|oracle edit|realization apply' \
        src test reference decision spec bin README.md pyproject.toml
    ```

**次へ進む条件：** 新しい通常動作を実装し、旧モデルへの不要な実行依存を整理した。

<details>
<summary>詳しい説明</summary>

変更するのは新仕様の通常実装であり、移行専用処理は引き続き `transition` に置く。

| 変更単位 | 主な確認対象 |
|---|---|
| 実行可能な reference の利用 | `src/oracle.py`、`pyproject.toml`、起動・配布・schema 読み込み。新配置のコードを直接使い、旧配置への fallback を残さない |
| 分類と配置 | `runtime_git.py`、doctor、refactor の対象集合。管理領域・Git ignore 等の既存境界も保つ |
| 検索と参照 | 新しい検索対象、ID から原文への到達、索引更新。旧本文を検索結果に残さない |
| decision plan/apply | CLI、設定、builder 呼出し、入力、各段階の権限、差分、失敗、join、適用基点 |
| 全 call の整合 | TUI/resume、run/session join、feedback、report、handoff。別経路から人間所有の内容を編集する経路を残さない |
| 利用・検証手順 | help、補完、README、fixture、通常テスト、配布テスト、品質検査の対象 path |

Python package 名 `oracle` は引き続き reference のコードを指し得るため、単語全体の機械置換はしない。検索ヒットは移行候補の位置情報であり、意図的な履歴・旧入力を検査する fixture 等まで無条件に削除しない。検索ゼロ件だけで適合性の確認を終えない。

旧設定や管理 state に変換が必要と分かった場合は、対象・変換内容・保持する情報を確定してから `transition` に専用処理を追加し、この手順に実行コマンドを追記する。現在のスクリプトは `.cmoc` の変更・削除、旧履歴の破棄、設定の自動再生成を行わない。具体的な schema 変更が未確定のまま汎用変換を作らない。

</details>

## 7. 検証して運用を切り替える

### 簡潔にまとめた手順

1. 移行用スクリプトと文書の検査を実行する。

    ```bash
    "$cmoc_python" -m ruff check transition
    "$cmoc_python" -m ruff format --check transition
    "$cmoc_python" -m mypy transition/migrate.py
    PYTHONDEVMODE=1 PYTHONWARNINGS="error::ResourceWarning" \
        "$cmoc_python" -m pytest transition/test_migrate.py -ra
    "$cmoc_python" transition/migrate.py check-docs
    ```

2. テスト・package・mypy・fixture が新配置に対応済みであることを確認し、更新後の通常検証を実行する。以下は移設後のコマンド例である。**Real Codex CLI を使うテストは、明示的な実行指示がある場合だけ行う。**

    ```bash
    "$cmoc_python" -m ruff check src reference/src test
    "$cmoc_python" -m ruff format --check src reference/src test
    "$cmoc_python" -m mypy src reference/src
    PYTHONDEVMODE=1 PYTHONWARNINGS="error::ResourceWarning" \
        "$cmoc_python" -m pytest test -ra -m "not real_path_integration"
    ```

3. 下の「切替の確認事項」に沿って内容を確認し、検証結果を記録して、人間が移行済みの基準 commit を確定する。
4. 新しい session で、小さな decision 変更 → plan → apply → 結果確認を一巡する。

**次へ進む条件：** 通常検証と人間による内容確認を終え、新フローを使えることを確認した。

<details>
<summary>詳しい説明</summary>

移行用テストは `transition` 内に置き、通常の製品テストとは明示的に分けて起動する。製品の最終検証は、工程 5・6 で更新したテスト実行手順を確認して行う。上の通常検証コマンドを実行する前に、pytest の pythonpath、package 設定、mypy path と fixture が新配置に対応していることを確認する。

Fake Codex CLI で二段階の順序、入力、権限、失敗・再実行、join、適用基点を検証する。Real Codex CLI を使うテストは人間が実行を明示した場合だけ別途追加し、Fake の成功を実経路の検証済みとは扱わない。

切替の確認事項は以下のとおり。

- 全体を reference へ移したコードを実行時に直接利用できる。製品の import・起動・配布・テストが `transition` に依存しない。
- 移行で引き継いだ既存要求と、工程 4 で人間が確定した decision・reference に対する spec・realization の整合を確認した。decision が当初空だったことや差分ゼロだけを理由に確認を省略していない。
- 人間所有の decision/reference、生成する spec/realization の境界が全 call に反映され、生成後のプロンプトも確認した。
- 新コマンドの通常動作を確認し、旧コマンドと旧分類への不要な依存を整理した。
- 移行前の未完了 run・旧設定・保存データの扱いが確定している。移行前の apply 基点や会話を暗黙に流用していない。
- 通常検証の結果と人間による確認結果を記録し、移行済みの基準 commit を人間が確定した。

切替後の一巡では、人間が小さな decision 変更を行い、結果が意図に合うことを確認する。これは運用上の確認であり、テストの成功だけで意味上の成功を保証したことにはしない。

</details>

## 8. 失敗時の扱いと後始末

### 簡潔にまとめた手順

1. 途中で失敗した場合は現在の工程に留まり、下の対処表に従う。後始末は運用切替後に行う。
2. 残す移行記録を保存し、新仕様の反映漏れと製品の `transition` 依存がないことを確認する。
3. 人間が `transition` を削除する。

**完了条件：** 必要な記録を保存し、`transition` を外しても製品が動作する。

<details>
<summary>詳しい説明</summary>

| 状況 | 行うこと |
|---|---|
| `plan` / 移設前検査の失敗 | 指摘された既存配置や未割当材料を確認する。移設先を削除して上書きしようとしない |
| rename 途中で中断 | 他の編集をせず、receipt を保持して同じ `move` を再実行する |
| パス更新の途中で中断 | 後続の人手編集を始めず、同じ `rewrite-paths` を再実行する |
| 移設後に内容を変更済み | `verify-move` を再度成功させるために編集を戻さない。後工程の差分・検証で確認する |
| 新版の実装・検証に失敗 | 現在の工程に留まり、旧 cmoc を新配置へ向けて通常運用しない |
| 移行全体を取り消す | 人間が移行前 commit と後続差分を照合し、新しい人間の編集・作業記録を保持してコードと配置をまとめて戻す。管理 state は Git の復元だけで戻ると仮定しない |

スクリプトに自動 rollback や一括削除は設けていない。元の内容は rename で保持され、移行後に人間が編集した内容も破棄しない。Git 未追跡・ignored な情報は基準 commit から復元できないので、必要な保存は人間が別途行う。

採用済みの新仕様が `transition` にしか残っておらず、decision・reference・spec への反映から漏れている状態がないことを確認する。未完了の移行で `work/move.json` を失うと、中断した移設の自動再開に使えなくなるため、後始末は最後に行う。

</details>
