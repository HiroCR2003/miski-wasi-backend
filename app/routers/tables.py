from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import UUID4, BaseModel

from app.db.mongo import col_tables
from app.schemas.order import SubmitTableOrderIn
from app.services.pricing import PricingError
from app.services.table_order_rules import DuplicateTableOrder, TableOrderLimit
from app.services.table_orders import TableOrderService, get_catalog, public_menu
from app.services.table_sessions import table_session_service
from app.services.tables import QR_TOKEN_PATTERN, code_key

router = APIRouter(prefix="/api/tables", tags=["tables"])
NO_STORE = {"Cache-Control": "no-store"}
PUBLIC_TABLE_FIELDS = {"_id": 0, "code": 1, "zone": 1, "name": 1}
TABLE_FIELDS = {**PUBLIC_TABLE_FIELDS, "id": 1}
orders = TableOrderService()


class BillRequestIn(BaseModel):
    deviceId: UUID4


def public_table(doc):
    return {"code": doc["code"], "zone": doc["zone"], "name": doc.get("name")}


async def active_table_by_token(token):
    if QR_TOKEN_PATTERN.fullmatch(token):
        doc = await col_tables().find_one({"qrToken": token, "active": True}, TABLE_FIELDS)
        if doc is not None:
            return doc
    raise HTTPException(status_code=404, detail="Código QR no válido.", headers=NO_STORE)


async def target_table(scanned, target_code):
    if target_code is None:
        return scanned
    try:
        key = code_key(target_code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc), headers=NO_STORE) from exc
    table = await col_tables().find_one({"codeKey": key, "active": True}, TABLE_FIELDS)
    if table is None:
        raise HTTPException(status_code=422, detail="La mesa elegida no está disponible.", headers=NO_STORE)
    return table


@router.get("/by-token/{token}")
async def table_by_token(token: str, response: Response):
    doc = await active_table_by_token(token)
    response.headers.update(NO_STORE)
    return {"tableId": doc["id"], **public_table(doc)}


@router.get("/by-token/{token}/menu")
async def table_menu(token: str, response: Response):
    doc = await active_table_by_token(token)
    response.headers.update(NO_STORE)
    return {"table": {"tableId": doc["id"], **public_table(doc)}, **public_menu(*await get_catalog())}


@router.get("/public-list")
async def public_tables(response: Response):
    response.headers.update(NO_STORE)
    cursor = col_tables().find({"active": True}, PUBLIC_TABLE_FIELDS).sort(
        [("zone", 1), ("sortOrder", 1), ("code", 1)]
    )
    return [public_table(doc) async for doc in cursor]


@router.get("/by-token/{token}/session")
async def public_session(token: str, response: Response, deviceId: UUID4, targetTableCode: str | None = None):
    table = await target_table(await active_table_by_token(token), targetTableCode)
    status, visit = await table_session_service.public_status(table["id"], str(deviceId))
    response.headers.update(NO_STORE)
    if visit:
        response.headers["X-Table-Visit"] = visit
    return status


@router.post("/by-token/{token}/bill-request")
async def request_bill(token: str, body: BillRequestIn, response: Response, targetTableCode: str | None = None):
    table = await target_table(await active_table_by_token(token), targetTableCode)
    response.headers.update(NO_STORE)
    try:
        return await table_session_service.request_bill(table["id"], str(body.deviceId))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc), headers=NO_STORE) from exc


@router.post("/by-token/{token}/orders", status_code=201)
async def submit_table_order(token: str, body: SubmitTableOrderIn, request: Request, response: Response):
    scanned = await active_table_by_token(token)
    target = await target_table(scanned, body.targetTableCode)
    address = request.client.host if request.client else "unknown"
    response.headers.update(NO_STORE)
    try:
        return await orders.submit(body, scanned, target, address)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc), headers=NO_STORE) from exc
    except TableOrderLimit as exc:
        raise HTTPException(status_code=429, detail=str(exc), headers=NO_STORE) from exc
    except DuplicateTableOrder as exc:
        raise HTTPException(
            status_code=409, detail={"code": "duplicate", "message": str(exc)}, headers=NO_STORE
        ) from exc
    except PricingError as exc:
        raise HTTPException(status_code=422, detail=str(exc), headers=NO_STORE) from exc


@router.get("/orders/{order_id}")
async def get_table_order(order_id: str, response: Response, deviceId: str = ""):
    try:
        device_id = UUID(deviceId)
    except ValueError:
        device_id = None
    summary = await orders.get(order_id, device_id) if device_id else None
    if summary is None:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.", headers=NO_STORE)
    response.headers.update(NO_STORE)
    return summary
