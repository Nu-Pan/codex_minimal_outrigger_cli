"""`cmoc decision plan` の read-only TUI workload。"""

from reference.request_builder.decision.format import build_decision_format_request
from reference.request_builder.decision.plan.launch_tui import (
    build_decision_plan_request,
)

from cmoc_runtime import (
    load_config,
    repo_root,
    run_cli_subcommand,
    run_codex_exec,
    run_codex_tui,
    start_subcommand_step,
    work_root,
)
from commons.prompt_editor_input import (
    ORIGINAL_PROMPT_PLACEHOLDER,
    collect_prompt_editor_input,
    edit_prompt_editor_input,
    ensure_prompt_editor_roots_ignored,
    reserve_prompt_editor_input,
)
from commons.runtime_decision_validation import require_decision_validation
from commons.runtime_paths import reuse_root_queries


def cmoc_decision_plan_impl() -> None:
    """CLI runtime を通して decision plan を実行する。"""
    # 形式検証と初回の調査には同じ実行 ID を使う。
    run_cli_subcommand(
        _cmoc_decision_plan_body,
        pre_log_check=ensure_prompt_editor_roots_ignored,
        command_name="decision plan",
        command_argv=["cmoc", "decision", "plan"],
        tui_process=True,
        total_steps=6,
    )


def _cmoc_decision_plan_body() -> None:
    """入力された decision 調査指示から Codex TUI を起動する。"""
    # 両 root だけを同じ探索から導出し、editor・agent 呼び出しへ結果を持ち越さない。
    with reuse_root_queries():
        root = repo_root()
        current_root = work_root()

    # decision 調査契約を含む完全 prompt の skeleton を handoff ガイドに使う。
    # {{work-root}}/spec/app_spec/sub_command/decision_plan.md
    start_subcommand_step(
        2, "完全プロンプトの skeleton を構築", "build prompt skeleton"
    )
    input_path = reserve_prompt_editor_input(root)
    complete_prompt_skeleton = build_decision_plan_request(
        ORIGINAL_PROMPT_PLACEHOLDER,
    ).prompt
    assert complete_prompt_skeleton is not None

    start_subcommand_step(3, "decision 調査指示を入力", "edit investigation")
    edit_prompt_editor_input(
        root,
        input_path,
        complete_prompt_skeleton,
    )
    instruction = collect_prompt_editor_input(
        root,
        input_path,
    )

    # 依頼本文は調査の会話だけに渡す。形式修正は main の保存内容をそのまま扱う。
    start_subcommand_step(4, "decision の形式を検証・修正", "validate decision")
    output = run_codex_exec(
        build_decision_format_request(root, "plan"),
        root=root,
        config=load_config(current_root),
        purpose="decision plan format",
    )
    require_decision_validation(root, output)
    start_subcommand_step(5, "TUI 起動パラメータを構築", "build TUI parameter")
    parameter = build_decision_plan_request(instruction)
    start_subcommand_step(
        6, "初回 exec と対話再開を起動", "launch initial exec and resume"
    )
    run_codex_tui(
        parameter,
        root=root,
        config=load_config(current_root),
        purpose="decision plan",
    )
