# Codex Minimal Outrigger CLI

## これを読みに来た AI へ

- 詳しくは `AGENTS.md` を参照

## Codex Minimal Outrigger CLI とは

- Codex CLI を用いた開発を補助する最小限度の外部ツール
- cmoc と略す

## 初期セットアップ

1. clone して中に入る
    ```bash
    git clone git@github.com:Nu-Pan/codex_minimal_outrigger_cli.git
    cd codex_minimal_outrigger_cli
    ```
2. cmoc の仮想環境を作成する。開発環境は Windows 11 上の WSL2 Ubuntu 26.04 LTS と VS Code を使う。Ubuntu 標準の Python 3.14 系で、`venv` を利用できるようにしておく。
    ```bash
    /usr/bin/python3 -m venv .venv
    ./.venv/bin/python --version
    ```
    `Python 3.14.x` と表示されることを確認してから、依存関係をインストールする。パッチバージョンは問わない。
    ```bash
    ./.venv/bin/python -m pip install -e '.[dev]'
    ```
3. `cmoc` コマンドにパスを通す
    - 現在のシェルで使う場合
        ```bash
        export PATH="$PWD/bin:$PATH"
        ```
    - 永続化する場合は `~/.bashrc` を手動編集するのがおすすめ
    - e.g. コマンドで追記するなら、実行後に `source ~/.bashrc` も実行する
        ```bash
        cat <<EOF >> ~/.bashrc
        export PATH="$PWD/bin:\$PATH"
        EOF
        source ~/.bashrc
        ```

## 基本ワークフロー

対話・非対話とも、Codex CLI の新版が利用できると、実行 ID の表示後に現在の版と新版を一度だけ案内する [SPC-000654]。更新は任意で、そのまま作業を続けられる。更新確認 [SPC-000653] ができない場合もあるため、案内がなくても最新版とは限らない。

1. 対象リポジトリで `cmoc doctor` を実行し、共通実行環境と設定を確認する。旧版の検索データを手動で削除する場合は、`cmoc doctor --help` で対象と手順を確認する。
2. 作業を始めるブランチで `cmoc session fork` を実行する。
3. 必要に応じて `cmoc decision assist` で何を要求として固定し、何をエージェントに任せるか相談する。目的や前提について質問されたら、案を選ぶために必要な点を伝える。推奨案で実現できること、理由、主な影響を確かめ、採否は自分で決める [SPC-000649]。相談だけならエージェントはファイルを変更しない。最初からでも対話の途中からでも、`decision/` や `reference/` の編集を依頼できる。形式違反が残っていても対話を続けられる。
4. main worktree で元からの変更と依頼した編集を確認する。失敗や取消の前に保存された編集も残る。関連する参照の修正を含めて採用分を session ブランチに commit し、作業ツリーとステージを clean にする。自分で直接編集してもよい。
5. 要求を変更した場合や、`spec/` だけを変更して実装の追従が残る場合は、同じ session で `cmoc decision apply` を実行する。commit 済みの変更を基に、decision の形式検証・修正、仕様の同期、実装やテストの追従が順番に進む。assist の対話内容は apply に渡らない。正常終了すると結果が session に自動で取り込まれる。
6. 端末に表示された primary report で実行結果、次の操作、判断事項と検証範囲を確認し、取り込まれた差分を調べる。指示や回答の原文、検証や後処理の記録は、報告に示された詳細記録で確認できる [SPC-000095]。変更・要対応事項・注意点がなく、全文確認でも重要事項がなかった正常終了時は、自動表示を省く [SPC-000096]。
7. 成果を確認したら、必要な改善を選ぶ。要求に照らして仕様・実装・テストを見直すには `cmoc refactor` を実行する。`Ctrl+C` で巡回を止めると、未確定の作業を取り消し、検証済みの確定分を session に取り込む。記録した問題に対処するには `cmoc feedback report` を使う。公開済みの案件一覧は、今回の実行結果を示す報告とは別に保存される [SPC-000404]。判定不能の案件は報告冒頭の「次の操作」の直後にまとまり、案件ごとのリンクから公開した判定理由と根拠の原文を確認できる [SPC-000656]。要求の変更が必要なら同じ session で手順 3 に戻り、変更を反映した成果で問題が解決したか確かめる。
8. 成果を採用する場合は `cmoc session join` で分岐元に取り込む。

apply が途中で止まったら、まず report で取り込み状況と停止理由を確認する。未取り込みで検査に合格する場合は `cmoc run join` で確定分を取り込める。想定外差分で停止した run から成果を取り出すには、人間が Codex CLI を直接起動して対処する。未取り込みの run 全体を破棄する場合に限り、破棄条件を確認して `cmoc run abandon` を使う。途中成果を取り込んでも次回の apply は前の比較始点から確認する。

取り込み済みなら後処理だけを再開する。feedback の自然完了時の自動取り込みには `cmoc feedback report`、それ以外の run には `cmoc run join`、session には同じ worktree で `cmoc session join` を使う。成否や変更の帰属が不明な場合は手を加えず、復旧の範囲と操作 [SPC-000516] を確認する。

要求を変えずに仕様を見直す場合や、実装の調査・修正を個別に依頼する場合は `cmoc tui` を使う。元からの変更と今回の編集を区別し、採用分を session ブランチに commit する。`cmoc tui` と `cmoc decision assist` の対話は `cmoc resume <実行ID>` で再開できる。旧コマンドの読み取り専用の対話やその再開履歴は対象外。詳しい操作と復旧方法は [cmoc 使用方法](spec/app_spec/usage.md) [SPC-000512] を参照。

## 開発時の通常検証

検査する worktree のルートで、[検証手順](spec/dev_rule/test_execution.md) の環境選択 [SPC-000613] と事前検査 [SPC-000614] を行う。選択した Python が 3.14 系で、この worktree の `pyproject.toml` の `project.requires-python` が `==3.14.*` であることを確認する。事前検査に合格したら、同じ `cmoc_python` で次を実行する。

```bash
"$cmoc_python" -m ruff check src reference/src test
"$cmoc_python" -m ruff format --check src reference/src test
"$cmoc_python" -m mypy src reference/src
PYTHONDEVMODE=1 PYTHONWARNINGS="error::ResourceWarning" "$cmoc_python" -m pytest test -ra -m "not real_path_integration"
```

## Tips

### Ctrl+S によるターミナルロック

ターミナルに Ctrl+S を入力するとプロセスの実行が止まってしまう。
Ctrl+S はエディタ上で連打するようなショートカットなので、かなり誤爆しやすい。
そのくせ、誤爆すると数時間停止に気づかないこともザラ。

`~/.bashrc` に以下を追記すれば Ctrl+S によるターミナルロックを無効化出来る。
```bash
# Disable terminal locking by Ctrl+S 
if [[ -t 0 ]]; then
    stty stop undef
    stty start undef
fi
```
