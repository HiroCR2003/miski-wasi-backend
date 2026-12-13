from ipaddress import ip_address
from time import monotonic

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pymongo import ReturnDocument

from app.core.admin_auth import require_role
from app.schemas.complaint import ComplaintIn, ComplaintReceiptOut, ComplaintResponseIn, ComplaintStatus
from app.services import complaint_service as service


router = APIRouter(prefix="/api", tags=["complaints"])
admin_router = APIRouter(prefix="/admin/complaints", dependencies=[Depends(require_role("admin"))])
RATE_WINDOW = 600
RATE_LIMIT = 8
MAX_TRACKED_IPS = 4096
PAGE_SIZE = 30
submission_counts: dict[str, int] = {}
reset_at = 0.0


def client_host(request: Request) -> str:
    forwarded = request.headers.getlist("x-forwarded-for")
    if forwarded:
        # Cloud Run's frontend appends the client IP after any caller-supplied entries.
        last_hop = forwarded[-1].rsplit(",", 1)[-1].strip()
        try:
            return str(ip_address(last_hop))
        except ValueError:
            pass
    return request.client.host if request.client else "unknown"


def limit_submission(request: Request):
    global reset_at
    now = monotonic()
    if now >= reset_at:
        submission_counts.clear()
        reset_at = now + RATE_WINDOW
    host = client_host(request)
    count = submission_counts.get(host, 0)
    if count >= RATE_LIMIT or (host not in submission_counts and len(submission_counts) >= MAX_TRACKED_IPS):
        raise HTTPException(429, "Espera unos minutos antes de volver a enviar.",
                            headers={"Retry-After": str(max(1, round(reset_at - now)))})
    submission_counts[host] = count + 1


@router.post("/complaints", response_model=ComplaintReceiptOut, status_code=201)
async def submit_complaint(payload: ComplaintIn, request: Request, response: Response):
    limit_submission(request)
    if payload.website:
        raise HTTPException(422, "No pudimos validar el envío del formulario.")
    response.headers["Cache-Control"] = "no-store"
    return await service.create_complaint(payload)


@admin_router.get("")
async def list_complaints(response: Response, status: ComplaintStatus | None = None, page: int = Query(1, ge=1)):
    response.headers["Cache-Control"] = "no-store"
    query = {"status": status} if status else {}
    projection = {"_id": 0, "number": 1, "createdAt": 1, "dueDate": 1, "kind": 1, "status": 1}
    cursor = service.complaints_collection().find(query, projection).sort([("createdAt", -1), ("_id", -1)])
    records = await cursor.skip((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1).to_list(length=PAGE_SIZE + 1)
    return {"items": records[:PAGE_SIZE], "hasMore": len(records) > PAGE_SIZE}


@admin_router.get("/{number}")
async def complaint_detail(number: str, response: Response):
    response.headers["Cache-Control"] = "no-store"
    record = await service.complaints_collection().find_one({"_id": number}, {"_id": 0})
    if record is None:
        raise HTTPException(404, "La hoja de reclamaciones no existe.")
    return record


@admin_router.patch("/{number}/response")
async def respond_to_complaint(number: str, payload: ComplaintResponseIn, response: Response):
    response.headers["Cache-Control"] = "no-store"
    collection = service.complaints_collection()
    changes = {
        "responseText": payload.responseText,
        "respondedAt": service.lima_now().isoformat(timespec="seconds"),
        "status": "respondido",
    }
    record = await collection.find_one_and_update(
        {"_id": number, "status": "pendiente"},
        {"$set": changes},
        projection={"_id": 0},
        return_document=ReturnDocument.AFTER,
    )
    if record is None:
        if await collection.find_one({"_id": number}, {"_id": 1}) is None:
            raise HTTPException(404, "La hoja de reclamaciones no existe.")
        raise HTTPException(409, "Ya se registró una respuesta para esta hoja.")

    sent = await service.send_complaint_response(record)
    await collection.update_one({"_id": number}, {"$set": {"responseEmailSent": sent}})
    return {**record, "responseEmailSent": sent}


router.include_router(admin_router)
