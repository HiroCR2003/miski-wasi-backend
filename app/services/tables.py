"""Validation and selection rules shared by the API and table seed."""

import re
from unicodedata import normalize

QR_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{22}")
MAIN_ZONE = "Salón principal"
ZONE_ALIASES = {
    MAIN_ZONE: ("Mesas", "Especiales"),
    **{f"Zona {letter}": (f"Salón {letter}",) for letter in "ABXM"},
}


def canonical_zone(zone: str) -> str:
    value = zone.strip().casefold()
    for label, aliases in ZONE_ALIASES.items():
        if any(value == name.casefold() for name in (label, *aliases)):
            return label
    return zone.strip()


def distinct_zones(zones):
    return list(dict.fromkeys(canonical_zone(zone) for zone in zones if isinstance(zone, str) and zone.strip()))


def table_name_key(name: str | None) -> str | None:
    return " ".join(normalize("NFKC", name or "").casefold().split()) or None


def order_in_zone(table):
    parts = re.split(r"(\d+)", table["code"].casefold())
    natural_code = tuple(int(part) if index % 2 else part for index, part in enumerate(parts))
    # The two first-floor groups used to have independent positions.
    legacy_special = table["zone"].strip().casefold() == "especiales"
    return legacy_special, table.get("sortOrder", 0), natural_code


def normalize_code(value: str) -> str:
    code = value.strip()
    if not 1 <= len(code) <= 12:
        raise ValueError("El código debe tener de 1 a 12 caracteres.")
    return code


def code_key(code: str) -> str:
    return normalize_code(code).casefold()


def range_codes(prefix: str, start: int, end: int) -> list[str]:
    if start < 1 or end < start or end - start + 1 > 50:
        raise ValueError("El rango debe ser ascendente, empezar en 1 o más y contener hasta 50 mesas.")
    prefix = prefix.strip()
    return [normalize_code(f"{prefix}{number}") for number in range(start, end + 1)]


def split_codes(codes: list[str], existing_keys: set[str]) -> tuple[list[str], list[str]]:
    seen = existing_keys.copy()
    available, skipped = [], []
    for code in codes:
        key = code_key(code)
        if key in seen:
            skipped.append(code)
        else:
            available.append(code)
            seen.add(key)
    return available, skipped
