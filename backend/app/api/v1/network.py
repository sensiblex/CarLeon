from fastapi import APIRouter, Body, Depends, HTTPException, Query

from app.api.deps import get_network_service
from app.blockchain.chain import BLOCK_ALREADY_PRESENT, InvalidBlockError
from app.core.config import settings
from app.core.security import require_api_key
from app.schemas.blockchain import BlockSubmission
from app.services.network_service import NetworkService, PeerNetworkError

router = APIRouter()
MAX_RANGE = 500


def _raise_peer_error(error: PeerNetworkError) -> None:
    raise HTTPException(
        status_code=error.status_code,
        detail=error.to_dict(),
    ) from error


@router.get("/identity", response_model=dict)
def get_node_identity(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": network.consensus.public_identity()}


@router.get("/info", response_model=dict)
def get_node_info(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": network.info()}


@router.get("/peers", response_model=dict)
def get_peers(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": network.peers_status()}


@router.post("/peers", response_model=dict, status_code=201)
def add_peer(
    payload: dict = Body(...),
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    peer_id = payload.get("peer_id") or payload.get("id")
    url = payload.get("url")
    if not isinstance(peer_id, str) or not peer_id or not isinstance(url, str):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_peer", "message": "Нужны peer_id и url"},
        )
    try:
        record = network.add_peer(peer_id, url)
    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_peer", "message": str(error)},
        ) from error
    return {"success": True, "data": record}


@router.post("/peers/{peer_id}/sync", response_model=dict)
def sync_peer_now(
    peer_id: str,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": network.sync_peer(peer_id)}


@router.post("/sync", response_model=dict)
def sync_all_now(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": network.sync_all()}


@router.get("/peers/{peer_id}/info", response_model=dict)
def get_peer_info(
    peer_id: str,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": network.peer_info(peer_id)}
    except PeerNetworkError as error:
        _raise_peer_error(error)


@router.get("/chain/info", response_model=dict)
def get_chain_info(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": network.info()}


@router.get("/chain/head", response_model=dict)
def get_chain_head(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    blocks = network.chain.chain
    if not blocks:
        raise HTTPException(status_code=404, detail="Цепочка пуста")
    return {"success": True, "data": blocks[-1].to_dict()}


@router.get("/blocks", response_model=dict)
def get_local_blocks_range(
    from_index: int | None = Query(default=None, ge=0),
    to_index: int | None = Query(default=None, ge=0),
    from_hash: str | None = Query(default=None),
    count: int | None = Query(default=None, ge=1, le=MAX_RANGE),
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        blocks = network.local_blocks(
            from_index=from_index,
            to_index=to_index,
            from_hash=from_hash,
            count=count,
        )
    except PeerNetworkError as error:
        _raise_peer_error(error)
    return {"success": True, "data": {"blocks": blocks}}


@router.get("/blocks/{block_hash}", response_model=dict)
def get_local_block(
    block_hash: str,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": network.local_block(block_hash).to_dict()}
    except PeerNetworkError as error:
        _raise_peer_error(error)


@router.post("/blocks", response_model=dict)
def receive_block(
    payload: BlockSubmission,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        receipt = network.receive_block(payload.block.model_dump())
        return {"success": True, "data": receipt}
    except PeerNetworkError as error:
        _raise_peer_error(error)
    except InvalidBlockError as error:
        already_present = bool(error.errors) and all(
            item.type == BLOCK_ALREADY_PRESENT for item in error.errors
        )
        raise HTTPException(
            status_code=422,
            detail={
                "code": "block_already_present" if already_present else "invalid_block",
                "message": "Полученный блок не прошёл проверку",
                "errors": [item.to_dict() for item in error.errors],
            },
        ) from error


@router.get("/peers/{peer_id}/blocks", response_model=dict)
def request_peer_blocks_range(
    peer_id: str,
    from_index: int = Query(..., ge=0),
    to_index: int = Query(..., ge=0),
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    if to_index - from_index + 1 > MAX_RANGE:
        raise HTTPException(
            status_code=422,
            detail={"code": "range_too_large", "message": f"Максимум {MAX_RANGE} блоков"},
        )
    try:
        blocks = network.peer_blocks(peer_id, from_index, to_index)
        return {"success": True, "data": {"blocks": blocks}}
    except PeerNetworkError as error:
        _raise_peer_error(error)


@router.get("/peers/{peer_id}/blocks/{block_hash}", response_model=dict)
def request_peer_block(
    peer_id: str,
    block_hash: str,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        block = network.peer_block(peer_id, block_hash)
        return {"success": True, "data": block}
    except PeerNetworkError as error:
        _raise_peer_error(error)


@router.post("/peers/{peer_id}/blocks/{block_hash}/send", response_model=dict)
def send_block_to_peer(
    peer_id: str,
    block_hash: str,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        receipt = network.send_block(peer_id, block_hash)
        return {"success": True, "data": receipt}
    except PeerNetworkError as error:
        _raise_peer_error(error)


@router.post("/peers/{peer_id}/blocks/raw", response_model=dict)
def forward_raw_block_to_peer(
    peer_id: str,
    payload: BlockSubmission,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    """Проброс произвольного блока на peer — для ручных негативных сценариев."""
    if settings.APP_ENV not in {"dev", "demo"}:
        raise HTTPException(
            status_code=404,
            detail="Проброс произвольных блоков доступен только в dev/demo",
        )
    try:
        receipt = network.forward_block(peer_id, payload.block.model_dump())
        return {"success": True, "data": receipt}
    except PeerNetworkError as error:
        _raise_peer_error(error)


@router.post("/notify", response_model=dict)
def receive_notify(
    payload: dict = Body(...),
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": network.handle_notify(payload)}


@router.post("/peers/{peer_id}/invalid-block-demo", response_model=dict)
def demonstrate_invalid_block_rejection(
    peer_id: str,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    if settings.APP_ENV not in {"dev", "demo"}:
        raise HTTPException(
            status_code=404,
            detail="Демонстрация некорректного блока доступна только в dev/demo",
        )
    try:
        evidence = network.probe_invalid_block(peer_id)
        return {"success": True, "data": evidence}
    except PeerNetworkError as error:
        _raise_peer_error(error)
