"""Тесты эндпоинтов блокчейна: добавление записей, проверка цепочки и файлов."""
from app.api import deps

HEADERS = {"X-API-Key": "test-key"}
BASE = "/api/v1/blockchain"


def add_status(client, deal_id="deal-1", status=1, **extra):
    return client.post(
        f"{BASE}/status",
        json={"deal_id": deal_id, "status": status, **extra},
        headers=HEADERS,
    )


def test_validate_fresh_chain(client):
    data = client.get(f"{BASE}/validate").json()["data"]
    assert data == {"valid": True, "first_break": None, "errors": []}


def test_validate_after_adding_records(client):
    assert add_status(client, status=1).status_code == 201
    assert add_status(client, status=2).status_code == 201
    assert client.get(f"{BASE}/validate").json()["data"]["valid"] is True


def test_validate_reports_tampered_block(client):
    add_status(client, status=1)
    add_status(client, status=2)
    # подмена содержимого записи в блоке 2 "в обход" API
    deps.get_blockchain_service().chain.chain[2].transactions[0].status = 9
    data = client.get(f"{BASE}/validate").json()["data"]
    assert data["valid"] is False
    assert data["first_break"]["block_index"] == 2
    assert data["first_break"]["type"] == "block_hash_mismatch"
    assert {e["type"] for e in data["errors"]} >= {"record_hash_mismatch"}


def test_validate_reports_broken_link(client):
    add_status(client, status=1)
    add_status(client, status=2)
    deps.get_blockchain_service().chain.chain[1].hash = "f" * 64
    data = client.get(f"{BASE}/validate").json()["data"]
    assert data["valid"] is False
    assert any(
        e["type"] == "previous_hash_mismatch" and e["block_index"] == 2
        for e in data["errors"]
    )


def test_add_record_with_file_and_verify(client, tmp_path):
    f = tmp_path / "contract.txt"
    f.write_text("договор v1")
    assert add_status(client, status=3, file_path=str(f)).status_code == 201
    assert client.get(f"{BASE}/files/verify").json()["data"]["valid"] is True

    f.write_text("договор v2 (подмена)")
    data = client.get(f"{BASE}/files/verify").json()["data"]
    assert data["valid"] is False
    assert data["errors"][0]["type"] == "file_mismatch"
    assert data["errors"][0]["block_index"] == 1


def test_missing_file_rejected(client, tmp_path):
    resp = add_status(client, status=3, file_path=str(tmp_path / "nope.txt"))
    assert resp.status_code == 422


def test_invalid_status_rejected(client):
    assert add_status(client, status=42).status_code == 422


def test_api_key_required(client):
    resp = client.post(f"{BASE}/status", json={"deal_id": "d", "status": 1})
    assert resp.status_code == 401


def test_deal_history(client):
    add_status(client, deal_id="d1", status=1)
    add_status(client, deal_id="d1", status=2)
    data = client.get(f"{BASE}/deals/d1/history").json()["data"]
    assert [tx["status"] for tx in data] == [1, 2]


def test_demo_tamper_reports_detailed_errors(client):
    add_status(client, status=1)
    resp = client.post(
        f"{BASE}/demo/tamper",
        json={"block_index": 1, "mutation": "tx_status"},
        headers=HEADERS,
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["tampered"] is True
    assert data["report"]["valid"] is False
    types = {e["type"] for e in data["report"]["errors"]}
    assert "record_hash_mismatch" in types
    assert "block_hash_mismatch" in types
    # validate-эндпоинт видит ту же порчу
    assert client.get(f"{BASE}/validate").json()["data"]["valid"] is False


def test_demo_tamper_previous_hash_breaks_link(client):
    add_status(client, status=1)
    add_status(client, status=2)
    client.post(
        f"{BASE}/demo/tamper",
        json={"block_index": 1, "mutation": "previous_hash"},
        headers=HEADERS,
    )
    data = client.get(f"{BASE}/validate").json()["data"]
    assert any(
        e["type"] == "previous_hash_mismatch" and e["block_index"] == 1
        for e in data["errors"]
    )


def test_demo_tamper_block_hash_breaks_next_link(client):
    add_status(client, status=1)
    add_status(client, status=2)
    client.post(
        f"{BASE}/demo/tamper",
        json={"block_index": 1, "mutation": "block_hash"},
        headers=HEADERS,
    )
    data = client.get(f"{BASE}/validate").json()["data"]
    types = {e["type"] for e in data["errors"]}
    assert "block_hash_mismatch" in types
    assert "previous_hash_mismatch" in types  # блок 2 ссылается на подменённый хэш


def test_demo_restore_returns_valid_chain(client):
    add_status(client, status=1)
    client.post(
        f"{BASE}/demo/tamper",
        json={"block_index": 1, "mutation": "index"},
        headers=HEADERS,
    )
    assert client.get(f"{BASE}/validate").json()["data"]["valid"] is False
    resp = client.post(f"{BASE}/demo/restore", headers=HEADERS)
    assert resp.status_code == 200
    assert resp.json()["data"]["tampered"] is False
    assert client.get(f"{BASE}/validate").json()["data"]["valid"] is True
    assert client.get(f"{BASE}/demo/state", headers=HEADERS).json()["data"]["tampered"] is False


def test_demo_tamper_rejects_bad_input(client):
    assert client.post(
        f"{BASE}/demo/tamper",
        json={"block_index": 99, "mutation": "block_hash"},
        headers=HEADERS,
    ).status_code == 422
    assert client.post(
        f"{BASE}/demo/tamper",
        json={"block_index": 0, "mutation": "hack_the_planet"},
        headers=HEADERS,
    ).status_code == 422


def test_demo_tamper_requires_api_key(client):
    assert client.post(
        f"{BASE}/demo/tamper",
        json={"block_index": 0, "mutation": "block_hash"},
    ).status_code == 401