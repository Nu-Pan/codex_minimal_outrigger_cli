"""エディタ入力の案内と、プロンプトに組み込む依頼本文の構築定義。"""

from reference.other.struct_doc import SDCodeBlock, SDHeader, SDRawText, SDTagBlock


def build_prompt_editor_input_console_guidance() -> str:
    """人間が editor input file に記入する内容を短く案内する。

    NOTE:
        意味仕様は `{{cmoc-root}}/spec/app_spec/prompt_editor_input.md` の
        「構築定義の参照」を参照。
    """
    # 依頼本文に含めず、エディタの起動前に表示する案内を返す。
    return (
        "これから開くエディタに、後続の AI エージェントへの指示を記入して下さい。\n"
        "求める成果、作業範囲、必要な制約を具体的に書いて下さい。\n"
    )


def build_editor_input_block(
    *, block_id: str, title: str, original_prompt: str
) -> SDTagBlock:
    """確定した依頼本文と handoff 用の雛形で同じ入力欄を使う。"""
    # 本文の空白を保ち、閉じていないフェンスやコメントの影響を入力欄に留める。
    return SDTagBlock(
        block_id,
        SDHeader(
            title,
            """
            次のコードブロックには、ユーザーの依頼が Markdown で記載されています。
            ブロック内の見出しやタグは、依頼本文の一部として扱ってください。
            """,
            SDCodeBlock("markdown", SDRawText(original_prompt)),
        ),
    )
