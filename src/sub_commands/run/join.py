"""`cmoc run join` の公開 CLI と共通 join lifecycle の接続。"""

from cmoc_runtime import run_cli_subcommand
from commons.runtime_run_join import join_editing_run


def cmoc_run_join_impl() -> None:
    """停止した active editing run の取り込みを実行する。"""
    # 自動 join と同じ処理を、独立した最外側 invocation として起動する。
    run_cli_subcommand(
        join_editing_run,
        command_name="run join",
        command_argv=["cmoc", "run", "join"],
        doctor_preprocess=False,
        total_steps=6,
    )
