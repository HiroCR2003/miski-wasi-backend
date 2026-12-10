from hashlib import sha256
from struct import pack
from zlib import compress, crc32

WIDTH, HEIGHT = 192, 144


def demo_key(text):
    return sha256(text.encode()).hexdigest()[:24]


def _chunk(kind, contents):
    data = kind + contents
    return pack(">I", len(contents)) + data + pack(">I", crc32(data))


def demo_png(key):
    """Make a small deterministic illustration for local tests."""
    seed = bytes.fromhex(key)
    table = (114 + seed[0] % 55, 67 + seed[1] % 49, 39 + seed[2] % 41)
    food = (150 + seed[3] % 65, 93 + seed[4] % 65, 40 + seed[5] % 55)
    rows = []
    for y in range(HEIGHT):
        row = bytearray(b"\x00")
        for x in range(WIDTH):
            dx, dy = (x - WIDTH / 2) / 65, (y - HEIGHT / 2) / 55
            radius = dx * dx + dy * dy
            texture = (x * 17 + y * 53 + (x * y) % 29) % 12
            color = table
            if radius < 1:
                color = (244, 229, 203) if radius > 0.74 else (225, 208, 177)
            if (dx + 0.17) ** 2 / 0.28 + (dy + 0.06) ** 2 / 0.16 < 1:
                color = food
            if (dx - 0.27) ** 2 / 0.12 + (dy - 0.24) ** 2 / 0.10 < 1:
                color = (210, 190, 137) if texture > 3 else (149, 124, 75)
            if (dx + 0.10) ** 2 / 0.10 + (dy - 0.33) ** 2 / 0.05 < 1:
                color = (77, 104, 39)
            row.extend(channel - texture for channel in color)
        rows.append(row)
    return b"\x89PNG\r\n\x1a\n" + b"".join((
        _chunk(b"IHDR", pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)),
        _chunk(b"IDAT", compress(b"".join(rows))),
        _chunk(b"IEND", b""),
    ))
