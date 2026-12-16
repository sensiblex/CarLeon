"""API консенсуса: записи через любую ноду, proposal/vote/commit."""
from fastapi import APIRouter, Body, Depends, HTTPException

from app.api.deps import get_network_service
from app.consensus.service import ConsensusError
from app.core.security import require_api_key
from app.services.network_service import NetworkService

router = APIRouter()


def _consensus(network: NetworkService):
    return network.consensus


def _raise(error: ConsensusError) -> None:
    raise HTTPException(status_code=error.status_code, detail=error.to_dict()) from error


@router.get("/status", response_model=dict)
def consensus_status(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": _consensus(network).status()}


@router.get("/records", response_model=dict)
def list_pending_records(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": {"records": _consensus(network).list_records()}}


@router.post("/records", response_model=dict, status_code=201)
def submit_record(
    payload: dict = Body(...),
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": _consensus(network).submit_record(payload)}
    except ConsensusError as error:
        _raise(error)


@router.get("/proposals", response_model=dict)
def list_proposals(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    return {"success": True, "data": {"proposals": _consensus(network).list_proposals()}}


@router.post("/proposals", response_model=dict, status_code=201)
def create_proposal(
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": _consensus(network).create_proposal()}
    except ConsensusError as error:
        _raise(error)


@router.get("/proposals/{proposal_id}", response_model=dict)
def get_proposal(
    proposal_id: str,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": _consensus(network).get_proposal(proposal_id)}
    except ConsensusError as error:
        _raise(error)


@router.post("/proposals/{proposal_id}/abort", response_model=dict)
def abort_proposal(
    proposal_id: str,
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": _consensus(network).abort_proposal(proposal_id)}
    except ConsensusError as error:
        _raise(error)


@router.post("/proposals/receive", response_model=dict)
def receive_proposal(
    payload: dict = Body(...),
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": _consensus(network).receive_proposal(payload)}
    except ConsensusError as error:
        _raise(error)


@router.post("/commits/receive", response_model=dict)
def receive_commit(
    payload: dict = Body(...),
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": _consensus(network).receive_commit(payload)}
    except ConsensusError as error:
        _raise(error)


@router.post("/election/request-vote", response_model=dict)
def request_election_vote(
    payload: dict = Body(...),
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": _consensus(network).receive_vote_request(payload)}
    except ConsensusError as error:
        _raise(error)


@router.post("/election/heartbeat", response_model=dict)
def receive_election_heartbeat(
    payload: dict = Body(...),
    network: NetworkService = Depends(get_network_service),
    _: None = Depends(require_api_key),
):
    try:
        return {"success": True, "data": _consensus(network).receive_heartbeat(payload)}
    except ConsensusError as error:
        _raise(error)
