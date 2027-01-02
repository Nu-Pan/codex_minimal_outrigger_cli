import json
from hashlib import sha256
from io import StringIO
from pathlib import Path

from _codex_support import codex_arg_value, codex_override_config
from markdown_it import MarkdownIt
from reference.other.struct_doc import render_sd_node_as_markdown
from reference.prompt_builder.policy.request_review import build_request_review_policy
from reference.request_builder.common.quota_probe import (
    PROBE_RESPONSE,
    build_quota_availability_probe_request,
)

from commons.runtime_config import write_config
from config.cmoc_config import CodexCallConfig, CodexModelProviderConfig


def split_prompt_fences(prompt: str) -> tuple[str, dict[str, list[str]]]:
    """規定の検査用に、フェンス外の文面と、言語ごとに出現順でまとめた原文を返す。"""
    # Markdown と同じ LF・CRLF・CR だけで行を数え、入力の改行は変換しない。
    with StringIO(prompt, newline="") as source:
        lines = source.readlines()

    # token.content では改行が LF に変わるため、位置だけを使って原文を切り出す。
    fences: dict[str, list[str]] = {}
    for token in MarkdownIt().disable("inline").parse(prompt):
        if token.type == "fence":
            start, end = token.map
            assert lines[end - 1].rstrip("\r\n") == token.markup
            body = "".join(lines[start + 1 : end - 1])
            fences.setdefault(token.info, []).append(body)
            lines[start:end] = ["\n"] * (end - start)
    return "".join(lines), fences


def _unique_definitions(pairs: list[tuple[str, str]]) -> dict[str, str]:
    # JSON も辞書にする前の組を受け取り、同値の重複も検出する。
    definitions = dict(pairs)
    assert len(definitions) == len(pairs), f"duplicate placeholder: {pairs}"
    assert all(isinstance(value, str) for value in definitions.values())
    return definitions


def assert_prompt_roots(
    prompt: str, repo_root: Path, work_root: Path
) -> dict[str, str]:
    """末尾の両 root を照合し、作業固有の値も含む定義をトークンごとに返す。"""
    # 依頼本文の同名見出しや別の JSON 入力を定義と取り違えない。
    _, heading, section = prompt.rpartition("\n# place holder definition\n")
    assert heading
    if section.lstrip("\n").startswith("- "):
        pairs = []
        for line in section.strip("\n").split("\n"):
            assert line.startswith("- ")
            token, value = line[2:].split(" = ", 1)
            pairs.append((token, value))
        definitions = _unique_definitions(pairs)
    else:
        # パス中のバッククォートに応じてフェンスの長さが変わる。
        instruction, fences = split_prompt_fences(section)
        assert instruction.strip() == "値の中にあるプレースホルダは再置換しないこと。"
        assert set(fences) == {"json"}
        [payload] = fences["json"]
        definitions = json.loads(payload, object_pairs_hook=_unique_definitions)

    # root が同じ場合も両方の定義が必要。
    assert definitions["{{repo-root}}"] == str(repo_root)
    assert definitions["{{work-root}}"] == str(work_root)
    return definitions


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


def assert_request_review_policy(instructions: str, *, selected: bool) -> None:
    """入力例を除いた指示で、対話用の共通規定を下位の見出しまで照合する。"""
    # 見出しの重複と、見出しを伴わずに別の箇所へ混入した本文も検出する。
    _, policy = build_request_review_policy()
    heading, body = render_sd_node_as_markdown(policy).strip().split("\n\n", 1)
    assert instructions.splitlines().count(heading) == selected
    assert instructions.count(body) == selected
    if not selected:
        return

    # 次の同階層の見出しまでを委任先と照合し、判断の見直しと承認の扱いを確かめる。
    fundamental = instructions.split('<cmoc_block id="fundamental_policy">', 1)[1]
    fundamental = fundamental.split("</cmoc_block>", 1)[0]
    review = fundamental.split(heading + "\n", 1)[1].split("\n# ", 1)[0].strip()
    assert review == body
    reconsider, judgment = review.split("## 人間の判断が必要な場合\n")
    assert "補足や指摘を受けたとき" in reconsider
    assert "根拠に基づいて判断を見直す" in reconsider
    assert "一律の事前承認を求めない" in judgment


def assert_assist_investigation(prompt: str, scope: str) -> None:
    """初回の調査範囲と、相談中に補足された場合の再確認を区別する。"""
    # 共通規定に似た記述があっても、相談固有の指示を所定の節で確認する。
    assert "関連する decision・reference・spec の現在の原文を判断の根拠とする" in scope
    rules = prompt.split("# 相談と編集の判断基準\n", 1)[1].split("\n# ", 1)[0]
    assert "補足や指摘を受けたら関連する原文を確かめ直す" in rules
    assert "仕様から実装の現状や不具合の有無を断定しない" in rules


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


def successful_answer(request):
    """設定や指示を検査する Fake でも、各作業の出力検証を通す。"""
    # 同じ設定で異なる出力を求める場合は、builder が指定した schema で回答例を選ぶ。
    if request.agent_call_kind == build_quota_availability_probe_request.__name__:
        return PROBE_RESPONSE
    if request.structured_output_schema_path is None:
        return "確認済み"
    answers = {
        "decision/apply/build_request.json": {
            "status": "completed",
            "report": "確認済み",
        },
        "realization/refactor/file_review_and_fix.json": {
            "status": "completed",
            "changed_paths": [],
            "report": "変更不要",
        },
        "common/conflict_resolution.json": {"status": "resolved", "report": "統合済み"},
        "common/primary_report_review.json": {
            "result": {
                "status": "no_findings",
                "outcomes": [],
                "verification": [],
                "findings": [],
            }
        },
        "feedback/report/normalize_issue.json": {"existing_issue_id": None},
    }
    relative = request.structured_output_schema_path.relative_to(
        reference_schema_path()
    )
    return json.dumps(answers[relative.as_posix()])


def assert_output_schema(argv, root, expected):
    """Fake の起動時点で schema の指定回数・保存先・保存本文を照合する。"""
    # 出力を要求しない call への指定や、同じ引数の二重指定も検出する。
    assert argv.count("--output-schema") == (expected is not None)
    if expected is not None:
        path = Path(argv[argv.index("--output-schema") + 1])
        assert path == root / ".cmoc/gu/schema" / f"{sha256(expected).hexdigest()}.json"
        assert path.read_bytes() == expected


def configure_join(root, config):
    """両 join の共有設定だけを、ほかの作業と区別できる値にする。"""
    # CLI からの読込を通すため、テスト用リポジトリの設定に保存する。
    config.codex.model_providers["shared"] = CodexModelProviderConfig(
        {"base_url": "https://shared.invalid/v1", "env_key": "SHARED_AUTH"}
    )
    config.codex.agent_calls["build_merge_conflict_resolution_request"] = (
        CodexCallConfig("shared", "shared-model", "shared-effort")
    )
    write_config(root / ".cmoc/gt/config.json", config)


def assert_join_call(call, root, source, target):
    """競合解消の各回で、統合元・統合先と共有設定を Fake の入力で確かめる。"""
    # 作業先は各 join で独立に確認し、そこへ両 commit を正しい向きで渡す。
    prompt = call["prompt"]
    definitions = assert_prompt_roots(prompt, root, call["cwd"])
    assert definitions["{{source_commit}}"] == source
    assert definitions["{{target_commit}}"] == target
    assert "# file access policy (join_conflict_resolution)" in prompt
    assert (
        "index を更新せず、作業結果を未コミットで残す"
        in objective_sections(prompt)["scope"]
    )

    # 再検査に基づく依頼でも、同じ設定・tool・出力形式を使う。
    argv = call["argv"]
    assert codex_arg_value(argv, "--model") == "shared-model"
    overrides = codex_override_config(argv)
    assert overrides["model_provider"] == "shared"
    assert overrides["model_reasoning_effort"] == "shared-effort"
    assert overrides["model_providers"] == {
        "shared": {"base_url": "https://shared.invalid/v1", "env_key": "SHARED_AUTH"}
    }
    assert {
        name for name, server in overrides["mcp_servers"].items() if server["enabled"]
    } == {"cmoc_feedback"}
    assert_output_schema(
        argv,
        root,
        reference_schema_path("common/conflict_resolution.json").read_bytes(),
    )
