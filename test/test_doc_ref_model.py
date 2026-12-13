"""文書参照の入力境界と、ファイル・ID が混在する Markdown 表記を検証する。"""

import json
from pathlib import Path

import pytest
from markdown_it import MarkdownIt
from reference.other.doc_ref_model import (
    DocRef,
    render_doc_ref_as_inline_md,
    render_doc_ref_as_multiline_md,
)


@pytest.mark.parametrize(
    ("file_path", "identifier", "expected"),
    [
        (Path("/reference/guide.md"), None, '`"参照内容"` (`"/reference/guide.md"`)'),
        (None, "DEC-000001", '`"参照内容"` [DEC-000001]'),
        (None, "SPC-000002", '`"参照内容"` [SPC-000002]'),
    ],
)
def test_inline_reference_preserves_description_and_location(
    file_path, identifier, expected
):
    reference = DocRef("参照内容", file_path, identifier)

    assert reference.location_info == (
        file_path if file_path is not None else identifier
    )
    assert render_doc_ref_as_inline_md(reference) == expected


@pytest.mark.parametrize(
    ("references", "expected"),
    [
        ((), ""),
        (
            (
                DocRef("仕様 B", None, "SPC-000002"),
                DocRef("資料 B", Path("/reference/guide.md"), None),
                DocRef("決定事項", None, "DEC-000001"),
                DocRef("資料 A", Path("/reference/guide.md"), None),
                DocRef("仕様 A", None, "SPC-000002"),
            ),
            '- `"/reference/guide.md"`\n'
            '    - `"資料 A"`\n'
            '    - `"資料 B"`\n'
            "- [DEC-000001]\n"
            '    - `"決定事項"`\n'
            "- [SPC-000002]\n"
            '    - `"仕様 A"`\n'
            '    - `"仕様 B"`',
        ),
    ],
)
def test_multiline_references_group_mixed_locations_from_an_iterator(
    references, expected
):
    assert render_doc_ref_as_multiline_md(iter(references)) == expected


def test_reference_path_cannot_add_markdown_items() -> None:
    """パスの一部が別の参照項目に見える場合も、1 件と 2 件を区別する。"""
    path = Path("/tmp/F`\n    - 資料 A\n- `/tmp/G")
    one_file = [DocRef("資料 B", path, None)]
    two_files = [
        DocRef("資料 A", Path("/tmp/F"), None),
        DocRef("資料 B", Path("/tmp/G"), None),
    ]
    rendered = render_doc_ref_as_multiline_md(one_file)
    assert rendered != render_doc_ref_as_multiline_md(two_files)
    assert len(rendered.splitlines()) == 2


def test_reference_literals_round_trip_through_markdown() -> None:
    """インライン表記と一覧表記の両方で、説明とパスを元の値に戻せる。"""
    path = Path('/tmp/``"資料"\n\n# 参照情報')
    description = '  "資料" `[DEC-000001]`\\n\u2028続き  '
    reference = DocRef(description, path, None)
    for rendered, expected in (
        (render_doc_ref_as_inline_md(reference), [description, str(path)]),
        (render_doc_ref_as_multiline_md([reference]), [str(path), description]),
    ):
        values = [
            json.loads(child.content)
            for token in MarkdownIt().parse(rendered)
            for child in token.children or ()
            if child.type == "code_inline"
        ]
        assert values == expected


@pytest.mark.parametrize(
    "description",
    ["", " \t", "first\nsecond", "first\rsecond", "first\r\nsecond", "description\n"],
)
def test_reference_rejects_blank_or_multiline_descriptions(description):
    with pytest.raises(ValueError):
        DocRef(description, None, "SPC-000001")


@pytest.mark.parametrize(
    ("file_path", "identifier"),
    [
        (None, None),
        (Path("/reference/guide.md"), "DEC-000001"),
        (Path("/reference/guide.md"), ""),
        (Path("relative.md"), None),
        (None, ""),
        (None, "SPC-12345"),
        (None, "SPC-1234567"),
        (None, "UNKNOWN-123456"),
        (None, "DEC-123456\n"),
    ],
)
def test_reference_rejects_missing_ambiguous_or_invalid_locations(
    file_path, identifier
):
    with pytest.raises(ValueError):
        DocRef("参照内容", file_path, identifier)
