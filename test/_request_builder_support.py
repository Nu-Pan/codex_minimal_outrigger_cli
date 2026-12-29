from pathlib import Path


def objective_sections(prompt: str) -> dict[str, str]:
    """実行時入力に含まれる見出しを拾わず、冒頭の依頼を項目ごとに返す。"""
    # 必須項目の後には、指定された任意項目だけが順に続く [SPC-000027]。
    objective, _ = prompt.split("</cmoc_block>", 1)
    opening, *parts = objective.split("\n# ")
    assert opening.strip() == '<cmoc_block id="objective">'
    sections = {}
    for part in parts:
        heading, body = part.split("\n", 1)
        assert heading not in sections and body.strip()
        sections[heading] = body.strip()
    optional = ("scope", "completion criteria", "non-goals")
    assert list(sections) == [
        "context",
        "task",
        "goal",
        *(name for name in optional if name in sections),
    ]
    return sections


def reference_schema_path(*parts: str) -> Path:
    """正本 schema の参照 path を返す。

    Args:
        *parts: `request_builder` からの schema 相対 path。

    Returns:
        指定した reference schema の path。
    """
    # 正本 schema をテストへ複製せず、{{work-root}}/reference/src/reference/request_builder/ を参照する。
    return (
        Path(__file__)
        .parents[1]
        .joinpath("reference", "src", "reference", "request_builder", *parts)
    )
