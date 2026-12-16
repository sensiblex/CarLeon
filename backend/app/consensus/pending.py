"""Durable-хранилище незавершённых операций консенсуса.

Хранится отдельно от blockchain.json: pending-записи, proposals, голоса
и результаты commit. Атомарная запись через временный файл.
"""
import json
import os
import tempfile
import time
from pathlib import Path


class PendingStoreError(ValueError):
    """Файл pending-состояния нельзя загрузить."""


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


class PendingStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.records: list[dict] = []
        self.proposals: dict[str, dict] = {}
        self.next_record_seq = 1
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise PendingStoreError(f"Файл {self.path} не является корректным JSON: {e}") from e
        if not isinstance(data, dict):
            raise PendingStoreError(f"Файл {self.path}: ожидался JSON-объект")
        records = data.get("records", [])
        proposals = data.get("proposals", {})
        if not isinstance(records, list) or not isinstance(proposals, dict):
            raise PendingStoreError(f"Файл {self.path}: неверный формат pending-состояния")
        self.records = records
        self.proposals = proposals
        self.next_record_seq = int(data.get("next_record_seq", 1))

    def save(self) -> None:
        _atomic_write(
            self.path,
            {
                "records": self.records,
                "proposals": self.proposals,
                "next_record_seq": self.next_record_seq,
                "saved_at": time.time(),
            },
        )
