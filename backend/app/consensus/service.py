"""Сервис консенсуса: proposal -> vote -> quorum -> commit с выборами лидера.

Состояния proposal: proposed -> committed | rejected | expired | aborted.
Pending-состояние (записи, proposals, голоса) хранится в PendingStore
отдельно от подтверждённой цепочки.
"""
import time
import uuid
import json
import os
import tempfile
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

from app.blockchain.block import Block
from app.blockchain.chain import InvalidBlockError
from app.blockchain.transaction import DealStatus, StatusChange, hash_file
from app.consensus.pending import PendingStore
from app.consensus.identity import NodeIdentity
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
        self.identity = NodeIdentity(store_path.parent / "node_identity.json")
        self.trusted_peers_path = store_path.parent / "trusted_peer_keys.json"
        try:
            self.trusted_peer_keys = json.loads(self.trusted_peers_path.read_text(encoding="utf-8")) if self.trusted_peers_path.exists() else {}
        except (OSError, ValueError):
            self.trusted_peer_keys = {}
        self.election_path = store_path.parent / "election_state.json"
        election = {}
        if self.election_path.exists():
            try:
                election = json.loads(self.election_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                election = {}
        self.current_term = int(election.get("current_term", 0))
        self.voted_for = election.get("voted_for")
        self.election_certificate = election.get("election_certificate")
        self.bootstrap_leader_id = self.leader_id
        self.leader_id = election.get("leader_id", self.leader_id)
        self.last_leader_contact = time.time()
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

    def public_identity(self) -> dict:
        return {"node_id": self.node_id, "public_key": self.identity.public_key_b64}

    def _signed_vote(self, node_id: str, proposal_id: str, decision: str, reason: str, **extra) -> dict:
        return self.identity.sign_vote(_vote(node_id, proposal_id, decision, reason, **extra))

    def _trusted_public_key(self, voter_id: str, vote: dict) -> str | None:
        if voter_id == self.node_id:
            return self.identity.public_key_b64
        if self.network is not None and hasattr(self.network, "peer_identity"):
            try:
                identity = self.network.peer_identity(voter_id)
                public_key = identity.get("public_key") if identity.get("node_id") == voter_id else None
                if not isinstance(public_key, str):
                    return None
                pinned = self.trusted_peer_keys.get(voter_id)
                if pinned is not None and pinned != public_key:
                    return None
                if pinned is None:
                    self.trusted_peer_keys[voter_id] = public_key
                    self.trusted_peers_path.parent.mkdir(parents=True, exist_ok=True)
                    fd, tmp = tempfile.mkstemp(dir=self.trusted_peers_path.parent, prefix="trusted-peers.")
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as stream:
                            json.dump(self.trusted_peer_keys, stream, indent=2)
                            stream.flush()
                            os.fsync(stream.fileno())
                        os.replace(tmp, self.trusted_peers_path)
                    finally:
                        if os.path.exists(tmp):
                            os.unlink(tmp)
                return public_key
            except Exception:
                return None
        # In isolated unit tests without a network, verify signature integrity.
        return vote.get("public_key")

    def _valid_signed_vote(self, voter_id: str, vote: dict, proposal_id: str) -> bool:
        from app.consensus.identity import NodeIdentity
        if not isinstance(vote, dict):
            return False
        if vote.get("node_id") != voter_id or vote.get("proposal_id") != proposal_id:
            return False
        trusted_key = self._trusted_public_key(voter_id, vote)
        if voter_id != self.node_id and self.network is not None and trusted_key is None:
            return False
        return NodeIdentity.verify_vote(vote, trusted_key)

    def _save_election_state(self) -> None:
        self.election_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.election_path.parent, prefix="election.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({"current_term": self.current_term, "voted_for": self.voted_for, "leader_id": self.leader_id, "election_certificate": self.election_certificate}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.election_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _signed_control(self, payload: dict) -> dict:
        return self.identity.sign_message(payload)

    def _verify_control(self, payload: dict, sender_id: str) -> bool:
        from app.consensus.identity import NodeIdentity
        trusted = self._trusted_public_key(sender_id, payload)
        if sender_id != self.node_id and self.network is not None and trusted is None:
            return False
        return NodeIdentity.verify_vote(payload, trusted)

    def _verify_election_certificate(self, certificate: dict, term: int, candidate: str) -> bool:
        if not isinstance(certificate, dict):
            return False
        allowed = set(self._known_peer_ids()) | {self.node_id}
        valid = set()
        for voter_id, vote in certificate.items():
            if (voter_id in allowed and isinstance(vote, dict)
                    and vote.get("voter_id") == voter_id
                    and vote.get("candidate_id") == candidate
                    and vote.get("term") == term
                    and vote.get("granted") is True
                    and self._verify_control(vote, voter_id)):
                valid.add(voter_id)
        return len(valid) >= (self.total_nodes() // 2 + 1)

    def receive_heartbeat(self, payload: dict) -> dict:
        term, leader = payload.get("term"), payload.get("leader_id")
        members = set(self._known_peer_ids()) | {self.node_id}
        if not isinstance(term, int) or term < 0 or leader not in members or not self._verify_control(payload, leader):
            raise ConsensusError("Некорректный или неподписанный heartbeat", status_code=422, code="invalid_heartbeat")
        certificate = payload.get("election_certificate")
        bootstrap_heartbeat = term == 0 and leader == self.bootstrap_leader_id
        if not bootstrap_heartbeat and not self._verify_election_certificate(certificate, term, leader):
            raise ConsensusError("Heartbeat не подтверждён большинством голосов", status_code=403, code="invalid_leader_certificate")
        if term < self.current_term:
            return {"accepted": False, "term": self.current_term}
        if term > self.current_term:
            self.current_term, self.voted_for = term, None
            self._save_election_state()
        self.leader_id = leader
        self.last_leader_contact = time.time()
        return {"accepted": True, "term": self.current_term, "leader_id": self.leader_id}

    def receive_vote_request(self, payload: dict) -> dict:
        term, candidate = payload.get("term"), payload.get("candidate_id")
        members = set(self._known_peer_ids()) | {self.node_id}
        if not isinstance(term, int) or candidate not in members or not self._verify_control(payload, candidate):
            raise ConsensusError("Некорректный или неподписанный запрос голоса", status_code=422, code="invalid_vote_request")
        candidate_height = payload.get("last_log_index", -1)
        candidate_hash = payload.get("last_log_hash")
        local_height = len(self.chain.chain) - 1
        local_hash = self._head_hash()
        if term < self.current_term:
            return {"granted": False, "term": self.current_term}
        if term > self.current_term:
            self.current_term, self.voted_for = term, None
            self.leader_id = None
            self._save_election_state()
        up_to_date = isinstance(candidate_height, int) and (
            candidate_height > local_height or
            (candidate_height == local_height and candidate_hash == local_hash)
        )
        granted = up_to_date and self.voted_for in (None, candidate)
        if granted:
            self.voted_for = candidate
            self.leader_id = None
            self._save_election_state()
        return self._signed_control({"granted": granted, "term": self.current_term, "voter_id": self.node_id, "candidate_id": candidate})

    def start_election(self) -> dict:
        self.current_term += 1
        self.voted_for = self.node_id
        self.leader_id = None
        self._save_election_state()
        votes = 1
        election_certificate = {
            self.node_id: self._signed_control({
                "term": self.current_term, "candidate_id": self.node_id,
                "voter_id": self.node_id, "granted": True,
            })
        }
        if self.network is not None:
            payload = self._signed_control({
                "term": self.current_term,
                "candidate_id": self.node_id,
                "last_log_index": len(self.chain.chain) - 1,
                "last_log_hash": self._head_hash(),
            })
            for peer_id in self._known_peer_ids():
                try:
                    peer = self.network._peer(peer_id)
                    response = self.network._request(peer, "POST", "/consensus/election/request-vote", payload)
                    data = response.get("data", {})
                    if (not isinstance(data, dict)
                            or data.get("voter_id") != peer_id
                            or data.get("candidate_id") != self.node_id
                            or not self._verify_control(data, peer_id)):
                        continue
                    if data.get("term", 0) > self.current_term:
                        self.current_term = data["term"]
                        self.voted_for = None
                        self.leader_id = None
                        self._save_election_state()
                        return {"elected": False, "term": self.current_term, "votes": votes}
                    if data.get("term") == self.current_term and data.get("granted") is True:
                        votes += 1
                        election_certificate[peer_id] = dict(data)
                except Exception:
                    continue
        majority = self.total_nodes() // 2 + 1
        if votes >= majority:
            self.leader_id = self.node_id
            self.election_certificate = election_certificate
            self.last_leader_contact = time.time()
            self._save_election_state()
            self.broadcast_heartbeat()
            return {"elected": True, "leader_id": self.node_id, "term": self.current_term, "votes": votes}
        return {"elected": False, "term": self.current_term, "votes": votes, "required": majority}

    def broadcast_heartbeat(self) -> None:
        if self.network is None or not self.is_leader:
            return
        payload = self._signed_control({
            "term": self.current_term,
            "leader_id": self.node_id,
            "election_certificate": self.election_certificate,
        })
        for peer_id in self._known_peer_ids():
            try:
                self.network._request(self.network._peer(peer_id), "POST", "/consensus/election/heartbeat", payload)
            except Exception:
                continue

    def maintain_leadership(self) -> None:
        if self.is_leader:
            self.broadcast_heartbeat()
            return
        # Stagger election deadlines by node ID to reduce simultaneous candidacies.
        members = sorted(set(self._known_peer_ids()) | {self.node_id})
        rank = members.index(self.node_id)
        timeout = max(10.0, getattr(self.network, "sync_poll_seconds", 5.0) * 3) + rank * 2.0
        if time.time() - self.last_leader_contact >= timeout:
            self.start_election()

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
        """Истекают только proposals без commit; наличие блока в цепи не доказывает quorum."""
        now = time.time()
        changed = False
        for proposal in self.store.proposals.values():
            if (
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
        """После перезапуска восстанавливаем только истечение срока proposal.

        Наличие блока в локальной цепи само по себе не является доказательством
        успешного голосования и не переводит proposal в committed.
        """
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

            proposal["votes"][self.node_id] = self._signed_vote(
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
            voter = data.get("node_id")
            decision = data.get("decision")
            if (
                voter == peer_id
                and data.get("proposal_id") == proposal["proposal_id"]
                and decision in {"accept", "reject"}
                and self._valid_signed_vote(peer_id, data, proposal["proposal_id"])
            ):
                # Keep the original signed payload intact; reconstructing it here
                # would discard the signature and public key.
                proposal["votes"][peer_id] = dict(data)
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
        valid_votes = {
            voter_id: vote
            for voter_id, vote in votes.items()
            if isinstance(voter_id, str)
            and isinstance(vote, dict)
            and vote.get("node_id") == voter_id
            and vote.get("proposal_id") == proposal.get("proposal_id")
            and vote.get("decision") in {"accept", "reject"}
            and self._valid_signed_vote(voter_id, vote, proposal.get("proposal_id"))
        }
        accepts = sum(1 for vote in valid_votes.values() if vote["decision"] == "accept")
        rejects = [vote for vote in valid_votes.values() if vote["decision"] == "reject"]
        required = int(proposal.get("quorum", self.quorum()))

        # Отказ одного участника не должен отменять proposal, если остальные
        # уже набрали установленный кворум.
        if accepts >= required:
            try:
                self._commit_proposal(proposal)
            except ConsensusError as error:
                proposal["status"] = ABORTED
                proposal["error"] = error.message
                return "aborted"
            return "committed"

        # Если оставшихся не проголосовавших узлов уже недостаточно для кворума,
        # предложение отклоняется. Если время просто закончилось — истекает.
        possible_accepts = accepts + max(0, self.total_nodes() - len(valid_votes))
        if rejects and possible_accepts < required:
            proposal["status"] = REJECTED
            first = rejects[0]
            proposal["error"] = f"quorum_impossible:{first.get('node_id')}:{first.get('reason')}"
            return "rejected"

        proposal["status"] = EXPIRED
        proposal["error"] = "quorum_not_reached"
        return "expired"

    def _commit_proposal(self, proposal: dict) -> None:
        block = Block.from_dict(proposal["block"])
        block.consensus_certificate = {
            "proposal_id": proposal["proposal_id"],
            "leader_id": proposal.get("leader_id"),
            "quorum": int(proposal.get("quorum", self.quorum())),
            "block_hash": block.hash,
            "index": block.index,
            "votes": proposal.get("votes", {}),
        }
        try:
            self.blockchain_service.accept_peer_block(block, consensus_verified=True)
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
        committed_block = next(
            (block for block in self.chain.chain if block.hash == proposal["block"].get("hash")),
            None,
        )
        block_payload = (
            committed_block.to_dict()
            if committed_block is not None
            else proposal["block"]
        )
        payload = {
            "proposal_id": proposal["proposal_id"],
            "leader_id": proposal.get("leader_id"),
            "block": block_payload,
            "votes": proposal.get("votes", {}),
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

    def verify_sync_certificate(self, block: Block) -> None:
        """Проверить сертификат кворума перед импортом блока при синхронизации."""
        certificate = block.consensus_certificate
        if not isinstance(certificate, dict):
            raise ConsensusError(
                "Блок не содержит сертификат консенсуса",
                status_code=409,
                code="missing_consensus_certificate",
            )
        proposal_id = certificate.get("proposal_id")
        leader_id = certificate.get("leader_id")
        votes = certificate.get("votes")
        try:
            required = int(certificate.get("quorum"))
        except (TypeError, ValueError):
            required = 0
        if (
            not isinstance(proposal_id, str) or not proposal_id
            or leader_id not in (set(self._known_peer_ids()) | {self.node_id})
            or certificate.get("block_hash") != block.hash
            or certificate.get("index") != block.index
            or not isinstance(votes, dict)
            or required < 1
        ):
            raise ConsensusError(
                "Некорректный сертификат консенсуса",
                status_code=409,
                code="invalid_consensus_certificate",
            )
        allowed = set(self._known_peer_ids()) | {self.node_id, self.leader_id}
        accepted = {
            voter_id for voter_id, vote in votes.items()
            if voter_id in allowed
            and isinstance(vote, dict)
            and vote.get("node_id") == voter_id
            and vote.get("proposal_id") == proposal_id
            and vote.get("decision") == "accept"
            and self._valid_signed_vote(voter_id, vote, proposal_id)
        }
        if leader_id not in accepted or len(accepted) < max(required, self.quorum()):
            raise ConsensusError(
                "Сертификат не подтверждает необходимый кворум",
                status_code=409,
                code="insufficient_quorum_certificate",
                details={"accepted_votes": sorted(accepted), "required_quorum": max(required, self.quorum())},
            )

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
            if data.get("leader_id") != self.leader_id:
                raise ConsensusError(
                    f"Proposal должен поступить от лидера '{self.leader_id}'",
                    status_code=403,
                    code="invalid_proposal_leader",
                )

            incoming_quorum = data.get("quorum")
            if (
                isinstance(incoming_quorum, bool)
                or not isinstance(incoming_quorum, int)
                or incoming_quorum != self.quorum()
            ):
                raise ConsensusError(
                    "Значение quorum в proposal не совпадает с конфигурацией ноды",
                    status_code=409,
                    code="quorum_mismatch",
                    details={"received": incoming_quorum, "expected": self.quorum()},
                )

            existing = self.store.proposals.get(proposal_id)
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

            if existing is not None:
                old_hash = existing.get("block", {}).get("hash")
                if old_hash != block.hash:
                    raise ConsensusError(
                        "proposal_id уже связан с другим блоком",
                        status_code=409,
                        code="proposal_id_conflict",
                    )
                status = existing.get("status")
                if status == COMMITTED:
                    return self._signed_vote(
                        self.node_id, proposal_id, "accept", "already_committed"
                    )
                stored = existing.get("votes", {}).get(self.node_id)
                if stored is not None:
                    return stored
                if status in FINAL_STATES:
                    return self._signed_vote(
                        self.node_id, proposal_id, "reject", f"proposal_{status}"
                    )

            active = self._active_proposal()
            if active is not None and active["proposal_id"] != proposal_id:
                if active.get("index") == index:
                    return self._signed_vote(
                        self.node_id,
                        proposal_id,
                        "reject",
                        "proposal_conflict",
                        details={"conflicting_proposal": active["proposal_id"]},
                    )
                return self._signed_vote(
                    self.node_id, proposal_id, "reject", "proposal_in_progress"
                )

            errors = [e.to_dict() for e in self.chain.validate_next_block(block)]
            if not block.transactions:
                errors.append({"type": "empty_block", "message": "пустой блок"})
            if errors:
                proposal = self._store_received(data, block, REJECTED, errors)
                return self._signed_vote(
                    self.node_id,
                    proposal_id,
                    "reject",
                    "invalid_proposal",
                    errors=errors,
                )

            proposal = self._store_received(data, block, PROPOSED, None)
            vote = self._signed_vote(self.node_id, proposal_id, "accept", "validated")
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
        return self._signed_vote(self.node_id, proposal_id, "reject", code, errors=[{"type": code, "message": message}])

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
        """Участник принимает commit только для ранее одобренного proposal."""
        self.check_timeouts()

        with self._lock:
            if not isinstance(payload, dict):
                raise ConsensusError(
                    "Commit должен быть объектом",
                    status_code=422,
                    code="invalid_commit",
                )

            proposal_id = payload.get("proposal_id")
            leader_id = payload.get("leader_id")
            block_data = payload.get("block")

            if (
                not isinstance(proposal_id, str)
                or not proposal_id
                or not isinstance(block_data, dict)
            ):
                raise ConsensusError(
                    "Нужны proposal_id и block",
                    status_code=422,
                    code="invalid_commit",
                )

            if leader_id != self.leader_id:
                raise ConsensusError(
                    f"Commit должен поступить от лидера '{self.leader_id}'",
                    status_code=403,
                    code="invalid_commit_leader",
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

            if proposal is None:
                raise ConsensusError(
                    f"Неизвестный proposal '{proposal_id}'",
                    status_code=404,
                    code="unknown_proposal",
                )

            if proposal.get("leader_id") != leader_id:
                raise ConsensusError(
                    "Лидер commit не совпадает с лидером proposal",
                    status_code=403,
                    code="invalid_commit_leader",
                )

            supplied_votes_for_block = payload.get("votes")
            block.consensus_certificate = {
                "proposal_id": proposal_id,
                "leader_id": leader_id,
                "quorum": int(proposal.get("quorum", self.quorum())),
                "block_hash": block.hash,
                "index": block.index,
                "votes": supplied_votes_for_block,
            }

            expected_block = proposal.get("block") or {}

            if (
                expected_block.get("hash") != block.hash
                or proposal.get("index") != block.index
            ):
                raise ConsensusError(
                    "Блок в commit не совпадает с сохранённым proposal",
                    status_code=409,
                    code="commit_mismatch",
                )

            status = proposal.get("status")

            if status == COMMITTED:
                if not any(b.hash == block.hash for b in self.chain.chain):
                    raise ConsensusError(
                        "Proposal отмечен committed, но блока нет в цепочке",
                        status_code=409,
                        code="commit_state_mismatch",
                    )

                return {
                    "accepted": True,
                    "status": "already_committed",
                    "node_id": self.node_id,
                    "index": block.index,
                    "hash": block.hash,
                }

            if status != PROPOSED:
                raise ConsensusError(
                    f"Proposal '{proposal_id}' не может быть подтверждён: "
                    f"состояние '{status}'",
                    status_code=409,
                    code="commit_conflict",
                )

            stored_vote = proposal.get("votes", {}).get(self.node_id)

            if not isinstance(stored_vote, dict) or stored_vote.get("decision") != "accept":
                raise ConsensusError(
                    "Нода не имеет сохранённого положительного голоса",
                    status_code=409,
                    code="missing_accept_vote",
                )

            supplied_votes = payload.get("votes")
            if not isinstance(supplied_votes, dict):
                raise ConsensusError(
                    "В commit отсутствует сертификат голосования",
                    status_code=422,
                    code="missing_vote_certificate",
                )

            certificate_local_vote = supplied_votes.get(self.node_id)
            if (
                not isinstance(certificate_local_vote, dict)
                or certificate_local_vote.get("node_id") != self.node_id
                or certificate_local_vote.get("proposal_id") != proposal_id
                or certificate_local_vote.get("decision") != "accept"
            ):
                raise ConsensusError(
                    "Сертификат не содержит сохранённый положительный голос этой ноды",
                    status_code=409,
                    code="local_vote_missing_from_certificate",
                )

            allowed_voters = set(self._known_peer_ids()) | {self.node_id, self.leader_id}
            accepted_voters = set()
            for voter_id, vote in supplied_votes.items():
                if (
                    voter_id in allowed_voters
                    and isinstance(vote, dict)
                    and vote.get("node_id") == voter_id
                    and vote.get("proposal_id") == proposal_id
                    and vote.get("decision") == "accept"
                    and self._valid_signed_vote(voter_id, vote, proposal_id)
                ):
                    accepted_voters.add(voter_id)

            required_quorum = self.quorum()
            if self.leader_id not in accepted_voters or len(accepted_voters) < required_quorum:
                raise ConsensusError(
                    f"Недостаточно подтверждённых голосов: {len(accepted_voters)}/{required_quorum}",
                    status_code=409,
                    code="insufficient_quorum_certificate",
                    details={
                        "accepted_votes": sorted(accepted_voters),
                        "required_quorum": required_quorum,
                    },
                )

            # Блок мог уже попасть в локальную цепь через штатную синхронизацию.
            # Это не подтверждает консенсус: выше всё равно проверены лидер,
            # proposal и сохранённый локальный accept vote. В таком случае
            # повторно добавлять блок не нужно.
            existing_at_index = (
                self.chain.chain[block.index]
                if 0 <= block.index < len(self.chain.chain)
                else None
            )
            if existing_at_index is not None:
                if existing_at_index.hash != block.hash or not self.chain.is_valid():
                    raise ConsensusError(
                        "Блок в локальной цепочке не совпадает с commit",
                        status_code=409,
                        code="commit_chain_mismatch",
                    )
            else:
                try:
                    self.blockchain_service.accept_peer_block(block, consensus_verified=True)
                except InvalidBlockError as error:
                    raise ConsensusError(
                        "Commit-блок не прошёл проверку цепочки",
                        status_code=422,
                        code="invalid_block",
                        details={"errors": [e.to_dict() for e in error.errors]},
                    ) from error

            consumed = set(proposal.get("record_ids", []))
            self.store.records = [
                record
                for record in self.store.records
                if record.get("record_id") not in consumed
            ]

            proposal["status"] = COMMITTED
            proposal["commit"] = {
                "committed_at": time.time(),
                "committed_by": leader_id,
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
            "term": self.current_term,
            "voted_for": self.voted_for,
            "quorum": self.quorum(),
            "quorum_configured": self.quorum_configured,
            "total_nodes": self.total_nodes(),
            "vote_timeout_seconds": self.vote_timeout_seconds,
            "pending_records": len(self.store.records),
            "active_proposal": self._proposal_summary(active) if active else None,
            "proposals_count": len(self.store.proposals),
            "chain_height": len(self.chain.chain) - 1,
        }
