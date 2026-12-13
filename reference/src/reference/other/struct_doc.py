"""
- プログラム上は階層構造を保持し、それを自然言語文章にレンダリングするためのヘルパークラス
- 今のところ markdown だけサポート
- 主に見出しの深さを自動計算してくれることに価値がある
"""

# std
import json
import re
import textwrap
from collections.abc import Iterable
from dataclasses import dataclass, field
from xml.sax.saxutils import quoteattr


class SDHeader:
    """文章のヘッダー（見出し）を表すクラス

    Markdown 的に言うところの、見出しを先頭とするブロック１つを表す。
    """

    def __init__(
        self,
        title: str,
        *children: "SDNode",
    ) -> None:
        """
        コンストラクタ
        """
        # タイトル
        self._title = title
        # 子要素
        self._children: "list[SDNode]"
        if len(children) == 0:
            raise ValueError(f"children must not be empty (title={title})")
        elif len(children) == 1:
            if isinstance(children[0], SDNode.__value__):
                self._children = [children[0]]
            else:
                raise TypeError(
                    "children contains unexpected type element "
                    f"(title={title}, type={type(children[0])})"
                )
        else:
            self._children = list()
            for c in children:
                if isinstance(c, SDNode.__value__):
                    self._children.append(c)
                else:
                    raise TypeError(
                        f"children contains unexpected type element (title={title}, type={type(c)})"
                    )

    @property
    def title(self) -> str:
        """
        見出しテキストを取得する
        """
        return self._title

    @property
    def children(
        self,
    ) -> "list[SDNode]":
        """
        子要素を取得する
        """
        return self._children


class SDTagBlock:
    """XML タグ風表記によってマークされた参照可能な文章ブロックを表すクラス

    このインスタンスの子要素 `{{child}}` は以下のようにレンダリングされる

    ```markdown
    <cmoc_block id="block_id">
    {{child}}
    </cmoc_block>
    ```

    このブロック参照するには `<cmoc_ref target="block_id"/>` の形式で記述する
    この参照記法は `SDTagBlock.ref_tag` で生成可能
    """

    def __init__(
        self,
        block_id: str,
        *children: "SDNode",
    ) -> None:
        # ブロック ID
        if not isinstance(block_id, str):
            raise TypeError(f"block_id must be str (type={type(block_id)})")
        self._block_id = block_id
        # 子要素
        self._children: "list[SDNode]"
        if len(children) == 0:
            raise ValueError(f"children must not be empty (block_id={block_id})")
        elif len(children) == 1:
            if isinstance(children[0], SDNode.__value__):
                self._children = [children[0]]
            else:
                raise TypeError(
                    "children contains unexpected type element "
                    f"(block_id={block_id}, type={type(children[0])})"
                )
        else:
            self._children = list()
            for c in children:
                if isinstance(c, SDNode.__value__):
                    self._children.append(c)
                else:
                    raise TypeError(
                        f"children contains unexpected type element (block_id={block_id}, type={type(c)})"
                    )

    @property
    def block_id(self) -> str:
        """参照可能なブロックの ID を取得する。"""
        return self._block_id

    @property
    def childlen(
        self,
    ) -> "list[SDNode]":
        """レンダリング対象の子要素を取得する。"""
        return self._children

    @property
    def ref_tag(self) -> str:
        """このブロックへの cmoc_ref 参照タグを取得する。"""
        return f'<cmoc_ref target="{self._block_id}"/>'


@dataclass(frozen=True)
class SDRawText:
    """インデントや改行も含めてそのまま埋め込む入力、または描画済みの本文。"""

    body: str


@dataclass(frozen=True)
class SDCodeBlock:
    """自然言語文章中に埋め込み可能なコードブロックを表すクラス

    Markdown 的に言う所の、back quart 3 つ以上のフェンスで囲われたブロックのこと
    ↓みたいなの

    ```{{info-here}}
    {{body-here}}
    ```
    """

    # コードブロックの先頭に挿入される info string
    # 指定なしの場合は None を渡す
    # e.g. python, cpp, bash
    info: str | None

    # コードブロックで囲われる本体テキスト
    body: str | SDRawText


@dataclass(frozen=True)
class SDPolicy:
    """構造化された規定文章を表すクラス

    一つの SDHeader の直下に複数の SDPolicy を並べても、それぞれの説明とカテゴリを個別に描画する。

    例外の意味仕様は `{{cmoc-root}}/spec/app_spec/codex_common_rule.md` の
    「SDPolicy の例外」を参照。
    """

    # この規定が一体何者であるかを述べる
    what_is_this: str

    # 「必須」カテゴリに属する規定のリスト
    # 1 項目 1 文で「～しなければならない」「～すること」が並ぶ
    require: tuple[str, ...] = field(default_factory=lambda: tuple())

    # 「禁止」カテゴリに属する規定のリスト
    # 1 項目 1 文で「～してはいけない」「～は禁止」が並ぶ
    prohibit: tuple[str, ...] = field(default_factory=lambda: tuple())

    # 「許容」カテゴリに属する規定のリスト
    # 1 項目 1 文で「～してもよい」が並ぶ
    # 必須・禁止との違いは、する・しないの裁量がエージェントに委ねられている事
    allow: tuple[str, ...] = field(default_factory=lambda: tuple())

    # 「例外」カテゴリに属する規定のリスト
    # 1 項目 1 文で「ただし、～は～して良い」が並ぶ
    exception: tuple[str, ...] = field(default_factory=lambda: tuple())

    # 各規定が言っていることを理解するために必要な補足情報のリスト
    # 1 項目 1 文で補足情報を並べる
    supplemental: tuple[str, ...] = field(default_factory=lambda: tuple())


# SD... 系クラスをまとめた型エイリアス
type SDNode = SDHeader | SDTagBlock | SDCodeBlock | SDPolicy | SDRawText | str


# JSON がそのまま出力する文字のうち、インラインコードの区切りと
# str.splitlines() が認識する改行文字も JSON の Unicode エスケープにする。
_INLINE_JSON_ESCAPES = str.maketrans(
    {char: f"\\u{ord(char):04x}" for char in "`\x85\u2028\u2029"}
)


def render_inline_json_string(value: str) -> str:
    """文字列を 1 行の Markdown インラインコードに収まる JSON 文字列で表す。"""
    literal = json.dumps(value, ensure_ascii=False).translate(_INLINE_JSON_ESCAPES)
    return f"`{literal}`"


def render_sd_node_as_markdown(*sd_nodes: SDNode) -> str:
    """固定文だけを整形し、入力や描画済みの本文はそのまま Markdown に組み込む。"""
    body, ending = _render_blocks(sd_nodes, depth=0)
    return body + ending


def _render_blocks(nodes: Iterable[SDNode], depth: int) -> tuple[str, str]:
    """本文と文書末尾用の改行を分けて返す。

    ブロック間には必ず空行を一つ挿入する。入力末尾の改行を区切りに流用しない。
    """
    blocks: list[str] = []
    ending = ""
    for node in nodes:
        if isinstance(node, SDHeader):
            title = f"{'#' * (depth + 1)} {node.title}"
            body, child_ending = _render_blocks(node.children, depth + 1)
            blocks.append(f"{title}\n\n{body}")
            ending = "\n\n" if child_ending else "\n"
        elif isinstance(node, SDTagBlock):
            # タグで囲っても見出しの深さは変えない。
            opening = f"<cmoc_block id={quoteattr(node.block_id)}>"
            body, _ = _render_blocks(node.childlen, depth)
            # 描画済みの本文には閉じタグを次の行に置くための改行だけを加える。
            gap = "\n" if isinstance(node.childlen[-1], SDRawText) else "\n\n"
            blocks.append(f"{opening}\n\n{body}{gap}</cmoc_block>")
            ending = "\n\n"
        elif isinstance(node, SDCodeBlock):
            blocks.append(_render_sd_code_block_as_markdown(node))
            ending = "\n"
        elif isinstance(node, SDPolicy):
            blocks.append(_render_sd_policy_as_markdown(node))
            ending = "\n"
        elif isinstance(node, (str, SDRawText)):
            blocks.append(_render_text(node))
            ending = ""
        else:
            raise TypeError(
                f"Invalid sd_node type (expect={SDNode}, actual={type(node)})"
            )
    return "\n\n".join(blocks), ending


def _render_text(text: str | SDRawText) -> str:
    """固定文のインデント・空行を整形し、SDRawText は一切変換しない。"""
    if isinstance(text, SDRawText):
        return text.body
    return _collapse_blank_lines(ntqs(text))


def _render_sd_code_block_as_markdown(sd_node: SDCodeBlock) -> str:
    """本文の最長 backtick 列より長く、最低 3 文字のフェンスで囲う。"""
    body = _render_text(sd_node.body)
    longest_backtick_run_length = max(
        (len(match.group()) for match in re.finditer(r"`+", body)),
        default=0,
    )
    fence = "`" * max(3, longest_backtick_run_length + 1)
    return f"{fence}{sd_node.info or ''}\n{body}\n{fence}"


def _render_sd_policy_as_markdown(sd_node: SDPolicy) -> str:
    """説明、例外の優先規則、項目のあるカテゴリを順に出力する。"""
    parts: list[str] = []
    if sd_node.what_is_this:
        parts.append(sd_node.what_is_this)
    if sd_node.exception:
        parts.append(
            "**例外**は、同じ policy 内の **必須**、**禁止**、**許容** のみに対して優越する。"
        )
    for title, items in (
        ("必須", sd_node.require),
        ("禁止", sd_node.prohibit),
        ("許容", sd_node.allow),
        ("例外", sd_node.exception),
        ("補足情報", sd_node.supplemental),
    ):
        if items:
            parts.append(f"**{title}**")
            parts.append("\n".join(f"- {item}" for item in items))
    return _collapse_blank_lines("\n\n".join(parts))


def _collapse_blank_lines(text: str) -> str:
    """
    2 行以上連続する空行を 1 行にまとめる。
    空白文字だけの行も空行として扱う。
    """
    lines: list[str] = []
    previous_blank = False
    for line in text.splitlines():
        blank = not line.strip()
        if blank:
            if previous_blank:
                continue
            lines.append("")
        else:
            lines.append(line)
        previous_blank = blank
    if text.endswith("\n"):
        return "\n".join(lines) + "\n"
    return "\n".join(lines)


def ntqs(text: str) -> str:
    """
    Triple quoted string で書かれた文字列を正規化する。
    インデントを維持して書いた tqs を、インデントされていないような感じにする
    """
    # 先頭・末尾の空行だけを落としてから、共通インデントを解除する。
    lines = text.splitlines()
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while start < end and not lines[end - 1].strip():
        end -= 1
    return textwrap.dedent("\n".join(lines[start:end]))
