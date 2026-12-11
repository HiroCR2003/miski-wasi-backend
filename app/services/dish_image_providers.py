import asyncio
import base64
import json
import logging
import re
import time
import uuid
from hashlib import sha256
from html import unescape
from http.client import HTTPException as HTTPTransportError
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from fastapi import HTTPException

from app.core.config import settings
from app.services.dish_image_fake import demo_png, demo_key
from app.services.dish_image_media import GENERATION_LIMIT, validate_image
from app.services.menu_ai_providers import ProviderUnavailable

logger = logging.getLogger(__name__)
GENERATION_TIMEOUT = 90
GENERATION_ERROR = "No pudimos generar la foto. Intenta de nuevo o elige otra forma de agregarla."
_provider_errors = (OSError, HTTPTransportError, ValueError, KeyError, TypeError, IndexError, AttributeError)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_bytes(url, headers, data, timeout, limit):
    request = Request(url, headers=headers, data=data)
    with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("Respuesta demasiado grande")
    return body


def _read_json(url, headers, data, timeout, limit):
    return json.loads(_read_bytes(url, headers, data, timeout, limit))


def _multipart(fields, references):
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for index, reference in enumerate(references):
        parts.append((
            f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; '
            f'filename="referencia-{index}.{reference.extension}"\r\nContent-Type: {reference.mime}\r\n\r\n'
        ).encode() + reference.data + b"\r\n")
    return b"".join(parts) + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


async def _generation_post(url, headers, payload, content_type="application/json"):
    data = json.dumps(payload).encode() if content_type == "application/json" else payload
    return await asyncio.to_thread(
        _read_json, url, {**headers, "Content-Type": content_type}, data,
        GENERATION_TIMEOUT, 3 * GENERATION_LIMIT,
    )


async def openai_generate(prompt, references, count):
    if not settings.OPENAI_API_KEY:
        raise ProviderUnavailable
    headers = {"Authorization": f"Bearer {settings.OPENAI_API_KEY}"}
    fields = {"model": settings.OPENAI_IMAGE_MODEL, "prompt": prompt, "n": count, "size": "1024x1024",
              "output_format": "jpeg", "output_compression": 85}
    if references:
        payload, content_type = _multipart(fields, references)
        response = await _generation_post("https://api.openai.com/v1/images/edits", headers, payload, content_type)
    else:
        response = await _generation_post("https://api.openai.com/v1/images/generations", headers, fields)
    return [entry["b64_json"] for entry in response["data"]]


async def gemini_generate(prompt, references, count):
    if not settings.GEMINI_API_KEY:
        raise ProviderUnavailable
    model = quote(settings.GEMINI_IMAGE_MODEL.removeprefix("models/"), safe="")
    parts = [{"text": prompt}, *({"inlineData": {
        "mimeType": reference.mime, "data": base64.b64encode(reference.data).decode("ascii"),
    }} for reference in references)]
    payload = {"contents": [{"parts": parts}], "generationConfig": {"responseModalities": ["IMAGE"]}}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"x-goog-api-key": settings.GEMINI_API_KEY}
    responses = await asyncio.gather(*(_generation_post(url, headers, payload) for _ in range(count)))
    return [next(
        (part["inlineData"]["data"] for part in response["candidates"][0]["content"]["parts"]
         if "inlineData" in part and not part.get("thought")), "",
    ) for response in responses]


def _generation_http_issue(provider, error):
    try:
        with error:
            body = json.loads(error.read(8192))
        details = body.get("error", {})
        reason = str(details.get("code", "")).lower()
        message = str(details.get("message", "")).lower()
    except (OSError, ValueError, AttributeError):
        reason = message = ""
    if reason in {"credit_balance_exhausted", "billing_hard_limit_reached", "insufficient_quota"}:
        return f"{provider} no tiene saldo o crédito disponible para imágenes."
    if error.code == 429 and ("quota" in message or "billing" in message):
        return f"{provider} no tiene cuota disponible para generar imágenes."
    if error.code == 429:
        return f"{provider} está limitando las solicitudes de imágenes. Intenta más tarde."
    if error.code in {401, 403}:
        return f"{provider} rechazó el acceso a la generación de imágenes. Revisa los permisos de la clave."
    if error.code == 404 or reason in {"model_not_found", "model_not_available"}:
        return f"El modelo de imágenes configurado en {provider} no está disponible."
    return f"{provider} no pudo completar la generación de la foto."


async def generate_images(dish_name, user_prompt, references, count, *, description="", serving_details=""):
    prompt = (
        f"Fotografía de carta de Miski Wasi, restaurante peruano: {dish_name}. "
        "Presenta una porción individual ya servida, con las guarniciones confirmadas ubicadas a un lado "
        "y el plato principal bien visible. Usa vajilla clara y sencilla, luz natural suave y una toma "
        "cercana de tres cuartos que muestre el plato sin recortar lo importante. Respeta la textura "
        "y el color propios de la preparación. Sin texto, marcas, manos ni escenas de cocina. "
        "Evita adornos, salsas o guarniciones que no estén indicados."
    )
    if description:
        prompt += (
            f" Descripción del plato: {description}. Respeta la preparación, los ingredientes"
            " y los acompañamientos indicados. Evita añadir ingredientes o guarniciones por tu cuenta."
        )
    if serving_details:
        prompt += (
            f" Emplatado confirmado por el restaurante: {serving_details}. "
            "Estos datos tienen prioridad sobre cualquier diferencia con la descripción o las fotografías."
        )
    if references:
        prompt += (
            " Usa las fotos adjuntas como referencia de encuadre, iluminación, escala y distribución del plato. "
            "No copies sus ingredientes, salsas ni acompañamientos a menos que estén indicados para este plato."
        )
    if user_prompt:
        prompt += f" Indicaciones del usuario: {user_prompt}"
    if settings.MENU_AI_FAKE:
        seed = prompt + "".join(sha256(ref.data).hexdigest() for ref in references)
        seed += uuid.uuid4().hex
        return "fake", [validate_image(await asyncio.to_thread(demo_png, demo_key(f"{seed}:{i}"))) for i in range(count)]

    deadline = time.monotonic() + GENERATION_TIMEOUT
    issues = []
    for name, label, generate in (("openai", "OpenAI", openai_generate), ("gemini", "Gemini", gemini_generate)):
        remaining = max(0, deadline - time.monotonic())
        try:
            # Reserve time for the fallback if the primary provider stalls.
            timeout = min(65, remaining) if name == "openai" and settings.GEMINI_API_KEY else remaining
            encoded = await asyncio.wait_for(generate(prompt, references, count), timeout=timeout)
            if len(encoded) != count:
                raise ValueError("Cantidad de fotos inesperada")
            return name, [validate_image(base64.b64decode(data, validate=True), GENERATION_LIMIT) for data in encoded]
        except ProviderUnavailable:
            continue
        except HTTPError as error:
            issues.append(_generation_http_issue(label, error))
            logger.warning("dish-images: generación %s devolvió HTTP %s", name, error.code)
        except (*_provider_errors, HTTPException) as error:
            logger.warning("dish-images: generación %s falló (%s)", name, type(error).__name__)
    raise ProviderUnavailable(" ".join(issues) or GENERATION_ERROR)
