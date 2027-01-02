"""完全 prompt に共通する作業規定の構造と最終文面を検証する。"""

from pathlib import Path

import pytest
from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import (
    SDHeader,
    SDPolicy,
    SDTagBlock,
    render_sd_node_as_markdown,
)
from reference.prompt_builder.complete_prompt import build_complete_prompt
from reference.prompt_builder.policy.fundamental import build_fundamental_policy
from reference.request_builder.basic import FileAccessMode


@pytest.mark.parametrize("cmoc_basic_instruction", [False, True])
@pytest.mark.parametrize("mode", [FileAccessMode.SPEC_WRITE, FileAccessMode.READONLY])
def test_fundamental_policy_is_always_included_once(
    cli_repository: Path, cmoc_basic_instruction: bool, mode: FileAccessMode
) -> None:
    """基本説明の有無やアクセスモードを問わず、二つの規定を一度だけ渡す。"""
    # 共通の規定は基本説明の選択に依存しない。
    prompt = build_complete_prompt(
        context="応答を確認する。",
        task="短い応答を返すこと",
        goal="疎通を判断できること",
        file_access_mode=mode,
        path_context=AgentCallPathContext(agent_call_cwd=cli_repository),
        include_cmoc_basic_instruction=cmoc_basic_instruction,
    )
    (header,) = [
        node
        for block in prompt
        if isinstance(block, SDTagBlock) and block.block_id == "fundamental_policy"
        for node in block.childlen
        if isinstance(node, SDHeader) and node.title == "fundamental policy"
    ]
    skills, sandbox = header.children
    assert isinstance(skills, SDPolicy)
    assert isinstance(sandbox, SDPolicy)
    rendered = render_sd_node_as_markdown(*prompt)
    assert rendered.count(f"# file access policy ({mode.value})\n") == 1
    assert rendered.count("# fundamental policy\n") == 1
    assert rendered.count("作業指示とスキルの扱い") == 1
    _, expected = build_fundamental_policy()
    assert rendered.count(render_sd_node_as_markdown(expected).rstrip()) == 1
    assert "このプロンプトの指定に従う" in "\n".join(skills.require)
    assert "目的・範囲・入力・権限を変更" in "\n".join(skills.prohibit)
    assert "変更の要否・適合性・完了の判定基準" in "\n".join(skills.prohibit)
    assert "要求・手順に反しない範囲" in "\n".join(skills.allow)

    required = "\n".join(sandbox.require)
    assert "参照を許された範囲" in required
    assert "承認を求める前に" in required and "根拠を確認" in required
    assert "対象コマンドと理由を明示" in required
    assert "sandbox の有無や承認の結果にかかわらず" in required
    assert "この作業の範囲" in required
    assert "ファイルの読み書きの制限、個別の禁止事項を守る" in required
    allowed = "\n".join(sandbox.allow)
    assert "decision の要求として、対象コマンドの sandbox 外実行が必須" in allowed
    assert "明記されている場合に限り、承認を求めてよい" in allowed
    assert "この承認に基づいて" in allowed
    assert "承認されたコマンドとその子孫プロセスに限る" in allowed
    supplemental = "\n".join(sandbox.supplemental)
    assert "最初から sandbox が無効な場合" in supplemental
    assert "通常のコマンド実行に sandbox 外実行の申請は不要" in supplemental
    assert "decision が明示的に委ねた範囲でのみ" in supplemental
