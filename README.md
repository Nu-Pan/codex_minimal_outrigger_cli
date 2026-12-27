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
2. python 仮想環境セットアップ
    ``` bash
    /usr/bin/python3 -m venv .venv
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

1. 対象リポジトリで `cmoc doctor` を実行し、設定と文書検索の準備を確認する。
2. 作業を始めるブランチで `cmoc session fork` を実行する。
3. 相談が必要なら `cmoc decision plan` を使う。エディタで依頼を確定すると、main worktree の decision を形式検証・修正し、読み取り専用の調査と対話に進む。形式修正は失敗時にも未コミットで残るので確認する。
4. 人間が固定する要求は `decision/` の Markdown に書き、必要な詳細は `reference/` に置く。採用した変更を session ブランチに commit し、作業ツリーとステージを clean にする。
5. `cmoc decision apply` を実行する。commit 済みの変更を基に、decision の形式検証・修正、`spec/` の仕様の同期、実装やテストの追従が順番に進む。plan の実行は任意で、対話内容は apply に渡らない。正常終了すると結果が session に自動で取り込まれる。
6. report と差分を確認し、採用する場合は `cmoc session join` で分岐元に取り込む。

apply が途中で止まったら、まず report で取り込み状況を確認する。未取り込みなら `cmoc run join` で確定済みの段階を取り込むか、`cmoc run abandon` で run を破棄する。失敗後に途中成果を取り込んでも次回の apply は前の比較始点から確認する。

個別の修正依頼には `cmoc tui` を使う。終了した対話は `cmoc resume <実行ID>` で再開できる。詳しい操作と復旧方法は [cmoc 使用方法](spec/app_spec/usage.md) を参照。

## 開発時の通常検証

```bash
.venv/bin/python -m ruff check src reference/src test
.venv/bin/python -m ruff format --check src reference/src test
.venv/bin/python -m mypy src reference/src
PYTHONDEVMODE=1 PYTHONWARNINGS="error::ResourceWarning" .venv/bin/python -m pytest test -ra -m "not real_path_integration"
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
