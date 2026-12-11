"""Content-addressed JSON artifacts in a project and owner scope."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_KIND = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _canonical_json(value: Any) -> bytes:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    if json.loads(encoded) != value:
        raise ValueError("Artifacts must contain JSON values with string object keys")
    return encoded


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _scope_id(value: str, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a nonempty string")
    return _digest(value.encode("utf-8"))


def _filesystem_path(path: Path) -> Path:
    # Hash components can bring even ordinary registry paths past MAX_PATH.
    value = str(path)
    if os.name != "nt" or value.startswith("\\\\?\\"):
        return path
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def _retry_windows_locked(action, *, attempts: int = 20, delay: float = 0.05):
    """Windows 上新建文件可能被杀软/索引器短暂独占（WinError 32 / Errno 13）。

    并发写同一 content 时 loser 线程要读 winner 刚发布的文件，winner 自己要
    清理 staged 文件，都会撞进这个窗口；短重试穿越它，耗尽仍失败才抛出。
    """
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


@dataclass(frozen=True, slots=True)
class EvaluationStore:
    """Store immutable artifacts under a trusted, absolute filesystem root.

    Artifact IDs are the SHA-256 of canonical UTF-8 JSON. A read always
    requires the same project, owner, and kind under which the object was put.
    Concurrent writers publish a complete file without replacing an existing one.
    The root filesystem must support hard links (e.g. NTFS, ext4).
    """

    root: Path
    project_id: str
    owner_id: str

    def __post_init__(self) -> None:
        root = Path(self.root)
        if not root.is_absolute():
            raise ValueError("Evaluation root must be absolute")
        object.__setattr__(self, "root", root.resolve())
        _scope_id(self.project_id, "project_id")
        _scope_id(self.owner_id, "owner_id")

    def _path(self, kind: str, artifact_id: str) -> Path:
        if not isinstance(kind, str) or not _KIND.fullmatch(kind):
            raise ValueError("Invalid evaluation artifact kind")
        if not isinstance(artifact_id, str) or not _DIGEST.fullmatch(artifact_id):
            raise ValueError("Invalid evaluation artifact ID: expected a SHA-256 digest")
        project = _scope_id(self.project_id, "project_id")
        owner = _scope_id(self.owner_id, "owner_id")
        # Prefix every component, including kinds such as Windows device names.
        path = _filesystem_path(
            self.root / f"p-{project}" / f"o-{owner}" / f"kind-{kind}" / f"{artifact_id}.json"
        )
        if _filesystem_path(path.resolve()) != path:
            raise ValueError("Evaluation artifact path must not redirect through symlinks or junctions")
        return path

    def put(self, kind: str, payload: dict) -> str:
        """Publish a JSON object and return its stable content ID."""
        if not isinstance(payload, dict):
            raise TypeError("Evaluation artifact payload must be a JSON object")
        content = _canonical_json(payload)
        artifact_id = _digest(content)
        path = self._path(kind, artifact_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            self._check_existing(path, content)
            return artifact_id

        with tempfile.NamedTemporaryFile(dir=path.parent, prefix="write-", delete=False) as file:
            staged = Path(file.name)
            try:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
                file.close()
                try:
                    os.link(staged, path)
                except FileExistsError:
                    self._check_existing(path, content)
            finally:
                file.close()
                _retry_windows_locked(staged.unlink)
        return artifact_id

    @staticmethod
    def _check_existing(path: Path, content: bytes) -> None:
        if _retry_windows_locked(path.read_bytes) != content:
            raise ValueError("Existing evaluation artifact does not match its content ID")

    def list_ids(self, kind: str) -> list[str]:
        """List artifact IDs within this project and owner scope."""
        directory = self._path(kind, "0" * 64).parent
        return sorted(path.stem for path in directory.glob("*.json") if _DIGEST.fullmatch(path.stem))

    def get(self, kind: str, id: str) -> dict:
        """Read a fresh copy of an artifact, verifying its content ID."""
        path = self._path(kind, id)
        content = path.read_bytes()
        if _digest(content) != id:
            raise ValueError("Stored evaluation artifact does not match its content ID")
        payload = json.loads(content)
        if not isinstance(payload, dict) or _canonical_json(payload) != content:
            raise ValueError("Stored evaluation artifact is not a canonical JSON object")
        return payload
