import asyncio
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from html import escape

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.config import PRIVACY_POLICY_VERSION, settings
from app.db.mongo import get_db
from app.schemas.complaint import ComplaintIn
from app.services.email_service import EmailService
from app.services.menu_rates import LIMA


logger = logging.getLogger(__name__)
email_service = EmailService()


def lima_now():
    return datetime.now(LIMA)


def add_business_days(start: date, days: int) -> date:
    current = start
    while days > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            days -= 1
    return current


def provider_details():
    return {
        "businessName": settings.LEGAL_BUSINESS_NAME,
        "tradeName": settings.LEGAL_TRADE_NAME,
        "ruc": settings.LEGAL_RUC,
        "address": settings.LEGAL_ADDRESS,
        "email": settings.LEGAL_CONTACT_EMAIL,
        "phone": settings.LEGAL_PHONE,
    }


def complaints_collection():
    return get_db()["complaints"]


async def next_number(year: int) -> str:
    counters = get_db()["complaint_counters"]
    key = {"_id": str(year)}
    increment = {"$inc": {"sequence": 1}}
    try:
        counter = await counters.find_one_and_update(
            key, increment, upsert=True, return_document=ReturnDocument.AFTER
        )
    except DuplicateKeyError:
        # Concurrent requests can race to create the first counter of the year.
        counter = await counters.find_one_and_update(key, increment, return_document=ReturnDocument.AFTER)
    return f"LR-{year}-{counter['sequence']:06d}"


def email_rows(rows) -> str:
    fields = []
    for label, value in rows:
        content = escape(str(value)).replace("\n", "<br>")
        fields.append(f"<dt><strong>{escape(label)}</strong></dt><dd>{content}</dd>")
    return "".join(fields)


def receipt_html(record: dict) -> str:
    provider = record["provider"]
    amount = record["claimedAmount"]
    registered_at = datetime.fromisoformat(record["createdAt"]).strftime("%d/%m/%Y %H:%M:%S")
    due_date = date.fromisoformat(record["dueDate"]).strftime("%d/%m/%Y")
    rows = [
        ("Número de hoja", record["number"]),
        ("Fecha y hora (Lima)", registered_at),
        ("Fecha límite de respuesta", due_date),
        ("Razón social", provider["businessName"]),
        ("Nombre comercial", provider["tradeName"]),
        ("RUC", provider["ruc"]),
        ("Domicilio del proveedor", provider["address"]),
        ("Correo del proveedor", provider["email"]),
        ("Teléfono o WhatsApp del proveedor", provider["phone"]),
        ("Consumidor", f"{record['firstName']} {record['lastName']}"),
        ("Documento", f"{record['documentType']} {record['documentNumber']}"),
        ("Domicilio del consumidor", record["address"]),
        ("Teléfono", record["phone"]),
        ("Correo", record["email"]),
        ("Menor de edad", "Sí" if record["isMinor"] else "No"),
        ("Padre, madre o apoderado", record["guardianName"] or "No aplica"),
        ("Bien contratado", record["goodType"].capitalize()),
        ("Descripción del bien", record["goodDescription"]),
        ("Monto reclamado", f"S/ {Decimal(amount):.2f}" if amount is not None else "Sin indicar"),
        ("Número de pedido", record["orderNumber"] or "Sin indicar"),
        ("Tipo de solicitud", record["kind"].capitalize()),
        ("Detalle", record["details"]),
        ("Pedido del consumidor", record["consumerRequest"]),
        ("Política de privacidad aceptada", record["privacyPolicyVersion"]),
    ]
    return f"<h1>Hoja de Reclamaciones</h1><dl>{email_rows(rows)}</dl>"


async def send_notice(number: str, purpose: str, to: str, subject: str, body: str) -> bool:
    try:
        sent = await asyncio.to_thread(email_service.send_email_sync, to, subject, body)
    except Exception as exc:
        logger.error("Error de correo de %s para %s (%s)", purpose, number, type(exc).__name__)
        return False
    if not sent:
        logger.error("No se envió el correo de %s para %s", purpose, number)
    return bool(sent)


async def create_complaint(payload: ComplaintIn) -> dict:
    now = lima_now()
    number = await next_number(now.year)
    record = {
        **payload.model_dump(mode="json", exclude={"website"}),
        "_id": number,
        "number": number,
        "createdAt": now.isoformat(timespec="seconds"),
        "dueDate": add_business_days(now.date(), 15).isoformat(),
        "status": "pendiente",
        "privacyPolicyVersion": PRIVACY_POLICY_VERSION,
        "provider": provider_details(),
    }
    await complaints_collection().insert_one(record)

    trade_name = record["provider"]["tradeName"]
    notify_email = settings.COMPLAINTS_NOTIFY_EMAIL.strip() or settings.ADMIN_NOTIFY_EMAIL
    email_sent, _ = await asyncio.gather(
        send_notice(number, "constancia", record["email"], f"Hoja de Reclamaciones {number} | {trade_name}", receipt_html(record)),
        send_notice(number, "aviso al restaurante", notify_email, f"Nueva hoja {number} | {trade_name}",
                    f"<p>Se registró una solicitud en el Libro de Reclamaciones. "
                    f"Abre la sección Reclamos del panel para ver la hoja {number}.</p>"),
    )
    return {**record, "emailSent": email_sent}


async def send_complaint_response(record: dict) -> bool:
    number = record["number"]
    provider = record["provider"]
    fields = [
        ("Hoja de Reclamaciones", number),
        ("Razón social", provider["businessName"]),
        ("RUC", provider["ruc"]),
        ("Fecha de respuesta (Lima)", datetime.fromisoformat(record["respondedAt"]).strftime("%d/%m/%Y %H:%M:%S")),
        ("Respuesta y acciones del proveedor", record["responseText"]),
    ]
    return await send_notice(
        number, "respuesta", record["email"], f"Respuesta a {number} | {provider['tradeName']}",
        f"<h1>Respuesta del proveedor</h1><dl>{email_rows(fields)}</dl>",
    )
