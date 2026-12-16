"""Persistent-хранилище известных узлов сети.

Узел помнит peers между перезапусками: адрес, доступность, совместимость
и состояние синхронизации. Статический PEERS_JSON только «сеет» список,
дальше источник истины — этот файл.
"""
import json
import os
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

SYNC_STATES = {
    "in_sync",
    "behind",
    "ahead",
    "diverged",
    "unreachable",
    "incompatible",
    "unknown",
}


@dataclass
class PeerRecord:
    peer_id: str
    url: str
    first_seen: float = 0.0
    last_seen: float = 0.0
    reachable: bool = False
    compatible: bool = False
    network_id: str | None = None
    genesis_hash: str | None = None
    height: int | None = None
    head_hash: str | None = None
    block_count: int | None = None
    sync_state: str = "unknown"
    first_missing_index: int | None = None
    last_sync_at: float | None = None
    last_error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "PeerRecord":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


class PeerStore:
    def __init__(self, path: Path | None):
        self.path = path
        self._lock = threading.RLock()
        self._records: dict[str, PeerRecord] = {}
        if path is not None and path.exists():
            self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        peers = data.get("peers") if isinstance(data, dict) else None
        if not isinstance(peers, list):
            return
        for entry in peers:
            if isinstance(entry, dict) and entry.get("peer_id") and entry.get("url"):
                record = PeerRecord.from_dict(entry)
                self._records[record.peer_id] = record

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(
                    {"peers": [r.to_dict() for r in self._records.values()]},
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
            raise

    def upsert(self, peer_id: str, url: str, **fields) -> PeerRecord:
        with self._lock:
            record = self._records.get(peer_id)
            now = time.time()
            if record is None:
                record = PeerRecord(
                    peer_id=peer_id, url=url, first_seen=now, last_seen=now
                )
                self._records[peer_id] = record
            else:
                record.url = url
                record.last_seen = now
            for key, value in fields.items():
                if key in PeerRecord.__dataclass_fields__:
                    setattr(record, key, value)
            self._save()
            return record

    def update(self, peer_id: str, **fields) -> PeerRecord | None:
        with self._lock:
            record = self._records.get(peer_id)
            if record is None:
                return None
            record.last_seen = time.time()
            for key, value in fields.items():
                if key in PeerRecord.__dataclass_fields__:
                    setattr(record, key, value)
            self._save()
            return record

    def get(self, peer_id: str) -> PeerRecord | None:
        with self._lock:
            return self._records.get(peer_id)

    def all(self) -> list[PeerRecord]:
        with self._lock:
            return list(self._records.values())
