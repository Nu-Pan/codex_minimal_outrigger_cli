# Codex Minimal Outrigger CLI（cmoc）で最初の相談を始める

## 1. 環境を用意する

Windows 11 の WSL2（Ubuntu 26.04 LTS）で、以下を準備します。

- 相談対象のリポジトリでコミットできるように Git を設定します。
- Codex CLI を導入し、利用するモデルプロバイダーに必要な認証を済ませます。
- 入力用に `code`、`nano`、`vim`、`vi` のいずれかを `PATH` から起動できるようにします。cmoc はこの順で選びます。
- Ubuntu 標準の Python 3.14 系で `venv` を使えるようにします。

## 2. cmoc をインストールする

以下の `/path/to/...` は実際のパスに置き換え、最後まで同じ端末で実行します。
まず、cmoc 自身のリポジトリ直下で仮想環境を作ります。

```bash
cd /path/to/codex_minimal_outrigger_cli
/usr/bin/python3 -m venv .venv
./.venv/bin/python --version
```

`Python 3.14.x` と表示されたら、同じ場所で依存パッケージをインストールし、cmoc の `bin` を `PATH` に加えます。

```bash
./.venv/bin/python -m pip install -e '.[dev]'
export PATH="$PWD/bin:$PATH"
```

## 3. 相談対象のリポジトリを準備する

相談対象の Git リポジトリの main worktree（通常はクローンしたディレクトリ）のルートに移ります。
Codex CLI が使う `$CODEX_HOME`（未設定なら `$HOME/.codex`）がディレクトリとして存在すると、`OK` と表示されます。

```bash
cd /path/to/project
test -d "${CODEX_HOME-$HOME/.codex}" && echo OK
```

`OK` を確認したら、ここで `cmoc doctor` を実行します。設定ファイル `.cmoc/gt/config.json` がなければ生成され、環境の準備に伴う追跡対象の変更は自動でコミットされます。

```bash
cmoc doctor
echo $?
```

## 4. 最初の相談をする

`cmoc doctor` が正常終了したこと（終了コード `0`）を確認してから、同じ場所で実行します。

```bash
cmoc decision assist
```

開いたエディタに相談内容を書き、ファイルを保存して閉じます。

> 検索機能を追加したいです。何を要求として残し、どこまでエージェントに任せるとよいですか？

初回の処理が成功すると、同じ会話の対話画面（TUI）が開き、回答を確認できます。
