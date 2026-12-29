"""サブコマンドを読み込む前にも使える cmoc の Python 環境検査。"""

import sys

from .runtime_errors import CmocError


def require_cmoc_python() -> None:
    """cmoc を起動した Python が対象系列を外れていれば、修復方法を示す。"""
    # 処理先のリポジトリには cmoc の仮想環境やプロジェクト設定を要求しない。
    if sys.version_info[:2] != (3, 14):
        raise CmocError(
            "cmoc の Python 実行環境が要件を満たしません。",
            ["cmoc の .venv を Python 3.14 系で作成し、依存関係を導入してください。"],
            f"python: {sys.executable}\nversion: {sys.version}",
        )
