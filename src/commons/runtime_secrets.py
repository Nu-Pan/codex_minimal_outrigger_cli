"""共有設定、feedback、通知に含めない秘密情報を文字列から識別する。"""

import re

_PRIVATE_KEY_LABEL = (
    r"(?:ENCRYPTED |RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY(?: BLOCK)?"
)
_KEY_BOUNDARY = re.compile(rf"-----(?:BEGIN|END) {_PRIVATE_KEY_LABEL}-----")
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key",
        re.compile(
            rf"-----BEGIN ({_PRIVATE_KEY_LABEL})-----.*?-----END \1-----",
            re.DOTALL,
        ),
    ),
    (
        "authorization",
        re.compile(r"(?i)\bAuthorization\s*:\s*[^\r\n]+"),
    ),
    (
        "credential",
        re.compile(
            r"(?i)\b(?:bearer[ \t]+[a-z0-9._~+/-]+=*|"
            r"(?:api[_-]?key|access[_-]?token|password|client[_-]?secret)[ \t]*=[ \t]*"
            r"""(?:"[^"\r\n]+"|'[^'\r\n]+'|[^\s&;]+))"""
        ),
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


def mask_secrets(value: str) -> tuple[str, int] | None:
    """秘密情報を置換して件数とともに返す。置換範囲が不明なら None を返す。"""
    # まとまりの大きな秘密情報を先に置換し、同じ箇所を重複して数えない。
    masked = value
    count = 0
    for kind, pattern in _SECRET_PATTERNS:
        masked, replacements = pattern.subn(f"[REDACTED:{kind}]", masked)
        count += replacements
        # 別の置換で鍵の境界が隠れる前に、終端を特定できない入力を区別する。
        if kind == "private_key" and _KEY_BOUNDARY.search(masked):
            return None
    return masked, count
