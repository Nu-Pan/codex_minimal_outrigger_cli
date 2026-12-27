# [SPC-000599] cmoc 開発環境

## [SPC-000600] 責務境界

本書は、VS Code 拡張と Python 環境の準備、依存関係の追加、および pip の操作に必要な条件を定め、検索用コンポーネントを準備する公開入口へ案内する。

構築済み環境での既存 test と品質検査の選択・実行・完了判定・報告は、`{{cmoc-root}}/spec/dev_rule/test_execution.md` の「cmoc の test・品質検査実行手順」を正本とする。テストタブ用の pytest 連携設定と操作手順は、同文書の「VS Code のテストタブから実行する」に従う。通常の test 実行だけを理由として、本書を事前に読む必要はない。

## [SPC-000601] 基本環境

- WSL2 Ubuntu 24.04 on Windows 11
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

- python3>=3.12.3 を前提とする
- システムワイドの `python3` の直接使用は原則禁止（例外として venv 作成時のみ使用可）
- 環境を構築する `{{work-root}}` は開発対象の worktree とし、そこで `pyproject.toml` と `.venv` を扱う。起動した cmoc の配置先からは決めない
- 環境構築後の Python インタプリタは `{{work-root}}/.venv/bin/python` を使う。検証時は対象 worktree を優先して構築済みの interpreter を選ぶ [SPC-000613]
- pip は `{{work-root}}/.venv/bin/python -m pip` を使う

## [SPC-000605] 仮想環境の管理

### [SPC-000606] `{{work-root}}/.venv` の新規作成

```bash
cd "{{work-root}}"
/usr/bin/python3 -m venv .venv
```

### [SPC-000607] `{{work-root}}/.venv` へのパッケージインストール

権限昇格付きでの実行が必要なら、ユーザーに依頼すること。

```bash
cd "{{work-root}}"
./.venv/bin/python -m pip install -e '.[dev]'
```

### [SPC-000608] `{{work-root}}/.venv` への新規パッケージ追加

- `pyproject.toml` に依存関係を追記する
- その後、上記のインストール手順を実行する

## [SPC-000609] 文書検索のセットアップ

検索用コンポーネントのセットアップは、処理対象の work-root で `cmoc doctor` を実行して行う。利用者に別途の検索専用セットアップ操作を要求しない。doctor を起動するための事前環境と、doctor が準備・修復する範囲は、`{{cmoc-root}}/spec/app_spec/doctor_preprocess.md` の「共通実行環境の検証」「検索用コンポーネントの準備と検査」に従う。

コンポーネントの採用・検証・配置は、`{{cmoc-root}}/spec/app_spec/document_search.md` の「初期方式と推論の失敗」「検索用コンポーネントの検証契約」「identity と保存先」に従う。開発で依存を更新する場合も同じ契約を満たす。受入確認と性能調整の境界は、同文書の「製品受入条件」「設定と未確定事項」を参照する。
