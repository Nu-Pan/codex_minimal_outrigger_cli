"""decision の形式検証 MCP tool の公開定義。

検証処理と stdio server は、この定義を直接利用する realization として実装する。
初回の検証と修正後の再検証には、同じ MCP tool を使用する。
"""

VALIDATION_MCP_SERVER = "cmoc_decision_validation"
VALIDATION_TOOL_NAME = "validate"

VALIDATION_TOOL_DESCRIPTION = r"""
この call の work-root 内にある decision file 全体を、保存済みの最新内容で検証する。
ファイルは変更せず、検証対象を絞り込む引数も受け付けない。

検査規則は以下の通り

- GitHub Flavored Markdown の見出しと本文を検査する
- コードブロック・inline code 内は検査の対象外とする
- decision ファイルは 0 件でもよい
- decision ファイルは空白だけでもよい
- decision ファイルに空白以外の内容がある場合、Markdown 見出しが少なくとも 1 件必要

見出し

- 見出しの先頭には正規表現 `\[DEC-[0-9]{6}\]` に一致する ID が必要
- 先頭の inline code 内の ID は見出しの ID として使えない。コード部分を読み飛ばして後続の参照を見出しの ID に繰り上げない
- ID は decision 全体で一意とする
- ID の欠番は許容する

見出しの先頭の ID を除く表題と本文

- 正規表現 `\[DEC-[^\[\]\r\n]*\]` に一致する表記を decision への参照とする
- 各参照は、形式が正しい実在する見出しの ID 一つと完全に一致すること。全角数字などを変換して照合しない

決定内容の意味の妥当性、SPC 参照、外部リンクは検査しない。
修正前後で決定内容や参照先が保たれているかは検査しない。
"""

VALIDATION_TOOL_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

VALIDATION_TOOL_INPUT_SCHEMA: dict[str, object] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "description": (
        "引数なし。work-root は call の起動時に固定され、検証対象は decision file 全体。"
        "不正な引数は JSON-RPC の入力エラー（code: -32602）となる。"
    ),
    "additionalProperties": False,
    "properties": {},
}

VALIDATION_TOOL_OUTPUT_SCHEMA: dict[str, object] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "description": (
        "MCP result の structuredContent。content の text にも同じ JSON を返す。"
        "全対象の検証が正常終了した場合と、検証を完了できなかった場合を区別する。"
    ),
    "oneOf": [
        {
            "type": "object",
            "description": (
                "全対象の検証が正常終了した結果。問題の有無にかかわらず isError は false。"
            ),
            "additionalProperties": False,
            "required": ["status", "problems"],
            "properties": {
                "status": {"type": "string", "const": "ok"},
                "problems": {
                    "type": "array",
                    "description": (
                        "検出した問題の全件。空配列だけが、機械的に検査した規則への違反がないことを表す。"
                        "決定内容の意味の妥当性を保証するものではない。"
                    ),
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["path", "line", "message"],
                        "properties": {
                            "path": {
                                "type": "string",
                                "minLength": 1,
                                "description": "問題がある decision file の work-root 相対の POSIX path。",
                            },
                            "line": {
                                "type": "integer",
                                "minimum": 1,
                                "description": "問題箇所の1始まりの行番号。",
                            },
                            "message": {
                                "type": "string",
                                "pattern": r"\S",
                                "description": "違反した規則と、修正箇所を判断するための説明。",
                            },
                        },
                    },
                },
            },
        },
        {
            "type": "object",
            "description": (
                "列挙・読み取り等に失敗し、検証を完了できなかった結果。isError は true。"
                "部分的な検証結果を問題なしとして返さず、problems も併記しない。"
            ),
            "additionalProperties": False,
            "required": ["status", "message"],
            "properties": {
                "status": {"type": "string", "const": "error"},
                "message": {
                    "type": "string",
                    "pattern": r"\S",
                    "description": "検証を完了できなかった理由。",
                },
            },
        },
    ],
}
