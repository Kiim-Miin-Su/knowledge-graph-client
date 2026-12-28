"""원본을 백업한 뒤 파일을 교체하고, 그 뒤에 편집하지 않은 파일만 되돌린다."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path


class StoreError(RuntimeError):
    pass


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Store:
    def __init__(self, folder: Path, vault: Path):
        self.folder = folder.expanduser().resolve()
        self.vault = vault
        if self.folder == vault or vault in self.folder.parents:
            raise StoreError("백업 폴더는 Vault 밖에 있어야 합니다. Vault 안에 두면 노트로 검색되거나 동기화됩니다")

    def replace(self, relative: str, before: bytes, after: bytes, note_id: str) -> None:
        now = datetime.now(timezone.utc)
        name = f"{now:%Y%m%dT%H%M%S%f}Z-{digest(relative.encode())[:8]}"
        entry = self.folder / "backups" / name
        entry.mkdir(parents=True, mode=0o700)
        _write_new(entry / "before.md", before)
        record = {
            "vault": str(self.vault),
            "path": relative,
            "note_id": note_id,
            "at": now.isoformat(),
            "before": digest(before),
            "after": digest(after),
        }
        _write_new(entry / "record.json", json.dumps(record, ensure_ascii=False, indent=2).encode())
        self._swap(relative, digest(before), after)

    def create(self, relative: str, data: bytes) -> None:
        """완성된 파일만 나타나게 하고, 같은 이름의 파일이 있으면 덮어쓰지 않는다."""
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = _write_temporary(path.parent, data)
        try:
            os.link(temporary, path)
        except FileExistsError as error:
            raise StoreError(f"같은 이름의 파일이 이미 있습니다: {relative}") from error
        finally:
            temporary.unlink()

    def previous_id(self, relative: str, before: bytes) -> str | None:
        """같은 자리의 같은 메모를 되돌렸다가 다시 정리하면 전에 받은 ID를 쓴다."""
        for _, record in self._records(relative):
            if record["before"] == digest(before):
                return record["note_id"]
        return None

    def restore(self, relative: str) -> str:
        """마지막 정리 전으로 되돌린다. 돌려주는 값은 사용한 백업 폴더 이름이다."""
        path = self.vault / relative
        if not path.is_file():
            raise StoreError(f"파일이 없습니다: {relative}")
        current = digest(path.read_bytes())
        records = self._records(relative)
        if not records:
            raise StoreError(f"이 파일의 백업이 없습니다: {relative}")
        entry, record = records[0]
        if current == record["before"]:
            raise StoreError("이미 정리 전 내용입니다")
        if current != record["after"]:
            raise StoreError(f"정리한 뒤에 편집된 파일이라 덮어쓰지 않았습니다. 원본: {entry / 'before.md'}")
        self._swap(relative, current, (entry / "before.md").read_bytes())
        return entry.name

    def _records(self, relative: str) -> list[tuple[Path, dict]]:
        wanted = unicodedata.normalize("NFC", relative)
        found = []
        for file in sorted((self.folder / "backups").glob("*/record.json"), reverse=True):
            record = json.loads(file.read_text(encoding="utf-8"))
            if record["vault"] == str(self.vault) and unicodedata.normalize("NFC", record["path"]) == wanted:
                found.append((file.parent, record))
        return found

    def _swap(self, relative: str, expected: str, data: bytes) -> None:
        path = self.vault / relative
        temporary = _write_temporary(path.parent, data)
        try:
            shutil.copymode(path, temporary)
            if digest(path.read_bytes()) != expected:
                raise StoreError(f"처리하는 동안 파일이 바뀌어 저장하지 않았습니다: {relative}")
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
        if digest(path.read_bytes()) != digest(data):
            raise StoreError(f"저장 직후 내용이 다릅니다: {relative}")


def _write_temporary(folder: Path, data: bytes) -> Path:
    handle, name = tempfile.mkstemp(prefix=".kg-", suffix=".tmp", dir=folder)
    with os.fdopen(handle, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    return Path(name)


def _write_new(path: Path, data: bytes) -> None:
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
