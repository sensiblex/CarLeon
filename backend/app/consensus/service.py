"""Сервис консенсуса: фиксированный лидер, proposal -> vote -> quorum -> commit.

Состояния proposal: proposed -> committed | rejected | expired | aborted.
Pending-состояние (записи, proposals, голоса) хранится в PendingStore
отдельно от подтверждённой цепочки.
"""
import time
import uuid
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

from app.blockchain.block import Block
from app.blockchain.chain import InvalidBlockError
from app.blockchain.transaction import DealStatus, StatusChange, hash_file
from app.consensus.pending import PendingStore
from app.services.network_service import PeerNetworkError

if TYPE_CHECKING:
    from app.services.blockchain_service import BlockchainService
    from app.services.network_service import NetworkService

PROPOSED = "proposed"
COMMITTED = "committed"
REJECTED = "rejected"
EXPIRED = "expired"
ABORTED = "aborted"
ACTIVE_STATES = {PROPOSED}
FINAL_STATES = {COMMITTED, REJECTED, EXPIRED, ABORTED}


class ConsensusError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        code: str = "consensus_error",
        details: object | None = None,
    ):
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


def _vote(node_id: str, proposal_id: str, decision: str, reason: str, **extra) -> dict:
    return {
        "node_id": node_id,
        "proposal_id": proposal_id,
        "decision": decision,
        "reason": reason,
        "at": time.time(),
        **extra,
    }


class ConsensusService:
    def __init__(
        self,
        blockchain_service: "BlockchainService",
        *,
        node_id: str,
        leader_id: str | None = None,
        quorum: int = 2,
        vote_timeout_seconds: float = 2.0,
        path: Path | None = None,
        network: "NetworkService | None" = None,
    ):
        self.blockchain_service = blockchain_service
        self.node_id = node_id
        self.leader_id = leader_id or node_id
        self.quorum_configured = quorum
        self.vote_timeout_seconds = vote_timeout_seconds
        self.network = network
        store_path = path or Path(blockchain_service.path).parent / "consensus_pending.json"
        self.store = PendingStore(store_path)
        self._lock = RLock()
        blockchain_service.consensus = self
        self._reconcile()

    # ---------- базовое состояние ----------

    @property
    def chain(self):
        return self.blockchain_service.chain

    @property
    def is_leader(self) -> bool:
        return self.node_id == self.leader_id

    def _known_peer_ids(self) -> list[str]:
        if self.network is None:
            return []
        return [pid for pid in self.network._known_peer_ids() if pid != self.node_id]

    def total_nodes(self) -> int:
        return 1 + len(self._known_peer_ids())

    def quorum(self) -> int:
        return max(1, min(self.quorum_configured, self.total_nodes()))

    def _require_leader(self) -> None:
        if not self.is_leader:
            raise ConsensusError(
                f"Только лидер '{self.leader_id}' может управлять консенсусом",
                status_code=403,
                code="not_leader",
            )

    def _head_hash(self) -> str:
        return self.chain.last_block.hash

    # ---------- pending-записи ----------

    def _next_record_id(self) -> str:
        rid = f"rec-{self.node_id}-{self.store.next_record_seq:05d}-{uuid.uuid4().hex[:4]}"
        self.store.next_record_seq += 1
        return rid

    def _add_pending_record(self, record: dict) -> dict:
        # дедупликация: повторный forward той же записи не создаёт дубль
        for existing in self.store.records:
            if existing.get("content_hash") == record.get("content_hash"):
                return existing
        self.store.records.append(record)
        self.store.save()
        return record

    def _build_record(self, deal_id: str, status: int, file_path: str | None) -> dict:
        try:
            deal_status = DealStatus(status)
        except ValueError as error:
            raise ConsensusError(
                f"Недопустимый статус {status}", status_code=422, code="invalid_status"
            ) from error
        file_hash = None
        if file_path is not None:
            if not Path(file_path).is_file():
                raise ConsensusError(
                    f"Файл не найден: {file_path}",
                    status_code=422,
                    code="file_not_found",
                )
            file_hash = hash_file(file_path)
        tx = StatusChange(
            deal_id=deal_id, status=deal_status, file_path=file_path, file_hash=file_hash
        )
        return {
            "record_id": self._next_record_id(),
            "received_at": time.time(),
            **tx.to_dict(),
        }

    def list_records(self) -> list[dict]:
        self.check_timeouts()
        return list(self.store.records)

    # ---------- приём записи через любую ноду ----------

    def submit_record(self, payload: dict) -> dict:
        """Принять запись от пользователя. На follower пересылается лидеру.

        Лок держится только на время сборки записи: форвардинг — это
        долгий HTTP-вызов, и всё это время нода должна отвечать на
        proposal/commit от лидера.
        """
        with self._lock:
            self.check_timeouts()
            forwarded = isinstance(payload.get("record"), dict)
            if forwarded:
                record = dict(payload["record"])
                if "record_id" not in record:
                    record["record_id"] = self._next_record_id()
                try:
                    StatusChange.from_dict(record)
                except (KeyError, TypeError, ValueError) as error:
                    raise ConsensusError(
                        f"Некорректная запись: {error}",
                        status_code=422,
                        code="invalid_record",
                    ) from error
            else:
                deal_id = payload.get("deal_id")
                status = payload.get("status")
                if not isinstance(deal_id, str) or not deal_id:
                    raise ConsensusError(
                        "Нужен непустой deal_id", status_code=422, code="invalid_record"
                    )
                if not isinstance(status, int):
                    raise ConsensusError(
                        "Нужен целочисленный status", status_code=422, code="invalid_record"
                    )
                record = self._build_record(deal_id, status, payload.get("file_path"))

        if self.is_leader:
            with self._lock:
                record = self._add_pending_record(record)
            proposal_result = None
            proposal_error = None
            try:
                proposal_result = self.create_proposal()
            except ConsensusError as error:
                proposal_error = error.to_dict()
            return {
                "accepted": True,
                "record_id": record["record_id"],
                "content_hash": record.get("content_hash"),
                "node_id": self.node_id,
                "forwarded": False,
                "pending": True,
                "proposal": proposal_result,
                "proposal_error": proposal_error,
            }

        receipt = self._forward_record_to_leader(record)
        return {
            "accepted": receipt.get("accepted", True),
            "record_id": record["record_id"],
            "content_hash": record.get("content_hash"),
            "node_id": self.node_id,
            "forwarded": True,
            "forwarded_to": self.leader_id,
            "leader_receipt": receipt,
        }

    def _forward_record_to_leader(self, record: dict) -> dict:
        if self.network is None:
            raise ConsensusError(
                "Сетевой сервис не подключён", status_code=503, code="leader_unavailable"
            )
        try:
            peer = self.network._peer(self.leader_id)
        except PeerNetworkError as error:
            raise ConsensusError(
                f"Лидер '{self.leader_id}' недоступен: {error.message}",
                status_code=503,
                code="leader_unavailable",
            ) from error
        try:
            # лидер отвечает только после полного цикла proposal->vote->commit,
            # поэтому таймаут должен перекрывать сбор голосов и рассылку commit
            peer_timeout = float(getattr(self.network, "timeout_seconds", 3.0))
            timeout = (
                self.vote_timeout_seconds * (len(self._known_peer_ids()) + 2)
                + peer_timeout
            )
            response = self.network._request(
                peer,
                "POST",
                "/consensus/records",
                {"record": record},
                timeout=timeout,
            )
        except PeerNetworkError as error:
            raise ConsensusError(
                f"Не удалось передать запись лидеру '{self.leader_id}': {error.message}",
                status_code=503,
                code="leader_unavailable",
                details=error.to_dict(),
            ) from error
        data = response.get("data")
        return data if isinstance(data, dict) else {"accepted": True}

    # ---------- proposals ----------

    def _active_proposal(self) -> dict | None:
        for proposal in self.store.proposals.values():
            if proposal.get("status") in ACTIVE_STATES:
                return proposal
        return None

    def _proposal_summary(self, proposal: dict) -> dict:
        return {
            "proposal_id": proposal["proposal_id"],
            "index": proposal["index"],
            "block_hash": proposal["block"]["hash"],
            "status": proposal.get("status"),
            "created_at": proposal.get("created_at"),
            "expires_at": proposal.get("expires_at"),
            "votes": proposal.get("votes", {}),
            "quorum": proposal.get("quorum"),
            "record_ids": proposal.get("record_ids", []),
            "error": proposal.get("error"),
            "commit": proposal.get("commit"),
        }

    def list_proposals(self) -> list[dict]:
        self.check_timeouts()
        return [self._proposal_summary(p) for p in self.store.proposals.values()]

    def get_proposal(self, proposal_id: str) -> dict:
        self.check_timeouts()
        proposal = self.store.proposals.get(proposal_id)
        if proposal is None:
            raise ConsensusError(
                f"Proposal '{proposal_id}' не найден",
                status_code=404,
                code="proposal_not_found",
            )
        return self._proposal_summary(proposal)

    def _check_position_conflict(self, index: int, exclude_id: str | None = None) -> None:
        for proposal in self.store.proposals.values():
            if proposal["proposal_id"] == exclude_id:
                continue
            if proposal.get("index") == index and proposal.get("status") in ACTIVE_STATES | {COMMITTED}:
                raise ConsensusError(
                    f"Позиция {index} уже занята proposal '{proposal['proposal_id']}'",
                    status_code=409,
                    code="position_conflict",
                    details={"conflicting_proposal": proposal["proposal_id"]},
                )

    def check_timeouts(self) -> None:
        now = time.time()
        confirmed = {b.hash for b in self.chain.chain}
        changed = False
        for proposal in self.store.proposals.values():
            block_hash = proposal.get("block", {}).get("hash")
            # блок мог приехать по sync без commit-уведомления — считаем committed
            if proposal.get("status") in (PROPOSED, EXPIRED) and block_hash in confirmed:
                proposal["status"] = COMMITTED
                proposal["commit"] = proposal.get("commit") or {
                    "committed_at": now,
                    "committed_by": proposal.get("leader_id"),
                    "recovered": True,
                }
                changed = True
            elif (
                proposal.get("status") == PROPOSED
                and proposal.get("expires_at") is not None
                and proposal["expires_at"] < now
            ):
                proposal["status"] = EXPIRED
                proposal["error"] = "proposal_expired"
                changed = True
        if changed:
            self.store.save()

    def _reconcile(self) -> None:
        """После перезапуска: истёкшие -> expired, подтверждённые в цепи -> committed."""
        confirmed = {b.hash for b in self.chain.chain}
        changed = False
        for proposal in self.store.proposals.values():
            status = proposal.get("status")
            block_hash = proposal.get("block", {}).get("hash")
            if status == PROPOSED and block_hash in confirmed:
                proposal["status"] = COMMITTED
                proposal["commit"] = proposal.get("commit") or {
                    "committed_at": time.time(),
                    "recovered": True,
                }
                changed = True
            elif status in (PROPOSED, REJECTED, EXPIRED, ABORTED):
                pass
        if changed:
            self.store.save()
        self.check_timeouts()

    def create_proposal(self) -> dict:
        """Лидер формирует proposal из pending-записей и рассылает на голосование."""
        self._require_leader()
        with self._lock:
            self.check_timeouts()
            active = self._active_proposal()
            if active is not None:
                raise ConsensusError(
                    f"Уже есть активный proposal '{active['proposal_id']}'",
                    status_code=409,
                    code="proposal_in_progress",
                    details={"proposal_id": active["proposal_id"]},
                )
            if not self.store.records:
                raise ConsensusError(
                    "Нет pending-записей для proposal", status_code=409, code="no_pending_records"
                )

            index = len(self.chain.chain)
            transactions = [
                StatusChange.from_dict(record) for record in self.store.records
            ]
            block = Block(
                index=index,
                transactions=transactions,
                previous_hash=self._head_hash(),
            )
            block.hash = block.calculate_hash()
            errors = self.chain.validate_next_block(block)
            if errors:
                raise ConsensusError(
                    "Не удалось сформировать валидный блок",
                    status_code=422,
                    code="invalid_proposal",
                    details={"errors": [e.to_dict() for e in errors]},
                )

            proposal_id = f"prop-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}"
            self._check_position_conflict(index)
            record_ids = [r["record_id"] for r in self.store.records]
            proposal = {
                "proposal_id": proposal_id,
                "leader_id": self.node_id,
                "index": index,
                "block": block.to_dict(),
                "status": PROPOSED,
                "created_at": time.time(),
                "expires_at": time.time() + self.vote_timeout_seconds * 2,
                "quorum": self.quorum(),
                "record_ids": record_ids,
                "votes": {},
                "vote_errors": {},
                "commit": None,
                "error": None,
            }
            self.store.proposals[proposal_id] = proposal
            self.store.save()

            proposal["votes"][self.node_id] = _vote(
                self.node_id, proposal_id, "accept", "leader_self_vote"
            )
            self.store.save()

            self._collect_votes(proposal)
            outcome = self._evaluate_proposal(proposal)
            self.store.save()
            return {"proposal": self._proposal_summary(proposal), "outcome": outcome}

    def _collect_votes(self, proposal: dict) -> None:
        if self.network is None:
            return
        deadline = time.time() + self.vote_timeout_seconds * max(1, len(self._known_peer_ids()))
        for peer_id in self._known_peer_ids():
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            try:
                peer = self.network._peer(peer_id)
                response = self.network._request(
                    peer,
                    "POST",
                    "/consensus/proposals/receive",
                    {"proposal": self._public_proposal(proposal)},
                    timeout=remaining,
                )
            except PeerNetworkError as error:
                proposal["vote_errors"][peer_id] = error.message
                continue
            except Exception as error:  # сеть/таймаут не должны ронять лидера
                proposal["vote_errors"][peer_id] = str(error)
                continue
            data = response.get("data") if isinstance(response, dict) else None
            if not isinstance(data, dict):
                proposal["vote_errors"][peer_id] = "invalid_vote_response"
                continue
            voter = data.get("node_id") or peer_id
            decision = data.get("decision")
            if decision in {"accept", "reject"}:
                proposal["votes"][voter] = {
                    "node_id": voter,
                    "proposal_id": proposal["proposal_id"],
                    "decision": decision,
                    "reason": str(data.get("reason", "")),
                    "at": time.time(),
                }
            else:
                proposal["vote_errors"][peer_id] = "invalid_vote_response"
            self.store.save()

    @staticmethod
    def _public_proposal(proposal: dict) -> dict:
        return {
            "proposal_id": proposal["proposal_id"],
            "leader_id": proposal.get("leader_id"),
            "index": proposal["index"],
            "block": proposal["block"],
            "quorum": proposal.get("quorum"),
            "created_at": proposal.get("created_at"),
            "expires_at": proposal.get("expires_at"),
        }

    def _evaluate_proposal(self, proposal: dict) -> str:
        votes = proposal.get("votes", {})
        accepts = sum(1 for v in votes.values() if v.get("decision") == "accept")
        rejects = [v for v in votes.values() if v.get("decision") == "reject"]
        if rejects:
            proposal["status"] = REJECTED
            proposal["error"] = f"reject:{rejects[0].get('node_id')}:{rejects[0].get('reason')}"
            return "rejected"
        if accepts >= proposal.get("quorum", self.quorum()):
            try:
                self._commit_proposal(proposal)
            except ConsensusError as error:
                proposal["status"] = ABORTED
                proposal["error"] = error.message
                return "aborted"
            return "committed"
        proposal["status"] = EXPIRED
        proposal["error"] = "quorum_not_reached"
        return "expired"

    def _commit_proposal(self, proposal: dict) -> None:
        block = Block.from_dict(proposal["block"])
        try:
            self.blockchain_service.accept_peer_block(block)
        except InvalidBlockError as error:
            raise ConsensusError(
                "Лидер не смог зафиксировать блок",
                status_code=422,
                code="commit_failed",
                details={"errors": [e.to_dict() for e in error.errors]},
            ) from error
        consumed = set(proposal.get("record_ids", []))
        self.store.records = [
            r for r in self.store.records if r.get("record_id") not in consumed
        ]
        proposal["status"] = COMMITTED
        proposal["commit"] = {
            "committed_at": time.time(),
            "committed_by": self.node_id,
            "block_count": len(self.chain.chain),
            "head_hash": self._head_hash(),
        }
        self.store.save()
        self._broadcast_commit(proposal)

    def _broadcast_commit(self, proposal: dict) -> None:
        if self.network is None:
            return
        payload = {
            "proposal_id": proposal["proposal_id"],
            "leader_id": proposal.get("leader_id"),
            "block": proposal["block"],
        }
        errors = {}
        for peer_id in self._known_peer_ids():
            try:
                peer = self.network._peer(peer_id)
                self.network._request(peer, "POST", "/consensus/commits/receive", payload)
            except Exception as error:
                errors[peer_id] = str(error)
        if errors:
            proposal.setdefault("commit", {})["notify_errors"] = errors
            self.store.save()

    def abort_proposal(self, proposal_id: str) -> dict:
        self._require_leader()
        with self._lock:
            proposal = self.store.proposals.get(proposal_id)
            if proposal is None:
                raise ConsensusError(
                    f"Proposal '{proposal_id}' не найден",
                    status_code=404,
                    code="proposal_not_found",
                )
            if proposal.get("status") != PROPOSED:
                raise ConsensusError(
                    f"Proposal уже в состоянии '{proposal.get('status')}'",
                    status_code=409,
                    code="invalid_state",
                )
            proposal["status"] = ABORTED
            proposal["error"] = "aborted_by_leader"
            self.store.save()
            return self._proposal_summary(proposal)

    # ---------- приём proposal участником ----------

    def receive_proposal(self, payload: dict) -> dict:
        """Участник проверяет proposal и возвращает решение accept/reject."""
        self.check_timeouts()
        with self._lock:
            data = payload.get("proposal") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                raise ConsensusError(
                    "Нужен объект proposal", status_code=422, code="invalid_proposal"
                )
            proposal_id = data.get("proposal_id")
            if not isinstance(proposal_id, str) or not proposal_id:
                raise ConsensusError(
                    "В proposal нет proposal_id", status_code=422, code="invalid_proposal"
                )

            existing = self.store.proposals.get(proposal_id)
            if existing is not None:
                status = existing.get("status")
                if status == COMMITTED:
                    return _vote(
                        self.node_id, proposal_id, "accept", "already_committed"
                    )
                stored = existing.get("votes", {}).get(self.node_id)
                if stored is not None:
                    return stored
                if status in FINAL_STATES:
                    return _vote(
                        self.node_id, proposal_id, "reject", f"proposal_{status}"
                    )

            index = data.get("index")
            block_data = data.get("block")
            try:
                block = Block.from_dict(block_data)
            except (KeyError, TypeError, ValueError) as error:
                return self._reject_received(
                    data, proposal_id, "invalid_block_format", str(error)
                )

            if not isinstance(index, int) or index != block.index:
                return self._reject_received(
                    data, proposal_id, "index_mismatch", "index proposal не совпадает с блоком"
                )

            active = self._active_proposal()
            if active is not None and active["proposal_id"] != proposal_id:
                if active.get("index") == index:
                    return _vote(
                        self.node_id,
                        proposal_id,
                        "reject",
                        "proposal_conflict",
                        details={"conflicting_proposal": active["proposal_id"]},
                    )
                return _vote(
                    self.node_id, proposal_id, "reject", "proposal_in_progress"
                )

            errors = [e.to_dict() for e in self.chain.validate_next_block(block)]
            if not block.transactions:
                errors.append({"type": "empty_block", "message": "пустой блок"})
            if errors:
                proposal = self._store_received(data, block, REJECTED, errors)
                return _vote(
                    self.node_id,
                    proposal_id,
                    "reject",
                    "invalid_proposal",
                    errors=errors,
                )

            proposal = self._store_received(data, block, PROPOSED, None)
            vote = _vote(self.node_id, proposal_id, "accept", "validated")
            proposal.setdefault("votes", {})[self.node_id] = vote
            self.store.save()
            return vote

    def _reject_received(self, data: dict, proposal_id: str, code: str, message: str) -> dict:
        block_data = data.get("block")
        try:
            block = Block.from_dict(block_data) if isinstance(block_data, dict) else None
        except (KeyError, TypeError, ValueError):
            block = None
        if block is not None:
            self._store_received(data, block, REJECTED, [{"type": code, "message": message}])
        return _vote(self.node_id, proposal_id, "reject", code, errors=[{"type": code, "message": message}])

    def _store_received(self, data: dict, block: Block, status: str, errors) -> dict:
        proposal_id = data["proposal_id"]
        proposal = {
            "proposal_id": proposal_id,
            "leader_id": data.get("leader_id"),
            "index": block.index,
            "block": block.to_dict(),
            "status": status,
            "created_at": data.get("created_at") or time.time(),
            "expires_at": data.get("expires_at") or time.time() + self.vote_timeout_seconds * 2,
            "quorum": data.get("quorum") or self.quorum(),
            "record_ids": [],
            "votes": {},
            "vote_errors": {},
            "commit": None,
            "error": "; ".join(e.get("message", "") for e in errors) if errors else None,
        }
        self.store.proposals[proposal_id] = proposal
        self.store.save()
        return proposal

    # ---------- приём commit ----------

    def receive_commit(self, payload: dict) -> dict:
        self.check_timeouts()
        with self._lock:
            proposal_id = payload.get("proposal_id") if isinstance(payload, dict) else None
            block_data = payload.get("block") if isinstance(payload, dict) else None
            if not isinstance(proposal_id, str) or not proposal_id or not isinstance(block_data, dict):
                raise ConsensusError(
                    "Нужны proposal_id и block", status_code=422, code="invalid_commit"
                )
            try:
                block = Block.from_dict(block_data)
            except (KeyError, TypeError, ValueError) as error:
                raise ConsensusError(
                    f"Некорректный блок в commit: {error}",
                    status_code=422,
                    code="invalid_commit",
                ) from error

            proposal = self.store.proposals.get(proposal_id)
            already = any(b.hash == block.hash for b in self.chain.chain)
            if already:
                if proposal is not None and proposal.get("status") != COMMITTED:
                    proposal["status"] = COMMITTED
                    proposal["commit"] = proposal.get("commit") or {
                        "committed_at": time.time(),
                        "committed_by": payload.get("leader_id"),
                    }
                    self.store.save()
                return {
                    "accepted": True,
                    "status": "already_committed",
                    "node_id": self.node_id,
                    "index": block.index,
                    "hash": block.hash,
                }

            if proposal is not None:
                # expired/committed не блокируют commit: блок идемпотентен
                if proposal.get("status") in {REJECTED, ABORTED}:
                    raise ConsensusError(
                        f"Proposal '{proposal_id}' в состоянии '{proposal.get('status')}'",
                        status_code=409,
                        code="commit_conflict",
                    )
                expected_hash = proposal.get("block", {}).get("hash")
                if expected_hash and expected_hash != block.hash:
                    raise ConsensusError(
                        "Блок в commit не совпадает с proposal",
                        status_code=409,
                        code="commit_mismatch",
                    )

            try:
                self.blockchain_service.accept_peer_block(block)
            except InvalidBlockError as error:
                raise ConsensusError(
                    "Commit-блок не прошёл проверку цепочки",
                    status_code=422,
                    code="invalid_block",
                    details={"errors": [e.to_dict() for e in error.errors]},
                ) from error

            if proposal is None:
                # catch-up: commit пришёл без известного proposal — фиксируем как committed
                proposal = self._store_received(
                    {
                        "proposal_id": proposal_id,
                        "leader_id": payload.get("leader_id"),
                        "created_at": time.time(),
                    },
                    block,
                    COMMITTED,
                    None,
                )
            consumed = set(proposal.get("record_ids", []))
            self.store.records = [
                r for r in self.store.records if r.get("record_id") not in consumed
            ]
            proposal["status"] = COMMITTED
            proposal["commit"] = {
                "committed_at": time.time(),
                "committed_by": payload.get("leader_id"),
                "block_count": len(self.chain.chain),
                "head_hash": self._head_hash(),
            }
            self.store.save()
            return {
                "accepted": True,
                "status": "committed",
                "node_id": self.node_id,
                "index": block.index,
                "hash": block.hash,
                "block_count": len(self.chain.chain),
                "head_hash": self._head_hash(),
            }

    # ---------- статус ----------

    def status(self) -> dict:
        self.check_timeouts()
        active = self._active_proposal()
        return {
            "node_id": self.node_id,
            "leader_id": self.leader_id,
            "is_leader": self.is_leader,
            "quorum": self.quorum(),
            "quorum_configured": self.quorum_configured,
            "total_nodes": self.total_nodes(),
            "vote_timeout_seconds": self.vote_timeout_seconds,
            "pending_records": len(self.store.records),
            "active_proposal": self._proposal_summary(active) if active else None,
            "proposals_count": len(self.store.proposals),
            "chain_height": len(self.chain.chain) - 1,
        }
