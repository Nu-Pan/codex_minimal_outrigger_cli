"""完全 prompt の構築定義。"""

import json
import re
from collections.abc import Sequence

from reference.other.path_model import AgentCallPathContext
from reference.other.struct_doc import SDCodeBlock, SDHeader, SDRawText, SDTagBlock
from reference.request_builder.basic import FileAccessMode

from .basic import PlaceholderMap

# local
from .policy.cmoc_basic import build_cmoc_basic_policy, build_document_reading_policy
from .policy.editor_input_handoff import build_editor_input_handoff_policy
from .policy.feedback_reporting import build_feedback_reporting_policy
from .policy.file_access import build_file_access_policy
from .policy.fundamental import build_fundamental_policy
from .policy.realization import build_realization_policy
from .policy.reference import (
    build_document_reference_policy,
    build_reference_integrity_policy,
    build_reference_policy,
)
from .policy.request_review import build_request_review_policy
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
    context: str,
    task: str,
    goal: str,
    scope: str | None = None,
    completion_criteria: str | None = None,
    non_goals: str | None = None,
    file_access_mode: FileAccessMode,
    path_context: AgentCallPathContext,
    static_sections: Sequence[SDHeader | SDTagBlock] = (),
    dynamic_sections: Sequence[SDHeader | SDTagBlock] = (),
    additional_placeholders: PlaceholderMap | None = None,
    include_request_review_policy: bool = False,
    include_cmoc_basic_instruction: bool = False,
    include_document_reading_policy: bool = False,
    include_reference_policy: bool = False,
    include_document_reference_policy: bool = False,
    include_reference_integrity_policy: bool = False,
    include_spec_policy: bool = False,
    include_realization_policy: bool = False,
    include_routing_policy: bool = False,
    include_editor_input_handoff_policy: bool = False,
    include_realization_feedback_criteria: bool = False,
    enable_feedback_reporting: bool = False,
) -> list[SDHeader | SDTagBlock]:
    """冒頭で作業の背景、依頼、期待する状態を伝え、必要な規定と入力を続ける。

    Args:
        context: 今回の作業が必要になった背景や、依頼を理解するための前提。
        task: 今回、何を対象に何をしてほしいか。
        goal: この呼び出しで得たい成果や、対象が満たすべき状態。
        scope: 作業の対象、判断の根拠、調査の起点、扱える範囲。
        completion_criteria: 成果や検証結果から完了を判断するための固有の条件。
        non_goals: 関連するが達成までは求めないこと。禁止事項は範囲や規定に記す。
        file_access_mode: 作業先での読み書きの上限を示す規定の選択に使う。
        path_context: この呼び出しの作業先と root の定義を各規定で共有する。
        static_sections: 共通規定の後に置く作業固有の判断基準や制約。
            手順や順序の指定が必要な場合だけ、ここに手順の見出しを加える。
        dynamic_sections: 固定の文面に続けて置く、依頼本文や比較対象などの実行時入力。
        additional_placeholders: 作業固有のプレースホルダ名と置換値の対応。
        include_request_review_policy: 依頼の目的と手段の確認、人間への提案と質問の基準を含めるか。
        include_cmoc_basic_instruction: ファイルの四区分と分類方法を含めるか。
        include_document_reading_policy: 要求の根拠や文書内の参照の読み方を含めるか。
        include_reference_policy: 回答や成果物での参照形式を含めるか。
        include_document_reference_policy: decision・spec に参照を残す条件を含めるか。
        include_reference_integrity_policy: 変更で影響を受ける参照の確認・修正基準を含めるか。
        include_spec_policy: spec が満たすべき状態を含めるか。
        include_realization_policy: realization が満たすべき状態と確認方法を含めるか。
        include_routing_policy: 関連する原文の検索・確認方法を含めるか。
        include_editor_input_handoff_policy: 依頼の引き渡しに関する文面を含めるか。
        include_realization_feedback_criteria: 報告規定に実装作業での追加条件を含めるか。
        enable_feedback_reporting: reporter の提供状態。有効なときだけ報告規定を含める。

    Returns:
        agent call へ渡す構造化済み prompt。

    NOTE
        objective では context、task、goal が必須。省略された項目の見出しは出力しない。
        同じ作業で冒頭からキャッシュを再利用できるよう、実行時入力は参照で示す。
        include_* は独立して文面を選び、enable_* は呼び出し側の提供判断を受け取る。
    """
    # 共通の root と作業固有の置換値を同じ規則で照合する。
    ph_map: PlaceholderMap = path_context.root_placeholder_definitions()
    if additional_placeholders is not None:
        _merge_placeholder_definitions(ph_map, additional_placeholders)

    # プロンプト構築ユーティリティ
    def _append(
        target_prompt: list[SDHeader | SDTagBlock],
        builder_result: tuple[PlaceholderMap, SDHeader],
    ) -> None:
        temp_ph_map, temp_prompt = builder_result
        _merge_placeholder_definitions(ph_map, temp_ph_map)
        target_prompt.append(temp_prompt)

    # 規定を読む前に、何を任され、どの状態を目指すかが分かるようにする。
    objective_prompt = [
        SDHeader("context", context),
        SDHeader("task", task),
        SDHeader("goal", goal),
    ]
    if scope is not None:
        objective_prompt.append(SDHeader("scope", scope))
    if completion_criteria is not None:
        objective_prompt.append(SDHeader("completion criteria", completion_criteria))
    if non_goals is not None:
        objective_prompt.append(SDHeader("non-goals", non_goals))
    objective = SDTagBlock("objective", *objective_prompt)

    # 読み書きの制限と作業の基本規定は常に含め、ほかの規定は作業ごとに選ぶ。
    fundamental_policy_prompt: list[SDHeader | SDTagBlock] = []
    if enable_feedback_reporting:
        _append(
            fundamental_policy_prompt,
            build_feedback_reporting_policy(
                path_context,
                include_realization_criteria=include_realization_feedback_criteria,
            ),
        )
    if include_editor_input_handoff_policy:
        _append(
            fundamental_policy_prompt,
            build_editor_input_handoff_policy(),
        )
    _append(
        fundamental_policy_prompt,
        build_file_access_policy(file_access_mode, path_context),
    )
    _append(fundamental_policy_prompt, build_fundamental_policy())
    if include_request_review_policy:
        _append(fundamental_policy_prompt, build_request_review_policy())
    if include_routing_policy:
        _append(fundamental_policy_prompt, build_routing_policy())
    if include_cmoc_basic_instruction:
        _append(
            fundamental_policy_prompt,
            build_cmoc_basic_policy(path_context),
        )
    if include_document_reading_policy:
        _append(fundamental_policy_prompt, build_document_reading_policy())
    if include_reference_policy:
        _append(
            fundamental_policy_prompt,
            build_reference_policy(),
        )
    if include_document_reference_policy:
        _append(fundamental_policy_prompt, build_document_reference_policy())
    fundamental_policy = SDTagBlock("fundamental_policy", *fundamental_policy_prompt)
    full_prompt: list[SDHeader | SDTagBlock] = [
        objective,
        SDHeader(
            "この依頼に適用する規定",
            f"上記の依頼 {objective.ref_tag} には、以下の基礎規定 {fundamental_policy.ref_tag} が適用される。",
        ),
        fundamental_policy,
    ]

    # 作業に応じて選択された規定だけを基礎規定の後に置く。
    if include_reference_integrity_policy:
        _append(
            full_prompt,
            build_reference_integrity_policy(),
        )
    if include_spec_policy:
        _append(
            full_prompt,
            build_spec_policy(),
        )
    if include_realization_policy:
        _append(
            full_prompt,
            build_realization_policy(path_context),
        )

    # 作業固有の規定や必要な手順は、実行時入力に先立つ固定部分にまとめる。
    full_prompt.extend(static_sections)

    # 呼び出しごとに変わる入力を置く。
    full_prompt.extend(dynamic_sections)

    # パスを含むプレースホルダの定義は必ず末尾に置く。
    full_prompt.append(_placeholder_definitions(ph_map))

    return full_prompt
