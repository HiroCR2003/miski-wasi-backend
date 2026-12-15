from contextlib import contextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import UUID4, BaseModel, Field, StringConstraints

from app.core.admin_auth import ORDER_ROLES, require_role, staff_actor
from app.schemas.order import StaffTableOrderIn
from app.services.pricing import PricingError
from app.services.table_order_rules import TableOrderLimit
from app.services.table_orders import TableOrderService, qr_catalog
from app.services.table_session_rules import InvalidTableOrderTransition
from app.services.table_sessions import table_session_service as tables

router = APIRouter(prefix="/api/staff/tables", tags=["staff-tables"])
staff_only = Depends(require_role(*ORDER_ROLES))
admin_only = Depends(require_role("admin"))
orders = TableOrderService()
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ChargeIn(BaseModel):
    paymentNote: str | None = Field(default=None, max_length=200)
    expectedTotal: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class CloseIn(BaseModel):
    reason: Reason


class ReleaseTableIn(BaseModel):
    sessionId: str | None
    orderIds: list[str]


class BulkReleaseTableIn(ReleaseTableIn):
    tableId: str


class BulkReleaseIn(BaseModel):
    tables: list[BulkReleaseTableIn] = Field(min_length=1)


class DeviceIn(BaseModel):
    status: Literal["approved", "blocked"]


class OrderActionIn(BaseModel):
    action: Literal["accept", "reject", "reject_block", "serve", "void"]
    reason: str | None = Field(default=None, max_length=200)


@contextmanager
def table_errors():
    try:
        yield
    except InvalidTableOrderTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (PricingError, TableOrderLimit) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("", dependencies=[staff_only])
async def table_plan():
    return await tables.list()


@router.get("/assigned-zones")
async def assigned_zones(session: dict = staff_only):
    return session.get("assignedZones", [])


@router.get("/{table_id}", dependencies=[staff_only])
async def table_detail(table_id: str):
    with table_errors():
        return await tables.detail(await tables.active_table(table_id))


@router.get("/{table_id}/menu", dependencies=[staff_only])
async def staff_table_menu(table_id: str, response: Response):
    with table_errors():
        table = await tables.active_table(table_id)
        response.headers["Cache-Control"] = "no-store"
        return {"table": table, **await qr_catalog()}


@router.post("/{table_id}/open", status_code=201)
async def open_table(table_id: str, session: dict = staff_only):
    with table_errors():
        await tables.active_table(table_id)
        return await tables.open(table_id, staff_actor(session))


@router.post("/{table_id}/cobrar-y-cerrar")
async def charge_table(table_id: str, body: ChargeIn | None = None, session: dict = staff_only):
    with table_errors():
        await tables.active_table(table_id)
        note = ((body.paymentNote or "").strip() or None) if body else None
        return await tables.close(
            table_id, staff_actor(session), paid=True, payment_note=note,
            expected_total=body.expectedTotal if body else None,
        )


@router.post("/liberar-todas")
async def release_all_tables(body: BulkReleaseIn, session: dict = staff_only):
    actor = staff_actor(session)
    released, skipped = [], []
    for entry in body.tables:
        try:
            await tables.active_table(entry.tableId)
            await tables.release(entry.tableId, actor, session_id=entry.sessionId, order_ids=entry.orderIds)
        except (LookupError, InvalidTableOrderTransition) as exc:
            skipped.append({"tableId": entry.tableId, "reason": str(exc)})
        else:
            released.append(entry.tableId)
    return {"released": released, "skipped": skipped}


@router.post("/{table_id}/liberar")
async def release_table(table_id: str, body: ReleaseTableIn, session: dict = staff_only):
    with table_errors():
        await tables.active_table(table_id)
        return await tables.release(table_id, staff_actor(session), session_id=body.sessionId, order_ids=body.orderIds)


@router.post("/{table_id}/cerrar-sin-cobrar")
async def close_table(table_id: str, body: CloseIn, session: dict = admin_only):
    with table_errors():
        await tables.active_table(table_id)
        return await tables.close(table_id, staff_actor(session), paid=False, reason=body.reason)


@router.patch("/{table_id}/devices/{device_id}")
async def update_device(table_id: str, device_id: UUID4, body: DeviceIn, session: dict = staff_only):
    with table_errors():
        await tables.active_table(table_id)
        return await tables.change_device(table_id, str(device_id), body.status, staff_actor(session))


@router.patch("/{table_id}/orders/{order_id}")
async def update_order(table_id: str, order_id: str, body: OrderActionIn, session: dict = staff_only):
    with table_errors():
        await tables.active_table(table_id)
        return await tables.change_order(table_id, order_id, body.action, staff_actor(session), body.reason)


@router.post("/{table_id}/orders", status_code=201)
async def take_order(table_id: str, body: StaffTableOrderIn, session: dict = staff_only):
    with table_errors():
        table = await tables.active_table(table_id)
        return await orders.take(body, table, staff_actor(session))
