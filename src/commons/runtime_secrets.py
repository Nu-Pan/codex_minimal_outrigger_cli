"""共有設定、feedback、通知に含めない秘密情報を文字列から識別する。"""

import re

_PRIVATE_KEY_LABEL = (
    r"(?:ENCRYPTED |RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY(?: BLOCK)?"
)
_KEY_BOUNDARY = re.compile(rf"-----(BEGIN|END) ({_PRIVATE_KEY_LABEL})-----")
_ASSIGNMENT = (
    r"(?:api[_-]?key|access[_-]?token|password|client[_-]?secret)[ \t]*=[ \t]*"
)
_QUOTED_START = re.compile(rf"""(?i)\b{_ASSIGNMENT}["']""")
# エスケープは二文字で読み、引用の直後に値が連結されていれば終端と見なさない。
_QUOTED_CREDENTIAL = re.compile(
    rf"(?i)\b{_ASSIGNMENT}"
    r"""(?:"(?:[^"\\\r\n]|\\[^\r\n])*+"|'(?:[^'\\\r\n]|\\[^\r\n])*+')"""
    r"""(?![a-z0-9_'"\\])"""
)
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "authorization",
        # 継続行と、値の直前で改行された Basic・Bearer はヘッダーと一緒に伏せる。
        re.compile(
            r"(?i)\bAuthorization[ \t]*:"
            r"(?:[ \t]*\r?\n(?=(?:Basic|Bearer)[ \t]))?"
            r"[^\r\n]*(?:\r?\n[ \t]+[^\r\n]*)*"
        ),
    ),
    (
        "credential",
        re.compile(rf"(?i)\b(?:bearer[ \t]+[a-z0-9._~+/-]+=*|{_ASSIGNMENT}[^\s&;]+)"),
    ),
    (
        "credential",
        re.compile(
            r"(?<![A-Za-z0-9])(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|"
            r"github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,})"
        ),
    ),
)


def contains_secret(value: str) -> bool:
    """共有・表示前に、部分的な秘密鍵を含む既知の形式を検出する。"""
    # 設定と通知では、置換できる形式でも原文を使わない。
    return bool(_KEY_BOUNDARY.search(value)) or any(
        pattern.search(value) for _, pattern in _SECRET_PATTERNS
    )


def _mask_private_keys(value: str) -> tuple[str, int | None]:
    # 隣り合う開始・終了だけを対にし、別の鍵の境界を内部に巻き込まない。
    boundaries = _KEY_BOUNDARY.finditer(value)
    parts = []
    offset = 0
    for start in boundaries:
        end = next(boundaries, None)
        if start[1] != "BEGIN" or end is None or end[1] != "END" or start[2] != end[2]:
            return "[REDACTED:private_key]", None
        parts.append(value[offset : start.start()])
        offset = end.end()
    count = len(parts)
    parts.append(value[offset:])
    return "[REDACTED:private_key]".join(parts), count


def mask_secrets(value: str) -> tuple[str, int | None]:
    """置換後の本文と件数を返す。境界不明なら本文全体を伏せ、件数を None にする。"""
    # 鍵の境界は、ヘッダーや代入の置換で隠れる前に確認する。
    masked, count = _mask_private_keys(value)
    if count is None:
        return masked, None

    # エスケープを含む引用値を先に処理し、終端不明の値を空白で切らない。
    if '"' in masked or "'" in masked:
        masked, quoted = _QUOTED_CREDENTIAL.subn("[REDACTED:credential]", masked)
        if _QUOTED_START.search(masked):
            return "[REDACTED:credential]", None
        count += quoted
    for kind, pattern in _SECRET_PATTERNS:
        masked, replacements = pattern.subn(f"[REDACTED:{kind}]", masked)
        count += replacements
    return masked, count
