import json
import logging
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import httpx

from app.blockchain.block import Block
from app.blockchain.chain import Blockchain, InvalidBlockError
from app.blockchain.transaction import StatusChange
from app.services.blockchain_service import BlockchainService
from app.services.peer_store import PeerStore

logger = logging.getLogger(__name__)


class PeerNetworkError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        code: str = "peer_error",
        details: object | None = None,
    ):
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


@dataclass(frozen=True)
class Peer:
    peer_id: str
    url: str

    @classmethod
    def parse_many(cls, raw: str) -> list["Peer"]:
        try:
            entries = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError("PEERS_JSON must contain a JSON array") from error
        if not isinstance(entries, list):
            raise ValueError("PEERS_JSON must contain a JSON array")

        peers: list[Peer] = []
        seen_ids: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("Each peer must be an object with id and url")
            peer_id = entry.get("id")
            url = entry.get("url")
            parsed_url = urlsplit(url) if isinstance(url, str) else None
            if (
                not isinstance(peer_id, str)
                or not peer_id
                or peer_id in seen_ids
                or parsed_url is None
                or parsed_url.scheme not in {"http", "https"}
                or not parsed_url.hostname
                or parsed_url.path not in {"", "/"}
                or parsed_url.username
                or parsed_url.password
                or parsed_url.query
                or parsed_url.fragment
            ):
                raise ValueError("Peer entries require a unique id and an http(s) base URL")
            peers.append(Peer(peer_id=peer_id, url=url.rstrip("/")))
            seen_ids.add(peer_id)
        return peers


class NetworkService:
    def __init__(
        self,
        blockchain_service: BlockchainService,
        *,
        node_id: str,
        network_id: str,
        peers_json: str,
        api_key: str,
        timeout_seconds: float = 3.0,
        transport: httpx.BaseTransport | None = None,
        peers_path=None,
        sync_poll_seconds: float = 5.0,
        leader_id: str | None = None,
        consensus_quorum: int = 2,
        consensus_vote_timeout: float = 2.0,
    ):
        self.blockchain_service = blockchain_service
        self.node_id = node_id
        self.network_id = network_id
        self.peers = Peer.parse_many(peers_json)
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.transport = transport
        self.peer_store = PeerStore(peers_path)
        self.sync_poll_seconds = sync_poll_seconds
        from app.consensus.service import ConsensusService

        self.consensus = ConsensusService(
            blockchain_service,
            node_id=node_id,
            leader_id=leader_id,
            quorum=consensus_quorum,
            vote_timeout_seconds=consensus_vote_timeout,
            network=self,
        )
        self._sync_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._sync_threads: set[threading.Thread] = set()
        self._threads_guard = threading.Lock()
        self._stop_event = threading.Event()
        self._poll_thread: threading.Thread | None = None
        for peer in self.peers:
            self.peer_store.upsert(peer.peer_id, peer.url)
        blockchain_service.on_new_block = self._on_local_new_block

    @property
    def chain(self) -> Blockchain:
        return self.blockchain_service.chain

    # ---------- базовое состояние ----------

    def peer_identity(self, peer_id: str) -> dict:
        peer = self._peer(peer_id)
        response = self._request(peer, "GET", "/identity")
        data = response.get("data")
        if not isinstance(data, dict) or data.get("node_id") != peer_id or not isinstance(data.get("public_key"), str):
            raise PeerNetworkError("Некорректная криптографическая идентичность узла", code="invalid_peer_identity")
        return data

    def info(self) -> dict:
        blocks = self.chain.chain
        head = blocks[-1] if blocks else None
        genesis = blocks[0] if blocks else None
        return {
            "node_id": self.node_id,
            "network_id": self.network_id,
            "genesis_hash": genesis.hash if genesis else None,
            "block_count": len(blocks),
            "height": head.index if head else -1,
            "head_hash": head.hash if head else None,
            "valid": self.chain.is_valid(),
        }

    def _peer(self, peer_id: str) -> Peer:
        for peer in self.peers:
            if peer.peer_id == peer_id:
                return peer
        record = self.peer_store.get(peer_id)
        if record is not None and record.url:
            return Peer(peer_id=record.peer_id, url=record.url)
        raise PeerNetworkError(
            f"Узел '{peer_id}' не настроен и не известен",
            status_code=404,
            code="unknown_peer",
        )

    def _known_peer_ids(self) -> list[str]:
        ids = [peer.peer_id for peer in self.peers]
        for record in self.peer_store.all():
            if record.peer_id not in ids:
                ids.append(record.peer_id)
        return ids

    def add_peer(self, peer_id: str, url: str) -> dict:
        parsed = Peer.parse_many(json.dumps([{"id": peer_id, "url": url}]))
        peer = parsed[0]
        record = self.peer_store.upsert(peer.peer_id, peer.url)
        return record.to_dict()

    def _sync_lock(self, peer_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._sync_locks.setdefault(peer_id, threading.Lock())

    def _request(
        self,
        peer: Peer,
        method: str,
        path: str,
        payload: dict | None = None,
        timeout: float | None = None,
    ) -> dict:
        url = f"{peer.url}/api/v1/network{path}"
        try:
            with httpx.Client(
                timeout=timeout if timeout is not None else self.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:
                response = client.request(
                    method,
                    url,
                    json=payload,
                    headers={"X-API-Key": self.api_key},
                )
        except httpx.TimeoutException as error:
            raise PeerNetworkError(
                f"Таймаут при обращении к узлу '{peer.peer_id}'",
                status_code=504,
                code="peer_timeout",
            ) from error
        except httpx.HTTPError as error:
            raise PeerNetworkError(
                f"Не удалось связаться с узлом '{peer.peer_id}': {error}",
                status_code=503,
                code="peer_unreachable",
            ) from error

        try:
            body = response.json()
        except ValueError:
            body = {"detail": response.text[:500]}
        if not response.is_success:
            detail = body.get("detail", body) if isinstance(body, dict) else body
            if isinstance(detail, dict):
                message = str(detail.get("message", detail))
                code = str(detail.get("code", "peer_rejected_request"))
            else:
                message = str(detail)
                code = "peer_rejected_request"
            raise PeerNetworkError(
                f"Узел '{peer.peer_id}' отклонил запрос: {message}",
                status_code=response.status_code,
                code=code,
                details=detail,
            )
        if not isinstance(body, dict):
            raise PeerNetworkError(
                f"Узел '{peer.peer_id}' вернул ответ не в формате JSON-объекта",
                code="invalid_peer_response",
            )
        return body

    # ---------- опрос и статус peers ----------

    def _remote_info(self, peer_id: str) -> tuple[Peer, dict]:
        peer = self._peer(peer_id)
        response = self._request(peer, "GET", "/info")
        remote_info = response.get("data")
        if not isinstance(remote_info, dict):
            raise PeerNetworkError(
                f"Узел '{peer_id}' вернул некорректное описание",
                code="invalid_peer_response",
            )
        return peer, remote_info

    def _check_compatible(self, peer_id: str, remote_info: dict) -> None:
        local_info = self.info()
        if (
            remote_info.get("node_id") != peer_id
            or remote_info.get("network_id") != self.network_id
            or remote_info.get("genesis_hash") != local_info["genesis_hash"]
            or remote_info.get("valid") is not True
        ):
            raise PeerNetworkError(
                f"Ответ узла '{peer_id}' не совпадает с ожидаемой идентичностью/сетью/genesis",
                status_code=409,
                code="incompatible_peer",
                details={
                    "expected_peer_id": peer_id,
                    "actual_peer_id": remote_info.get("node_id"),
                    "local_network_id": self.network_id,
                    "peer_network_id": remote_info.get("network_id"),
                    "local_genesis_hash": local_info["genesis_hash"],
                    "peer_genesis_hash": remote_info.get("genesis_hash"),
                    "peer_chain_valid": remote_info.get("valid"),
                },
            )

    def _compatible_peer_info(self, peer_id: str) -> tuple[Peer, dict]:
        peer, remote_info = self._remote_info(peer_id)
        self._check_compatible(peer_id, remote_info)
        return peer, remote_info

    @staticmethod
    def _state_from_compare(local: dict, remote: dict) -> str:
        if remote.get("head_hash") == local.get("head_hash"):
            return "in_sync"
        local_h = int(local.get("height", -1))
        remote_h = int(remote.get("height", -1))
        if remote_h > local_h:
            return "behind"
        if remote_h < local_h:
            return "ahead"
        return "diverged"

    def _record_remote_seen(
        self, peer_id: str, remote_info: dict, *, reachable: bool, compatible: bool
    ) -> None:
        self.peer_store.update(
            peer_id,
            reachable=reachable,
            compatible=compatible,
            network_id=remote_info.get("network_id"),
            genesis_hash=remote_info.get("genesis_hash"),
            height=remote_info.get("height"),
            head_hash=remote_info.get("head_hash"),
            block_count=remote_info.get("block_count"),
        )

    def peer_info(self, peer_id: str) -> dict:
        peer = self._peer(peer_id)
        try:
            _, remote_info = self._remote_info(peer_id)
            local_info = self.info()
            compatible = (
                remote_info.get("node_id") == peer_id
                and remote_info.get("network_id") == self.network_id
                and remote_info.get("genesis_hash") == local_info["genesis_hash"]
                and remote_info.get("valid") is True
            )
            self._record_remote_seen(
                peer_id, remote_info, reachable=True, compatible=compatible
            )
            record = self.peer_store.get(peer_id)
            state = self._state_from_compare(local_info, remote_info)
            if record is not None and record.sync_state == "diverged":
                state = "diverged"
            return {
                "peer_id": peer.peer_id,
                "url": peer.url,
                "reachable": True,
                "compatible": compatible,
                "node": remote_info,
                "sync_state": state,
                "first_missing_index": record.first_missing_index if record else None,
                "last_sync_at": record.last_sync_at if record else None,
                "last_error": record.last_error if record else None,
                "error": None if compatible else "Идентификатор узла, сеть или genesis не совпадают",
            }
        except PeerNetworkError as error:
            self.peer_store.update(peer_id, reachable=False, compatible=False)
            record = self.peer_store.get(peer_id)
            return {
                "peer_id": peer.peer_id,
                "url": peer.url,
                "reachable": False,
                "compatible": False,
                "node": None,
                "sync_state": "unreachable",
                "first_missing_index": record.first_missing_index if record else None,
                "last_sync_at": record.last_sync_at if record else None,
                "last_error": error.message,
                "error": error.to_dict(),
            }

    def peers_status(self) -> list[dict]:
        return [self.peer_info(peer_id) for peer_id in self._known_peer_ids()]

    # ---------- чтение блоков у peer ----------

    def local_block(self, block_hash: str) -> Block:
        for block in self.chain.chain:
            if block.hash == block_hash:
                return block
        raise PeerNetworkError(
            f"Блок '{block_hash}' не найден в локальной цепочке",
            status_code=404,
            code="block_not_found",
        )

    def local_blocks(
        self,
        from_index: int | None = None,
        to_index: int | None = None,
        from_hash: str | None = None,
        count: int | None = None,
    ) -> list[dict]:
        blocks = self.chain.chain
        if from_hash is not None:
            start = next(
                (i for i, b in enumerate(blocks) if b.hash == from_hash), None
            )
            if start is None:
                raise PeerNetworkError(
                    f"Блок '{from_hash}' не найден в локальной цепочке",
                    status_code=404,
                    code="block_not_found",
                )
            from_index = start
        start = 0 if from_index is None else max(0, from_index)
        end = len(blocks) - 1 if to_index is None else min(to_index, len(blocks) - 1)
        result = blocks[start : end + 1] if start <= end else []
        if count is not None:
            result = result[:count]
        return [b.to_dict() for b in result]

    def peer_block(self, peer_id: str, block_hash: str) -> dict:
        peer, _ = self._compatible_peer_info(peer_id)
        response = self._request(
            peer, "GET", f"/blocks/{quote(block_hash, safe='')}"
        )
        block = response.get("data")
        if not isinstance(block, dict):
            raise PeerNetworkError(
                f"Узел '{peer_id}' вернул некорректный блок",
                code="invalid_peer_response",
            )
        return block

    def peer_blocks(
        self,
        peer_id: str,
        from_index: int,
        to_index: int,
    ) -> list[dict]:
        peer, _ = self._compatible_peer_info(peer_id)
        response = self._request(
            peer,
            "GET",
            f"/blocks?from_index={from_index}&to_index={to_index}",
        )
        data = response.get("data")
        blocks = data.get("blocks") if isinstance(data, dict) else None
        if not isinstance(blocks, list):
            raise PeerNetworkError(
                f"Узел '{peer_id}' вернул некорректный диапазон блоков",
                code="invalid_peer_response",
            )
        return blocks

    def _remote_block_at(self, peer_id: str, index: int) -> dict | None:
        try:
            blocks = self.peer_blocks(peer_id, index, index)
        except PeerNetworkError as error:
            if error.code in {"peer_unreachable", "peer_timeout"}:
                raise
            return None
        return blocks[0] if blocks else None

    # ---------- отправка блоков ----------

    def send_block(self, peer_id: str, block_hash: str) -> dict:
        peer, _ = self._compatible_peer_info(peer_id)
        block = self.local_block(block_hash)
        return self._post_block(peer_id, peer, block.to_dict())

    def _post_block(self, peer_id: str, peer: Peer, block_data: dict) -> dict:
        response = self._request(
            peer,
            "POST",
            "/blocks",
            {"block": block_data},
        )
        receipt = response.get("data")
        if not isinstance(receipt, dict):
            raise PeerNetworkError(
                f"Узел '{peer_id}' вернул некорректное подтверждение",
                code="invalid_peer_response",
            )
        return {"peer_id": peer_id, **receipt}

    def forward_block(self, peer_id: str, block_data: dict) -> dict:
        """Отправить произвольный блок (не обязательно из локальной цепочки)
        на приём peer-узлу. Используется учебной лабораторией для ручных
        негативных сценариев."""
        peer, _ = self._compatible_peer_info(peer_id)
        return self._post_block(peer_id, peer, block_data)

    # ---------- приём блоков ----------

    def receive_block(self, block_data: dict) -> dict:
        try:
            block = Block.from_dict(block_data)
        except (KeyError, TypeError, ValueError) as error:
            raise PeerNetworkError(
                f"Структура блока некорректна: {error}",
                status_code=422,
                code="invalid_block_format",
            ) from error

        try:
            self.consensus.verify_sync_certificate(block)
        except Exception as error:
            if isinstance(error, PeerNetworkError):
                raise
            raise PeerNetworkError(
                str(error), status_code=409, code=getattr(error, "code", "invalid_consensus_certificate")
            ) from error
        self.blockchain_service.accept_peer_block(block, consensus_verified=True)
        return {
            "accepted": True,
            "node_id": self.node_id,
            "index": block.index,
            "hash": block.hash,
            "block_count": len(self.chain.chain),
            "head_hash": self.chain.last_block.hash,
            "validation": {"valid": True, "errors": []},
        }

    # ---------- push: уведомление о новом блоке ----------

    def _on_local_new_block(self, block: Block) -> None:
        thread = threading.Thread(target=self._broadcast_async, daemon=True)
        with self._threads_guard:
            self._sync_threads.add(thread)
        thread.start()

    def notify_payload(self) -> dict:
        info = self.info()
        return {
            "node_id": self.node_id,
            "network_id": self.network_id,
            "genesis_hash": info["genesis_hash"],
            "height": info["height"],
            "block_count": info["block_count"],
            "head_hash": info["head_hash"],
        }

    def broadcast_notify(self) -> None:
        """Синхронная рассылка head всем известным peers (для тестов/ручных вызовов)."""
        payload = self.notify_payload()
        for peer_id in self._known_peer_ids():
            try:
                peer = self._peer(peer_id)
            except PeerNetworkError:
                continue
            try:
                self._request(peer, "POST", "/notify", payload)
                self.peer_store.update(peer_id, reachable=True)
            except PeerNetworkError as error:
                self.peer_store.update(peer_id, reachable=False, last_error=error.message)

    def _broadcast_async(self) -> None:
        try:
            self.broadcast_notify()
        except Exception:
            logger.exception("notify broadcast failed")
        finally:
            with self._threads_guard:
                self._sync_threads.discard(threading.current_thread())

    def handle_notify(self, payload: dict, *, background: bool = True) -> dict:
        """Принять уведомление о вершине peer и при необходимости запустить догон."""
        sender_id = payload.get("node_id") if isinstance(payload, dict) else None
        if not isinstance(sender_id, str) or not sender_id or sender_id == self.node_id:
            return {"accepted": False, "reason": "unknown_or_self_sender"}
        try:
            peer = self._peer(sender_id)
        except PeerNetworkError:
            return {"accepted": False, "reason": "unknown_peer"}

        local_info = self.info()
        compatible = (
            payload.get("network_id") == self.network_id
            and payload.get("genesis_hash") == local_info["genesis_hash"]
        )
        self.peer_store.upsert(
            sender_id,
            peer.url,
            reachable=True,
            compatible=compatible,
            network_id=payload.get("network_id"),
            genesis_hash=payload.get("genesis_hash"),
            height=payload.get("height"),
            head_hash=payload.get("head_hash"),
            block_count=payload.get("block_count"),
            sync_state="unknown",
        )
        if not compatible:
            self.peer_store.update(sender_id, sync_state="incompatible")
            return {"accepted": True, "sync_scheduled": False, "reason": "incompatible"}

        needs_sync = (
            payload.get("head_hash") != local_info["head_hash"]
            or payload.get("height") != local_info["height"]
        )
        if not needs_sync:
            self.peer_store.update(sender_id, sync_state="in_sync")
            return {"accepted": True, "sync_scheduled": False}

        if background:
            self._spawn_sync(sender_id)
        else:
            self.sync_peer(sender_id)
        return {"accepted": True, "sync_scheduled": True}

    # ---------- pull: синхронизация ----------

    def _spawn_sync(self, peer_id: str) -> threading.Thread:
        thread = threading.Thread(
            target=self._sync_peer_guarded, args=(peer_id,), daemon=True
        )
        with self._threads_guard:
            self._sync_threads.add(thread)
        thread.start()
        return thread

    def _sync_peer_guarded(self, peer_id: str) -> None:
        try:
            self.sync_peer(peer_id)
        except Exception:
            logger.exception("sync with %s failed", peer_id)
        finally:
            with self._threads_guard:
                self._sync_threads.discard(threading.current_thread())

    def _find_common_ancestor(
        self, peer_id: str, local_height: int, remote_height: int
    ) -> int:
        """Индекс последнего общего блока (-1 — общего нет).

        Сначала проверяем вершину более короткой цепочки (1 запрос);
        при несовпадении — бинарный поиск по индексам.
        """
        probe = min(local_height, remote_height)
        remote_block = self._remote_block_at(peer_id, probe)
        if remote_block is not None and remote_block.get("hash") == self.chain.chain[
            probe
        ].hash:
            return probe
        lo, hi, answer = 0, probe - 1, -1
        while lo <= hi:
            mid = (lo + hi) // 2
            remote_block = self._remote_block_at(peer_id, mid)
            if remote_block is None:
                return answer
            if remote_block.get("hash") == self.chain.chain[mid].hash:
                answer = mid
                lo = mid + 1
            else:
                hi = mid - 1
        return answer

    def _pull_blocks(self, peer_id: str, from_index: int, to_index: int) -> dict:
        blocks = self.peer_blocks(peer_id, from_index, to_index)
        received = 0
        skipped = 0
        for raw in sorted(
            blocks, key=lambda b: b.get("index", 0) if isinstance(b, dict) else 0
        ):
            try:
                block = Block.from_dict(raw)
            except (KeyError, TypeError, ValueError) as error:
                return {
                    "received": received,
                    "skipped": skipped,
                    "error": f"некорректная структура блока: {error}",
                }
            try:
                self.consensus.verify_sync_certificate(block)
                self.blockchain_service.accept_peer_block(block, consensus_verified=True)
                received += 1
            except InvalidBlockError as error:
                already = bool(error.errors) and all(
                    item.type == "block_already_present" for item in error.errors
                )
                if already:
                    skipped += 1
                    continue
                return {
                    "received": received, "skipped": skipped,
                    "error": str(error),
                    "errors": [item.to_dict() for item in error.errors],
                }
            except Exception as error:
                return {
                    "received": received, "skipped": skipped,
                    "error": f"consensus_certificate_rejected: {error}",
                }
        return {"received": received, "skipped": skipped, "error": None}

    def _push_blocks(self, peer_id: str, peer: Peer, from_index: int, to_index: int) -> dict:
        sent = 0
        for index in range(from_index, to_index + 1):
            block = self.chain.chain[index]
            try:
                self._post_block(peer_id, peer, block.to_dict())
                sent += 1
            except PeerNetworkError as error:
                if error.status_code == 422 and error.code == "block_already_present":
                    sent += 1
                    continue
                return {"sent": sent, "error": error.message}
        return {"sent": sent, "error": None}

    def sync_peer(self, peer_id: str) -> dict:
        """Синхронизировать цепочку с peer в обе стороны. Не бросает исключений."""
        report = {
            "peer_id": peer_id,
            "state": "unknown",
            "local_height": len(self.chain.chain) - 1,
            "remote_height": None,
            "common_ancestor_index": None,
            "first_missing_index": None,
            "blocks_received": 0,
            "blocks_sent": 0,
            "duplicates_skipped": 0,
            "errors": [],
        }
        try:
            peer = self._peer(peer_id)
        except PeerNetworkError as error:
            report["state"] = "unreachable"
            report["errors"].append(error.message)
            self.peer_store.update(peer_id, sync_state="unreachable", last_error=error.message)
            return report

        with self._sync_lock(peer_id):
            try:
                _, remote_info = self._remote_info(peer_id)
            except PeerNetworkError as error:
                state = (
                    "incompatible"
                    if error.code in {"incompatible_peer", "invalid_peer_response"}
                    else "unreachable"
                )
                report["state"] = state
                report["errors"].append(error.message)
                self.peer_store.update(
                    peer_id, sync_state=state, reachable=False, last_error=error.message
                )
                return report

            try:
                self._check_compatible(peer_id, remote_info)
            except PeerNetworkError as error:
                report["state"] = "incompatible"
                report["errors"].append(error.message)
                self._record_remote_seen(peer_id, remote_info, reachable=True, compatible=False)
                self.peer_store.update(peer_id, sync_state="incompatible")
                return report

            self._record_remote_seen(peer_id, remote_info, reachable=True, compatible=True)
            local_height = len(self.chain.chain) - 1
            remote_height = int(remote_info.get("height", -1))
            report["local_height"] = local_height
            report["remote_height"] = remote_height

            if remote_height < 0 or local_height < 0:
                report["state"] = "diverged"
                self.peer_store.update(peer_id, sync_state="diverged")
                return report

            try:
                ancestor = self._find_common_ancestor(peer_id, local_height, remote_height)
            except PeerNetworkError as error:
                report["state"] = "unreachable"
                report["errors"].append(error.message)
                self.peer_store.update(
                    peer_id, sync_state="unreachable", last_error=error.message
                )
                return report
            report["common_ancestor_index"] = ancestor

            if ancestor == local_height and ancestor == remote_height:
                report["state"] = "in_sync"
                self.peer_store.update(
                    peer_id, sync_state="in_sync", first_missing_index=None, last_error=None, last_sync_at=time.time()
                )
                return report

            if ancestor == local_height and remote_height > local_height:
                try:
                    pull = self._pull_blocks(peer_id, local_height + 1, remote_height)
                except PeerNetworkError as error:
                    report["state"] = "unreachable"
                    report["errors"].append(error.message)
                    self.peer_store.update(
                        peer_id, sync_state="unreachable", last_error=error.message
                    )
                    return report
                report["blocks_received"] = pull["received"]
                report["duplicates_skipped"] = pull.get("skipped", 0)
                if pull["error"]:
                    report["state"] = "error"
                    report["errors"].append(pull["error"])
                    if pull.get("errors"):
                        report["errors"].extend(pull["errors"])
                    self.peer_store.update(
                        peer_id,
                        sync_state="behind",
                        first_missing_index=local_height + 1 + pull["received"],
                        last_error=pull["error"],
                        last_sync_at=time.time(),
                    )
                    return report
                report["state"] = "in_sync"
                self.peer_store.update(
                    peer_id, sync_state="in_sync", first_missing_index=None, last_error=None, last_sync_at=time.time()
                )
                return report

            if ancestor == remote_height and local_height > remote_height:
                try:
                    push = self._push_blocks(peer_id, peer, remote_height + 1, local_height)
                except PeerNetworkError as error:
                    report["state"] = "unreachable"
                    report["errors"].append(error.message)
                    self.peer_store.update(
                        peer_id, sync_state="unreachable", last_error=error.message
                    )
                    return report
                report["blocks_sent"] = push["sent"]
                if push["error"]:
                    report["state"] = "error"
                    report["errors"].append(push["error"])
                    self.peer_store.update(peer_id, sync_state="ahead", last_error=push["error"])
                    return report
                report["state"] = "in_sync"
                self.peer_store.update(
                    peer_id, sync_state="in_sync", first_missing_index=None, last_error=None, last_sync_at=time.time()
                )
                return report

            report["state"] = "diverged"
            report["first_missing_index"] = ancestor + 1
            self.peer_store.update(
                peer_id,
                sync_state="diverged",
                first_missing_index=ancestor + 1,
                last_error=None,
                last_sync_at=time.time(),
            )
            return report

    def sync_all(self) -> list[dict]:
        return [self.sync_peer(peer_id) for peer_id in self._known_peer_ids()]

    # ---------- фоновый pull-опрос ----------

    def start_sync_loop(self) -> None:
        if self.sync_poll_seconds <= 0:
            return
        if self._poll_thread is not None and self._poll_thread.is_alive():
            return
        self._stop_event.clear()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name=f"sync-{self.node_id}", daemon=True
        )
        self._poll_thread.start()

    def stop_sync_loop(self) -> None:
        self._stop_event.set()
        thread = self._poll_thread
        if thread is not None:
            thread.join(timeout=2.0)
            self._poll_thread = None

    def _poll_loop(self) -> None:
        while not self._stop_event.wait(self.sync_poll_seconds):
            try:
                self.consensus.maintain_leadership()
            except Exception:
                logger.exception("consensus leadership maintenance failed")
            try:
                self.sync_all()
            except Exception:
                logger.exception("periodic sync failed")

    def join_sync_threads(self, timeout: float = 10.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._threads_guard:
                threads = [t for t in self._sync_threads if t.is_alive()]
            if not threads:
                return
            for thread in threads:
                thread.join(timeout=max(0.0, deadline - time.time()))

    # ---------- старое: ручная отправка ----------

    def probe_invalid_block(self, peer_id: str) -> dict:
        peer, remote_before = self._compatible_peer_info(peer_id)
        if not self.chain.chain:
            raise PeerNetworkError(
                "Нельзя подготовить пробный блок для пустой цепочки",
                status_code=409,
                code="empty_chain",
            )
        transaction = StatusChange(
            deal_id=f"invalid-probe-{self.node_id}",
            status=0,
        )
        candidate = Block(
            index=len(self.chain.chain),
            transactions=[transaction],
            previous_hash=self.chain.last_block.hash,
        )
        candidate.hash = "0" * 64
        if candidate.hash == candidate.calculate_hash():
            candidate.hash = "f" * 64
        # Демонстрационный запрос должен пройти проверку сертификата, чтобы
        # тестировать именно отклонение повреждённого хэша блока.
        proposal_id = f"invalid-probe-{self.node_id}-{peer_id}"
        candidate.consensus_certificate = {
            "proposal_id": proposal_id,
            "leader_id": peer_id,
            "quorum": 1,
            "block_hash": candidate.hash,
            "index": candidate.index,
            "votes": {
                peer_id: {
                    "node_id": peer_id,
                    "proposal_id": proposal_id,
                    "decision": "accept",
                }
            },
        }
        try:
            self._request(
                peer,
                "POST",
                "/blocks",
                {"block": candidate.to_dict()},
            )
        except PeerNetworkError as error:
            if (error.status_code == 422 and error.code == "invalid_block") or error.code in {
                "invalid_consensus_certificate", "insufficient_quorum_certificate"
            }:
                after_response = self._request(peer, "GET", "/info")
                remote_after = after_response.get("data", {})
                unchanged = (
                    remote_after.get("block_count") == remote_before.get("block_count")
                    and remote_after.get("head_hash") == remote_before.get("head_hash")
                )
                return {
                    "accepted": False,
                    "peer_id": peer_id,
                    "rejected_hash": candidate.hash,
                    "error": error.details or {"code": error.code, "message": error.message},
                    "receiver_before": remote_before,
                    "receiver_after": remote_after,
                    "receiver_unchanged": unchanged,
                }
            raise
        raise PeerNetworkError(
            f"Узел '{peer_id}' принял заведомо некорректный блок",
            status_code=502,
            code="invalid_block_was_accepted",
        )
