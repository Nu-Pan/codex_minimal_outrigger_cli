# [DEC-000019] cmoc 自身が reference に委ねる定義

cmoc は委任先を直接利用する原則 [DEC-000031] に従い、以下の事項を各項目に示す定義に委ねる。委任には各事項の実現に必要な文面・処理を含む。リンク先はすべて cmoc 自身のリポジトリの `reference/src/reference/` 以下にある。

## [DEC-000020] 作業先・設定・呼び出しの共通部分

- **worktree の照合と各 root の導出**　[path_model.py](../reference/src/reference/other/path_model.py)\
  `AgentCallPathContext`、`RootPathPlaceHolder`\
  `resolve_work_root`、`resolve_repo_root`\
  `resolve_run_root`、`resolve_cmoc_root`

- **設定の構造・キー・既定値と検索設定の制約**　[cmoc_config.py](../reference/src/reference/other/cmoc_config.py)\
  `CmocConfig`、`CmocConfigCodex`\
  `CodexCallConfig`、`CodexModelProviderConfig`\
  `DocumentSearchConfig`

- **呼び出し引数、アクセスモード、MCP の提供指定、再開入力**　[request_builder/basic.py](../reference/src/reference/request_builder/basic.py)\
  `AgentCallParameter`、`FileAccessMode`、`TuiResumeTarget`

- **プロンプトの各部分から渡すプレースホルダと置換値の型**　[prompt_builder/basic.py](../reference/src/reference/prompt_builder/basic.py)\
  `PlaceholderMap`

- **プロンプトの組み立てと順序**　[complete_prompt.py](../reference/src/reference/prompt_builder/complete_prompt.py)\
  `build_complete_prompt`

- **入力案内と依頼本文の組み込み**　[editor_input.py](../reference/src/reference/prompt_builder/editor_input.py)\
  `build_prompt_editor_input_console_guidance`、`build_editor_input_block`

- **構造化した文面の Markdown 表現**　[struct_doc.py](../reference/src/reference/other/struct_doc.py)\
  `SDPolicy`、`render_sd_node_as_markdown`

- **文書参照のデータ構造と表示**　[doc_ref_model.py](../reference/src/reference/other/doc_ref_model.py)\
  `DocRef`、`render_doc_ref_as_inline_md`、`render_doc_ref_as_multiline_md`

## [DEC-000021] エージェントへ伝える共通の文面

- **四区分と分類方法**　[cmoc_basic.py](../reference/src/reference/prompt_builder/policy/cmoc_basic.py)\
  `build_cmoc_basic_policy`

- **要求と仕様の区別、委任の範囲、文書内の項目と参照の読み方**　[cmoc_basic.py](../reference/src/reference/prompt_builder/policy/cmoc_basic.py)\
  `build_document_reading_policy`

- **資料・skill の扱いと sandbox 外実行の申請条件**　[fundamental.py](../reference/src/reference/prompt_builder/policy/fundamental.py)\
  `build_fundamental_policy`

- **直接アクセスの制限と例外**　[file_access.py](../reference/src/reference/prompt_builder/policy/file_access.py)\
  `build_file_access_policy`

- **回答や成果物の参照形式と報告時の例外**　[reference.py](../reference/src/reference/prompt_builder/policy/reference.py)\
  `build_reference_policy`

- **decision・spec に残す参照の書き方**　[reference.py](../reference/src/reference/prompt_builder/policy/reference.py)\
  `build_document_reference_policy`

- **編集や変更への追従で影響を受ける参照の確認と修正**　[reference.py](../reference/src/reference/prompt_builder/policy/reference.py)\
  `build_reference_integrity_policy`

- **spec で補った仕様を見直す基準と記述方法**　[spec.py](../reference/src/reference/prompt_builder/policy/spec.py)\
  `build_spec_policy`

- **realization の適合性・検証・報告**　[realization.py](../reference/src/reference/prompt_builder/policy/realization.py)\
  `build_realization_policy`

- **検索と原文の確認**　[routing.py](../reference/src/reference/prompt_builder/policy/routing.py)\
  `build_routing_policy`

- **依頼の引き渡し**　[editor_input_handoff.py](../reference/src/reference/prompt_builder/policy/editor_input_handoff.py)\
  `build_editor_input_handoff_policy`

- **feedback の報告と再確認に共通する判定基準、realization 作業時の追加条件**　[feedback_reporting.py](../reference/src/reference/prompt_builder/policy/feedback_reporting.py)\
  `build_feedback_criteria`

- **feedback の報告時に伝える判定基準と提出手順の組み立て**　[feedback_reporting.py](../reference/src/reference/prompt_builder/policy/feedback_reporting.py)\
  `build_feedback_reporting_policy`

## [DEC-000022] 作業ごとの呼び出し

各作業の指示文と組み立て方、呼び出し種別、作業先、アクセスモード、MCP の提供と出力 schema の選択を次の関数に委ねる。アクセスモードは作業ごとの読み書きの上限 [DEC-000006] に従って選ぶ。

apply の両段階、両 join の競合解消、feedback の同一性判定、realization の調査と改善、重要事項の確認で使う Structured Output の形式と各項目の意味は、各関数が指定する JSON Schema 全体に委ねる。「出力 schema」は、対応する Python ファイルの拡張子を `.json` に替えたファイルを指す。

- **apply の形式検証・修正**　[format.py](../reference/src/reference/request_builder/decision/format.py)\
  `build_decision_format_request`

- **決定の相談・編集と再開**　[decision/assist/build_request.py](../reference/src/reference/request_builder/decision/assist/build_request.py)\
  `build_decision_assist_request`

- **spec 同期と realization 追従**　[decision/apply/build_request.py](../reference/src/reference/request_builder/decision/apply/build_request.py)（[出力 schema](../reference/src/reference/request_builder/decision/apply/build_request.json)）\
  `build_decision_apply_spec_request`\
  `build_decision_apply_realization_request`

- **汎用 TUI と再開**　[tui/build_request.py](../reference/src/reference/request_builder/tui/build_request.py)\
  `build_tui_request`

- **run join の入力**　[run/join/conflict_resolution.py](../reference/src/reference/request_builder/run/join/conflict_resolution.py)\
  `build_run_join_conflict_resolution_request`

- **session join の入力**　[session/join/conflict_resolution.py](../reference/src/reference/request_builder/session/join/conflict_resolution.py)\
  `build_session_join_conflict_resolution_request`

- **両 join の競合解消**　[common/conflict_resolution.py](../reference/src/reference/request_builder/common/conflict_resolution.py)（[出力 schema](../reference/src/reference/request_builder/common/conflict_resolution.json)）\
  `build_merge_conflict_resolution_request`

- **feedback の同一性判定**　[normalize_issue.py](../reference/src/reference/request_builder/feedback/report/normalize_issue.py)（[出力 schema](../reference/src/reference/request_builder/feedback/report/normalize_issue.json)）\
  `build_feedback_issue_normalization_request`

- **feedback の修正**　[remediate_issue.py](../reference/src/reference/request_builder/feedback/report/remediate_issue.py)\
  `build_feedback_issue_remediation_request`\
  判定と作業失敗の報告の形式・各項目の意味は [remediate_issue.json](../reference/src/reference/request_builder/feedback/report/remediate_issue.json) 全体に委ねる。この出力 schema は修正用 MCP [DEC-000023] の `validate_result` の入力に使う。Codex CLI の最終回答には指定しない。

- **realization の調査と改善**　[file_review_and_fix.py](../reference/src/reference/request_builder/realization/refactor/file_review_and_fix.py)（[出力 schema](../reference/src/reference/request_builder/realization/refactor/file_review_and_fix.json)）\
  `build_realization_refactor_request`

- **重要事項の確認**　[primary_report_review.py](../reference/src/reference/request_builder/common/primary_report_review.py)（[出力 schema](../reference/src/reference/request_builder/common/primary_report_review.json)）\
  `build_primary_report_review_request`

- **回復確認**　[quota_probe.py](../reference/src/reference/request_builder/common/quota_probe.py)\
  `build_quota_availability_probe_request`、応答として求める文字列 `PROBE_RESPONSE`

## [DEC-000023] MCP tool と検索モデル

- **decision の検査規則と検証 tool の公開定義**　[decision_validation.py](../reference/src/reference/mcp/decision_validation.py)\
  `VALIDATION_MCP_SERVER`、`VALIDATION_TOOL_NAME`\
  `VALIDATION_TOOL_DESCRIPTION`、`VALIDATION_TOOL_ANNOTATIONS`\
  `VALIDATION_TOOL_INPUT_SCHEMA`、`VALIDATION_TOOL_OUTPUT_SCHEMA`

- **文書検索 tool の公開定義**　[document_search.py](../reference/src/reference/mcp/document_search.py)\
  `SEARCH_MCP_SERVER`、`SEARCH_TOOL_NAME`\
  `SearchErrorCode`、`build_search_tool_description`\
  `SEARCH_TOOL_INPUT_SCHEMA`、`SEARCH_TOOL_OUTPUT_SCHEMA`

- **検索設定 `candidate_count` と検索引数 `limit` に共通する候補数の範囲**　[document_search.py](../reference/src/reference/mcp/document_search.py)\
  `SEARCH_CANDIDATE_COUNT_MIN`、`SEARCH_CANDIDATE_COUNT_MAX`

- **埋め込みモデルと文書・検索文の入力条件**　[document_search.py](../reference/src/reference/mcp/document_search.py)\
  `EMBEDDING_MODEL`、`EMBEDDING_QUERY_TEMPLATE` とその直前のコメント

- **handoff ガイドの生成**　[guide.py](../reference/src/reference/mcp/editor_input_handoff/guide.py)\
  `build_editor_input_handoff_guide`

- **handoff 本文と送信元情報**　[body.py](../reference/src/reference/mcp/editor_input_handoff/body.py)\
  `build_editor_input_handoff_body`、`EditorInputHandoffSource`

- **ガイド取得の入力**　[get_handoff_guide_input.json](../reference/src/reference/mcp/editor_input_handoff/get_handoff_guide_input.json) のルート schema

- **ガイド取得の結果**　[get_handoff_guide_result.json](../reference/src/reference/mcp/editor_input_handoff/get_handoff_guide_result.json) のルート schema

- **依頼の上書き入力**　[overwrite_input.json](../reference/src/reference/mcp/editor_input_handoff/overwrite_input.json) のルート schema

- **feedback の報告入力**　[reporter_input.json](../reference/src/reference/mcp/feedback/reporter_input.json) のルート schema

- **feedback の修正用 MCP の公開名、各操作の説明と引数、結果の意味**　[remediation.py](../reference/src/reference/mcp/feedback/remediation.py)\
  `REMEDIATION_MCP_SERVER`、`RemediationTool`、`build_remediation_tools`\
  結果案の検査には修正結果の schema [DEC-000022] をそのまま使う。
