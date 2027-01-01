"""対話の新規起動で、ガイド作成から初回 exec まで同じ main worktree を使う。"""

from collections.abc import Callable
from pathlib import Path

from basic.acp import AgentCallParameter

from .prompt_editor_input import (
    ORIGINAL_PROMPT_PLACEHOLDER,
    collect_prompt_editor_input,
    edit_prompt_editor_input,
    ensure_prompt_editor_roots_ignored,
    reserve_prompt_editor_input,
)
from .runtime_cli import defer_update_notice, run_cli_subcommand, start_subcommand_step
from .runtime_codex_tui import run_codex_tui
from .runtime_config import load_config
from .runtime_errors import CmocError
from .runtime_paths import repo_root, reuse_root_queries, work_root

_InitialBuilder = Callable[[str], AgentCallParameter]


def run_editor_tui(command: str, builder: _InitialBuilder, *, purpose: str) -> None:
    """共通前処理とエディタ入力を経て、指定された対話を開始する。"""
    # 初回と自動移行先を一つのサブコマンド実行として記録する。
    run_cli_subcommand(
        _start_tui,
        builder,
        purpose,
        pre_log_check=ensure_prompt_editor_roots_ignored,
        command_name=command,
        command_argv=["cmoc", *command.split()],
        tui_process=True,
        total_steps=5,
    )


def _check_main(parameter: AgentCallParameter, main_worktree: Path) -> None:
    # ガイドや入力を別の作業先へ流用せず、builder の戻り値をそのまま使う。
    if parameter.agent_call_cwd != main_worktree:
        raise CmocError(
            "対話の作業先が main worktree と一致しません。",
            ["Git の worktree 登録と起動元を確認してください。"],
            f"expected: {main_worktree}, agent_call_cwd: {parameter.agent_call_cwd}",
        )


def _start_tui(builder: _InitialBuilder, purpose: str) -> None:
    # 設定は起動元から取得し、入力保存と対話は main に固定する。
    with reuse_root_queries():
        root = repo_root()
        config_root = work_root()

    # エディタ待機中の引き渡しには、依頼本文だけを未確定としたガイドを渡す。
    start_subcommand_step(
        2, "完全プロンプトの skeleton を構築", "build prompt skeleton"
    )
    input_path = reserve_prompt_editor_input(root)
    skeleton = builder(ORIGINAL_PROMPT_PLACEHOLDER)
    _check_main(skeleton, root)
    assert skeleton.prompt is not None
    start_subcommand_step(3, "オリジナルプロンプトを入力", "edit original prompt")
    with defer_update_notice():
        edit_prompt_editor_input(root, input_path, skeleton.prompt)
    instruction = collect_prompt_editor_input(root, input_path)

    # 確定した本文を同じ builder に渡し、再度作業先を照合してから起動する。
    start_subcommand_step(4, "TUI 起動パラメータを構築", "build TUI parameter")
    parameter = builder(instruction)
    _check_main(parameter, root)
    start_subcommand_step(
        5, "初回 exec と対話再開を起動", "launch initial exec and resume"
    )
    run_codex_tui(
        parameter, root=root, config=load_config(config_root), purpose=purpose
    )
