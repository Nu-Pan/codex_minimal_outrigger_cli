"""構造化文書の Markdown renderer 単体の整形挙動を検証する。

根拠:
- {{work-root}}/reference/src/reference/other/struct_doc.py
"""

from collections.abc import Callable

import pytest
from reference.other.struct_doc import (
    SDCodeBlock,
    SDHeader,
    SDPolicy,
    SDRawText,
    SDTagBlock,
    render_sd_node_as_markdown,
)


def test_render_sd_node_as_markdown_collapses_consecutive_blank_lines() -> None:
    """Markdown rendererが連続blank lineを一つへ縮約することを検証する。"""
    doc = SDHeader(
        "root",
        "first\n\n\n   \nsecond",
    )

    rendered = render_sd_node_as_markdown(doc)

    assert "\n\n\n" not in rendered
    assert rendered == "# root\n\nfirst\n\nsecond\n"


def test_render_sd_node_as_markdown_collapses_code_block_blank_lines() -> None:
    """固定文のコードブロックでは連続する空行を一つにまとめる。"""
    doc = SDHeader("root", SDCodeBlock("text", "first\n\n\nsecond"))

    rendered = render_sd_node_as_markdown(doc)

    assert rendered == "# root\n\n```text\nfirst\n\nsecond\n```\n\n"


def test_raw_text_preserves_whitespace_between_formatted_blocks() -> None:
    """入力の先頭・末尾の改行を見出しやタグの区切りと独立に保つ。"""
    body = "\n\tfirst\r\n \n\n\tsecond\u2028third  \n\n"
    raw = SDRawText(body)
    doc = SDTagBlock(
        "target",
        SDHeader("input", "    before\n\n\n    example", raw),
        SDHeader("next", "    after"),
    )

    assert render_sd_node_as_markdown(raw) == body
    assert (
        f"# input\n\nbefore\n\nexample\n\n{body}\n\n# next\n\nafter\n\n</cmoc_block>"
        in render_sd_node_as_markdown(doc)
    )


def test_raw_code_block_preserves_body_and_extends_fence() -> None:
    """コードフェンスの長さを決めるときも入力は整形しない。"""
    body = "    A\r\n\n\n    ````\u2028B\n"

    rendered = render_sd_node_as_markdown(SDCodeBlock("text", SDRawText(body)))

    assert rendered == f"`````text\n{body}\n`````\n"


def test_render_sd_node_as_markdown_uses_fence_longer_than_dynamic_body() -> None:
    """本文の backtick 列が外側の code block を閉じないことを検証する。"""
    body = "before\n```\ninside\n````\nafter"

    rendered = render_sd_node_as_markdown(SDHeader("root", SDCodeBlock("text", body)))

    assert rendered == f"# root\n\n`````text\n{body}\n`````\n\n"


def test_sd_tag_block_renders_variadic_roots_and_generates_its_reference() -> None:
    """参照 block を可変長 root として描画し、対応する参照表記を生成する。"""
    block = SDTagBlock("target", SDHeader("body", "content"))

    rendered = render_sd_node_as_markdown(
        SDHeader("map", block.ref_tag),
        block,
    )

    assert block.ref_tag == '<cmoc_ref target="target"/>'
    assert '<cmoc_block id="target">' in rendered
    assert "# body" in rendered.splitlines()
    assert "## body" not in rendered.splitlines()


def test_sd_tag_block_accepts_pre_rendered_markdown_as_opaque_child() -> None:
    """描画済み文字列 child を外側で再検査せずそのまま埋め込む。"""
    pre_rendered = '# rendered\n\n\n<cmoc_ref target="inner-target"/>\n'

    rendered = render_sd_node_as_markdown(
        SDHeader("map", '<cmoc_ref target="outer-target"/>'),
        SDHeader(
            "container",
            SDTagBlock("outer-target", SDRawText(pre_rendered)),
        ),
    )

    assert (
        f'<cmoc_block id="outer-target">\n\n{pre_rendered}\n</cmoc_block>\n'
    ) in rendered


@pytest.mark.parametrize(
    ("roots", "expected_counts"),
    [
        pytest.param(
            [SDHeader("map", '<cmoc_ref target="missing"/>')],
            {'<cmoc_ref target="missing"/>': 1},
            id="missing-target",
        ),
        pytest.param(
            [
                SDTagBlock("duplicate", SDHeader("first", "body")),
                SDTagBlock("duplicate", SDHeader("second", "body")),
            ],
            {'<cmoc_block id="duplicate">': 2},
            id="duplicate-block-id",
        ),
        pytest.param(
            [SDHeader("map", '<cmoc_ref target="target" />')],
            {'<cmoc_ref target="target" />': 1},
            id="invalid-reference-syntax",
        ),
    ],
)
def test_render_sd_node_as_markdown_does_not_validate_references(
    roots: list[SDHeader | SDTagBlock], expected_counts: dict[str, int]
) -> None:
    """参照先欠落、block id 重複、不正な参照記法をそのまま render する。"""
    rendered = render_sd_node_as_markdown(*roots)

    for fragment, count in expected_counts.items():
        assert rendered.count(fragment) == count


@pytest.mark.parametrize("exception", [(), ("例外事項",)])
def test_sd_policy_renders_only_non_empty_categories_in_fixed_order(
    exception: tuple[str, ...],
) -> None:
    """SDPolicy は説明と存在するカテゴリだけを所定順で描画する。"""
    rendered = render_sd_node_as_markdown(
        SDHeader(
            "policy",
            SDPolicy(
                what_is_this="規定の説明",
                require=("必須事項",),
                prohibit=("禁止事項",),
                allow=("許容事項",),
                exception=exception,
                supplemental=("補足事項",),
            ),
        )
    )

    assert [
        line
        for line in rendered.splitlines()
        if line in {"**必須**", "**禁止**", "**許容**", "**例外**", "**補足情報**"}
    ] == [
        "**必須**",
        "**禁止**",
        "**許容**",
        *(["**例外**"] if exception else []),
        "**補足情報**",
    ]
    assert "規定の説明" in rendered
    assert "- 必須事項" in rendered
    assert "- 禁止事項" in rendered
    assert "- 許容事項" in rendered
    assert "- 補足事項" in rendered
    if exception:
        assert "- 例外事項" in rendered
        assert "同じ policy 内の **必須**、**禁止**、**許容** のみに対して優越する" in (
            rendered
        )
        assert rendered.index("優越する") < rendered.index("\n**必須**\n")
    else:
        assert "**例外**" not in rendered
        assert "優越する" not in rendered


@pytest.mark.parametrize(
    ("constructor", "context"),
    [
        pytest.param(
            lambda: SDHeader("root", object()),
            "title=root",
            id="sd-header",
        ),
        pytest.param(
            lambda: SDTagBlock("root", object()),
            "block_id=root",
            id="sd-tag-block",
        ),
    ],
)
def test_struct_nodes_reject_an_invalid_single_child(
    constructor: Callable[[], object], context: str
) -> None:
    """単一の不正 child は構築対象を示す TypeError で拒否する。"""
    with pytest.raises(TypeError, match=context):
        constructor()
