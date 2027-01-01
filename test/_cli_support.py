from functools import cache
from pathlib import Path

from click.testing import CliRunner, Result
from typer.main import get_command

from commons.runtime_config import write_config
from commons.runtime_paths import pushd
from config.cmoc_config import CmocConfig


class _CliRunner(CliRunner):
    """不変な command tree の構築を共有し、Context は invocation ごとに作る。"""

    def __init__(self):
        super().__init__()
        # 利用側は command 登録を変更せず、callback が読む handler だけを置換する。
        self._command = cache(get_command)

    def invoke(self, app, *args, **kwargs):
        return super().invoke(self._command(app), *args, **kwargs)


runner = _CliRunner()


def seed_config(root: Path) -> None:
    """通常起動の設定を用意し、管理物の修復・検証は試験対象の doctor に残す。"""
    # {{work-root}}/spec/app_spec/doctor_preprocess.md
    write_config(root / ".cmoc/gt/config.json", CmocConfig())


def run_doctor(root: Path) -> Result:
    """doctor CLI を対象 worktree の cwd で実行する。"""
    from main import app

    # {{work-root}}/spec/app_spec/sub_command/doctor.md
    # {{work-root}}/spec/app_spec/doctor_preprocess.md
    # os.chdir と CliRunner の isolation は process-global なので共有 lock 内で実行する。
    with pushd(root):
        result = runner.invoke(app, ["doctor"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return result


def terminal_primary_report(result: Result | str) -> Path:
    """terminal result または captured output の primary report path を取り出す。"""
    # {{work-root}}/spec/app_spec/console_and_file_log.md
    prefix = "- primary report ("
    output = result if isinstance(result, str) else result.output
    for line in output.splitlines():
        if line.startswith(prefix) and "): `" in line and line.endswith("`"):
            return Path(line.split("): `", 1)[1][:-1])
    raise AssertionError(f"primary report is missing from terminal result:\n{output}")


def detail_path(primary: Path) -> Path:
    """端末で案内した今回の報告に、同じ実行の詳細記録が示されていることを確認する。"""
    root = next(path for path in primary.parents if path.name == "report")
    detail = root / "detail" / primary.name
    text = primary.read_text()
    assert str(detail) in text and primary != detail
    assert "## 実行記録" not in text and "## 元の指示" not in text
    assert detail.is_file()
    return detail
