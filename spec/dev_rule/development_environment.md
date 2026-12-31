# [SPC-000599] cmoc 開発環境

## [SPC-000600] 責務境界

本書は、VS Code 拡張と Python 環境の準備、依存関係の追加、および pip の操作に必要な条件を定める。

構築済み環境での既存 test と品質検査の選択・実行・完了判定・報告は、cmoc のテストと品質検査の手順 [SPC-000610] を正本とする。テストタブ用の pytest 連携設定と操作手順は、VS Code でのテスト実行 [SPC-000618] に従う。通常の test 実行だけを理由として、本書を事前に読む必要はない。

## [SPC-000601] 基本環境

- Windows 11 上の WSL2 Ubuntu 26.04 LTS
- VS Code (with Remote Development Extension)
- `{{work-root}}/codex_minimal_outrigger_cli.code-workspace` を VS Code で開いた環境
- Microsoft の Python 拡張 (`ms-python.python`) を WSL 側にインストールし、有効にした環境
- Codex CLI が利用可能

## [SPC-000602] ファイルエンコード

- 原則として UTF-8 BOM なしで統一する
- ツールの都合による場合に限り、例外を許容する

## [SPC-000603] ファイル・ディレクトリ名の命名規則

- decision の要求や現行の spec に名前の指定がある場合は、その指定に従う [SPC-000269]
    - 例：`config.json`
- 一般的な標準仕様・規約などで定められている場合は、それに従う
    - 例：`*.code-workspace`, `AGENTS.md`
- 指定がない場合は、スネークケースとする
    - 例：`sub_commands`

## [SPC-000604] Python 実行環境

実行・開発・検証に使う Python は、基本環境 [SPC-000601] の Ubuntu 標準の 3.14 系に固定する。パッチバージョンの更新は許容する。

- システムワイドの `python3` の直接使用は原則禁止（例外として venv 作成時のみ使用可）
- 環境を構築する `{{work-root}}` は cmoc 自身を開発する worktree とし、その直下にプロジェクト仮想環境 `.venv` を置く。起動した cmoc の配置先からは決めない
- 依存関係は `{{work-root}}/pyproject.toml` で管理し、`project.requires-python` の値は文字列 `==3.14.*` とする
- 環境構築後の Python インタプリタは `{{work-root}}/.venv/bin/python` を使う。検証時は対象 worktree を優先して構築済みの interpreter を選ぶ [SPC-000613]
- pip は `{{work-root}}/.venv/bin/python -m pip` を使う

## [SPC-000605] 仮想環境の管理

### [SPC-000606] `{{work-root}}/.venv` の新規作成

```bash
cd "{{work-root}}"
/usr/bin/python3 -m venv .venv
./.venv/bin/python --version
```

表示されたバージョンが Python 実行環境 [SPC-000604] で指定した系列に属することを確認してから、パッケージをインストールする。

### [SPC-000607] `{{work-root}}/.venv` へのパッケージインストール

権限昇格付きでの実行が必要なら、ユーザーに依頼すること。

```bash
cd "{{work-root}}"
./.venv/bin/python -m pip install -e '.[dev]'
```

### [SPC-000608] `{{work-root}}/.venv` への新規パッケージ追加

- `pyproject.toml` に依存関係を追記する
- その後、上記のインストール手順を実行する
