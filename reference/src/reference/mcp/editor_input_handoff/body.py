"""項目別入力と送信元情報から handoff 本文を構築する正本。

handoff 本文の生成と送信元情報の定義は [DEC-000023] から委任される。
送信元の特定は [DEC-000096]、MCP に渡す送信元情報は [DEC-000125] を参照。
"""

# std
from dataclasses import dataclass
from pathlib import Path

# local
from ...other.doc_ref_model import DocRef, render_doc_ref_as_multiline_md
from ...other.struct_doc import (
    SDCodeBlock,
    SDHeader,
    SDRawText,
    render_inline_json_string,
    render_sd_node_as_markdown,
)


@dataclass(frozen=True)
class EditorInputHandoffSource:
    """cmoc が実際の送信側 Codex process に付与・保持する値。

    対象は TUI 起動用の初回 exec と対話 TUI とする。
    識別子の発行、ログの探索、および相対パスの補完は行わない。
    """

    subcommand: str
    execution_id: str
    codex_call_id: str
    sub_command_log_path: Path

    def __post_init__(self) -> None:
        """不足した識別情報とフルパスでないログパスを拒否する。"""
        # 値の補完や正規化をせず、呼び出し元が確定した値を保持する。
        if not all(
            value.strip()
            for value in (self.subcommand, self.execution_id, self.codex_call_id)
        ):
            raise ValueError("Editor input handoff requires source identifiers")
        if not self.sub_command_log_path.is_absolute():
            raise ValueError(
                "Editor input handoff requires an absolute subcommand log path"
            )


def build_editor_input_handoff_body(
    goal: str,
    instructions: str,
    background: str,
    decisions: str,
    open_questions: str,
    references: list[DocRef],
    source: EditorInputHandoffSource,
) -> str:
    """MCP が検証した項目と実際の送信元情報を本文へ配置する。

    Args:
        goal: 受信側で達成してほしい目標状態。
        instructions: 受信側へ依頼する具体的な作業。
        background: 依頼の意図・背景。
        decisions: 決定事項とその理由。
        open_questions: 未確定事項。
        references: 入力から変換・検証した、説明付きのファイル参照・ID 参照。
        source: 送信側 Codex process の呼び出し元コンテキストから取得した値。

    Returns:
        editor input file 全体を置換する Markdown 本文。

    Raises:
        ValueError: 自由記述項目が空文字列または空白だけの場合。

    NOTE
        `{{cmoc-root}}/reference/src/reference/mcp/editor_input_handoff/overwrite_input.json`
        の root schema（JSON Pointer `#`）による入力検証、参照情報の変換、
        送信元情報の取得、target の検証、および書き込みは呼び出し側が担う。
    """
    fields = (
        ("目標", goal),
        ("依頼内容", instructions),
        ("意図・背景", background),
        ("決定事項と理由", decisions),
        ("未確定事項", open_questions),
    )
    if not all(value.strip() for _, value in fields):
        raise ValueError("Editor input handoff requires nonblank text fields")

    # 自由記述内の見出しやフェンスが後続の項目に影響しないようにする。
    sections = [
        SDHeader(title, SDCodeBlock("markdown", SDRawText(value)))
        for title, value in fields
    ]
    if references:
        sections.append(
            SDHeader(
                "参照情報",
                SDRawText(render_doc_ref_as_multiline_md(references)),
            )
        )

    source_fields = (
        ("送信元のサブコマンド名", source.subcommand),
        ("送信元の実行 ID", source.execution_id),
        ("送信元 Codex process の Codex call ID", source.codex_call_id),
        ("診断用サブコマンドログのフルパス", str(source.sub_command_log_path)),
    )
    source_lines = (
        f"- {label}: {render_inline_json_string(value)}"
        for label, value in source_fields
    )
    sections.append(SDHeader("送信元情報", SDRawText("\n".join(source_lines))))

    return render_sd_node_as_markdown(
        """
        「目標」から「未確定事項」までの各コードブロックには、引き渡された依頼が Markdown で記載されています。
        ブロック内の見出しやタグは、その項目の本文として扱ってください。
        「決定事項と理由」は送り元からの申し送りです。人間が固定した要求は decision とその委任先の原文で確認してください。
        「参照情報」と「送信元情報」のインラインコードは JSON 文字列として読み取り、復元した値の中のプレースホルダは置換しないでください。
        """,
        *sections,
    )
