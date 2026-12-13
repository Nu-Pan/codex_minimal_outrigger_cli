"""完全 prompt の構築定義。"""

import json
import re

from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDCodeBlock, SDHeader, SDRawText, SDTagBlock
from reference.request_builder.basic import FileAccessMode

from .basic import PlaceholderMap

# local
from .policy.cmoc_basic import build_cmoc_basic_policy
from .policy.editor_input_handoff import build_editor_input_handoff_policy
from .policy.feedback_reporting import build_feedback_reporting_policy
from .policy.file_access import build_file_access_policy
from .policy.fundamental import build_fundamental_policy
from .policy.realization import build_realization_policy
from .policy.reference import build_reference_integrity_policy, build_reference_policy
from .policy.routing import build_routing_policy
from .policy.spec import build_spec_policy


def _merge_placeholder_definitions(
    destination: PlaceholderMap,
    source: PlaceholderMap,
) -> None:
    """同名 placeholder の異値上書きを拒否しながら定義を統合する。

    NOTE
        各 part は参照する placeholder だけを申告し、同じ文字列表現の重複は統合する。
        同名異値を後勝ちにすると call 内で path context が分裂するため拒否する。
    """
    for name, value in source.items():
        if name in destination and str(destination[name]) != str(value):
            raise ValueError(
                "Conflicting placeholder definition "
                f"(name={name}, current={destination[name]}, new={value})"
            )
        destination.setdefault(name, value)


def _placeholder_definitions(ph_map: PlaceholderMap) -> SDHeader:
    """置換値を固定文の整形に通さず、値と定義の区切りを一意に保つ。"""
    # そのまま一行で読める値だけなら、通常の箇条書きを使う。
    values = {f"{{{{{name}}}}}": str(value) for name, value in ph_map.items()}
    title = "place holder definition"
    if all(re.fullmatch(r"[\w./:-]+", value) for value in values.values()):
        lines = (f"- {key} = {value}" for key, value in values.items())
        return SDHeader(title, SDRawText("\n".join(lines)))

    # 改行・空白・Markdown 記号を含む値は、定義全体を一つの規則で読めるようにする。
    return SDHeader(
        title,
        "値の中にあるプレースホルダは再置換しないこと。",
        SDCodeBlock("json", SDRawText(json.dumps(values, indent=2))),
    )


def build_complete_prompt(
    *,
    task: str,
    scope: str | None = None,
    completion_criteria: str | None = None,
    non_goals: str | None = None,
    file_access_mode: FileAccessMode,
    path_context: AgentCallPathContext,
    aux_static_prompt: list[SDHeader | SDTagBlock] = list(),
    aux_dynamic_prompt: list[SDHeader | SDTagBlock] = list(),
    aux_placeholder_def: PlaceholderMap = dict(),
    cmoc_basic_instruction: bool = False,
    reference_policy: bool = False,
    reference_integrity_policy: bool = False,
    spec_policy: bool = False,
    realization_policy: bool = False,
    routing_policy: bool = False,
    enable_document_search_mcp: bool = False,
    editor_input_handoff_policy: bool = False,
    enable_feedback_reporting: bool = False,
) -> list[SDHeader | SDTagBlock]:
    """選択された agent 向け文面を完全 prompt として構築する。

    Args:
        task: agent call で実行する行為と対象。
        scope: 対象、根拠、起点、および作業範囲。
        completion_criteria: agent call 終了後に検証可能な call 固有の状態。
        non_goals: 逸脱が予想される隣接作業のうち call 固有の対象外。
        reference_policy: 情報源への参照形式を定める文面を含めるか。
        reference_integrity_policy: 変更の影響を受ける参照の確認・修正基準を含めるか。
        spec_policy: spec が満たすべき状態を定める文面を含めるか。
        realization_policy: realization が満たすべき状態とその確認方法を含めるか。
        routing_policy: repository 内の参照先を選ぶ routing 文面を含めるか。
        enable_document_search_mcp: その call で文書検索 MCP を有効にするか。
        editor_input_handoff_policy: editor input handoff 文面を含めるか。
        enable_feedback_reporting: reporter の提供判断と同じ値。報告規定を含めるか。

    Returns:
        agent call へ渡す構造化済み prompt。

    NOTE
        プロンプトは変動が少ないものを前に、変動が多いものを後に配置する。
        これはキャッシュヒット率を上げるための措置。
    NOTE
        policy 系の有効・無効化フラグの効果は相互に独立。
        勝手に前提規定を有効化したりはしない。
    """
    # place holder map 構築先
    ph_map: PlaceholderMap = path_context.root_placeholder_definitions()
    _merge_placeholder_definitions(ph_map, aux_placeholder_def)

    # プロンプト構築ユーティリティ
    def _append(
        target_prompt: list[SDHeader | SDTagBlock],
        builder_result: tuple[PlaceholderMap, SDHeader],
    ) -> None:
        temp_ph_map, temp_prompt = builder_result
        _merge_placeholder_definitions(ph_map, temp_ph_map)
        target_prompt.append(temp_prompt)

    # 最終的なフルプロンプト構築先
    # NOTE
    #   読み飛ばされると困る内容は prompt 先頭で参照を明示する。
    full_prompt: list[SDHeader | SDTagBlock] = list()
    full_prompt.append(
        SDHeader(
            "プロンプト内の重要な情報",
            """
            - このセッションにおける基礎的な作業規定: <cmoc_ref target="fundamental_policy"/>
            - このセッションの目的: <cmoc_ref target="objective"/>
            """,
        )
    )

    # 基礎規定プロンプト
    # NOTE
    #   無視されると困るような、全ての作業の基礎となるような作業規定
    #   重要な指示なので StructBlock で囲って「プロンプト内地図」から参照する
    fundamental_policy_prompt: list[SDHeader | SDTagBlock] = list()
    if enable_feedback_reporting:
        _append(
            fundamental_policy_prompt,
            build_feedback_reporting_policy(path_context),
        )
    if editor_input_handoff_policy:
        _append(
            fundamental_policy_prompt,
            build_editor_input_handoff_policy(),
        )
    file_access_policy_result = build_file_access_policy(
        file_access_mode,
        path_context,
    )
    if file_access_policy_result is not None:
        _append(
            fundamental_policy_prompt,
            file_access_policy_result,
        )
    _append(fundamental_policy_prompt, build_fundamental_policy())
    if routing_policy:
        _append(
            fundamental_policy_prompt,
            build_routing_policy(
                enable_document_search_mcp=enable_document_search_mcp,
            ),
        )
    if cmoc_basic_instruction:
        _append(
            fundamental_policy_prompt,
            build_cmoc_basic_policy(path_context),
        )
    if reference_policy:
        _append(
            fundamental_policy_prompt,
            build_reference_policy(),
        )
    full_prompt.append(SDTagBlock("fundamental_policy", *fundamental_policy_prompt))

    # 基礎的ではない規定プロンプト
    # NOTE
    #   基礎とか根幹ってほどじゃないけど、でも大事な規定。
    # NOTE
    #   指定された通りに規定の有効・無効を反映する。
    #   依存先規定の自動注入みたいな余計なことはしない
    if reference_integrity_policy:
        _append(
            full_prompt,
            build_reference_integrity_policy(),
        )
    if spec_policy:
        _append(
            full_prompt,
            build_spec_policy(),
        )
    if realization_policy:
        _append(
            full_prompt,
            build_realization_policy(path_context),
        )
    # caller 指定の追加プロンプト (static)
    if aux_static_prompt:
        full_prompt.extend(aux_static_prompt)

    # caller 指定の目的
    objective_prompt = [SDHeader("task", task)]
    if scope is not None:
        objective_prompt.append(SDHeader("scope", scope))
    if completion_criteria is not None:
        objective_prompt.append(SDHeader("completion criteria", completion_criteria))
    if non_goals is not None:
        objective_prompt.append(SDHeader("non-goals", non_goals))
    full_prompt.append(
        SDTagBlock(
            "objective",
            *objective_prompt,
        )
    )

    # caller 指定の追加プロンプト (dynamic)
    if aux_dynamic_prompt:
        full_prompt.extend(aux_dynamic_prompt)

    # placeholder 定義
    # NOTE
    #   特にパスはものすごく変動するので、絶対にプロンプト末尾に置く。
    full_prompt.append(_placeholder_definitions(ph_map))

    return full_prompt
