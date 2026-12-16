from collections.abc import Generator
from pathlib import Path

from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.services.blockchain_service import BlockchainService
from app.services.network_service import NetworkService

# Единственный экземпляр сервиса на процесс (данные держим в JSON-файле).
_blockchain_service: BlockchainService | None = None
_network_service: NetworkService | None = None


def _peers_store_path() -> Path:
    if settings.PEERS_STORE_PATH is not None:
        return Path(settings.PEERS_STORE_PATH)
    return Path(settings.CHAIN_JSON_PATH).parent / "peers.json"


def _make_network_service(blockchain_service: BlockchainService) -> NetworkService:
    return NetworkService(
        blockchain_service,
        node_id=settings.NODE_ID,
        network_id=settings.NETWORK_ID,
        peers_json=settings.PEERS_JSON,
        api_key=settings.API_KEY,
        timeout_seconds=settings.PEER_REQUEST_TIMEOUT_SECONDS,
        peers_path=_peers_store_path(),
        sync_poll_seconds=settings.SYNC_POLL_SECONDS,
        leader_id=settings.LEADER_NODE_ID,
        consensus_quorum=settings.CONSENSUS_QUORUM,
        consensus_vote_timeout=settings.CONSENSUS_VOTE_TIMEOUT_SECONDS,
    )


def get_blockchain_service() -> BlockchainService:
    global _blockchain_service
    if _blockchain_service is None:
        _blockchain_service = BlockchainService(Path(settings.CHAIN_JSON_PATH))
    return _blockchain_service


def get_network_service() -> NetworkService:
    global _network_service
    if _network_service is None:
        _network_service = _make_network_service(get_blockchain_service())
    return _network_service


def configure_network_service(blockchain_service: BlockchainService) -> NetworkService:
    global _blockchain_service, _network_service
    _blockchain_service = blockchain_service
    _network_service = _make_network_service(blockchain_service)
    return _network_service


def get_db_session() -> Generator[Session, None, None]:
    yield from get_db()


DBDep = Depends(get_db_session)
BlockchainDep = Depends(get_blockchain_service)
