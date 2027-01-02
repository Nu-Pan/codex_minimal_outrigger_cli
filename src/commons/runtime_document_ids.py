"""decision の形式検証と両 join で共用する見出し・参照の抽出。"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Literal

from markdown_it import MarkdownIt
from markdown_it.parser_block import ParserBlock, RuleFuncBlockType
from markdown_it.rules_block import StateBlock, lheading, paragraph
from markdown_it.rules_inline.backticks import backtick
from markdown_it.rules_inline.image import image
from markdown_it.rules_inline.state_inline import StateInline
from markdown_it.token import Token

type Location = tuple[str, int]
type Reference = tuple[str, str]
type Problem = dict[str, str | int]

_ID = re.compile(r"\[(DEC|SPC)-[0-9]{6}\]")
_REFERENCE = re.compile(r"\[(?:DEC|SPC)-[^\[\]\r\n]*\]")
_BLOCK_NESTING_LIMIT = 100


class _DocumentBlocks(ParserBlock):
    """入れ子の上限で本文が読み飛ばされる前に検査を止める。"""

    def tokenize(self, state: StateBlock, startLine: int, endLine: int) -> None:
        # markdown-it は上限に達すると、リストの後の見出しも含め末尾まで飛ばす。
        # 空行やインデントが戻った行は、この階層で読むべき本文ではない。
        if state.level >= _BLOCK_NESTING_LIMIT:
            line = state.skipEmptyLines(startLine)
            if line < endLine and state.sCount[line] >= state.blkIndent:
                raise ValueError(
                    f"Markdown block nesting limit reached at line {line + 1}"
                )

        # リスト一段で二階層を使うため、ブロックだけ default preset と同じ深さまで許す。
        # インライン解析には commonmark の再帰制限を残す。
        previous = state.md.options.maxNesting
        state.md.options.maxNesting = _BLOCK_NESTING_LIMIT
        try:
            super().tokenize(state, startLine, endLine)
        finally:
            state.md.options.maxNesting = previous


def _with_content_line(rule: RuleFuncBlockType) -> RuleFuncBlockType:
    # 段落と下線付き見出しは、全角空白だけの行なども strip して inline を作る。
    def parse(state: StateBlock, start: int, end: int, silent: bool) -> bool:
        # 引用符やリスト記号を除いた行を取得できるのは、親ブロックの解析中だけ。
        matched = rule(state, start, end, silent)
        if not matched or silent:
            return matched

        # 開始・inline・終了のうち、本文の開始行だけを原文の位置に合わせる。
        inline = state.tokens[-2]
        if inline.map and inline.content:
            while start + 1 < inline.map[1]:
                if state.getLines(start, start + 1, state.blkIndent, False).strip():
                    break
                start += 1
            inline.map[0] = start
        return True

    return parse


def _mark_code(state: StateInline, silent: bool) -> bool:
    # 元の表記と改行を保持するため、parser が認識した code span の位置だけを記録する。
    start = state.pos
    count = len(state.tokens)
    matched = backtick(state, silent)
    if (
        not silent
        and len(state.tokens) > count
        and state.tokens[-1].type == "code_inline"
    ):
        state.tokens[-1].meta["span"] = (start, state.pos)
    return matched


def _mark_image(state: StateInline, silent: bool) -> bool:
    # 画像の代替テキストは「![」の直後を起点に別の StateInline で解析される。
    label_start = state.pos + len("![")
    matched = image(state, silent)
    if matched and not silent:
        state.tokens[-1].meta["label_start"] = label_start
    return matched


def _mark_code_positions(children: list[Token], mask: bytearray, base: int = 0) -> None:
    # 入れ子の画像でも、コードの範囲を最上位の inline token の位置に戻す。
    for child in children:
        if child.type == "code_inline":
            start, end = child.meta["span"]
            mask[base + start : base + end] = b"\x01" * (end - start)
        elif child.type == "image" and child.children:
            _mark_code_positions(child.children, mask, base + child.meta["label_start"])


@dataclass
class DocumentIds:
    """定義位置と、参照元項目・参照先の組ごとの位置を区別して集める。"""

    definitions: dict[str, list[Location]] = field(
        default_factory=lambda: defaultdict(list)
    )
    references: dict[Reference, list[Location]] = field(
        default_factory=lambda: defaultdict(list)
    )
    problems: list[Problem] = field(default_factory=list)

    def add(self, path: str, text: str, role: Literal["decision", "spec"]) -> None:
        """GFM の見出しと本文を読み、コード中の ID と表題中の参照を区別する。"""
        # table・取り消し線も対象にし、リンク化など表示用の変換は行わない。
        parser = MarkdownIt("commonmark")
        parser.block = _DocumentBlocks()
        parser.enable(["table", "strikethrough"])
        parser.block.ruler.at("paragraph", _with_content_line(paragraph))
        parser.block.ruler.at("lheading", _with_content_line(lheading))
        parser.inline.ruler.at("backticks", _mark_code)
        parser.inline.ruler.at("image", _mark_image)
        tokens = parser.parse(text)
        prefix = "DEC" if role == "decision" else "SPC"
        heading = False
        source = path
        line = 1
        for index, token in enumerate(tokens):
            if token.map:
                line = token.map[0] + 1
            if token.type not in {"inline", "html_block"}:
                continue
            body = token.content
            # inline code を読み飛ばして後続の ID を先頭に繰り上げない。
            offset = 0
            if index and tokens[index - 1].type == "heading_open":
                heading = True
                match = _ID.match(body)
                if match and match[1] == prefix:
                    source = match[0]
                    self.definitions[source].append((path, line))
                    offset = match.end()
                else:
                    source = f"{path}:{line}"
                    self.problems.append(
                        _problem(
                            (path, line), f"Missing or invalid {prefix} heading ID."
                        )
                    )
            # コードを空白に置換すると、その前後の括弧から原文にない参照が生じる。
            # 原文で照合し、参照の括弧がコード中にある候補を除く。
            in_code = None
            if token.children and "`" in body:
                in_code = bytearray(len(body))
                _mark_code_positions(token.children, in_code)
            for ref in _REFERENCE.finditer(body, offset):
                if in_code is not None and (
                    in_code[ref.start()] or in_code[ref.end() - 1]
                ):
                    continue
                # 直前の参照からの改行だけを数え、コード内の改行も含める。
                line += body.count("\n", offset, ref.start())
                offset = ref.end()
                self.references[source, ref[0]].append((path, line))
        if text.strip() and not heading:
            self.problems.append(
                _problem((path, 1), "Nonblank document has no heading.")
            )

    def decision_problems(self) -> list[Problem]:
        """全ファイルの定義が確定した後に、重複と未解決の DEC 参照を加える。"""
        # SPC の存在や決定内容の意味は検査しない。
        problems = self.problems.copy()
        for item, locations in self.definitions.items():
            if len(locations) > 1:
                problems.extend(
                    _problem(loc, f"Duplicate heading ID {item}.") for loc in locations
                )
        for (_, target), refs in self.references.items():
            if (
                target.startswith("[DEC-")
                and len(self.definitions.get(target, ())) != 1
            ):
                problems.extend(
                    _problem(loc, f"Unresolved reference {target}.") for loc in refs
                )
        return problems


def _problem(location: Location, message: str) -> Problem:
    # 検証 MCP の公開 schema に従って位置を返す。
    return {"path": location[0], "line": location[1], "message": message}
