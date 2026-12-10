from dataclasses import dataclass
from email.message import Message
from email.parser import BytesHeaderParser
from zlib import crc32

from fastapi import HTTPException, Request
from starlette.requests import ClientDisconnect

MIB = 1024 * 1024
MAX_IMAGE = 8 * MIB
MAX_AUDIO = 10 * MIB
MAX_REQUEST = MAX_AUDIO + 16 * 1024
MAX_SECONDS = 183  # Tolerancia para el último bloque de los grabadores del navegador.
UPLOAD_ERROR = "Envía una sola foto o grabación en el campo «file»."
FORMAT_ERROR = "Formato no válido. Usa JPG, PNG, WEBP o HEIC, o un audio WEBM, OGG, MP4, M4A, MP3 o WAV."


@dataclass(frozen=True)
class MenuMedia:
    data: bytes
    mime: str
    extension: str

    @property
    def is_audio(self):
        return self.mime.startswith("audio/")


def _uint(data, start, width, order="big"):
    return int.from_bytes(data[start:start + width], order)


def _valid_jpeg(data):
    if not data.startswith(b"\xff\xd8\xff") or not data.endswith(b"\xff\xd9"):
        return False
    offset, has_frame = 2, False
    while offset + 4 <= len(data) and data[offset] == 0xFF:
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        marker = data[offset]
        length = _uint(data, offset + 1, 2)
        if length < 2 or offset + 1 + length > len(data) - 2:
            return False
        if marker == 0xDA:  # Start of Scan
            return has_frame and length >= 6 and offset + 1 + length < len(data) - 2
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            has_frame = length >= 8 and _uint(data, offset + 4, 2) > 0 and _uint(data, offset + 6, 2) > 0
        offset += length + 1
    return False


def _valid_png(data):
    if not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        return False
    if not _uint(data, 16, 4) or not _uint(data, 20, 4):
        return False
    offset, has_image = 8, False
    view = memoryview(data)
    while offset + 12 <= len(data):
        length = _uint(data, offset, 4)
        kind, crc_offset = data[offset + 4:offset + 8], offset + 8 + length
        if crc_offset + 4 > len(data) or crc32(view[offset + 4:crc_offset]) != _uint(data, crc_offset, 4):
            return False
        offset = crc_offset + 4
        if kind == b"IDAT" and length > 0:
            has_image = True
        if kind == b"IEND":
            return has_image and length == 0 and offset == len(data)
    return False


def _mp4_boxes(data, start, end):
    for _ in range(4096):
        if start + 8 > end:
            return
        size, kind = _uint(data, start, 4), data[start + 4:start + 8]
        header = 16 if size == 1 else 8
        size = _uint(data, start + 8, 8) if size == 1 else size or end - start
        if size < header or start + size > end:
            return
        yield kind, start + header, start + size
        start += size
    if start < end:
        raise ValueError("Contenedor ISO demasiado complejo")


def _fragment_end(data, boxes, track_id, default_duration):
    ticks = 0
    for kind, start, end in boxes:
        if kind != b"moof":
            continue
        for kind, left, right in _mp4_boxes(data, start, end):
            if kind != b"traf":
                continue
            fields = list(_mp4_boxes(data, left, right))
            header = next((a for field, a, b in fields if field == b"tfhd" and b - a >= 8), None)
            if header is None or _uint(data, header + 4, 4) != track_id:
                continue
            flags = _uint(data, header + 1, 3)
            duration_offset = header + 8 + (8 if flags & 1 else 0) + (4 if flags & 2 else 0)
            sample_duration = _uint(data, duration_offset, 4) if flags & 8 else default_duration
            for field, a, b in fields:
                if field == b"tfdt" and b - a >= 8:
                    ticks = _uint(data, a + 4, 8 if data[a] == 1 else 4)
                if field != b"trun" or b - a < 8:
                    continue
                flags = _uint(data, a + 1, 3)
                count = _uint(data, a + 4, 4)
                entry = a + 8 + (4 if flags & 1 else 0) + (4 if flags & 4 else 0)
                if flags & 0x100:
                    width = 4 * (flags & 0xF00).bit_count()
                    if entry + width * count <= b:
                        ticks += sum(_uint(data, entry + index * width, 4) for index in range(count))
                else:
                    ticks += count * sample_duration
    return ticks


def _iso_media(data):
    boxes = list(_mp4_boxes(data, 0, len(data)))
    if not boxes or boxes[0][0] != b"ftyp":
        return None
    _, start, end = boxes[0]
    brands = {data[pos:pos + 4] for pos in range(start, end, 4)}
    if any(box[0] == b"meta" for box in boxes) and not brands & {b"avif", b"avis"}:
        if brands & {b"heic", b"heix", b"hevc", b"hevx"}:
            return "image/heic", "heic", 0
        if brands & {b"mif1", b"msf1"}:
            return "image/heif", "heif", 0
    if not any(box[0] == b"mdat" and box[2] > box[1] for box in boxes):
        return None
    for kind, start, end in boxes:
        if kind != b"moov":
            continue
        movie = list(_mp4_boxes(data, start, end))
        defaults = {
            _uint(data, a + 4, 4): _uint(data, a + 12, 4)
            for field, left, right in movie if field == b"mvex"
            for kind, a, b in _mp4_boxes(data, left, right) if kind == b"trex" and b - a >= 24
        }
        durations = []
        for kind, track_start, track_end in movie:
            if kind != b"trak":
                continue
            track = {kind: (a, b) for kind, a, b in _mp4_boxes(data, track_start, track_end)}
            if b"mdia" not in track or b"tkhd" not in track:
                continue
            track_header = track[b"tkhd"][0]
            track_id = _uint(data, track_header + (20 if data[track_header:track_header + 1] == b"\x01" else 12), 4)
            fields = {kind: (a, b) for kind, a, b in _mp4_boxes(data, *track[b"mdia"])}
            handler = fields.get(b"hdlr", (0, 0))[0]
            if data[handler + 8:handler + 12] != b"soun" or b"mdhd" not in fields:
                continue
            header, stop = fields[b"mdhd"]
            time_start, width = (header + 20, 8) if data[header:header + 1] == b"\x01" else (header + 12, 4)
            scale = _uint(data, time_start, 4)
            if scale and time_start + 4 + width <= stop:
                ticks = _uint(data, time_start + 4, width)
                if ticks in (0, (1 << (width * 8)) - 1):
                    ticks = _fragment_end(data, boxes, track_id, defaults.get(track_id, 0))
                if ticks:
                    durations.append(ticks / scale)
        if durations:
            return "audio/mp4", "m4a" if b"M4A " in brands else "mp4", max(durations)
    return None


def _wav_duration(data):
    end = _uint(data, 4, 4, "little") + 8
    offset, bytes_per_second, audio_bytes = 12, 0, 0
    if end > len(data):
        return None
    while offset + 8 <= end:
        kind, length = data[offset:offset + 4], _uint(data, offset + 4, 4, "little")
        offset += 8
        if offset + length > end:
            return None
        if kind == b"fmt " and length >= 16:
            bytes_per_second = _uint(data, offset + 8, 4, "little")
        if kind == b"data":
            audio_bytes += length
        offset += length + length % 2
    return audio_bytes / bytes_per_second if audio_bytes and bytes_per_second else None


def _ogg_duration(data):
    offset, rates, samples = 0, {}, {}
    while offset + 27 <= len(data) and data[offset:offset + 5] == b"OggS\x00":
        segments = data[offset + 26]
        body = offset + 27 + segments
        end = body + sum(data[offset + 27:body])
        if end > len(data):
            return None
        serial = _uint(data, offset + 14, 4, "little")
        if data[offset + 5] & 2:
            if data[body:body + 8] == b"OpusHead":
                rates[serial] = 48000
            elif data[body:body + 7] == b"\x01vorbis":
                rates[serial] = _uint(data, body + 12, 4, "little")
        position = _uint(data, offset + 6, 8, "little")
        if position != 2**64 - 1:
            samples[serial] = position
        offset = end
    if offset != len(data) or not rates or not all(rates.values()) or not any(samples.values()):
        return None
    return sum(samples.get(serial, 0) / rate for serial, rate in rates.items())


def _mp3_duration(data):
    offset, seconds = 0, 0.0
    if data.startswith(b"ID3") and len(data) >= 10:
        offset = 10
        for value in data[6:10]:
            if value & 128:
                return None
            offset = ((offset - 10) << 7) + value + 10
        if data[5] & 16:
            offset += 10
    frames = 0
    while offset + 4 <= len(data):
        header = _uint(data, offset, 4)
        version, layer = (header >> 19) & 3, (header >> 17) & 3
        bitrate, sample = (header >> 12) & 15, (header >> 10) & 3
        if header >> 21 != 0x7FF or version == 1 or layer != 1 or not 1 <= bitrate <= 14 or sample == 3:
            break
        rates = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320) if version == 3 else (
            8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160
        )
        hz = (44100, 48000, 32000)[sample] // {3: 1, 2: 2, 0: 4}[version]
        samples = 1152 if version == 3 else 576
        offset += (samples // 8) * rates[bitrate - 1] * 1000 // hz + ((header >> 9) & 1)
        if offset > len(data):
            return None
        seconds += samples / hz
        frames += 1
    return seconds if frames >= 2 else None


def _ebml_int(data, start, end, keep_marker=False):
    first = data[start] if start < end else 0
    length = 9 - first.bit_length()
    if length > 8 or start + length > end:
        raise ValueError("EBML inválido")
    number = _uint(data, start, length)
    if not keep_marker:
        number ^= 1 << (7 * length)
        if number == (1 << (7 * length)) - 1:
            number = None
    return number, start + length


def _ebml_elements(data, start, end):
    while start < end:
        kind, start = _ebml_int(data, start, end, keep_marker=True)
        length, start = _ebml_int(data, start, end)
        stop = end if length is None else start + length
        if stop > end:
            raise ValueError("EBML incompleto")
        yield kind, start, stop
        start = stop


def _webm_duration(data):
    scale, timestamp, duration, is_audio, has_blocks = 1_000_000, 0, 0, False, False
    for element, start, end in _ebml_elements(data, 0, len(data)):
        if element == 0x1A45DFA3:
            if not any(kind == 0x4282 and data[a:b] == b"webm" for kind, a, b in _ebml_elements(data, start, end)):
                return None
        if element != 0x18538067:
            continue
        for kind, left, right in _ebml_elements(data, start, end):
            if kind == 0x1549A966:  # Info
                for field, a, b in _ebml_elements(data, left, right):
                    if field == 0x2AD7B1 and b - a <= 8:
                        scale = _uint(data, a, b - a)
            if kind == 0x1654AE6B:  # Tracks
                for track, a, b in _ebml_elements(data, left, right):
                    if track == 0xAE and any(
                        field == 0x83 and data[x:y] == b"\x02" for field, x, y in _ebml_elements(data, a, b)
                    ):
                        is_audio = True
            if kind == 0x1F43B675:  # Cluster
                cluster_time = 0
                for field, a, b in _ebml_elements(data, left, right):
                    if field == 0xE7 and b - a <= 8:
                        cluster_time = _uint(data, a, b - a)
                    blocks = [(field, a, b)]
                    if field == 0xA0:  # BlockGroup
                        blocks = _ebml_elements(data, a, b)
                    for block, x, y in blocks:
                        if block in (0xA1, 0xA3):
                            _, time_offset = _ebml_int(data, x, y)
                            if time_offset + 3 <= y:
                                has_blocks = True
                                relative = int.from_bytes(data[time_offset:time_offset + 2], "big", signed=True)
                                timestamp = max(timestamp, cluster_time + relative)
                duration = max(duration, timestamp * scale / 1_000_000_000)
    return duration if is_audio and has_blocks else None


def detect_media(data: bytes):
    if _valid_jpeg(data):
        return "image/jpeg", "jpg", 0
    if _valid_png(data):
        return "image/png", "png", 0
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP" and data[12:16] in (b"VP8 ", b"VP8L", b"VP8X"):
        if _uint(data, 4, 4, "little") + 8 == len(data):
            return "image/webp", "webp", 0
    if data[4:8] == b"ftyp":
        return _iso_media(data)

    formats = (
        (b"RIFF", "audio/wav", "wav", _wav_duration),
        (b"OggS", "audio/ogg", "ogg", _ogg_duration),
        (b"\x1aE\xdf\xa3", "audio/webm", "webm", _webm_duration),
        (b"", "audio/mpeg", "mp3", _mp3_duration),
    )
    for magic, mime, extension, duration_for in formats:
        if data.startswith(magic):
            if extension == "wav" and data[8:12] != b"WAVE":
                return None
            duration = duration_for(data)
            return (mime, extension, duration) if duration is not None else None
    return None


async def read_menu_media(request: Request) -> MenuMedia:
    # FastAPI's UploadFile spools to disk and requires python-multipart; the
    # single-file contract lets us parse just the bounded envelope in memory.
    content_type = Message()
    content_type["content-type"] = request.headers.get("content-type", "")
    boundary = content_type.get_boundary()
    if content_type.get_content_type() != "multipart/form-data" or not boundary or not (
        boundary.isascii() and 1 <= len(boundary) <= 70 and all(32 <= ord(c) < 127 for c in boundary)
    ):
        raise HTTPException(400, UPLOAD_ERROR)

    content_length = request.headers.get("content-length", "")
    if content_length.isdecimal() and int(content_length) > MAX_REQUEST:
        raise HTTPException(413, "El archivo supera el límite de 10 MB.")
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_REQUEST:
                raise HTTPException(413, "El archivo supera el límite de 10 MB.")
            body.extend(chunk)
    except ClientDisconnect:
        raise HTTPException(400, "Se canceló la carga del archivo.") from None

    delimiter = b"--" + boundary.encode("ascii")
    headers_end = body.find(b"\r\n\r\n", len(delimiter) + 2, len(delimiter) + 8192)
    final_boundary = b"\r\n" + delimiter + b"--"
    if body.endswith(b"\r\n"):
        del body[-2:]
    if not body.startswith(delimiter + b"\r\n") or not body.endswith(final_boundary) or headers_end < 0:
        raise HTTPException(400, UPLOAD_ERROR)
    file_end = body.find(b"\r\n" + delimiter, headers_end + 4)
    if file_end != len(body) - len(final_boundary):
        raise HTTPException(400, UPLOAD_ERROR)
    headers = BytesHeaderParser().parsebytes(bytes(body[len(delimiter) + 2:headers_end]))
    if (
        headers.get_content_disposition() != "form-data"
        or headers.get_param("name", header="content-disposition") != "file"
        or not headers.get_filename()
        or "Content-Transfer-Encoding" in headers
    ):
        raise HTTPException(400, UPLOAD_ERROR)

    data = bytes(body[headers_end + 4:file_end])
    try:
        detected = detect_media(data)
    except ValueError:
        detected = None
    if not detected:
        raise HTTPException(400, FORMAT_ERROR)
    mime, extension, duration = detected
    if mime.startswith("image/") and len(data) > MAX_IMAGE:
        raise HTTPException(413, "La imagen supera el límite de 8 MB.")
    if len(data) > MAX_AUDIO:
        raise HTTPException(413, "La grabación supera el límite de 10 MB.")
    if duration > MAX_SECONDS:
        raise HTTPException(413, "La grabación debe durar como máximo 3 minutos.")
    return MenuMedia(data, mime, extension)
