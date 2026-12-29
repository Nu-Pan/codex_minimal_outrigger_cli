"""quota と一時障害の回復確認に使う応答、指示文と起動パラメータの定義。"""

from pathlib import Path

from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import render_sd_node_as_markdown
from reference.prompt_builder.complete_prompt import build_complete_prompt
from reference.request_builder.basic import (
    AgentCallParameter,
    FileAccessMode,
)

PROBE_RESPONSE = "OK"


def build_quota_availability_probe_request(
    agent_call_cwd: Path,
) -> AgentCallParameter:
    """Codex CLI の回復確認用 agent call を構築する。"""
    path_context = AgentCallPathContext(agent_call_cwd=agent_call_cwd)
    prompt = build_complete_prompt(
        context="利用制限や一時的な障害で Codex CLI を利用できなくなり、作業の再開を待っています。",
        task=f"`{PROBE_RESPONSE}` だけを 1 回返してください。",
        goal="呼び出し元がこの応答だけで Codex CLI を再び利用できるか判断できること。",
        scope="""
        - 引用符、装飾、説明は付けないこと。追加の調査や作業を行わないこと
        """,
        file_access_mode=FileAccessMode.READONLY,
        path_context=path_context,
        enable_feedback_reporting=True,
        # NOTE 利用可否の観測だけが目的なので調査用の policy は含めない
    )
    return AgentCallParameter(
        agent_call_kind=build_quota_availability_probe_request.__name__,
        file_access_mode=FileAccessMode.READONLY,
        prompt=render_sd_node_as_markdown(*prompt),
        structured_output_schema_path=None,
        agent_call_cwd=path_context.agent_call_cwd,
        # NOTE 短い応答による可用性確認には文書検索を使わない。
        enable_document_search_mcp=False,
    )
