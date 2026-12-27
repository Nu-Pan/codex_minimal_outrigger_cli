from pathlib import Path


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
