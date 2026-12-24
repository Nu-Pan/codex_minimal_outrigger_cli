# [DEC-000057] decision のファイル構成

cmoc 自身の `decision/` では、決定の内容に応じて次のようにファイルを使い分ける。cmoc を利用する他のリポジトリには、この構成を求めない。

| ファイル | 記述する内容 |
|---|---|
| `vision.md` | cmoc の存在目的と、仕組みを評価する基準 |
| `concept.md` | 目的を実現するための基本的な考え方 |
| `method.md` | 各コンセプトを実現する具体的な仕組み |
| `workflow.md` | 人間がサブコマンドを組み合わせて開発を進める手順 |
| `subcommand.md` | 各サブコマンドの役割と期待する動作 |
| `files.md` | 四区分の配置と編集者、reference への委任の原則、項目の識別と参照、decision の形式修正 |
| `agent_call.md` | エージェントの作業先・権限・指示と文書検索、呼び出し設定と障害からの回復、結果の受理と報告 |
| `session.md` | session と編集 run による作業の隔離、成果の取り込みと復旧 |
| `testing.md` | cmoc 自身のテストで確かめる範囲と Fake Codex CLI・Real Codex CLI の使い分け |
| `guarantees.md` | 各機能で維持する動作、例外や失敗時に守る条件、cmoc 自身の開発と検証に関する要求 |
| `reference.md` | reference への委任先と委ねる範囲 |
| `constraints.md` | cmoc のコンセプトと外部のツールや実行環境との整合を取るための判断 |
| `considered_alternative.md` | cmoc であえて採用しなかった案とその理由 |
| `structure.md` | cmoc 自身の decision のファイル構成 |
