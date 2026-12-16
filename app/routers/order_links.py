import asyncio
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import UUID4, BaseModel, Field, StringConstraints, model_validator

from app.core.admin_auth import require_role
from app.schemas.catalog import MenuTimePrice
from app.schemas.order import CustomerPhone, LinkedCustomerName, SubmitOrderIn, SubmitOrderOut
from app.services.catalog_service import CatalogService
from app.services.menu_rates import LIMA
from app.services.order_links import (
    OrderLinkUnavailable, load_order_link, new_order_link_id, order_link_catalog, order_links,
)
from app.services.order_service import OrderService
from app.services.pricing import PriceChanged, PricingError

router = APIRouter(prefix="/api", tags=["order-links"])
admin_only = Depends(require_role("admin"))
catalog = CatalogService()
orders = OrderService()

Clock = Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class PickupSchedule(BaseModel):
    mode: Literal["pickup"] = "pickup"


class CustomSchedule(BaseModel):
    mode: Literal["custom"]
    days: Annotated[set[Annotated[int, Field(ge=0, le=6)]], Field(min_length=1)]
    start: Clock
    end: Clock

    @model_validator(mode="after")
    def check_range(self):
        if self.start >= self.end:
            raise ValueError("La hora de cierre debe ser posterior a la de apertura.")
        return self


class PickupRate(BaseModel):
    mode: Literal["pickup"] = "pickup"


class CustomRate(MenuTimePrice):
    mode: Literal["custom"]


class LinkSettings(BaseModel):
    name: Name
    deliveryPoint: str = Field(default="", max_length=160)
    schedule: Annotated[PickupSchedule | CustomSchedule, Field(discriminator="mode")] = Field(default_factory=PickupSchedule)
    rate: Annotated[PickupRate | CustomRate, Field(discriminator="mode")] = Field(default_factory=PickupRate)


class LinkActive(BaseModel):
    active: bool = Field(strict=True)


class LinkCustomer(BaseModel):
    name: LinkedCustomerName
    phone: CustomerPhone


class LinkCheckout(BaseModel):
    requestId: UUID4
    expectedTotal: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class LinkOrderIn(SubmitOrderIn):
    customer: LinkCustomer
    checkout: LinkCheckout


async def link_or_404(link_id):
    try:
        return await load_order_link(link_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/admin/order-links", dependencies=[admin_only])
async def list_order_links():
    return [{"id": row.pop("_id"), **row} async for row in order_links().find().sort("name", 1)]


@router.post("/admin/order-links", dependencies=[admin_only], status_code=status.HTTP_201_CREATED)
async def create_order_link(body: LinkSettings):
    record = body.model_dump(mode="json")
    record["deliveryPoint"] = body.deliveryPoint.strip()
    link_id = new_order_link_id(body.name)
    await order_links().insert_one({"_id": link_id, "active": True, **record})
    return await link_or_404(link_id)


@router.put("/admin/order-links/{link_id}", dependencies=[admin_only])
async def update_order_link(link_id: str, body: LinkSettings):
    record = body.model_dump(mode="json")
    if "rate" not in body.model_fields_set:
        record.pop("rate")
    record["deliveryPoint"] = body.deliveryPoint.strip()
    await order_links().update_one({"_id": link_id}, {"$set": record})
    return await link_or_404(link_id)


@router.patch("/admin/order-links/{link_id}/active", dependencies=[admin_only])
async def set_order_link_active(link_id: str, body: LinkActive):
    await order_links().update_one({"_id": link_id}, {"$set": {"active": body.active}})
    return await link_or_404(link_id)


@router.get("/admin/order-links/{link_id}/orders", dependencies=[admin_only])
async def list_link_orders(
    link_id: str, day: date | None = None, status: Literal["created", "en_camino", "entregado", "cancelado"] | None = None,
    pcId: UUID4 | None = None, page: Annotated[int, Query(ge=1)] = 1,
):
    await link_or_404(link_id)
    query = {"orderLink.id": link_id}
    if day is not None:
        start = datetime.combine(day, datetime.min.time(), tzinfo=LIMA)
        query["createdAt"] = {"$gte": start.timestamp(), "$lt": (start + timedelta(days=1)).timestamp()}
    if status is not None:
        statuses = ["created", "preparando", None] if status == "created" else [status]
        query["status"] = {"$in": statuses}
    page_size = 25
    result = await orders.get_all_orders(pc_id=pcId, query=query, offset=(page - 1) * page_size, limit=page_size + 1)
    return {"orders": result[:page_size], "hasMore": len(result) > page_size}


@router.get("/order-links/{link_id}/catalog")
async def get_order_link_catalog(link_id: str, response: Response):
    link = await link_or_404(link_id)
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(LIMA)
    items, extras = await asyncio.gather(catalog.get_items(at=now.timestamp()), catalog.get_extras())
    return await order_link_catalog(catalog, link, now, items, extras)


@router.post("/order-links/{link_id}/orders", response_model=SubmitOrderOut)
async def submit_link_order(link_id: str, body: LinkOrderIn):
    payload = body.model_dump()
    payload["customer"] = {"firstName": body.customer.name, "lastName": "", "email": "",
                           "phone": body.customer.phone}
    payload["checkout"] = {"deliveryMethod": "pickup", "expectedTotal": body.checkout.expectedTotal}
    try:
        return await orders.create_order(payload, link_id=link_id, request_id=body.checkout.requestId)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except OrderLinkUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    except PriceChanged as exc:
        raise HTTPException(409, detail={
            "code": "price_changed", "total": exc.total, "subtotal": exc.subtotal, "message": str(exc),
        }) from exc
    except PricingError as exc:
        raise HTTPException(422, str(exc)) from exc
