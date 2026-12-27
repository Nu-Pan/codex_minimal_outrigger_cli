# [SPC-000587] コーディング規則

## [SPC-000588] 基本

- cmoc は Python を基本として実装する。例外として、`{{cmoc-root}}/spec/app_spec/document_search.md` の「初期方式と推論の失敗」が定める推論処理には JavaScript を認める。分類・同期・保存・MCP へ例外を広げない
- Python のコーディングスタイルは PEP 8 を遵守する
- 命名、責務、入出力を明確に保つ
- オーバーエンジニアリングを避け、要求を満たすために必要な範囲の変更にとどめる

## [SPC-000589] cwd を表す識別子

cwd を表す内部識別子には、cwd の主体または具体的な役割を含める。

- 呼び出される agent call に設定する cwd は `agent_call_cwd` とする
- cmoc process 自身の cwd は `cmoc_process_cwd` とする
- 同じスコープで複数の agent call を扱う場合は、必要に応じて `probe_agent_call_cwd` のように agent call の役割も含める
- 値の具体的な役割が分かっている場合は、`run_worktree` や `main_worktree` のような名前を優先する
- `Path.cwd()` や `subprocess.run(cwd=...)` など、Python または利用ライブラリが定める API 名は変更しない

## [SPC-000590] 型ヒント

- 型注釈は、`{{work-root}}/src` と `{{work-root}}/reference/src` にある関数・メソッドの引数と戻り値に必須とする
- `{{work-root}}/test` は、型注釈の必須範囲に含めない
- `Any` は外部境界など必要な局所範囲に限って許容し、型付け済みの値へ不必要に流出させない
- 型エラーは実装または正確な型注釈で解消する
- 広範な `type: ignore`、根拠のない `cast`、`Any`、または検査対象からの除外によって型エラーを隠してはいけない
- 型チェッカーと実行時挙動を揃えるため、`from __future__ import annotations` は使わない

## [SPC-000591] import のルール

- 実行に使う Python 環境 [SPC-000613] にかかわらず、開発中は対象の `{{work-root}}/src` と `{{work-root}}/reference/src` を import の探索先とする
- 可能なら `.` を起点とする相対 import を行う
- 循環参照は、まずモジュール分割や構造調整で回避を試みる
- どうしても回避不能な場合のみ `TYPE_CHECKING` を使ってよい

## [SPC-000592] docstring

- docstring の機械検査対象は、`{{work-root}}/src` と `{{work-root}}/reference/src` の公開 module・class・function・method とする
- private helper と `{{work-root}}/test` は、この機械検査を必須としない
- docstring は Google style に従う
- シグネチャや型注釈を言い換えるだけの説明は避ける。Google style を成立させるために必要な構造は、冗長とは扱わない
- コードだけでは役割を読み取りにくい対象には説明を残す。説明の有用性は人手で判断する
- 補足説明は、対象が docstring を持てる場合は docstring 内の `NOTE` に、持てない場合は `NOTE` コメントに書く

## [SPC-000593] 機械検査の限界

Ruff・mypy の検査に成功しても、`Any` の必要性や docstring の有用性が保証されるわけではない。

## [SPC-000594] コメントと言語

- コメントは基本的に日本語で書く
- 変数名・型名などの識別子は日本語に訳さなくてよい
- 英単語のままの方が伝わりやすい場合は、無理に日本語へ訳さない
- 文字コードに起因するトラブルシューティングの支障を避けるため、ログメッセージは英語で書く
- 関数内では、処理のまとまりごとに、その内容をコメントで簡潔に説明する
    - 関数の先頭のコードブロックにも、`#` によるコメントを付ける。`"""` による docstring と混同して省略しない
- 特定のコードブロックへの補足は、そのブロックに隣接するコメントに書く

## [SPC-000595] 非公開の識別子

- 非公開の識別子とは、定義した範囲の外へ公開しない識別子を指す。例えば、モジュール外やクラス外に公開しないものが該当する
- 非公開の識別子には、先頭に `_` を付ける
