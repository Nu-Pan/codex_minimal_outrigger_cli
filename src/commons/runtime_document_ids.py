"""decision の形式検証と両 join で共用する見出し・参照の抽出。"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Literal

from markdown_it import MarkdownIt
from markdown_it.rules_inline.backticks import backtick
from markdown_it.rules_inline.state_inline import StateInline

type Location = tuple[str, int]
type Reference = tuple[str, str]
type Problem = dict[str, str | int]

_ID = re.compile(r"\[(DEC|SPC)-[0-9]{6}\]")
_REFERENCE = re.compile(r"\[(?:DEC|SPC)-[^\[\]\r\n]*\]")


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
        parser = MarkdownIt("commonmark").enable(["table", "strikethrough"])
        parser.inline.ruler.at("backticks", _mark_code)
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
            if token.children and "`" in body:
                masked = list(body)
                for child in token.children:
                    if child.type == "code_inline":
                        start, end = child.meta["span"]
                        masked[start:end] = re.sub(r"[^\n]", " ", body[start:end])
                body = "".join(masked)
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
            for ref in _REFERENCE.finditer(body, offset):
                self.references[source, ref[0]].append(
                    (path, line + body.count("\n", 0, ref.start()))
                )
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
