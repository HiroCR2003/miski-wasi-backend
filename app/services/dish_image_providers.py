import asyncio
import base64
import json
import logging
import time
import uuid
from hashlib import sha256
from http.client import HTTPException as HTTPTransportError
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


def _read_json(url, headers, data, timeout, limit):
    request = Request(url, headers=headers, data=data)
    with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("Respuesta demasiado grande")
    return json.loads(body)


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


async def generate_images(dish_name, user_prompt, references, count):
    prompt = (
        f"Fotografía realista de comida peruana casera: {dish_name}. "
        "Plato servido en un restaurante sencillo, luz natural, sin texto, logos ni manos."
    )
    if user_prompt:
        prompt += f" Indicaciones del usuario: {user_prompt}"
    if settings.MENU_AI_FAKE:
        seed = prompt + "".join(sha256(ref.data).hexdigest() for ref in references)
        seed += uuid.uuid4().hex
        return "fake", [validate_image(await asyncio.to_thread(demo_png, demo_key(f"{seed}:{i}"))) for i in range(count)]

    deadline = time.monotonic() + GENERATION_TIMEOUT
    for name, generate in (("openai", openai_generate), ("gemini", gemini_generate)):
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
        except (*_provider_errors, HTTPException) as error:
            logger.warning("dish-images: generación %s falló (%s)", name, type(error).__name__)
    raise ProviderUnavailable(GENERATION_ERROR)
