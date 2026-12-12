import asyncio
import json
import logging
from base64 import urlsafe_b64decode
from urllib.parse import urlsplit

from app.core.config import settings
from app.db.mongo import col_staff, get_db

log = logging.getLogger(__name__)


def subscriptions():
    return get_db()["staff_push_subscriptions"]


def configured():
    return bool(settings.WEB_PUSH_PUBLIC_KEY and settings.WEB_PUSH_PRIVATE_KEY and settings.WEB_PUSH_SUBJECT)


def valid_endpoint(endpoint):
    if not endpoint.isascii() or any(ord(char) <= 32 for char in endpoint) or "\\" in endpoint:
        return False
    url = urlsplit(endpoint)
    host = url.hostname or ""
    provider = host in {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"}
    provider = provider or host.endswith((".push.apple.com", ".notify.windows.com"))
    return (
        provider and url.scheme == "https" and url.netloc.lower() in (host, f"{host}:443")
        and len(url.path) > 1 and not url.fragment
    )


def valid_key(encoded, length):
    decoded = urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    return len(decoded) == length and (length != 65 or decoded[0] == 4)


def table_notice(order, body):
    return {
        "title": f"Mesa {order['tableCode']}",
        "body": body,
        "tag": f"order-{order['orderId']}",
        "tableId": order["tableId"],
    }


def order_notice(order):
    if not order or not order.get("deviceId") or order.get("status") not in {"confirmado", "por_confirmar"}:
        return None
    body = "Nuevo pedido por confirmar" if order["status"] == "por_confirmar" else "Nuevo pedido en cocina"
    return table_notice(order, body)


def send(subscription, notice):
    from pywebpush import WebPushException, webpush
    from requests import Session

    class PushSession(Session):
        def request(self, method, url, **kwargs):
            kwargs["allow_redirects"] = False
            return super().request(method, url, **kwargs)

    with PushSession() as session:
        try:
            result = webpush(
                subscription_info=subscription, data=json.dumps(notice),
                vapid_private_key=settings.WEB_PUSH_PRIVATE_KEY,
                vapid_claims={"sub": settings.WEB_PUSH_SUBJECT},
                ttl=300, timeout=8, requests_session=session,
            )
        except WebPushException as error:
            if error.response is not None and error.response.status_code in (404, 410):
                return False
            raise
        return 200 <= result.status_code < 300


async def deliver(row, notice):
    # Match the original endpoint and owner so an expired delivery cannot remove a new subscription.
    match = {"_id": row["_id"], "staffId": row["staffId"], "subscription.endpoint": row["subscription"]["endpoint"]}
    try:
        if await asyncio.to_thread(send, row["subscription"], notice):
            return True
        await subscriptions().delete_one(match)
    except Exception as error:
        log.warning("No se pudo enviar el aviso push (%s).", type(error).__name__)
    return False


async def notify_staff(notice):
    if not notice or not configured():
        return
    try:
        staff = await col_staff().find(
            {"active": True, "role": "mozo"}, {"_id": 0, "id": 1, "authVersion": 1},
        ).to_list(None)
        versions = {person["id"]: person.get("authVersion") for person in staff}
        sent = set()
        batch = []
        async for row in subscriptions().find({"staffId": {"$in": list(versions)}}):
            endpoint = row["subscription"]["endpoint"]
            if row.get("authVersion") != versions[row["staffId"]] or endpoint in sent:
                continue
            sent.add(endpoint)
            batch.append(deliver(row, notice))
            if len(batch) == 5:
                await asyncio.gather(*batch)
                batch.clear()
        if batch:
            await asyncio.gather(*batch)
    except Exception as error:
        log.warning("No se pudieron preparar los avisos push (%s).", type(error).__name__)
