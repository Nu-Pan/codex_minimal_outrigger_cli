# [SPC-000596] cmoc コード設計

## [SPC-000597] CLI まわり

CLI は Typer で実装し、エントリーポイントから引数解釈までを `{{work-root}}/src/main.py` が担う。各末端サブコマンドの本命処理は、コマンドの階層に沿った `{{work-root}}/src/sub_commands/{{sub command name}}.py` に分ける。Typer 関数は対応する処理を呼び出すだけにする [DEC-000122]。

例えば、`cmoc session fork` の本命処理は、`{{work-root}}/src/sub_commands/session/fork.py` に関数 `cmoc_session_fork_impl` として実装する。`{{work-root}}/src/main.py` の対応する Typer 関数は、`cmoc_session_fork_impl` の呼び出しだけを行う。

## [SPC-000598] 共通系

realization 内で複数のサブコマンドが共用する処理は、開発対象の `{{work-root}}/src/commons` に置く [DEC-000080]。作業先の照合、設定、指示文、出力 schema など、reference に委ねた定義 [DEC-000019] は同じ worktree の委任先を直接利用し、共通化のために `src` へ移したり複製したりしない [SPC-000267]。
