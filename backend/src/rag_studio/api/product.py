"""/api/v1/projects/{pid}/contract(제품 계약) · /api/v1/capabilities(기술·모델 목록)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..application import capabilities, model_library
from ..application import product_contracts as svc
from ..domain.product_contract import ProductContractInput
from ..storage.files import LocalFileStore
from .deps import db_session

router = APIRouter(prefix="/api/v1", tags=["product"])
DB = Annotated[Session, Depends(db_session, scope="function")]


@router.get("/projects/{pid}/contract")
def get_contract(pid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.get(s, pid)}


@router.post("/projects/{pid}/contract", status_code=201)
def save_contract(pid: str, body: ProductContractInput, s: DB) -> dict[str, Any]:
    return {"data": svc.save(s, pid, body)}


@router.get("/projects/{pid}/contract/versions")
def contract_versions(pid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.versions(s, pid)}


@router.get("/projects/{pid}/contract/versions/{cid}")
def contract_version(pid: str, cid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.get_version(s, pid, cid)}


@router.get("/capabilities")
def list_capabilities(s: DB, request: Request) -> dict[str, Any]:
    files = request.app.state.files
    root = files.root / "models" if isinstance(files, LocalFileStore) else model_library.bundled_root()
    return {"data": capabilities.listing(s, root)}
