from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_blockchain_service
from app.core.config import settings
from app.core.security import require_api_key
from app.schemas.blockchain import BlockRead, DemoTamperIn, StatusChangeIn
from app.services.blockchain_service import BlockchainService
from app.consensus.service import ConsensusError

router = APIRouter()


def _require_demo_env() -> None:
    if settings.APP_ENV not in {"dev", "demo"}:
        raise HTTPException(
            status_code=404,
            detail="Учебная порча цепочки доступна только в dev/demo",
        )


@router.post("/status", response_model=dict, status_code=201)
def add_status_change(
    payload: StatusChangeIn,
    blockchain: BlockchainService = Depends(get_blockchain_service),
    _: None = Depends(require_api_key),
):
    try:
        result = blockchain.submit_record(
            payload.deal_id, payload.status, payload.file_path
        )
    except FileNotFoundError:
        raise HTTPException(
            status_code=422, detail=f"File not found: {payload.file_path}"
        )
    except ValueError:
        raise HTTPException(status_code=422, detail=f"Invalid status {payload.status}")
    except ConsensusError as error:
        raise HTTPException(
            status_code=error.status_code, detail=error.to_dict()
        ) from error
    return {"success": True, "data": result}


@router.get("", response_model=dict)
def get_chain(blockchain: BlockchainService = Depends(get_blockchain_service)):
    return {"success": True, "data": blockchain.chain_dump()}


@router.get("/validate", response_model=dict)
def validate_chain(blockchain: BlockchainService = Depends(get_blockchain_service)):
    """Проверка цепочки. Если невалидна - в ответе первая точка разрыва и все ошибки."""
    return {"success": True, "data": blockchain.validate()}


@router.get("/files/verify", response_model=dict)
def verify_files(blockchain: BlockchainService = Depends(get_blockchain_service)):
    """Сверка реальных файлов с хэшами, сохранёнными в записях."""
    return {"success": True, "data": blockchain.verify_files()}


@router.get("/deals/{deal_id}/history", response_model=dict)
def get_deal_history(
    deal_id: str,
    blockchain: BlockchainService = Depends(get_blockchain_service),
):
    return {"success": True, "data": blockchain.deal_history(deal_id)}


@router.get("/demo/state", response_model=dict)
def demo_state(
    blockchain: BlockchainService = Depends(get_blockchain_service),
    _: None = Depends(require_api_key),
):
    _require_demo_env()
    return {"success": True, "data": {"tampered": blockchain.demo_tampered}}


@router.post("/demo/tamper", response_model=dict)
def demo_tamper(
    payload: DemoTamperIn,
    blockchain: BlockchainService = Depends(get_blockchain_service),
    _: None = Depends(require_api_key),
):
    _require_demo_env()
    try:
        result = blockchain.demo_tamper(payload.block_index, payload.mutation)
    except IndexError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"success": True, "data": result}


@router.post("/demo/restore", response_model=dict)
def demo_restore(
    blockchain: BlockchainService = Depends(get_blockchain_service),
    _: None = Depends(require_api_key),
):
    _require_demo_env()
    return {"success": True, "data": blockchain.demo_restore()}