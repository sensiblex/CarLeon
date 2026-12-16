from fastapi import HTTPException, status as http_status
from sqlalchemy.orm import Session

from app.models.deal import Deal
from app.models.tracking_point import TrackingPoint
from app.schemas.tracking import TrackingPointCreate
from app.services.blockchain_service import BlockchainService


def add_tracking_point(
    db: Session,
    blockchain: BlockchainService,
    deal: Deal,
    payload: TrackingPointCreate,
) -> TrackingPoint:
    try:
        blockchain.validate_status(payload.status)
    except ValueError:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid status {payload.status}",
        )

    result = blockchain.submit_record(str(deal.id), int(payload.status))
    if result.get("outcome") != "committed" or not result.get("tx_hash"):
        # Не создаём SQL-историю до фактической фиксации события в блокчейне.
        # Иначе UI показывал бы статус сделки, которого в цепочке нет.
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={
                "code": "tracking_not_committed",
                "message": "Событие принято, но не подтверждено консенсусом. Повторите попытку позже.",
                "outcome": result.get("outcome"),
                "record_id": result.get("record_id"),
            },
        )

    point = TrackingPoint(
        deal_id=deal.id,
        status=int(payload.status),
        comment=payload.comment,
        tx_hash=result["tx_hash"],
        block_index=result["block_index"],
    )
    db.add(point)

    deal.status = payload.status
    db.commit()
    db.refresh(point)
    return point


def list_points(db: Session, deal_id: str) -> list[TrackingPoint]:
    from sqlalchemy import select

    return list(
        db.scalars(
            select(TrackingPoint)
            .where(TrackingPoint.deal_id == deal_id)
            .order_by(TrackingPoint.created_at)
        )
    )