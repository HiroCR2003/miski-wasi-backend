import re
from email.message import Message
from email.parser import BytesHeaderParser

from fastapi import HTTPException, Request
from starlette.requests import ClientDisconnect

from app.services.menu_ai_media import MIB, MenuMedia, detect_media

UPLOAD_LIMIT = 2 * MIB
GENERATION_LIMIT = 5 * MIB
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
FORM_ERROR = "Envía los datos de la foto como formulario."


def validate_image(data: bytes, limit=UPLOAD_LIMIT) -> MenuMedia:
    if len(data) > limit:
        raise HTTPException(413, f"La imagen supera el límite de {limit // MIB} MB.")
    try:
        detected = detect_media(data)
    except (ValueError, IndexError):
        detected = None
    if not detected or detected[0] not in IMAGE_TYPES:
        raise HTTPException(415, "La foto debe ser una imagen JPG, PNG o WEBP válida.")
    mime, extension, _ = detected
    if mime == "image/webp" and not _has_webp_frame(data):
        raise HTTPException(415, "El archivo WEBP está incompleto.")
    return MenuMedia(data, mime, extension)


def _has_webp_frame(data):
    offset, has_frame = 12, False
    while offset + 8 <= len(data):
        kind = data[offset:offset + 4]
        size = int.from_bytes(data[offset + 4:offset + 8], "little")
        start = offset + 8
        offset = start + size + size % 2
        if offset > len(data):
            return False
        has_frame |= (
            (kind == b"VP8 " and size > 10 and data[start + 3:start + 6] == b"\x9d\x01\x2a")
            or (kind == b"VP8L" and size > 5 and data[start] == 0x2F)
            or (kind == b"ANMF" and size > 24 and data[start + 16:start + 20] in {b"VP8 ", b"VP8L", b"ALPH"})
        )
    return has_frame and offset == len(data)


async def image_form(request: Request, maximum_files: int):
    """Parse the bounded multipart envelope in memory, including file contents."""
    content = Message()
    content["content-type"] = request.headers.get("content-type", "")
    boundary = content.get_boundary()
    if content.get_content_type() != "multipart/form-data" or not boundary or not re.fullmatch(
        r"[ -~]{1,70}", boundary,
    ):
        raise HTTPException(400, FORM_ERROR)

    limit = maximum_files * UPLOAD_LIMIT + 32 * 1024
    length = request.headers.get("content-length", "")
    if length.isdecimal() and int(length) > limit:
        raise HTTPException(413, "Las fotos superan el límite de carga.")
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise HTTPException(413, "Las fotos superan el límite de carga.")
            body.extend(chunk)
    except ClientDisconnect:
        raise HTTPException(400, "Se canceló la carga de las fotos.") from None

    marker = b"--" + boundary.encode("ascii")
    if not body.startswith(marker + b"\r\n"):
        raise HTTPException(400, FORM_ERROR)
    parts = re.split(rb"\r\n" + re.escape(marker) + rb"(?=\r\n|--(?:\r\n)?\Z)", body, maxsplit=8)
    if parts[-1] not in (b"--", b"--\r\n"):
        raise HTTPException(400, FORM_ERROR)
    parts[0] = parts[0][len(marker):]
    fields, files = {}, []
    for part in parts[:-1]:
        end = part.find(b"\r\n\r\n", 2, 8192)
        if end < 0 or not part.startswith(b"\r\n"):
            raise HTTPException(400, FORM_ERROR)
        headers = BytesHeaderParser().parsebytes(part[2:end])
        name = headers.get_param("name", header="content-disposition")
        if not name or headers.get_content_disposition() != "form-data" or "Content-Transfer-Encoding" in headers:
            raise HTTPException(400, FORM_ERROR)
        data = part[end + 4:]
        if headers.get_filename():
            if len(files) >= maximum_files:
                raise HTTPException(400, f"Puedes adjuntar hasta {maximum_files} fotos.")
            files.append((name, validate_image(data)))
        else:
            if name in fields or len(data) > 8192:
                raise HTTPException(400, FORM_ERROR)
            try:
                fields[name] = data.decode("utf-8").strip()
            except UnicodeError:
                raise HTTPException(400, FORM_ERROR) from None
    return fields, files
