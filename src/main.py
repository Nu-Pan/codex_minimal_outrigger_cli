"""cmoc の CLI command tree と起動時の Click/Typer 境界を定義する。"""

import inspect
import os
import sys
from collections.abc import Callable, Sequence
from typing import Any, cast

import click
import typer

# help・補完・通常の解析エラーでは command runtime を初期化しない。
# 各 handler は callback 内で読み込み、起動環境の検査とエラー描画だけを共有する。
from commons.runtime_errors import CmocError, render_error
from commons.runtime_python import require_cmoc_python


def _patch_typer_click_help_compatibility() -> None:
    """Click 8.2 の metavar 引数変更を Typer の help 実装へ反映する。"""
    # {{work-root}}/spec/dev_rule/design_rule.md
    # CLI の引数解釈とライブラリ間の互換境界は main.py に閉じ込める。
    if "ctx" in inspect.signature(click.Option.make_metavar).parameters:
        # Click 8.2 は metavar の生成に context を要求するが、Typer 0.12 の rich
        # help は標準 click.Option に context を渡さない。
        original_click_make_metavar = cast(
            Callable[[click.Option, click.Context | None], str],
            click.Option.make_metavar,
        )

        def context_for_metavar(ctx: click.Context | None) -> click.Context | None:
            """context 省略時に、現在の Click context を利用する。"""
            if ctx is not None:
                return ctx
            try:
                return click.get_current_context()
            except RuntimeError:
                # Direct な help rendering では context stack がないことがある。
                # Click の built-in ParamType は None を受け取って metavar を生成できる。
                return None

        def click_make_metavar_compatibility(
            self: click.Option,
            ctx: click.Context | None = None,
        ) -> str:
            """Click 標準 option の context 省略呼び出しを補完する。"""
            return original_click_make_metavar(
                self,
                context_for_metavar(ctx),
            )

        setattr(
            click.Option,
            "make_metavar",
            click_make_metavar_compatibility,
        )

        original_typer_make_metavar = cast(
            Callable[..., str],
            typer.core.TyperOption.make_metavar,
        )
        typer_make_metavar_parameters = inspect.signature(
            original_typer_make_metavar
        ).parameters

        def make_metavar_compatibility(
            self: typer.core.TyperOption,
            ctx: click.Context | None = None,
        ) -> str:
            """Typer から context なしで呼ばれる metavar を補完する。"""
            if "ctx" in typer_make_metavar_parameters:
                return original_typer_make_metavar(
                    self,
                    context_for_metavar(ctx),
                )
            return original_typer_make_metavar(self)

        setattr(
            typer.core.TyperOption,
            "make_metavar",
            make_metavar_compatibility,
        )


_patch_typer_click_help_compatibility()


class _CmocTyperGroup(typer.core.TyperGroup):
    """通常の CLI 引数解析エラーを cmoc のエラーレポートへ変換する。"""

    def main(
        self: "_CmocTyperGroup",
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        windows_expand_args: bool = True,
        **extra: Any,
    ) -> Any:
        """補完時以外の Click 例外を cmoc 形式に変換して実行する。"""
        click_kwargs = {
            "args": args,
            "prog_name": prog_name,
            "complete_var": complete_var,
            "windows_expand_args": windows_expand_args,
            **extra,
        }
        if "_CMOC_COMPLETE" in os.environ:
            # {{work-root}}/spec/app_spec/cli_auto_completion.md
            # 空の marker も通常実行ではなく補完 probe として扱い、副作用を防ぐ。
            if not os.environ["_CMOC_COMPLETE"]:
                if standalone_mode:
                    raise SystemExit(0)
                return 0
            # {{work-root}}/spec/app_spec/cli_auto_completion.md
            # `_CMOC_COMPLETE` を常に Click へ明示し、呼び出し側の prog_name に
            # 依存して通常 command が実行される経路を防ぐ。
            completion_kwargs = {**click_kwargs, "complete_var": "_CMOC_COMPLETE"}
            return super().main(standalone_mode=standalone_mode, **completion_kwargs)
        try:
            result = super().main(standalone_mode=False, **click_kwargs)
        # {{work-root}}/spec/app_spec/error_handling.md
        except click.ClickException as exc:
            # Close の未受理入力にも invocation report と終了コード 1 を確定する。
            invocation_arguments = list(args) if args is not None else sys.argv[1:]
            if invocation_arguments[:2] == ["feedback", "close"]:
                from sub_commands.feedback.close import (
                    cmoc_feedback_close_parse_error_impl,
                )

                try:
                    cmoc_feedback_close_parse_error_impl(
                        invocation_arguments, exc.format_message()
                    )
                except typer.Exit as close_exit:
                    if standalone_mode:
                        raise SystemExit(close_exit.exit_code) from exc
                    return close_exit.exit_code
                return 1
            # {{work-root}}/spec/app_spec/error_handling.md
            # スタックを表示しない解析エラーは、描画用の例外を送出せず整形する。
            report_error = CmocError(
                "CLI 引数解析に失敗しました。",
                [
                    "コマンド名、サブコマンド名、option、引数を確認して再実行してください。"
                ],
                exc.format_message(),
            )
            typer.echo(
                f"{render_error(report_error)}\n- 終了コード: `{exc.exit_code}`",
                err=True,
            )
            if standalone_mode:
                raise SystemExit(exc.exit_code) from exc
            raise
        if standalone_mode and isinstance(result, int):
            raise SystemExit(result)
        return result


app = typer.Typer(
    cls=_CmocTyperGroup,
    no_args_is_help=True,
    rich_markup_mode=None,
)
session_app = typer.Typer(no_args_is_help=True, rich_markup_mode=None)
decision_app = typer.Typer(no_args_is_help=True, rich_markup_mode=None)
realization_app = typer.Typer(no_args_is_help=True, rich_markup_mode=None)
run_app = typer.Typer(no_args_is_help=True, rich_markup_mode=None)
feedback_app = typer.Typer(no_args_is_help=True, rich_markup_mode=None)
app.add_typer(session_app, name="session")
app.add_typer(decision_app, name="decision")
app.add_typer(realization_app, name="realization")
app.add_typer(run_app, name="run")
app.add_typer(feedback_app, name="feedback")


@app.command(
    epilog="""旧版の検索データの手動削除（任意）

    cmoc は自動削除しません。共有するすべての配置・リポジトリ・worktree で
    旧版の利用を終え、関連プロセスの停止を確認してください。

    1. 旧版の実行ファイルの実体から配置先を確認します。
    /opt/cmoc/bin/cmoc なら {{cmoc-root}} は /opt/cmoc です。
    {{cmoc-root}}/.cmoc/gu/document_search/ は配置ごとに共有した
    検索用モデル・実行環境・管理情報です。

    2. 各リポジトリで git worktree list --porcelain を実行します。
    main の {{repo-root}}/.cmoc/gu/document_search/ は共有の文書埋め込みキャッシュ、
    main と残存する run を含む各 {{work-root}}/.cmoc/gu/document_search/ は
    その worktree の索引です。重なる保存先は一度だけ扱います。

    3. 旧版を実行した本人が id -u で <uid> を調べます。
    /tmp/cmoc_asset_cache/<uid>/ は同じホスト・ユーザーで共有しています。
    旧版の doctor のログ {{repo-root}}/.cmoc/gu/log/sub_command/{{execution-id}}.jsonl
    で資材の識別情報と保存先を照合し、検索用モデル・依存物の取得分だけを対象にします。

    4. 実体・所有者・用途を確認し、旧版の検索専用と分かるものだけを
    ファイルマネージャーなどで削除します。ディレクトリごと削除できるのは
    中身がすべて対象の場合だけです。他用途・使用中・帰属不明のものは残し、
    リンク先をたどらず、.cmoc/gu 全体、共有キャッシュ全体、設定ファイルは削除しないでください。"""
)
def doctor() -> None:
    """作業先で共通実行環境と設定を検査・修復し、設定ファイルがなければ生成します。"""
    from sub_commands.doctor import cmoc_doctor_impl

    cmoc_doctor_impl()


@app.command()
def tui() -> None:
    """Codex TUI を cmoc の依頼文と設定で起動する CLI 入口。"""
    from sub_commands.tui import cmoc_tui_impl

    cmoc_tui_impl()


@app.command()
def resume(execution_id: str = typer.Argument(...)) -> None:
    """終了済みの実行 ID が示す TUI workload の会話を再開する。"""
    from sub_commands.resume import cmoc_resume_impl

    cmoc_resume_impl(execution_id)


@session_app.command("fork")
def session_fork() -> None:
    """現在 branch から session branch を作る CLI 入口。"""
    from sub_commands.session.fork import cmoc_session_fork_impl

    cmoc_session_fork_impl()


@session_app.command("join")
def session_join() -> None:
    """session branch の成果を home branch へ取り込む CLI 入口。"""
    from sub_commands.session.join import cmoc_session_join_impl

    cmoc_session_join_impl()


@session_app.command("abandon")
def session_abandon() -> None:
    """session branch を取り込まず破棄する CLI 入口。"""
    from sub_commands.session.abandon import cmoc_session_abandon_impl

    cmoc_session_abandon_impl()


@decision_app.command("assist")
def decision_assist() -> None:
    """決定について相談し、必要に応じて編集を依頼する。"""
    # 決定の相談・編集の公開入口 [SPC-000321]。
    from sub_commands.decision.assist import cmoc_decision_assist_impl

    cmoc_decision_assist_impl()


@decision_app.command("apply")
def decision_apply() -> None:
    """決定の変更を spec に同期し、realization に反映する。"""
    # {{work-root}}/spec/app_spec/sub_command/decision_apply.md
    from sub_commands.decision.apply import cmoc_decision_apply_impl

    cmoc_decision_apply_impl()


@realization_app.command("refactor")
def realization_refactor() -> None:
    """full realization refactor cycle を開始する CLI 入口。"""
    from sub_commands.realization.refactor import (
        cmoc_realization_refactor_impl,
    )

    cmoc_realization_refactor_impl()


@run_app.command("join")
def run_join() -> None:
    """active editing run を session branch へ取り込む CLI 入口。"""
    from sub_commands.run.join import cmoc_run_join_impl

    cmoc_run_join_impl()


@run_app.command("abandon")
def run_abandon() -> None:
    """active editing run を破棄する CLI 入口。"""
    from sub_commands.run.abandon import cmoc_run_abandon_impl

    cmoc_run_abandon_impl()


@feedback_app.command("report")
def feedback_report() -> None:
    """pending feedback observation から current report を publication する。"""
    # {{work-root}}/spec/app_spec/sub_command/feedback_report.md
    from sub_commands.feedback.report import cmoc_feedback_report_impl

    cmoc_feedback_report_impl()


@feedback_app.command("close")
def feedback_close(
    case_id: str | None = typer.Argument(None, help="終了する案件 ID（必須）"),
    reason: str | None = typer.Option(
        None, "--reason", help="人間が外部解決を確認した理由（必須）"
    ),
) -> None:
    """外部解決済みの inconclusive 案件を終了する。"""
    from sub_commands.feedback.close import cmoc_feedback_close_impl

    cmoc_feedback_close_impl(case_id, reason)


def main() -> None:
    """console script から Typer app を起動する。"""
    # 古い仮想環境でも、3.14 の構文を含むサブコマンドの import 前に案内する。
    if "_CMOC_COMPLETE" not in os.environ:
        try:
            require_cmoc_python()
        except CmocError as exc:
            typer.echo(f"{render_error(exc)}\n- 終了コード: `1`", err=True)
            raise SystemExit(1) from exc
    app(prog_name="cmoc")


if __name__ == "__main__":
    main()
