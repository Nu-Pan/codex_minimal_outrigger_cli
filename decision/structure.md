# [DEC-000057] decision のファイル構成

cmoc 自身の `decision/` では、決定の内容に応じて次のようにファイルを使い分ける。cmoc を利用する他のリポジトリには、この構成を求めない。

| ファイル | 記述する内容 |
|---|---|
| `vision.md` | cmoc の存在目的と、仕組みを評価する基準 |
| `concept.md` | 目的を実現するための基本的な考え方 |
| `method.md` | 各コンセプトを実現する具体的な仕組み |
| `workflow.md` | 人間がサブコマンドを組み合わせて開発を進める手順 |
| `subcommand.md` | 各サブコマンドの役割と期待する動作 |
| `reference.md` | reference への委任先と委ねる範囲 |
| `constraints.md` | cmoc のコンセプトと外部のツールや実行環境との整合を取るための判断 |
| `structure.md` | cmoc 自身の decision のファイル構成 |
| `misc.md` | 上記のいずれにも当てはまらない個別の決定 |
