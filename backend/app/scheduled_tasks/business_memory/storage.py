"""定时任务业务记忆存储：候选快照、发布指针、尝试状态与跨进程租约。

目录（任务专属，按隔离键分层）::

    <data registry>/scheduled_tasks/business_memory/<命名空间>/<归属范围>/<task_id>/
      candidates/v<N>.json      候选快照（版本化，只增不改）
      published.json            发布指针（只指向明确批准的候选版本）
      state.json                最近一次尝试与最近一次成功的输入指纹
      publication_log.jsonl     批准、回退与模式切换记录（含操作人）
      lease.json                有期限的跨进程租约

隔离键的三段都经 ``isolation_segment`` 编码成"可读前缀-原值摘要"，不同的身份、任务或
命名空间不会落到同一目录，也不能借文件名拼接越界。旧执行摘要链路的 cases.jsonl、
MEMORY.md 与元数据不在此目录，也绝不作为本链路的输入。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import portalocker

from app.agent.memory.memory_paths import safe_memory_segment
from app.utils.path_config import get_data_registry

from .contracts import canonical_json

SNAPSHOT_SCHEMA = "scheduled_task_business_memory.v1"


class LeaseLost(RuntimeError):
    """租约已被其他进程接管或已过期：在途结果不得写入。"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, default=str)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def snapshot_digest(snapshot: dict[str, Any]) -> str:
    body = {key: value for key, value in snapshot.items() if key != "digest"}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()[:24]


def deployment_namespace() -> str:
    """实际部署的项目命名空间（原值）；数据注册表根目录本身已是部署级隔离。"""
    from config.settings import settings

    return str(getattr(settings, "project_id", "") or "")


_SLUG_MAX_CHARS = 40
_DIGEST_CHARS = 16


def isolation_segment(value: Any, *, field: str) -> str:
    """隔离键的单段目录名：可读前缀加原值摘要，任何两个不同的值都不会落到同一目录。

    直接拿原值当目录名，在大小写不敏感的文件系统上 ``Alice`` 与 ``alice`` 是同一目录；
    把 ``:`` 换成 ``_`` 这类有损编码会让 ``a:b`` 与 ``a_b`` 同目录；去首尾空白、
    Unicode 规范化差异也都会把两个身份并到一个目录。摘要按原值的 UTF-8 字节计算，
    不做任何折叠，前缀只为人读。目录名固定以十六进制摘要结尾，也规避了尾点、
    尾空格与保留名的问题。
    """
    raw = str(value)
    safe_memory_segment(raw, field=field)  # 只做校验：非空、长度、禁用字符与控制符
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")[:_SLUG_MAX_CHARS].rstrip("-") or "id"
    return f"{slug}-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:_DIGEST_CHARS]}"


class BusinessMemoryStorage:
    """单个定时任务的业务记忆存储。"""

    def __init__(self, task: Any, *, base_dir: Path | None = None, namespace: str | None = None):
        owner_scope = getattr(task, "owner_user_id", None)
        if owner_scope is None or not str(owner_scope).strip():
            # 缺身份时拒绝扩大到共享范围。
            raise ValueError("business memory requires a task owner scope")
        self.namespace = isolation_segment(namespace or deployment_namespace(), field="namespace")
        self.owner_scope = isolation_segment(owner_scope, field="owner scope")
        self.task_id = isolation_segment(getattr(task, "task_id", ""), field="task ID")
        base = Path(base_dir) if base_dir else get_data_registry() / "scheduled_tasks" / "business_memory"
        self.task_dir = (base / self.namespace / self.owner_scope / self.task_id).resolve()
        if not self.task_dir.is_relative_to(base.resolve()):
            raise ValueError("business memory directory escapes the registry")
        self.candidates_dir = self.task_dir / "candidates"
        self.pointer_file = self.task_dir / "published.json"
        self.state_file = self.task_dir / "state.json"
        self.log_file = self.task_dir / "publication_log.jsonl"
        self.lease_file = self.task_dir / "lease.json"
        self.lock_file = self.task_dir / ".lock"

    @contextmanager
    def _lock(self) -> Iterator[None]:
        self.task_dir.mkdir(parents=True, exist_ok=True)
        with portalocker.Lock(str(self.lock_file), mode="a", timeout=15,
                              flags=portalocker.LOCK_EX | portalocker.LOCK_NB):
            yield

    def _read_json(self, path: Path) -> dict[str, Any] | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    # ---- 租约：模型调用期间不持有，只在提交时核对 ----

    def acquire_lease(self, seconds: float, *, holder: str = "") -> str | None:
        """取得有期限的跨进程租约；已有未过期租约时返回 None。"""
        if seconds <= 0:
            raise ValueError("lease seconds must be positive")
        now = _now()
        token = uuid.uuid4().hex
        with self._lock():
            current = self._read_json(self.lease_file)
            expires = _parse((current or {}).get("expires_at"))
            if current and expires is not None and expires > now:
                return None
            self._write_lease(token, holder, now, now + timedelta(seconds=seconds))
        return token

    def _write_lease(self, token: str, holder: str, acquired: datetime, expires: datetime) -> None:
        _write_json_atomic(self.lease_file, {
            "token": token, "holder": str(holder)[:80],
            "acquired_at": acquired.isoformat(timespec="seconds"),
            "expires_at": expires.isoformat(timespec="seconds"),
        })

    def _lease_valid_unlocked(self, token: str) -> bool:
        current = self._read_json(self.lease_file)
        expires = _parse((current or {}).get("expires_at"))
        return bool(current) and current.get("token") == token and expires is not None and expires > _now()

    def lease_valid(self, token: str) -> bool:
        with self._lock():
            return self._lease_valid_unlocked(token)

    def release_lease(self, token: str) -> None:
        with self._lock():
            current = self._read_json(self.lease_file)
            if current and current.get("token") == token:
                self.lease_file.unlink(missing_ok=True)

    # ---- 候选快照 ----

    def candidate_path(self, version: int) -> Path:
        return self.candidates_dir / f"v{int(version)}.json"

    def candidate_versions(self) -> list[int]:
        if not self.candidates_dir.is_dir():
            return []
        versions = []
        for path in self.candidates_dir.glob("v*.json"):
            digits = path.stem[1:]
            if digits.isdigit():
                versions.append(int(digits))
        return sorted(versions)

    def publish_candidate(self, snapshot: dict[str, Any], *, lease_token: str) -> int:
        """在锁内核对租约后原子写入下一个候选版本；租约失效则拒绝写入。"""
        with self._lock():
            if not self._lease_valid_unlocked(lease_token):
                raise LeaseLost("business memory lease lost before candidate commit")
            version = max(self.candidate_versions() + [0]) + 1
            document = {**snapshot, "schema": SNAPSHOT_SCHEMA, "version": version}
            document["digest"] = snapshot_digest(document)
            _write_json_atomic(self.candidate_path(version), document)
            return version

    def read_candidate(self, version: int) -> dict[str, Any] | None:
        document = self._read_json(self.candidate_path(int(version)))
        if not document or document.get("schema") != SNAPSHOT_SCHEMA:
            return None
        if document.get("digest") != snapshot_digest(document):
            return None
        return document

    # ---- 发布指针：候选与发布隔离，批准只移动指针 ----

    def pointer(self) -> dict[str, Any] | None:
        return self._read_json(self.pointer_file)

    def published(self) -> dict[str, Any] | None:
        pointer = self.pointer()
        return pointer if pointer and pointer.get("version") else None

    def read_published(self) -> dict[str, Any] | None:
        pointer = self.published()
        if not pointer:
            return None
        document = self.read_candidate(int(pointer["version"]))
        if document is None or document.get("digest") != pointer.get("digest"):
            return None
        return document

    def approve(self, version: int, *, approver: str, note: str = "") -> dict[str, Any]:
        approver = str(approver or "").strip()
        if not approver:
            raise ValueError("approver is required to publish a business memory snapshot")
        with self._lock():
            document = self.read_candidate(int(version))
            if document is None:
                raise ValueError(f"business memory candidate v{version} not found or corrupted")
            record = {
                "action": "approve", "version": int(version), "digest": document["digest"],
                "approver": approver[:80], "at": _now().isoformat(timespec="seconds"), "note": str(note)[:200],
            }
            _write_json_atomic(self.pointer_file, {
                "version": int(version), "digest": document["digest"], "approved_by": approver[:80],
                "approved_at": record["at"], "note": str(note)[:200],
            })
            self._append_log(record)
            return record

    def revoke(self, *, approver: str, reason: str = "") -> bool:
        """回退入口：撤销发布指针，候选文件保留供追溯。"""
        approver = str(approver or "").strip()
        if not approver:
            raise ValueError("approver is required to revoke a business memory snapshot")
        with self._lock():
            pointer = self.pointer()
            if not pointer or not pointer.get("version"):
                return False
            record = {
                "action": "revoke", "version": pointer.get("version"), "digest": pointer.get("digest"),
                "approver": approver[:80], "at": _now().isoformat(timespec="seconds"), "reason": str(reason)[:200],
            }
            _write_json_atomic(self.pointer_file, {
                "version": None, "digest": None, "revoked_by": approver[:80],
                "revoked_at": record["at"], "reason": str(reason)[:200],
            })
            self._append_log(record)
            return True

    def _append_log(self, record: dict[str, Any]) -> None:
        self.task_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_file, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def record_operator_action(self, action: str, *, actor: str, **details: Any) -> dict[str, Any]:
        """记录操作人在本任务上的管理动作（如切换模式），与批准、回退同一条审计链。"""
        actor = str(actor or "").strip()
        if not actor:
            raise ValueError("approver is required to record a business memory action")
        record = {
            "action": str(action), "approver": actor[:80],
            "at": _now().isoformat(timespec="seconds"), **details,
        }
        with self._lock():
            self._append_log(record)
        return record

    def publication_log(self) -> list[dict[str, Any]]:
        try:
            lines = self.log_file.read_text(encoding="utf-8").splitlines()
        except (FileNotFoundError, OSError):
            return []
        records = []
        for line in lines:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                records.append(value)
        return records

    # ---- 尝试状态 ----

    def read_state(self) -> dict[str, Any]:
        return self._read_json(self.state_file) or {}

    def update_state(self, **fields: Any) -> dict[str, Any]:
        with self._lock():
            state = self._read_json(self.state_file) or {}
            state.update(fields)
            state["updated_at"] = _now().isoformat(timespec="seconds")
            _write_json_atomic(self.state_file, state)
            return state

    def delete(self) -> bool:
        """删除任务时整目录清除；同名重建的任务读不到旧快照。"""
        if not self.task_dir.exists():
            return False
        shutil.rmtree(self.task_dir)
        return True
