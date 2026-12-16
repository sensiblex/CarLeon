"""Тесты консенсуса: proposal -> vote -> quorum -> commit на кластере из 3 нод."""
import json
import threading
import time

import httpx
import pytest

from app.blockchain import Blockchain, StatusChange
from app.blockchain.block import Block
from app.consensus.service import ConsensusError
from app.services.blockchain_service import BlockchainService
from app.services.network_service import NetworkService

NODES = ["node-a", "node-b", "node-c"]
HEADERS = {"X-API-Key": "test-key"}
CONSENSUS = "/api/v1/network/consensus"


class Cluster:
    """Три ноды в одном процессе; HTTP между ними — httpx.MockTransport."""

    def __init__(self, tmp_path, vote_timeout=1.0):
        self.nodes: dict[str, NetworkService] = {}
        self.down: set[str] = set()
        self.fail_mode: dict[str, str] = {}
        self.slow: dict[str, float] = {}
        for nid in NODES:
            blockchain = BlockchainService(tmp_path / nid / "chain.json")
            peers = [
                {"id": other, "url": f"http://{other}:8000"}
                for other in NODES
                if other != nid
            ]
            net = NetworkService(
                blockchain,
                node_id=nid,
                network_id="test-net",
                peers_json=json.dumps(peers),
                api_key="k",
                leader_id="node-a",
                consensus_quorum=2,
                consensus_vote_timeout=vote_timeout,
                transport=httpx.MockTransport(self._dispatch),
            )
            self.nodes[nid] = net

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        mode = self.fail_mode.get(host)
        if mode == "timeout":
            raise httpx.ReadTimeout("simulated timeout", request=request)
        if host in self.down or host not in self.nodes:
            raise httpx.ConnectError(f"node {host} is down", request=request)
        delay = self.slow.get(host)
        if delay:
            time.sleep(delay)
        node = self.nodes[host]
        path = request.url.path
        try:
            body = json.loads(request.content) if request.content else {}
        except json.JSONDecodeError:
            body = {}
        return self._invoke(node, request.method, path, request.url.params, body)

    @staticmethod
    def _invoke(node: NetworkService, method: str, path: str, params, body: dict):
        def ok(data):
            return httpx.Response(200, json={"success": True, "data": data})

        def call(fn, *args):
            try:
                return ok(fn(*args))
            except ConsensusError as error:
                return httpx.Response(
                    error.status_code, json={"detail": error.to_dict()}
                )
            except Exception as error:  # noqa: BLE001 - имитация HTTP-слоя
                return httpx.Response(500, json={"detail": {"message": str(error)}})

        if path.endswith("/identity") and method == "GET":
            return ok(node.consensus.public_identity())
        if path.endswith("/info") and method == "GET":
            return ok(node.info())
        if path.endswith("/notify") and method == "POST":
            return ok({"accepted": True})
        if path.endswith("/blocks") and method == "GET":
            blocks = node.local_blocks(
                from_index=_int(params.get("from_index")),
                to_index=_int(params.get("to_index")),
            )
            return ok({"blocks": blocks})
        if path.endswith("/consensus/records") and method == "POST":
            return call(node.consensus.submit_record, body)
        if path.endswith("/consensus/proposals/receive") and method == "POST":
            return call(node.consensus.receive_proposal, body)
        if path.endswith("/consensus/commits/receive") and method == "POST":
            return call(node.consensus.receive_commit, body)
        if path.endswith("/consensus/election/request-vote") and method == "POST":
            return call(node.consensus.receive_vote_request, body)
        if path.endswith("/consensus/election/heartbeat") and method == "POST":
            return call(node.consensus.receive_heartbeat, body)
        return httpx.Response(404, json={"detail": {"message": "unknown route"}})

    def height(self, nid: str) -> int:
        return len(self.nodes[nid].chain.chain) - 1

    def head(self, nid: str) -> str:
        return self.nodes[nid].chain.last_block.hash


def _int(value):
    return int(value) if value not in (None, "") else None


def _valid_proposal_for(node: NetworkService, deal_id: str) -> dict:
    """Собрать валидный proposal вручную (как это делает лидер)."""
    chain = Blockchain()
    tx = StatusChange(deal_id=deal_id, status=4)
    block = chain.add_block([tx])
    # block.index=1, previous_hash=genesis — совпадает с любой свежей нодой
    return {
        "proposal_id": f"manual-{deal_id}",
        "leader_id": "node-a",
        "index": block.index,
        "block": block.to_dict(),
        "quorum": 2,
    }


def test_record_via_follower_reaches_leader_and_commits(tmp_path):
    cluster = Cluster(tmp_path)

    receipt = cluster.nodes["node-b"].consensus.submit_record(
        {"deal_id": "deal-1", "status": 4}
    )

    assert receipt["accepted"] is True
    assert receipt["forwarded"] is True
    assert receipt["forwarded_to"] == "node-a"
    leader_data = receipt["leader_receipt"]
    assert leader_data["forwarded"] is False
    assert leader_data["proposal"]["outcome"] == "committed"

    for nid in NODES:
        assert cluster.height(nid) == 1
        assert cluster.nodes[nid].consensus.store.records == []
        statuses = [p["status"] for p in cluster.nodes[nid].consensus.store.proposals.values()]
        assert statuses == ["committed"]
    assert cluster.head("node-a") == cluster.head("node-b") == cluster.head("node-c")


def test_leader_submits_and_single_node_self_commits(tmp_path):
    cluster = Cluster(tmp_path)
    receipt = cluster.nodes["node-a"].consensus.submit_record(
        {"deal_id": "deal-2", "status": 2}
    )
    assert receipt["proposal"]["outcome"] == "committed"
    assert cluster.height("node-a") == 1


def test_non_leader_cannot_create_proposal(tmp_path):
    cluster = Cluster(tmp_path)
    with pytest.raises(ConsensusError) as error:
        cluster.nodes["node-b"].consensus.create_proposal()
    assert error.value.code == "not_leader"
    assert error.value.status_code == 403


def test_invalid_proposal_is_rejected_with_reason(tmp_path):
    cluster = Cluster(tmp_path)
    proposal = _valid_proposal_for(cluster.nodes["node-b"], "bad-1")
    proposal["block"]["hash"] = "0" * 64

    vote = cluster.nodes["node-b"].consensus.receive_proposal({"proposal": proposal})

    assert vote["decision"] == "reject"
    assert vote["node_id"] == "node-b"
    assert vote["proposal_id"] == "manual-bad-1"
    assert any(e["type"] == "block_hash_mismatch" for e in vote["errors"])
    stored = cluster.nodes["node-b"].consensus.store.proposals["manual-bad-1"]
    assert stored["status"] == "rejected"
    assert cluster.height("node-b") == 0


def test_proposal_from_wrong_leader_is_rejected(tmp_path):
    cluster = Cluster(tmp_path)
    proposal = _valid_proposal_for(cluster.nodes["node-b"], "wrong-leader")
    proposal["leader_id"] = "attacker"

    with pytest.raises(ConsensusError) as error:
        cluster.nodes["node-b"].consensus.receive_proposal({"proposal": proposal})

    assert error.value.code == "invalid_proposal_leader"
    assert error.value.status_code == 403
    assert "manual-wrong-leader" not in cluster.nodes["node-b"].consensus.store.proposals
    assert cluster.height("node-b") == 0


def test_proposal_id_cannot_be_reused_for_another_block(tmp_path):
    cluster = Cluster(tmp_path)
    node = cluster.nodes["node-b"]
    first = _valid_proposal_for(node, "immutable-first")
    vote = node.consensus.receive_proposal({"proposal": first})
    assert vote["decision"] == "accept"

    second_chain = Blockchain()
    second_block = second_chain.add_block(
        [StatusChange(deal_id="immutable-second", status=5)]
    )
    changed = dict(first)
    changed["block"] = second_block.to_dict()
    changed["index"] = second_block.index

    with pytest.raises(ConsensusError) as error:
        node.consensus.receive_proposal({"proposal": changed})

    assert error.value.code == "proposal_id_conflict"
    stored = node.consensus.store.proposals[first["proposal_id"]]
    assert stored["block"]["hash"] == first["block"]["hash"]
    assert len(node.chain.chain) == 1


def test_two_active_proposals_for_same_position_conflict(tmp_path):
    cluster = Cluster(tmp_path)
    first = _valid_proposal_for(cluster.nodes["node-b"], "pos-1")
    vote1 = cluster.nodes["node-b"].consensus.receive_proposal({"proposal": first})
    assert vote1["decision"] == "accept"

    second = _valid_proposal_for(cluster.nodes["node-b"], "pos-2")
    second["proposal_id"] = "manual-pos-2"
    vote2 = cluster.nodes["node-b"].consensus.receive_proposal({"proposal": second})
    assert vote2["decision"] == "reject"
    assert vote2["reason"] == "proposal_conflict"

    # на лидере proposal на ту же позицию после commit тоже невозможен:
    # index уже занят подтверждённым блоком, validate_next_block отклонит.
    # Сначала «истекаем» ручные proposal на node-b, иначе они блокируют приём.
    for stored in cluster.nodes["node-b"].consensus.store.proposals.values():
        if stored["status"] == "proposed":
            stored["status"] = "expired"
    cluster.nodes["node-b"].consensus.store.save()
    leader = cluster.nodes["node-a"].consensus
    leader._add_pending_record(leader._build_record("x", 1, None))
    result = leader.create_proposal()
    assert result["outcome"] == "committed"
    # повторный proposal на следующую позицию без записей -> no_pending_records
    with pytest.raises(ConsensusError) as error:
        leader.create_proposal()
    assert error.value.code == "no_pending_records"


def test_insufficient_quorum_expires_proposal(tmp_path):
    cluster = Cluster(tmp_path)
    cluster.down.update({"node-b", "node-c"})

    receipt = cluster.nodes["node-a"].consensus.submit_record(
        {"deal_id": "deal-q", "status": 3}
    )

    assert receipt["proposal"]["outcome"] == "expired"
    assert cluster.height("node-a") == 0
    assert len(cluster.nodes["node-a"].consensus.store.records) == 1
    proposal = next(iter(cluster.nodes["node-a"].consensus.store.proposals.values()))
    assert proposal["status"] == "expired"
    assert proposal["error"] == "quorum_not_reached"


def test_vote_timeout_counts_as_missing_vote(tmp_path):
    cluster = Cluster(tmp_path, vote_timeout=0.3)
    cluster.fail_mode["node-c"] = "timeout"

    receipt = cluster.nodes["node-a"].consensus.submit_record(
        {"deal_id": "deal-t", "status": 5}
    )

    # node-b проголосовал accept -> кворум 2 достигнут несмотря на таймаут node-c
    assert receipt["proposal"]["outcome"] == "committed"
    proposal_id = receipt["proposal"]["proposal"]["proposal_id"]
    stored = cluster.nodes["node-a"].consensus.store.proposals[proposal_id]
    assert "node-c" in stored["vote_errors"]
    assert stored["votes"]["node-b"]["decision"] == "accept"
    # commit-рассылка до node-c тоже не дошла — догонит синхронизацией
    assert cluster.height("node-a") == 1
    assert cluster.height("node-b") == 1
    assert cluster.height("node-c") == 0


def test_follower_down_leader_and_one_node_commit(tmp_path):
    cluster = Cluster(tmp_path)
    cluster.down.add("node-c")

    receipt = cluster.nodes["node-a"].consensus.submit_record(
        {"deal_id": "deal-f", "status": 6}
    )
    assert receipt["proposal"]["outcome"] == "committed"
    assert cluster.height("node-a") == 1
    assert cluster.height("node-b") == 1
    assert cluster.height("node-c") == 0

    # reconnect: node-c догоняет подтверждённую цепочку
    cluster.down.discard("node-c")
    report = cluster.nodes["node-c"].sync_peer("node-a")
    assert report["state"] == "in_sync"
    assert cluster.height("node-c") == 1
    assert cluster.head("node-c") == cluster.head("node-a")


def test_leader_down_blocks_new_consensus(tmp_path):
    cluster = Cluster(tmp_path)
    cluster.down.add("node-a")
    before = {nid: cluster.height(nid) for nid in NODES}

    with pytest.raises(ConsensusError) as error:
        cluster.nodes["node-b"].consensus.submit_record({"deal_id": "d", "status": 1})
    assert error.value.code == "leader_unavailable"
    assert error.value.status_code == 503

    with pytest.raises(ConsensusError) as error:
        cluster.nodes["node-b"].consensus.create_proposal()
    assert error.value.code == "not_leader"

    assert {nid: cluster.height(nid) for nid in NODES} == before


def test_commit_is_idempotent(tmp_path):
    cluster = Cluster(tmp_path)
    receipt = cluster.nodes["node-a"].consensus.submit_record(
        {"deal_id": "deal-i", "status": 7}
    )
    proposal = receipt["proposal"]["proposal"]
    payload = {
        "proposal_id": proposal["proposal_id"],
        "leader_id": "node-a",
        "block": proposal_block(cluster, proposal["proposal_id"]),
        "votes": cluster.nodes["node-a"].consensus.store.proposals[
            proposal["proposal_id"]
        ]["votes"],
    }
    first = cluster.nodes["node-b"].consensus.receive_commit(payload)
    second = cluster.nodes["node-b"].consensus.receive_commit(payload)
    assert first["accepted"] is True
    assert second["status"] == "already_committed"
    assert cluster.height("node-b") == 1


def test_leader_rejects_vote_claiming_another_node_identity(tmp_path):
    cluster = Cluster(tmp_path)
    leader = cluster.nodes["node-a"].consensus
    proposal = {
        "proposal_id": "spoofed-vote",
        "leader_id": "node-a",
        "index": 1,
        "block": {},
        "votes": {
            "node-a": {
                "node_id": "node-a",
                "proposal_id": "spoofed-vote",
                "decision": "accept",
            }
        },
        "vote_errors": {},
    }

    original_request = cluster.nodes["node-a"]._request
    def spoofed_request(peer, method, path, payload=None, timeout=None):
        if path.endswith("/consensus/proposals/receive"):
            return {"data": {
                "node_id": "node-c",
                "proposal_id": "spoofed-vote",
                "decision": "accept",
            }}
        return original_request(peer, method, path, payload, timeout=timeout)

    cluster.nodes["node-a"]._request = spoofed_request
    leader._collect_votes(proposal)

    assert "node-b" not in proposal["votes"]
    assert proposal["vote_errors"]["node-b"] == "invalid_vote_response"


def test_commit_rejected_without_quorum_certificate(tmp_path):
    cluster = Cluster(tmp_path)
    node_b = cluster.nodes["node-b"]
    proposal = _valid_proposal_for(node_b, "no-cert")
    node_b.consensus.receive_proposal({"proposal": proposal})

    payload = {
        "proposal_id": proposal["proposal_id"],
        "leader_id": "node-a",
        "block": proposal["block"],
        "votes": {
            "node-a": {
                "node_id": "node-a",
                "proposal_id": proposal["proposal_id"],
                "decision": "accept",
            }
        },
    }
    with pytest.raises(ConsensusError) as error:
        node_b.consensus.receive_commit(payload)
    assert error.value.code == "local_vote_missing_from_certificate"
    assert cluster.height("node-b") == 0


def proposal_block(cluster, proposal_id):
    return cluster.nodes["node-a"].consensus.store.proposals[proposal_id]["block"]


def test_restart_restores_pending_state(tmp_path):
    cluster = Cluster(tmp_path, vote_timeout=0.2)
    cluster.down.update({"node-b", "node-c"})
    cluster.nodes["node-a"].consensus.submit_record({"deal_id": "d-r", "status": 1})
    assert cluster.height("node-a") == 0

    # "перезапуск" лидера на тех же файлах
    blockchain = BlockchainService(tmp_path / "node-a" / "chain.json")
    peers = [{"id": o, "url": f"http://{o}:8000"} for o in ("node-b", "node-c")]
    rebooted = NetworkService(
        blockchain,
        node_id="node-a",
        network_id="test-net",
        peers_json=json.dumps(peers),
        api_key="k",
        leader_id="node-a",
        consensus_quorum=2,
        consensus_vote_timeout=0.2,
        transport=httpx.MockTransport(cluster._dispatch),
    )
    time.sleep(0.5)  # expires_at = created + 2*timeout
    status = rebooted.consensus.status()
    assert status["pending_records"] == 1
    assert status["proposals_count"] == 1
    proposals = rebooted.consensus.list_proposals()
    assert proposals[0]["status"] == "expired"
    assert len(blockchain.chain.chain) == 1


def test_forward_to_leader_uses_extended_timeout(tmp_path):
    """Лидер отвечает после полного цикла голосования — таймаут должен его перекрывать."""
    cluster = Cluster(tmp_path, vote_timeout=1.0)
    node_b = cluster.nodes["node-b"]
    captured = {}
    original = node_b._request

    def spy(peer, method, path, payload=None, timeout=None):
        if path.endswith("/consensus/records"):
            captured["timeout"] = timeout
        return original(peer, method, path, payload, timeout=timeout)

    node_b._request = spy
    node_b.consensus.submit_record({"deal_id": "t-out", "status": 1})

    # старый дефолт был timeout_seconds=3 — новый должен быть заметно больше
    assert captured["timeout"] > node_b.timeout_seconds
    assert captured["timeout"] >= node_b.consensus.vote_timeout_seconds * 4


def test_duplicate_pending_record_is_deduplicated(tmp_path):
    cluster = Cluster(tmp_path)
    leader = cluster.nodes["node-a"].consensus
    record = leader._build_record("dup", 1, None)
    leader._add_pending_record(record)
    again = leader._add_pending_record(dict(record))
    assert again["record_id"] == record["record_id"]
    assert len(leader.store.records) == 1


def test_syncing_block_does_not_mark_proposal_committed_without_commit(tmp_path):
    """Синхронизация блока не доказывает, что proposal получил quorum."""
    cluster = Cluster(tmp_path)
    node_b = cluster.nodes["node-b"]
    proposal = _valid_proposal_for(node_b, "sync-1")
    node_b.consensus.receive_proposal({"proposal": proposal})

    with pytest.raises(PermissionError):
        node_b.blockchain_service.accept_peer_block(Block.from_dict(proposal["block"]))
    node_b.consensus.check_timeouts()

    stored = node_b.consensus.store.proposals[proposal["proposal_id"]]
    assert stored["status"] == "proposed"
    assert stored["commit"] is None

    # Только валидное commit-сообщение от настроенного лидера завершает proposal.
    result = node_b.consensus.receive_commit({
        "proposal_id": proposal["proposal_id"],
        "leader_id": "node-a",
        "block": proposal["block"],
        "votes": {
            "node-a": cluster.nodes["node-a"].consensus._signed_vote(
                "node-a", proposal["proposal_id"], "accept", "leader_self_vote"
            ),
            "node-b": node_b.consensus.store.proposals[proposal["proposal_id"]]["votes"]["node-b"],
        },
    })
    assert result["status"] == "committed"
    assert stored["status"] == "committed"
    assert len(node_b.chain.chain) == 2


def test_submit_does_not_block_voting_on_sender(tmp_path):
    """Регрессия: follower, отправивший запись, должен отвечать на proposal
    лидера, пока ждёт ответ на forward (лок не держится на HTTP-вызове)."""
    cluster = Cluster(tmp_path, vote_timeout=1.0)
    cluster.slow["node-a"] = 0.6  # лидер «думает» дольше обычного
    result_box: dict = {}

    def sender():
        result_box["receipt"] = cluster.nodes["node-b"].consensus.submit_record(
            {"deal_id": "race-1", "status": 4}
        )

    thread = threading.Thread(target=sender)
    thread.start()
    time.sleep(0.15)  # forward уже в полёте, ответ лидера ещё не пришёл

    proposal = _valid_proposal_for(cluster.nodes["node-b"], "race-vote")
    start = time.time()
    vote = cluster.nodes["node-b"].consensus.receive_proposal({"proposal": proposal})
    elapsed = time.time() - start

    assert vote["decision"] == "accept"
    assert elapsed < 0.5  # не ждали конца forward
    # «гасим» ручной proposal, иначе он заблокирует приём настоящего от лидера
    for stored in cluster.nodes["node-b"].consensus.store.proposals.values():
        if stored["status"] == "proposed":
            stored["status"] = "expired"
    cluster.nodes["node-b"].consensus.store.save()

    thread.join(timeout=15)
    assert result_box["receipt"]["leader_receipt"]["proposal"]["outcome"] == "committed"


def test_consensus_api_single_node(client):
    response = client.post(
        f"{CONSENSUS}/records",
        json={"deal_id": "api-deal", "status": 4},
        headers=HEADERS,
    )
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["accepted"] is True
    assert data["proposal"]["outcome"] == "committed"

    status = client.get(f"{CONSENSUS}/status", headers=HEADERS).json()["data"]
    assert status["is_leader"] is True
    assert status["quorum"] == 1
    assert status["chain_height"] == 1

    chain = client.get("/api/v1/blockchain", headers=HEADERS).json()["data"]
    assert len(chain["chain"]) == 2
    assert chain["chain"][1]["transactions"][0]["deal_id"] == "api-deal"

    empty = client.post(f"{CONSENSUS}/proposals", headers=HEADERS)
    assert empty.status_code == 409
    assert empty.json()["detail"]["code"] == "no_pending_records"


def test_consensus_api_requires_key(client):
    assert client.get(f"{CONSENSUS}/status").status_code == 401
    assert (
        client.post(f"{CONSENSUS}/records", json={"deal_id": "d", "status": 1}).status_code
        == 401
    )


def test_quorum_can_commit_despite_one_reject_vote(tmp_path):
    cluster = Cluster(tmp_path)
    node_c = cluster.nodes["node-c"].consensus
    node_c.receive_proposal = lambda payload: node_c._signed_vote(
        "node-c", payload["proposal"]["proposal_id"], "reject", "temporary_policy_reject"
    )

    receipt = cluster.nodes["node-a"].consensus.submit_record(
        {"deal_id": "majority-wins", "status": 2}
    )

    assert receipt["proposal"]["outcome"] == "committed"
    assert cluster.height("node-a") == 1
    assert cluster.height("node-b") == 1



def test_proposal_with_mismatched_quorum_is_rejected(tmp_path):
    cluster = Cluster(tmp_path)
    proposal = _valid_proposal_for(cluster.nodes["node-b"], "wrong-quorum")
    proposal["quorum"] = 1

    with pytest.raises(ConsensusError) as error:
        cluster.nodes["node-b"].consensus.receive_proposal({"proposal": proposal})

    assert error.value.code == "quorum_mismatch"
    assert "manual-wrong-quorum" not in cluster.nodes["node-b"].consensus.store.proposals


def test_direct_record_is_disabled_when_consensus_is_attached(tmp_path):
    cluster = Cluster(tmp_path)
    service = cluster.nodes["node-a"].blockchain_service

    with pytest.raises(RuntimeError, match="Прямое создание блоков отключено"):
        service.record("bypass-consensus", 4)

    assert len(service.chain.chain) == 1


def test_submit_record_refuses_to_create_block_without_consensus(tmp_path):
    service = BlockchainService(tmp_path / "standalone" / "chain.json")

    with pytest.raises(RuntimeError, match="Консенсус не подключён"):
        service.submit_record("no-consensus", 4)

    assert len(service.chain.chain) == 1


def test_ed25519_vote_signature_detects_tampering(tmp_path):
    cluster = Cluster(tmp_path)
    signer = cluster.nodes["node-b"].consensus
    verifier = cluster.nodes["node-a"].consensus
    vote = signer._signed_vote("node-b", "proposal-sign", "accept", "validated")
    assert verifier._valid_signed_vote("node-b", vote, "proposal-sign") is True
    tampered = dict(vote)
    tampered["decision"] = "reject"
    assert verifier._valid_signed_vote("node-b", tampered, "proposal-sign") is False
    assert verifier._valid_signed_vote("node-b", vote, "another-proposal") is False


def test_majority_election_replaces_unavailable_leader(tmp_path):
    cluster = Cluster(tmp_path)
    result = cluster.nodes["node-b"].consensus.start_election()
    assert result["elected"] is True
    assert result["votes"] >= 2
    assert cluster.nodes["node-a"].consensus.leader_id == "node-b"
    assert cluster.nodes["node-b"].consensus.leader_id == "node-b"
    assert cluster.nodes["node-c"].consensus.leader_id == "node-b"
    assert all(node.consensus.current_term == 1 for node in cluster.nodes.values())


def test_node_cannot_vote_twice_in_same_term(tmp_path):
    cluster = Cluster(tmp_path)
    node = cluster.nodes["node-c"].consensus
    first = node.receive_vote_request(cluster.nodes["node-a"].consensus._signed_control({
        "term": 4, "candidate_id": "node-a", "last_log_index": 0,
        "last_log_hash": node._head_hash(),
    }))
    second = node.receive_vote_request(cluster.nodes["node-b"].consensus._signed_control({
        "term": 4, "candidate_id": "node-b", "last_log_index": 0,
        "last_log_hash": node._head_hash(),
    }))
    assert first["granted"] is True
    assert second["granted"] is False
    assert node.voted_for == "node-a"


def test_election_requires_majority(tmp_path):
    cluster = Cluster(tmp_path)
    cluster.down.update({"node-a", "node-c"})
    result = cluster.nodes["node-b"].consensus.start_election()
    assert result["elected"] is False
    assert result["votes"] == 1
    assert cluster.nodes["node-b"].consensus.leader_id is None


def test_election_term_and_vote_survive_service_restart(tmp_path):
    cluster = Cluster(tmp_path)
    node_c = cluster.nodes["node-c"]
    signed_request = cluster.nodes["node-a"].consensus._signed_control({
        "term": 7,
        "candidate_id": "node-a",
        "last_log_index": len(node_c.chain.chain) - 1,
        "last_log_hash": node_c.chain.last_block.hash,
    })
    assert node_c.consensus.receive_vote_request(signed_request)["granted"] is True

    restarted = NetworkService(
        node_c.blockchain_service,
        node_id="node-c",
        network_id="test-net",
        peers_json=json.dumps([
            {"id": "node-a", "url": "http://node-a:8000"},
            {"id": "node-b", "url": "http://node-b:8000"},
        ]),
        api_key="k",
        peers_path=tmp_path / "node-c" / "peers-restarted.json",
        leader_id="node-a",
        consensus_quorum=2,
        transport=httpx.MockTransport(cluster._dispatch),
    )
    assert restarted.consensus.current_term == 7
    assert restarted.consensus.voted_for == "node-a"


def test_election_rejects_spoofed_candidate_identity(tmp_path):
    cluster = Cluster(tmp_path)
    receiver = cluster.nodes["node-c"].consensus
    forged = cluster.nodes["node-b"].consensus._signed_control({
        "term": 3,
        "candidate_id": "node-a",
        "last_log_index": 0,
        "last_log_hash": receiver._head_hash(),
    })
    with pytest.raises(ConsensusError):
        receiver.receive_vote_request(forged)


def test_heartbeat_requires_majority_certificate(tmp_path):
    cluster = Cluster(tmp_path)
    sender = cluster.nodes["node-c"].consensus
    forged = sender._signed_control({"term": 2, "leader_id": "node-c", "election_certificate": {}})
    with pytest.raises(ConsensusError) as error:
        cluster.nodes["node-a"].consensus.receive_heartbeat(forged)
    assert error.value.code == "invalid_leader_certificate"


def test_peer_public_key_is_pinned_and_rotation_is_rejected(tmp_path, monkeypatch):
    cluster = Cluster(tmp_path)
    verifier = cluster.nodes["node-a"].consensus
    signer = cluster.nodes["node-b"].consensus
    vote = signer._signed_vote("node-b", "pin-test", "accept", "test")
    assert verifier._valid_signed_vote("node-b", vote, "pin-test") is True
    monkeypatch.setattr(verifier.network, "peer_identity", lambda peer_id: {
        "node_id": peer_id,
        "public_key": cluster.nodes["node-c"].consensus.identity.public_key_b64,
    })
    assert verifier._valid_signed_vote("node-b", vote, "pin-test") is False


def test_maintenance_triggers_election_after_leader_timeout(tmp_path):
    cluster = Cluster(tmp_path)
    candidate = cluster.nodes["node-b"].consensus
    candidate.last_leader_contact = time.time() - 120

    candidate.maintain_leadership()

    assert candidate.leader_id == "node-b"
    assert candidate.current_term == 1
    assert cluster.nodes["node-c"].consensus.leader_id == "node-b"


def test_node_identity_key_is_stable_across_restart(tmp_path):
    from app.consensus.identity import NodeIdentity

    key_path = tmp_path / "node_identity.json"
    first = NodeIdentity(key_path)
    first_signature = first.sign_message({"purpose": "persistence-check"})

    restarted = NodeIdentity(key_path)

    assert restarted.public_key_b64 == first.public_key_b64
    assert NodeIdentity.verify_vote(first_signature, restarted.public_key_b64)
