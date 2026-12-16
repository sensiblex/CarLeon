HEADERS = {"X-API-Key": "test-key"}


def _create_deal(client) -> str:
    resp = client.post(
        "/api/v1/deals",
        json={
            "track_code": "TRK-001",
            "title": "Toyota Camry",
            "supplier": "supplier-1",
            "buyer": "buyer-1",
        },
        headers=HEADERS,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]["track_code"]


def test_add_tracking_point(client):
    code = _create_deal(client)
    resp = client.post(
        f"/api/v1/deals/{code}/tracking",
        json={"status": 1, "comment": "Order created"},
        headers=HEADERS,
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()["data"]
    assert body["status"] == 1
    assert body["tx_hash"]
    assert body["block_index"] == 1


def test_invalid_status_rejected(client):
    code = _create_deal(client)
    resp = client.post(
        f"/api/v1/deals/{code}/tracking",
        json={"status": 42},
        headers=HEADERS,
    )
    assert resp.status_code == 422


def test_api_key_required(client):
    code = _create_deal(client)
    resp = client.post(
        f"/api/v1/deals/{code}/tracking",
        json={"status": 1},
    )
    assert resp.status_code == 401

def test_pending_consensus_does_not_create_tracking_point_or_change_deal(client, monkeypatch):
    from app.api import deps

    code = _create_deal(client)
    service = deps.get_blockchain_service()
    monkeypatch.setattr(
        service,
        "submit_record",
        lambda *args, **kwargs: {
            "accepted": True,
            "record_id": "pending-1",
            "tx_hash": None,
            "block_index": None,
            "pending": True,
            "outcome": "expired",
        },
    )

    response = client.post(
        f"/api/v1/deals/{code}/tracking",
        json={"status": 1, "comment": "not committed"},
        headers=HEADERS,
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "tracking_not_committed"
    assert client.get(f"/api/v1/deals/{code}/tracking").json()["data"] == []
    deal = client.get(f"/api/v1/deals/{code}").json()["data"]
    assert deal["status"] == 0


def test_deal_with_blockchain_history_cannot_be_deleted(client):
    code = _create_deal(client)
    tracked = client.post(
        f"/api/v1/deals/{code}/tracking",
        json={"status": 1, "comment": "committed"},
        headers=HEADERS,
    )
    assert tracked.status_code == 201

    response = client.delete(f"/api/v1/deals/{code}", headers=HEADERS)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "deal_has_immutable_history"
    assert client.get(f"/api/v1/deals/{code}").status_code == 200


def test_committed_tracking_point_cannot_be_deleted(client):
    code = _create_deal(client)
    created = client.post(
        f"/api/v1/deals/{code}/tracking",
        json={"status": 1, "comment": "immutable"},
        headers=HEADERS,
    )
    assert created.status_code == 201
    point_id = created.json()["data"]["id"]

    response = client.delete(
        f"/api/v1/deals/{code}/tracking/{point_id}", headers=HEADERS
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "tracking_point_has_immutable_record"
    assert len(client.get(f"/api/v1/deals/{code}/tracking").json()["data"]) == 1
