"""feedback raw observation の検査と durable store を扱う。

この file は 16,000 文字を超えるが、schema 検査、secret masking、path 正規化、
fingerprint、content hash、atomic publish、および未処理件数は、同じ immutable raw
observation の byte 表現と保存先を共有する。分割すると受理時と report 時で raw
record の同一性判定が重複するため、raw observation store の境界にまとめる。

対応する仕様:

- `{{work-root}}/spec/app_spec/feedback_observation.md`
- `{{work-root}}/spec/app_spec/feedback_state.md`
- `{{work-root}}/reference/src/reference/mcp/feedback/reporter_input.json`
"""

import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .runtime_feedback_protocol import (
    REPORTER_PROTOCOL_VERSION,
    load_reporter_input_schema,
)
from .runtime_ids import is_common_id, new_id
from .runtime_secrets import mask_secrets

OBSERVATION_SCHEMA_VERSION = 1
REPORTER_VERSION = "1"
_MAX_PAYLOAD_BYTES = 32 * 1024
PATH_EVIDENCE_KINDS = frozenset({"file", "log"})
_UUID7_BODY_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)


class FeedbackRejected(Exception):
    """reporter submission の domain rejection を表す。"""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        """公開する rejection code と再試行可否を保持する。"""
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def result(self) -> dict[str, object]:
        """MCP tool result に載せる domain object を返す。"""
        return {
            "status": "rejected",
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }


def rfc3339_now() -> str:
    """UTC の RFC 3339 timestamp を生成する。"""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def uuid7_prefixed(prefix: str) -> str:
    """種類を表す prefix に時刻順の UUIDv7 を付けて ID を発行する。"""
    # 保存済み ID と同じ小文字・ハイフン付きの表記を使う。
    return f"{prefix}{uuid.uuid7()}"


def is_uuid7_prefixed(value: object, prefix: str) -> bool:
    """指定 prefix と lowercase UUIDv7 だけから成る ID かを返す。"""
    return (
        isinstance(value, str)
        and re.fullmatch(
            re.escape(prefix) + _UUID7_BODY_PATTERN.pattern,
            value,
        )
        is not None
    )


def is_observation_id(value: object) -> bool:
    """agent の共通 ID または machine rule hash の observation ID かを返す。"""
    return is_common_id(value, "fbo") or (
        isinstance(value, str) and re.fullmatch(r"fbo_[0-9a-f]{32}", value) is not None
    )


def canonical_json_bytes(value: object) -> bytes:
    """hash と重複判定に使用する canonical UTF-8 JSON を返す。"""
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    """byte 列の lowercase SHA256 を返す。"""
    return hashlib.sha256(value).hexdigest()


@lru_cache(maxsize=1)
def reporter_input_schema() -> dict[str, Any]:
    """collector と doctor が使う正本 schema を読み、schema 自体も検査する。"""
    # reporter の discovery と同じ resource を、受け入れ前に検査する。
    loaded = load_reporter_input_schema()
    Draft202012Validator.check_schema(loaded)
    return loaded


@lru_cache(maxsize=1)
def _reporter_validator() -> Draft202012Validator:
    """正本 schema から受け入れ検査用 validator を構築する。"""
    return Draft202012Validator(reporter_input_schema())


def reporter_input_validation_errors(payload: object, *, prefix: str = "") -> list[str]:
    """申告単体または保存 record 内での位置と、正本 schema の違反条件を返す。"""
    # 受信時は最初の違反を返すため、入力のキー順によらず位置順に並べる。
    errors = sorted(
        _reporter_validator().iter_errors(payload),
        key=lambda item: tuple(str(part) for part in item.path),
    )
    # 違反値や未知のキーを含む message は、未置換の秘密情報や応答サイズ超過の
    # 原因になる。required の不足名を含め、条件は schema 側の情報だけで示す。
    diagnostics = []
    for error in errors:
        path = prefix + "".join(f"/{part}" for part in error.path)
        if error.validator == "required":
            reason = error.message
        else:
            expected = json.dumps(error.validator_value, ensure_ascii=False)
            reason = f"{error.validator}={expected}"
        diagnostics.append(f"{path or '/'}: {reason}")
    return diagnostics


def feedback_root(repo: Path) -> Path:
    """repository 共通の feedback 永続データ root を返す。"""
    return repo / ".cmoc" / "gu" / "feedback"


def observation_root(repo: Path) -> Path:
    """schema version 1 の raw observation root を返す。"""
    return feedback_root(repo) / "observation" / "v1"


@contextmanager
def observation_publication_lock(repo: Path) -> Iterator[None]:
    """collector publication と report cut inventory の短い境界を直列化する。"""
    # {{work-root}}/spec/app_spec/feedback_state.md
    root = feedback_root(repo)
    if _has_symlink_component(root):
        raise FeedbackRejected(
            "context_invalid", f"feedback storage path uses a symlink: {root}"
        )
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".observation.lock"
    if lock_path.is_symlink() or (lock_path.exists() and not lock_path.is_file()):
        raise FeedbackRejected(
            "context_invalid", f"observation lock is not a regular file: {lock_path}"
        )
    with lock_path.open("a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def parse_rfc3339(value: str) -> datetime:
    """timezone-aware RFC 3339 timestamp を datetime として検査する。"""
    if (
        re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})",
            value,
        )
        is None
    ):
        raise ValueError("timestamp must use RFC 3339 syntax")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        raise ValueError("observed_at must include a timezone")
    return parsed


def observation_path(repo: Path, observation_id: str, observed_at: str) -> Path:
    """observation ID と発生日時から immutable raw file path を返す。"""
    if not is_observation_id(observation_id):
        raise ValueError(f"invalid observation ID: {observation_id!r}")
    occurred = parse_rfc3339(observed_at)
    return (
        observation_root(repo)
        / f"{occurred.year:04d}"
        / f"{occurred.month:02d}"
        / f"{occurred.day:02d}"
        / f"{observation_id}.json"
    )


def _has_symlink_component(path: Path) -> bool:
    """path の lexical component に symlink が含まれるかを返す。"""
    # resolve と階層ごとの Path 再生成を避け、存在しない子の祖先も調べる。
    current = os.fspath(path.absolute())
    while current != os.path.dirname(current):
        try:
            if stat.S_ISLNK(os.lstat(current).st_mode):
                return True
        except OSError as exc:
            # Path.is_symlink と同じく、欠落・非 directory・循環の先も祖先を調べる。
            if exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP):
                raise
        except ValueError:
            # 不正な子の表記があっても、その親の symlink を見落とさない。
            pass
        current = os.path.dirname(current)
    return False


def _atomic_create(path: Path, content: bytes) -> bool:
    """durable な sibling temporary file を排他的な atomic rename で publish する。"""
    if _has_symlink_component(path):
        raise FeedbackRejected(
            "context_invalid", f"feedback storage path uses a symlink: {path}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # staging も directory lock 内で行い、他の writer の未完成 file を読まない。
        # 再保存は staging を省き、先行 rename 後の flush 失敗も回復できるようにする。
        fcntl.flock(directory_fd, fcntl.LOCK_EX)
        temporary_prefix = f".{path.name}."
        # 無関係な artifact が多い directory でも、候補だけを Path にする。
        sibling_temporaries = [
            path.parent / name
            for name in os.listdir(path.parent)
            if name.startswith(temporary_prefix) and name.endswith(".tmp")
        ]
        for candidate in sibling_temporaries:
            try:
                regular = stat.S_ISREG(candidate.lstat().st_mode)
            except FileNotFoundError:
                regular = False
            if not regular or candidate.read_bytes() != content:
                raise FeedbackRejected(
                    "context_invalid",
                    f"feedback temporary record differs or is not regular: {candidate}",
                )
        # 排他取得後の一回の lstat で、存在と symlink を含む種類を取り直す。
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            mode = None
        if mode is not None:
            if not stat.S_ISREG(mode):
                raise FeedbackRejected(
                    "context_invalid",
                    f"feedback record path is not a regular file: {path}",
                )
            for candidate in sibling_temporaries:
                candidate.unlink(missing_ok=True)
            os.fsync(directory_fd)
            return False

        temporary = path.parent / f".{path.name}.{secrets.token_hex(12)}.tmp"
        try:
            # この writer の byte 列は再読せず、flush 後にだけ final name へ公開する。
            with temporary.open("xb") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            os.rename(temporary, path)
            for candidate in sibling_temporaries:
                candidate.unlink(missing_ok=True)
            os.fsync(directory_fd)
        finally:
            temporary.unlink(missing_ok=True)
        return True
    finally:
        fcntl.flock(directory_fd, fcntl.LOCK_UN)
        os.close(directory_fd)


def write_immutable_bytes(path: Path, content: bytes) -> str:
    """同一 byte 列だけを再利用できる durable file を保存する。"""
    digest = sha256_bytes(content)
    if _atomic_create(path, content):
        return digest
    try:
        current = path.read_bytes()
    except OSError as exc:
        raise FeedbackRejected(
            "context_invalid", f"existing feedback record cannot be read: {path}"
        ) from exc
    if sha256_bytes(current) != digest:
        raise FeedbackRejected(
            "context_invalid", f"immutable feedback record differs: {path}"
        )
    return digest


def recover_immutable_bytes_from_temporary(
    path: Path,
    expected_sha256: str,
) -> bool:
    """完全な sibling temporary file を期待 hash の immutable file へ回収する。"""
    if _has_symlink_component(path):
        raise FeedbackRejected(
            "context_invalid", f"feedback storage path uses a symlink: {path}"
        )
    if not path.parent.is_dir():
        return False
    prefix = f".{path.name}."
    candidates = [
        candidate
        for candidate in path.parent.iterdir()
        if candidate.name.startswith(prefix) and candidate.name.endswith(".tmp")
    ]
    if not candidates:
        return False
    if os.path.lexists(path):
        if path.is_symlink() or not path.is_file():
            raise FeedbackRejected(
                "context_invalid", f"feedback record path is not regular: {path}"
            )
        content = path.read_bytes()
        if sha256_bytes(content) != expected_sha256:
            raise FeedbackRejected(
                "context_invalid", f"feedback record hash differs: {path}"
            )
        write_immutable_bytes(path, content)
        return True
    contents: list[bytes] = []
    for candidate in candidates:
        if candidate.is_symlink() or not candidate.is_file():
            raise FeedbackRejected(
                "context_invalid",
                f"feedback temporary record is not regular: {candidate}",
            )
        content = candidate.read_bytes()
        if sha256_bytes(content) != expected_sha256:
            raise FeedbackRejected(
                "context_invalid",
                f"feedback temporary record hash differs: {candidate}",
            )
        contents.append(content)
    if any(content != contents[0] for content in contents[1:]):
        raise FeedbackRejected(
            "context_invalid",
            f"feedback temporary records differ for: {path}",
        )
    write_immutable_bytes(path, contents[0])
    return True


def write_immutable_json(path: Path, value: dict[str, Any]) -> str:
    """同一内容だけを再利用できる immutable JSON record を保存する。"""
    return write_immutable_bytes(path, canonical_json_bytes(value))


def _store_observation(
    repo: Path,
    observation_id: str,
    observed_at: str,
    envelope: dict[str, Any],
) -> Path:
    """observation ID の重複を全日付 directory で検査して保存する。"""
    from .runtime_feedback_intake import record_observation_receipt

    path = observation_path(repo, observation_id, observed_at)
    try:
        content = canonical_json_bytes(envelope)
    except (TypeError, UnicodeError, ValueError) as exc:
        raise FeedbackRejected(
            "context_invalid", "observation must be valid UTF-8 JSON"
        ) from exc
    digest = sha256_bytes(content)
    root = observation_root(repo)
    if _has_symlink_component(root):
        raise FeedbackRejected(
            "context_invalid", f"feedback storage path uses a symlink: {root}"
        )
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise FeedbackRejected(
            "context_invalid", f"feedback observation root is unavailable: {root}"
        ) from exc

    try:
        with observation_publication_lock(repo):
            directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(directory_fd, fcntl.LOCK_EX)
                for existing in root.rglob(path.name):
                    if existing == path:
                        continue
                    if _has_symlink_component(existing) or not existing.is_file():
                        raise FeedbackRejected(
                            "context_invalid",
                            f"observation ID path is not a regular file: {existing}",
                        )
                    try:
                        existing_content = existing.read_bytes()
                    except OSError as exc:
                        raise FeedbackRejected(
                            "context_invalid",
                            f"existing observation cannot be read: {existing}",
                        ) from exc
                    if sha256_bytes(existing_content) != digest:
                        raise FeedbackRejected(
                            "context_invalid",
                            f"observation ID collision or corruption: {existing}",
                        )
                    record_observation_receipt(repo, existing, digest)
                    return existing.resolve()
                saved_digest = write_immutable_bytes(path, content)
                record_observation_receipt(repo, path, saved_digest)
                return path.resolve()
            finally:
                fcntl.flock(directory_fd, fcntl.LOCK_UN)
                os.close(directory_fd)
    except OSError as exc:
        raise FeedbackRejected(
            "context_invalid", f"feedback observation storage is unavailable: {root}"
        ) from exc


def mask_feedback_text(value: str) -> str:
    """report cut に保存する text へ raw observation と同じ secret masking を適用する。"""
    # 参照元の抜粋などで境界を確定できない場合も、伏せた結果だけを使う。
    return mask_secrets(value)[0]


def masked_feedback_json(value: object, *, indent: int | None = None) -> str:
    """報告用に各文字列を伏せてから JSON 化し、区切りやエスケープを保つ。"""
    # 受理済みの記録は拒否できないため、境界不明の項目は全体を伏せて表示する。
    masked, _ = _mask_payload(value, for_display=True)
    return json.dumps(masked, ensure_ascii=False, indent=indent)


def _mask_payload(value: Any, *, for_display: bool = False) -> tuple[Any, int]:
    """JSON object の key と value 内の文字列を再帰的に secret masking する。"""
    # 申告は一部でも安全に置換できない場合、保存前に全体を拒否する。
    if isinstance(value, str):
        masked, count = mask_secrets(value)
        if count is None:
            if for_display:
                return masked, 1
            raise FeedbackRejected("suspected_secret", "unsafe secret boundary")
        return masked, count
    if isinstance(value, list):
        masked_items: list[Any] = []
        total = 0
        for item in value:
            masked, count = _mask_payload(item, for_display=for_display)
            masked_items.append(masked)
            total += count
        return masked_items, total
    if isinstance(value, dict):
        masked_object: dict[str, Any] = {}
        total = 0
        for key, item in value.items():
            masked_key, key_count = _mask_payload(key, for_display=for_display)
            if masked_key in masked_object:
                if for_display:
                    return "[REDACTED:secret]", 1
                raise FeedbackRejected(
                    "suspected_secret",
                    "payload keys collide after secret redaction",
                )
            masked, count = _mask_payload(item, for_display=for_display)
            masked_object[masked_key] = masked
            total += key_count + count
        return masked_object, total
    return value, 0


def structured_output_subject(kind: str, command: object) -> tuple[str, str] | None:
    """出力が異なる共通設定の作業だけ、再発判定の用途を区別する。"""
    # 設定キーを上書きせず、用途が不明な共有 call は集計しない。
    if kind != "development_edit":
        return "agent_call_kind", kind
    if command in ("decision apply", "refactor"):
        return "agent_call_kind_and_task", f"{kind}/{str(command).replace(' ', '_')}"
    return None


def _normalized_evidence_path(
    repo: Path, work_root: Path, raw_path: str, index: int
) -> Path:
    """相対パスの基準を観測元に固定し、両 root のいずれかに収まることを確認する。"""
    # 欠落だけを許容し、symlink の循環や権限不足で解決できない経路は拒否する。
    try:
        normalized = Path(
            os.path.realpath(work_root / raw_path, strict=os.path.ALLOW_MISSING)
        )
    except (OSError, ValueError) as exc:
        raise FeedbackRejected(
            "path_outside_repo", f"/evidence/{index}/path: cannot be normalized"
        ) from exc
    # 置換前の path は拒否理由に含めず、対象の根拠を添字で示す。
    if not normalized.is_relative_to(repo) and not normalized.is_relative_to(work_root):
        raise FeedbackRejected(
            "path_outside_repo", f"/evidence/{index}/path: outside repository"
        )
    return normalized


def _fingerprint(path: Path) -> dict[str, object]:
    """evidence file の現在 fingerprint と取得状態を返す。"""
    # 内容を取得できない場合も、その時点の状態を保持する。
    state = "missing"
    digest: str | None = None
    try:
        # 存在と種類は同じ stat で確認し、次の fingerprint では取り直す。
        try:
            mode = path.stat().st_mode
        except OSError as exc:
            # pathlib の exists/is_file と同じ「存在しない」扱いを保つ。
            if exc.errno not in {errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP}:
                raise
        except ValueError:
            pass  # pathlib と同じく、表現できない path は存在しないものとする。
        else:
            if not stat.S_ISREG(mode):
                state = "not_file"
            else:
                digest = sha256_bytes(path.read_bytes())
                state = "hashed"
    except OSError:
        state = "unreadable"
        digest = None
    return {
        "normalized_path": str(path),
        "state": state,
        "sha256": digest,
    }


def validate_agent_payload(
    payload: object, repo: Path, *, work_root: Path | None = None
) -> tuple[dict[str, Any], list[dict[str, object]], int]:
    """reporter input を schema、安全性、path 境界で検査する。"""
    if not isinstance(payload, dict):
        raise FeedbackRejected("schema_invalid", "payload must be a JSON object")
    try:
        payload_bytes = canonical_json_bytes(payload)[:-1]
    except (TypeError, UnicodeError, ValueError) as exc:
        raise FeedbackRejected(
            "schema_invalid", "payload must be valid UTF-8 JSON"
        ) from exc
    if len(payload_bytes) > _MAX_PAYLOAD_BYTES:
        raise FeedbackRejected("payload_too_large", "payload exceeds 32 KiB")
    if isinstance(payload.get("evidence"), list) and not payload["evidence"]:
        raise FeedbackRejected("evidence_empty", "evidence must not be empty")

    # schema の唯一の正本を使い、最初の違反だけを安定した domain result にする。
    errors = reporter_input_validation_errors(payload)
    if errors:
        raise FeedbackRejected("schema_invalid", errors[0])
    evidence = payload.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        raise FeedbackRejected("evidence_empty", "evidence must not be empty")

    # secret masking で `..` や symlink を含む元の path が別の repo 内 path に
    # 変形されても、入力時点の repository 境界を迂回できないよう先に検査する。
    # capability の root は共有し、evidence の symlink は検査のたびに解決する。
    if any(
        isinstance(item, dict) and item.get("kind") in PATH_EVIDENCE_KINDS
        for item in evidence
    ):
        repo = repo.resolve()
        if work_root is not None and work_root != repo:
            work_root = work_root.resolve()
    base = work_root or repo
    for index, item in enumerate(evidence):
        if not isinstance(item, dict) or item.get("kind") not in PATH_EVIDENCE_KINDS:
            continue
        raw_path = item.get("path")
        if not isinstance(raw_path, str):
            raise FeedbackRejected("evidence_empty", "path evidence requires a path")
        _normalized_evidence_path(repo, base, raw_path, index)

    # secret は schema 検査後に mask し、mask 後の payload を raw record に保存する。
    masked_value, redaction_count = _mask_payload(payload)
    if not isinstance(masked_value, dict):
        raise FeedbackRejected("suspected_secret", "payload could not be redacted")
    # 置換がなければ検証済みの内容と同じ。置換した場合だけ、短い credential より
    # 長い marker による field・payload size の超過を再検査する。
    if redaction_count:
        try:
            masked_payload_bytes = canonical_json_bytes(masked_value)[:-1]
        except (TypeError, UnicodeError, ValueError) as exc:
            raise FeedbackRejected(
                "schema_invalid", "payload must be valid UTF-8 JSON"
            ) from exc
        if len(masked_payload_bytes) > _MAX_PAYLOAD_BYTES:
            raise FeedbackRejected(
                "payload_too_large", "redacted payload exceeds 32 KiB"
            )
        masked_errors = reporter_input_validation_errors(masked_value)
        if masked_errors:
            raise FeedbackRejected("schema_invalid", masked_errors[0])
    masked_evidence = masked_value.get("evidence")
    if not isinstance(masked_evidence, list) or not masked_evidence:
        raise FeedbackRejected("suspected_secret", "required evidence was redacted")
    meaningful_evidence = False
    redaction_marker = re.compile(r"\[REDACTED:[a-z_]+\]")
    for item in masked_evidence:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if isinstance(text, str) and redaction_marker.sub("", text).strip():
            meaningful_evidence = True
        path = item.get("path")
        if item.get("kind") in PATH_EVIDENCE_KINDS and isinstance(path, str):
            if redaction_marker.sub("", path).strip():
                meaningful_evidence = True
    if not meaningful_evidence:
        raise FeedbackRejected(
            "suspected_secret", "required evidence has no meaning after redaction"
        )

    # path は毎回再検査し、同じ正規化先の内容取得だけ submission 内で共有する。
    fingerprints: list[dict[str, object]] = []
    fingerprints_by_path: dict[Path, dict[str, object]] = {}
    for index, item in enumerate(masked_evidence):
        if not isinstance(item, dict):
            continue
        if item.get("kind") not in PATH_EVIDENCE_KINDS:
            continue
        raw_path = item.get("path")
        if not isinstance(raw_path, str):
            raise FeedbackRejected("evidence_empty", "path evidence requires a path")
        normalized = _normalized_evidence_path(repo, base, raw_path, index)
        if normalized not in fingerprints_by_path:
            fingerprints_by_path[normalized] = _fingerprint(normalized)
        fingerprints.append(
            {"evidence_index": index, **fingerprints_by_path[normalized]}
        )
    return masked_value, fingerprints, redaction_count


def store_agent_observation(
    repo: Path,
    context: dict[str, Any],
    payload: object,
    *,
    observed_at: str | None = None,
    observation_id: str | None = None,
) -> tuple[dict[str, object], Path]:
    """検証済み agent observation を raw immutable record として保存する。"""
    masked, fingerprints, redaction_count = validate_agent_payload(
        payload, repo, work_root=Path(context["work_root"])
    )
    observed_at = observed_at or rfc3339_now()
    observation_id = observation_id or new_id(repo, "fbo")
    envelope: dict[str, Any] = {
        "schema_version": OBSERVATION_SCHEMA_VERSION,
        "observation_id": observation_id,
        "source": "agent_report",
        "observed_at": observed_at,
        "context": context,
        "versions": {
            "reporter": REPORTER_VERSION,
            "reporter_protocol": REPORTER_PROTOCOL_VERSION,
            "observation_schema": OBSERVATION_SCHEMA_VERSION,
            "rule_id": None,
        },
        "payload": masked,
        "evidence_fingerprints": fingerprints,
        "source_event": None,
    }
    path = _store_observation(repo, observation_id, observed_at, envelope)
    return {
        "status": "accepted",
        "observation_id": observation_id,
        "redaction_count": redaction_count,
    }, path


def machine_observation_id(rule_id: str, event_id: str) -> str:
    """同じ stable event の再検出で変わらない observation ID を返す。"""
    digest = hashlib.sha256(f"{rule_id}\0{event_id}".encode("utf-8")).hexdigest()
    return f"fbo_{digest[:32]}"


def machine_workload_limitation(rule_id: str) -> str:
    """機械検出規則ごとに、観測元で解決できなかった理由を返す。"""
    # raw の削除後に未終了案件を再確認するときも同じ理由を使う。
    return {
        "feedback.reporter_unavailable.v1": "reporter の利用不能は本命 workload では修復できないため、後続の確認が必要である。",
        "codex.structured_output_validation_exhausted.v1": "現在の論理 call では正式な出力を受理できず、builder と schema の確認が必要である。",
    }[rule_id]


def store_machine_observation(
    repo: Path,
    context: dict[str, Any],
    *,
    rule_id: str,
    category: str,
    subject_type: str,
    normalized_subject_id: str,
    summary: str,
    impact: str,
    human_action: str,
    event: dict[str, Any],
    log_path: Path,
) -> tuple[str, Path]:
    """allowlist rule の occurrence を deterministic raw record として保存する。"""
    event_id = event["event_id"]
    observed_at = event["occurred_at"]
    observation_id = machine_observation_id(rule_id, event_id)
    source_event_fields = {
        key: value
        for key, value in event.items()
        if key
        not in {
            "message",
            "stderr",
            "command_text",
        }
    }
    payload: dict[str, Any] = {
        "rule_id": rule_id,
        "rule_version": 1,
        "category": category,
        "subject_type": subject_type,
        "normalized_subject_id": normalized_subject_id,
        "summary": summary,
        "impact": impact,
        "workload_limitation": machine_workload_limitation(rule_id),
        "human_action": human_action,
        "event_fields": source_event_fields,
    }
    masked_payload, _ = _mask_payload(payload)
    if not isinstance(masked_payload, dict):
        raise FeedbackRejected(
            "suspected_secret", "machine observation payload could not be redacted"
        )

    # machine identity と source event の相互参照は redact できない。これらの
    # field 自体に secret が含まれる場合は、不整合な raw record を保存せず拒否する。
    protected_payload_fields = {
        "rule_id",
        "rule_version",
        "category",
        "subject_type",
        "normalized_subject_id",
    }
    protected_event_fields = {
        "event_schema_version",
        "event_id",
        "event_type",
        "occurred_at",
        "subcommand_invocation_id",
        "agent_call_id",
        "agent_call_kind",
        "codex_call_id",
        "codex_session_id",
        "component",
        "failure_code",
        "call_log_path",
        "schema_sha256",
        "last_failure_stage",
    }
    masked_event_fields = masked_payload.get("event_fields")
    if not isinstance(masked_event_fields, dict):
        raise FeedbackRejected(
            "suspected_secret", "machine event fields could not be redacted"
        )
    for field in protected_payload_fields:
        if masked_payload.get(field) != payload.get(field):
            raise FeedbackRejected(
                "suspected_secret",
                f"machine payload identity field cannot be redacted: {field}",
            )
    for field in protected_event_fields:
        if masked_event_fields.get(field) != source_event_fields.get(field):
            raise FeedbackRejected(
                "suspected_secret",
                f"machine event identity field cannot be redacted: {field}",
            )

    envelope: dict[str, Any] = {
        "schema_version": OBSERVATION_SCHEMA_VERSION,
        "observation_id": observation_id,
        "source": "machine_rule",
        "observed_at": observed_at,
        "context": context,
        "versions": {
            "reporter": None,
            "reporter_protocol": None,
            "observation_schema": OBSERVATION_SCHEMA_VERSION,
            "rule_id": rule_id,
        },
        "payload": masked_payload,
        "evidence_fingerprints": [],
        "source_event": {
            "event_id": event_id,
            "event_type": event["event_type"],
            "event_schema_version": event["event_schema_version"],
            "log_path": str(log_path.resolve()),
            "event_sha256": sha256_bytes(canonical_json_bytes(event)),
        },
    }
    path = _store_observation(repo, observation_id, observed_at, envelope)
    return observation_id, path


def iter_observation_paths(repo: Path) -> list[Path]:
    """存在する raw observation file を path 順で列挙する。"""
    root = observation_root(repo)
    if _has_symlink_component(root) or not root.is_dir():
        return []
    return sorted(
        path
        for path in root.rglob("fbo_*.json")
        if not _has_symlink_component(path) and path.is_file()
    )


def read_json_object(path: Path, *, content: bytes | None = None) -> dict[str, Any]:
    """UTF-8 JSON file または取得済み byte 列を object として読む。"""
    # hash 検査済みの byte 列がある場合は file を読み直さない。
    text = (
        path.read_text(encoding="utf-8") if content is None else content.decode("utf-8")
    )
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError(f"JSON top-level must be an object: {path}")
    return value


def unprocessed_observation_paths(repo: Path) -> list[Path]:
    """raw store に残る pending observation を返す。"""
    # publication 後 cleanup 中の observation だけを処理済みとして除外する。
    from .runtime_feedback_state import published_cleanup_observation_ids

    root = observation_root(repo)
    # {{work-root}}/spec/app_spec/feedback_observation.md
    # 不正な親 component を、存在しない初期 state として扱わない。
    current = os.path.abspath(root)
    while current != os.path.dirname(current):
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            current = os.path.dirname(current)
            continue
        except OSError as exc:
            raise ValueError(
                f"feedback observation root is not a regular directory: {root}"
            ) from exc
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise ValueError(
                f"feedback observation root is not a regular directory: {root}"
            )
        current = os.path.dirname(current)
    # 親は directory ごとに検査し、各 file から同じ祖先を再走査しない。
    # scandir の失敗を伝播させ、読めない subtree を空の inventory にしない。
    validated_paths: list[Path] = []
    directories = [root] if root.exists() else []
    while directories:
        directory = directories.pop()
        if _has_symlink_component(directory):
            raise ValueError(
                f"feedback observation store has an invalid artifact: {directory}"
            )
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    directories.append(path)
                elif (
                    not stat.S_ISREG(mode)
                    or path.suffix != ".json"
                    or not path.name.startswith("fbo_")
                ):
                    raise ValueError(
                        f"feedback observation store has an invalid artifact: {path}"
                    )
                else:
                    validated_paths.append(path)
    processed_ids = published_cleanup_observation_ids(repo)
    return sorted(path for path in validated_paths if path.stem not in processed_ids)


def feedback_completion_counts(
    repo: Path,
) -> tuple[int | None, list[str]]:
    """通常サブコマンド完了時の pending observation 件数と warning を返す。"""
    # {{work-root}}/spec/app_spec/console_and_file_log.md
    # {{work-root}}/spec/app_spec/feedback_observation.md
    try:
        pending = unprocessed_observation_paths(repo)
    except Exception:
        return (
            None,
            [
                "repository-local feedback state を安全に検証できないため件数を計算できません。",
            ],
        )
    warnings: list[str] = []
    # notification threshold は詳細を展開せず report 実行だけを促す。
    # 件数または古い一件で通知が確定した後は、残りの本文を読む必要がない。
    threshold_reached = len(pending) >= 100
    if not threshold_reached:
        now = datetime.now(timezone.utc)
        for path in pending:
            try:
                observation = read_json_object(path)
                observed_at = observation.get("observed_at")
                if not isinstance(observed_at, str):
                    continue
                age = now - parse_rfc3339(observed_at).astimezone(timezone.utc)
                if age.total_seconds() >= 7 * 86400:
                    threshold_reached = True
                    break
            except OSError, UnicodeError, ValueError, json.JSONDecodeError:
                continue
    if threshold_reached:
        warnings.append(
            "pending feedback が蓄積しています。`cmoc feedback report` を実行してください。"
        )
    return len(pending), warnings
