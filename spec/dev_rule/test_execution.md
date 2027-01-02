# [SPC-000610] cmoc の test・品質検査実行手順

## [SPC-000611] 責務境界

この文書は、構築済みの cmoc 開発環境における test と品質検査の選択・起動場所・実行・完了判定・報告を定める。VS Code のテストタブ用の pytest 連携設定と操作手順も本書で扱う。関連する要件は、次の正本に従う。

- realization test が満たすべき意味上の要件は、cmoc テスト実装規約 [SPC-000631] を正本とする。
- Codex CLI の呼び出しには、引数による設定の上書き [SPC-000011]、sandbox と承認設定 [SPC-000013]、コマンド単位の sandbox 外実行 [SPC-000014] を適用する。
- 型注釈と docstring の意味上の品質要件は、型ヒント [SPC-000590] と docstring [SPC-000592] が所有する。
- Python 環境の新規構築、依存関係の追加、および pip 操作は、cmoc 開発環境 [SPC-000599] を正本とする。

この手順の実行中に環境を新規構築したり、依存関係を追加したり、pip を実行したりしてはいけない。この手順を根拠に、agent call の file access mode、作業範囲、または sandbox の書き込み先を広げてはいけない。

通常検証のコマンドは、開発作業を行う agent の sandbox が有効ならその中で、最初から無効なら sandbox 外実行の申請をせずに通常どおり実行する。Real Codex CLI を使う追加検証の起動 [SPC-000626] だけは親 sandbox の有無に応じた専用の手順に従う。

## [SPC-000612] 通常検証と追加検証を選択する

通常検証と追加検証の使い分け [DEC-000018] は、agent による開発時の focused test、全件検証、および fresh な完了ゲートに適用する。製品の通常機能としての Codex CLI 呼び出しは対象としない。

通常検証は、Real Codex CLI を使わない test と所定の品質検査から成る。Codex CLI 呼び出しを伴う制御の検証には Fake Codex CLI を使用する。通常検証に属する test の全件検証を、本書では full test と呼ぶ。

実経路統合テストを含む Real Codex CLI を使う test は、その実行をユーザーが明示的に指示した場合に限り、通常検証へ追加する。一般的なテスト・検証の依頼や agent 独自の判断は、この明示指示に含めない。通常検証の失敗や Codex CLI の更新を理由に、自動で Real Codex CLI を使う test を実行してはいけない。

選択した追加検証は通常検証と別 command に分け、Real Codex CLI を使う追加検証の起動 [SPC-000626] に従う。

## [SPC-000613] repository root と Python interpreter を決定する

同じリポジトリの構築済み `.venv` を使い、その場所にかかわらず現在の worktree を検査する。Python interpreter は、現在の worktree、次いで main worktree の順に選ぶ。

次の例では、検査対象の root を `cmoc_work_root`、main の root を `cmoc_main_root` に絶対パスで設定しておく。cmoc の呼び出しでは作業先の定義 [DEC-000020] による `{{work-root}}` と `{{repo-root}}` を使う。

手動で特定する場合は `git rev-parse --show-toplevel` と `git worktree list --porcelain -z` で作業先と登録を照合する。main の候補では、そこが worktree の root であり、Git の管理ディレクトリが検査対象の共通管理ディレクトリと一致することを確かめる。管理先を分離した配置もあるため、`--git-common-dir` の親を main と推定しない。必要な root を一意に確認できなければ、そこで検証を止める。

```bash
cd "${cmoc_work_root:?}" || exit 1
if [[ -x "$cmoc_work_root/.venv/bin/python" ]]; then
    cmoc_python="$cmoc_work_root/.venv/bin/python"
elif [[ -x "${cmoc_main_root:?}/.venv/bin/python" ]]; then
    cmoc_python="$cmoc_main_root/.venv/bin/python"
else
    echo "cmoc Python environment is not built" >&2
    exit 1
fi
```

- linked worktree に `.venv` がない場合は、main worktree の `.venv` を使用してよい。
- main worktree の interpreter を使用する場合も、command の cwd と検査対象は現在の worktree とする。
- システム Python または別 repository の仮想環境へ fallback してはいけない。

## [SPC-000614] 構築済み環境を preflight する

検査開始前に、現在の worktree に次の path が存在することを確認する。

- `pyproject.toml`
- `src`
- `reference/src`
- `test`

検査に使う機械可読な realization 設定は、現在の worktree の `pyproject.toml` とする。main worktree の interpreter を使う場合も同じファイルを読む。

選択した Python の系列と `project.requires-python` の文字列を、Python 実行環境 [SPC-000604] の指定とそれぞれ照合する。

```bash
"$cmoc_python" - <<'PY'
import sys
import tomllib

with open("pyproject.toml", "rb") as config:
    requires_python = tomllib.load(config)["project"]["requires-python"]
print(sys.version.split()[0], repr(requires_python))
if sys.version_info[:2] != (3, 14) or requires_python != "==3.14.*":
    raise SystemExit(1)
PY
```

系列と設定値が両方とも一致した場合に限り、同じ interpreter で検査用の module を確認する。

```bash
"$cmoc_python" -m pytest --version
"$cmoc_python" -m ruff --version
"$cmoc_python" -m mypy --version
```

必要な path・version・module の不足は環境構築が必要な状態として扱う。設定値の取得失敗や不一致も含め、事前検査に合格しなければ検査を開始せず、未完了の理由を具体的に報告する。

## [SPC-000615] focused test と検査対象を選択する

変更中の検査対象は、通常検証と追加検証の選択 [SPC-000612] で定める実行対象の中から、変更した外部挙動または制御ロジックを直接検証する最小範囲を選ぶ。

- 明示された test failure を再現する場合は、その node ID を focused test とする。
- repository local skill の metadata を変更した場合は、`test/test_skill_metadata.py` を focused test とする。
- implementation の変更では、`rg` による import・symbol の参照検索と test 本文から、対応する test file または node ID を選ぶ。
- test helper の変更では、helper を直接検証する test と、変更した interface の主要な利用側を選ぶ。
- test file に実経路統合テストとそれ以外の test が混在する場合は、`real_path_integration` marker で別 command に分ける。
- 以下の pytest command で、marker だけでは Real Codex CLI を使う test を通常検証から除外できない場合は、test paths または node ID で対象を調整する。full test では、通常検証に属する test を全件含める。
- Ruff の first-party 対象は `src`、`reference/src`、`test` とし、変更中は変更 path に絞ってよい。
- mypy の対象は `src` と `reference/src` とし、`test` を追加しない。
- 文書だけを変更した場合は、参照、用語、path、command、および project 設定との整合性を検査する。apply の spec 同期では読める範囲に限り、`pyproject.toml` など realization との照合は追従段階で行う [SPC-000315]。

## [SPC-000616] 選択した Python interpreter で pytest を実行する

cmoc の pytest は、focused test と full test、実経路統合テストとそれ以外の test のいずれでも、選択した Python から起動する。

```bash
"$cmoc_python" -m pytest <pytest arguments>
```

- `pytest` executable を直接起動して、選択した interpreter を迂回してはいけない。
- pytest の隔離だけを理由として run 固有の `TMPDIR` を設定してはいけない。
- `TMPDIR`、`TMP`、または `TEMP` が設定済みの場合も、選択した interpreter から pytest を起動する。

## [SPC-000617] Python development mode と ResourceWarning 検査を適用する

通常検証と追加検証の全 pytest command で、pytest を実行する Python process に development mode と `ResourceWarning` のエラー化を適用する。

```bash
PYTHONDEVMODE=1 PYTHONWARNINGS="error::ResourceWarning" \
    "$cmoc_python" -m pytest <pytest arguments>
```

- `ResourceWarning` 以外の全 warning を、この手順だけを根拠に一律でエラー化してはいけない。
- 第三者 library の warning を除外する場合は、実際の出力を根拠に category、module、message の最小範囲へ限定し、理由を記録する。
- project code の resource leak を warning filter、広範な pytest 設定、または環境変数の解除で隠してはいけない。

## [SPC-000618] VS Code のテストタブから実行する

WSL 上の既存ワークスペースで Microsoft の Python 拡張を使い、テストタブから pytest の探索、個別・ファイル単位・全件の実行、および失敗箇所の確認ができる構成にする。既定の実行対象は、通常検証と追加検証の選択 [SPC-000612] が定める通常検証に属する test（以下、この節では通常テスト）とする。

pytest とテスト配置の根拠は、テストの基本規則 [SPC-000635]、実経路統合テストの意味と marker の根拠は、実経路統合テスト [SPC-000637]、実経路統合テストの用語と選択 [SPC-000638] を参照する。

### [SPC-000619] ワークスペースと Python interpreter を確認する

1. 開発の基本環境 [SPC-000601] に定める既存の `codex_minimal_outrigger_cli.code-workspace` を WSL 接続で開く。拡張機能ビューの WSL 側で Python 拡張が有効であることを確認する。
2. 対象の workspace folder が現在の worktree root を指し、`${workspaceFolder}` がその path に解決されることを確認する。
3. リポジトリと Python 環境の選択 [SPC-000613] に従って interpreter を決め、コマンドパレットの `Python: Select Interpreter` でその path を選択して確認する。現在の worktree と main worktree の選択条件、cwd、および検査対象は同節に従う。`python.defaultInterpreterPath` の設定変更だけで、既に選択済みの interpreter が切り替わるとは扱わない。
4. 選択した Python で pytest が動作することを、構築済み環境の事前検査 [SPC-000614] に従って確認する。

環境の新規構築や依存関係の準備が必要な場合は、この実行手順を始める前に、Python 実行環境 [SPC-000604]、仮想環境の管理 [SPC-000605] に従って準備する。

### [SPC-000620] pytest 連携と環境変数を設定する

既存ワークスペースに Python 拡張の pytest 連携を設定し、通常検証の対象を CLI と揃える。次は `real_path_integration` marker で追加検証を分離できる場合の設定例である。

```json
{
  "python.testing.pytestEnabled": true,
  "python.testing.unittestEnabled": false,
  "python.testing.cwd": "${workspaceFolder}",
  "python.testing.pytestArgs": ["test", "-ra", "-m", "not real_path_integration"],
  "python.envFile": "${workspaceFolder}/.vscode/python_testing.env"
}
```

`codex_minimal_outrigger_cli.code-workspace` の `settings` とフォルダーの `.vscode/settings.json` を確認し、対象フォルダーで有効な設定と `pyproject.toml` の `[tool.pytest.ini_options]` を照合して統合する。設定ファイルの配置や分割は固定しない。marker だけでは対象を分離できない場合の調整は、検査対象の選択 [SPC-000615] に従う。

環境変数の意味上の要件と適用範囲は、Python 開発モードと ResourceWarning の検査 [SPC-000617] を正本とする。同節の実行設定を、`python.envFile` で指定する環境変数ファイルから Python 拡張へ渡す。環境変数ファイルへの記述例は次のとおりとする。

```dotenv
PYTHONDEVMODE=1
PYTHONWARNINGS=error::ResourceWarning
```

環境変数ファイルの配置先は既存のファイルと設定に合わせて選ぶ。設定後は通常テストの再探索と実行 [SPC-000621] で、pytest を実行する Python process に両変数が適用されることを確認する。統合ターミナルだけで環境変数を設定したことを、この確認の代わりにしてはいけない。

### [SPC-000621] 通常テストを探索して実行する

1. テストと設定を保存し、テストタブの更新操作、または `Test: Refresh Tests` で再探索する。探索に失敗した場合は、表示されたエラーと Python の出力を確認する。
2. 設定の受入確認 [SPC-000623] では、完了ゲート [SPC-000625] の通常テスト用 pytest コマンドに `--collect-only -q` を加えて node ID を一覧し、実行前にテストタブの探索結果と照合する。対象が異なる場合は、pytest 連携設定 [SPC-000620] を見直して再探索する。
3. 個々の test の実行ボタンで個別実行し、ファイルの実行ボタンでそのファイル内の対象 test を実行する。設定の確認には `test/test_pytest_environment.py` の各テストを使う。開発モードと `ResourceWarning` のエラー化が有効で、cwd と import 元 [SPC-000591] が現在の worktree を指すことを確認する。
4. テストタブの「すべて実行」で、探索された通常テストを全件実行する。
5. 結果をテストタブで確認する。失敗した test は、結果とエディターの失敗表示から該当箇所とエラー内容を確認する。

### [SPC-000622] 人間が実経路統合テストへ切り替える

以下は、人間が実経路統合テストを UI から実行する場合の手順である。テスト自体の実行条件は、実経路統合テストの実行 [SPC-000628] を参照する。

1. `python.testing.pytestArgs` を `["test", "-ra", "-m", "real_path_integration"]` に切り替える。
2. `Test: Refresh Tests` で再探索し、実経路統合テストが対象になっていることを確認してから、個別・ファイル単位・全件のいずれかで実行する。
3. 実行後は、変更前の通常テスト用の引数へ戻して再探索し、通常テストが既定対象に戻ったことを確認する。

agent による Real Codex CLI 使用テストの選択は、通常検証と追加検証の選択 [SPC-000612] に従う。設定追加や UI 手順整備の依頼を、追加検証の実行に対する明示指示とみなしてはいけない。agent の sandbox と command の起動場所には、引き続き変更中の検査 [SPC-000624]、最終変更後の検査 [SPC-000625]、Real Codex CLI を使う追加検証の起動 [SPC-000626] を適用する。

### [SPC-000623] VS Code のテスト連携の受入条件

設定実装後、VS Code 上で次を確認する。

- テストの探索、個別実行、ファイル単位実行、通常テスト全件実行、および失敗箇所とエラー内容の表示が、上記の操作でできる。
- Python 拡張が選択した Python で pytest を起動し、cwd と検査対象が現在の worktree になっている。main worktree の interpreter を使う場合も同じ条件を満たす。
- pytest を実行する Python process に、Python 開発モードと ResourceWarning の検査 [SPC-000617] の設定が適用されている。
- UI と本書の CLI 手順で実行対象が一致し、既定の「すべて実行」が通常テストを欠落なく含み、Real Codex CLI を使う test を含まない。`real_path_integration` marker だけで分離できないケースがある場合も、この条件を満たす。分離のためのテスト変更は、テストの削除・統合 [SPC-000636] に従う。
- 人間による実経路統合テストへの切り替えと通常テストへの復帰が、再探索後の対象に反映される。agent による Real Codex CLI 使用テストの実行を伴う確認には、通常検証と追加検証の選択 [SPC-000612] の条件を適用する。

pytest 設定などの変更後の品質検査は、最終変更後の検査 [SPC-000625]、検証完了の判定 [SPC-000629] に従う。UI の受入確認で完了ゲートを代替しない。

設定例の記載だけで、設定の反映、VS Code 上の動作確認、またはテスト実行を完了扱いにしない。

VS Code の機能については、Microsoft の [Python testing](https://code.visualstudio.com/docs/python/testing)、[Python settings reference](https://code.visualstudio.com/docs/python/settings-reference)、[Python environments](https://code.visualstudio.com/docs/python/environments) を技術参考とする。cmoc の検証は、decision の要求 [DEC-000018] と本書を含む現行の spec に従う。

## [SPC-000624] 変更中の検査を実行する

変更中は、通常検証の起動条件 [SPC-000611] に従って focused test を実行する。

```bash
PYTHONDEVMODE=1 PYTHONWARNINGS="error::ResourceWarning" \
    "$cmoc_python" -m pytest \
    <test paths or node IDs> -ra -m "not real_path_integration"
```

- 追加検証の対象に選ばれた実経路統合テストは、実経路統合テストの実行 [SPC-000628] に従って別 command で実行する。
- 変更した first-party path に Ruff check と Ruff format check を実行する。
- `src` または `reference/src` の変更には、変更 module と主要な利用側に mypy を実行する。
- failure は、実行環境、外部 executable、model provider、quota、timeout、helper、または test assertion のどこで発生したかを分類する。

## [SPC-000625] fresh な完了ゲートを実行する

`src`、`reference/src`、`test` の Python code、Ruff・mypy・pytest の設定、または開発依存関係を変更した場合は、最後の変更後に次の通常検証の全 command を現在の worktree で fresh に実行する。

cmoc 自身への apply では、追従対象の差分 [SPC-000314] に含まれる `reference/src` の Python コードの変更も数える。realization の追加修正の有無にかかわらず、追従段階で実行する。

```bash
"$cmoc_python" -m ruff check src reference/src test
"$cmoc_python" -m ruff format --check src reference/src test
"$cmoc_python" -m mypy src reference/src
PYTHONDEVMODE=1 PYTHONWARNINGS="error::ResourceWarning" \
    "$cmoc_python" -m pytest \
    test -ra -m "not real_path_integration"
```

- 過去の実行結果、focused test、または一部 command の成功だけで完了扱いにしてはいけない。
- 追加検証を指示されている場合は、その検証も最後の変更後に、Real Codex CLI を使う追加検証の起動 [SPC-000626] に従って fresh に実行する。
- Ruff check、Ruff format check、mypy、および通常検証の全 pytest command に、通常検証の起動条件 [SPC-000611] を適用する。

`cmoc refactor` で変更を確定する時点は、確定前の調査と検証 [SPC-000442] に従う。反復する workload であることを理由に、本節の完了ゲートを複数の変更単位や一巡の終了まで先送りしない。停止要求で検査を打ち切った場合は、その結果を未完了とし、停止・rollback のためにゲートを追加実行しない。

## [SPC-000626] Real Codex CLI を使う追加検証を起動する

本書で親 sandbox は開発作業を行う agent の shell command を囲む境界、子 sandbox は被テスト cmoc が起動する Codex の shell command を囲む境界を指す。

通常検証と追加検証の選択 [SPC-000612] に従い、明示された追加検証だけを起動するコマンドを用意する。cwd と Python interpreter はリポジトリと Python 環境の選択 [SPC-000613] に従う。Python の実行設定には、Python 開発モードと ResourceWarning の検査 [SPC-000617] を適用する。

テストランナーの起動条件 [DEC-000056] は次のとおりとする。

- **親 sandbox が有効な場合**　固定 socket path の保護と内側の Codex による directory 検査が衝突する入れ子を避けるため、コマンド単位の sandbox 外実行 [SPC-000014] を申請する。承認を得て、そのコマンドでテストランナーを親 sandbox の外で起動する。承認が得られなければ追加検証は未実行とし、検証完了の判定 [SPC-000629] と検証結果の報告 [SPC-000630] に従う。
- **親 sandbox がない場合**　sandbox 外実行の申請をせず、同じコマンドで通常どおり起動する。

被テスト cmoc の隔離はテストの基本規則 [SPC-000635] に従い、検証に必要な子 sandbox はテスト環境で用意する。被テスト cmoc は子の Codex CLI にも、引数による設定の上書き [SPC-000011] と sandbox・承認設定 [SPC-000013] の通常の呼び出し規約を適用する。

承認が得られない場合も含め、親 sandbox の外での起動を `TMPDIR` の変更、予約 socket directory などの保護ディレクトリの権限変更、子 sandbox の無効化、または CLI の旧 sandbox への切り替えで代替してはいけない。

### [SPC-000627] 未実測事項

有効な親 sandbox の外でテストランナーを起動した場合 [DEC-000056] に子 Codex の shell が正常に動くかは、2026-10-07 時点では未実測だった。明示された追加検証では子 shell の実行結果まで確認し、Codex CLI 自体の終了コード 0 だけで正常動作と判定してはいけない。仕様変更だけを、issue 解消や性能改善の実証として扱わない。

## [SPC-000628] 実経路統合テストを実行する

通常検証と追加検証の選択 [SPC-000612] に従って追加検証の対象となった実経路統合テストには、次の command を用意し、Real Codex CLI を使う追加検証の起動 [SPC-000626] の手順を適用する。変更中の focused test では `test` を対応する test paths または node ID に置き換え、fresh な完了ゲートでは実経路統合テストの全件を対象とする。

```bash
PYTHONDEVMODE=1 PYTHONWARNINGS="error::ResourceWarning" \
    "$cmoc_python" -m pytest \
    test -ra -m real_path_integration
```

- 実経路統合テストの成立条件、専用のモデル設定、quota、および model provider の扱いは、実経路統合テスト [SPC-000637] を正本とする。
- pytest command から具体的な model provider またはモデル名を上書きしてはならない。

## [SPC-000629] 完了を判定する

必要な検証に未実施や失敗があれば、作業は未完了とする。最終変更後の完了ゲート [SPC-000625] では、通常検証の全 command と、明示された追加検証のすべてが成功した場合に限り完了とする。実経路統合テストを追加した場合は、実経路統合テスト [SPC-000637] が定める検証要件も満たす必要がある。

- 明示指示がなく Real Codex CLI を使う test が実行対象外の場合、その未実行は通常検証や作業の未完了理由にしない。
- 指示された追加検証に未実行、失敗、または環境不足による skip がある場合は、追加検証と作業を未完了とする。通常検証の成功で代替してはいけない。
- その他の skip は reason と対象を確認し、今回必要な検証を欠く場合は未完了とする。
- test または品質検査の失敗を残したまま完了扱いにしてはいけない。
- development mode と `ResourceWarning` 検査だけで、すべての resource leak を検出できる保証はない。

## [SPC-000630] 実行結果を報告する

検証範囲の報告 [DEC-000052] では、Fake Codex CLI で確かめた cmoc の制御や呼び出し前後の動作と、Real Codex CLI で実際に確かめた範囲を区別する。次の情報を分けて報告する。

- 使用した worktree root と Python interpreter
- preflight の結果
- 実行した command と各終了状態
- Ruff check、Ruff format check、および mypy の結果
- 通常検証の focused test と full test の結果
- Real Codex CLI を使う test に対する明示指示の有無と、指示された追加検証の範囲
- 追加検証の実行有無と結果。指示があった場合は、親 sandbox の有無、sandbox 外実行の申請の要否と承認状況、実行した場合の起動場所を示す。実経路統合テストでは focused test と full pytest の結果を区別する
- test 数、skip 数、および skip reason
- model provider、quota、timeout など、出力から確認できた実行上の原因
- 通常検証と追加検証それぞれが fresh に完了したか、および作業の完了判定。未完了ならその範囲と理由。環境の不足があれば、何が足りず、どの検証に影響したか

明示指示がない場合、Real Codex CLI を使う test は「実行対象外（明示指示なし）」と報告し、実行成功や環境不足による skip と区別する。指示された追加検証は、成功、失敗、未実行、または環境不足による skip とその理由を報告する。Fake Codex CLI だけによる成功を、Real Codex CLI との互換性や実経路の検証済みという結果として報告してはいけない。

test が失敗したとき、期待値を変更すべきかという意味上の判断は、実行上の原因分類とは別に扱う。この判断が必要な場合は、別の仕様調査であることを明示する。
