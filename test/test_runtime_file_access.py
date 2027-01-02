"""FileAccessMode の永続化値を検証する。

根拠:
- {{work-root}}/reference/src/reference/request_builder/basic.py

全 mode での起動引数の共通性と未知 mode の拒否は test_runtime_codex_profile.py で検証する。
"""

from basic.acp import FileAccessMode


def test_file_access_mode_values_are_json_ready() -> None:
    """FileAccessMode の永続化値は JSON schema 側と共有できる文字列にする。"""
    assert FileAccessMode.READONLY.value == "readonly"
    assert FileAccessMode.DECISION_ASSIST.value == "decision_assist"
    assert FileAccessMode.TUI_WRITE.value == "tui_write"
    assert (
        FileAccessMode.SPEC_AND_REALIZATION_WRITE.value == "spec_and_realization_write"
    )
    assert FileAccessMode.DECISION_WRITE.value == "decision_write"
    assert FileAccessMode.REALIZATION_WRITE.value == "realization_write"
    assert FileAccessMode.JOIN_CONFLICT_RESOLUTION.value == "join_conflict_resolution"
    assert FileAccessMode.SPEC_WRITE.value == "spec_write"
