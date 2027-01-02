"""VS Code と CLI のどちらから起動しても、pytest 自身の実行環境を検査する。"""

import os
import sys
import warnings
from pathlib import Path

import pytest
from reference.other import path_model

from commons import runtime_paths


def test_pytest_uses_current_worktree() -> None:
    """main の仮想環境を共有しても、テストと同じ worktree のコードを検査する。"""
    # interpreter の配置先とは独立に、収集されたテストの場所を基準にする。
    work_root = Path(__file__).resolve().parents[1]
    assert Path.cwd() == work_root
    assert Path(runtime_paths.__file__).resolve().is_relative_to(work_root / "src")
    assert (
        Path(path_model.__file__).resolve().is_relative_to(work_root / "reference/src")
    )


def test_pytest_development_mode() -> None:
    """環境変数の受け渡しと Python 起動時の反映を確認する。"""
    # Python 起動後に環境変数を追加しても開発モードは切り替わらない。
    assert os.environ.get("PYTHONDEVMODE")
    assert sys.flags.dev_mode


def test_pytest_resource_warning_is_error() -> None:
    """pytest の警告フィルター適用後も ResourceWarning が例外になる。"""
    # リソースを実際にリークさせず、テスト本体での警告の扱いを確かめる。
    assert os.environ.get("PYTHONWARNINGS")
    with pytest.raises(ResourceWarning):
        warnings.warn("pytest warning filter probe", ResourceWarning)
