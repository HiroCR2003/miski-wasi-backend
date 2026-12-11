from collections import Counter, deque
from contextlib import contextmanager
from hashlib import sha256
import json
from time import monotonic

from app.services.pricing import COURSES

MAX_LINES = 10
MAX_UNITS = 20
DEVICE_LIMIT = 5
IP_LIMIT = 60
RATE_WINDOW = 600
DUPLICATE_WINDOW = 120

DUPLICATE_MESSAGE = "Ya enviaste este mismo pedido hace un momento. ¿Enviarlo otra vez?"


class TableOrderLimit(ValueError):
    pass


class DuplicateTableOrder(ValueError):
    pass


def validate_cart_limits(cart_menus, cart):
    if len(cart_menus) + len(cart) > MAX_LINES:
        raise TableOrderLimit("El pedido puede tener como máximo 10 líneas.")
    quantities = (line.get("qty") for line in (*cart_menus, *cart))
    if sum(qty for qty in quantities if type(qty) is int and qty > 0) > MAX_UNITS:
        raise TableOrderLimit("El pedido puede tener como máximo 20 unidades.")


def order_fingerprint(priced):
    """Identify the items and note, independent of line order, prices and cart IDs."""
    def extras(line):
        return tuple(sorted(extra["id"] for extra in line["extras"]))

    menus = Counter()
    for line in priced["cartMenus"]:
        picks = tuple(line["picks"].get(course, "") for course in COURSES)
        key = (line["menuId"], picks, extras(line))
        if line.get("singleCourse") or line.get("note"):
            key += (line.get("singleCourse", ""), line.get("note", ""))
        menus[key] += line["qty"]
    dishes = Counter()
    for line in priced["cart"]:
        key = (line["itemId"], line["bebida"], extras(line))
        if line.get("note"):
            key += (line["note"],)
        dishes[key] += line["qty"]

    content = [sorted(menus.items()), sorted(dishes.items()), priced.get("note") or ""]
    return sha256(json.dumps(content, ensure_ascii=False).encode("utf-8")).hexdigest()


class TableOrderGuard:
    """Reserve capacity while Mongo writes and count successful orders in a rolling window."""

    def __init__(self, clock=monotonic):
        self.clock = clock
        self.accepted = deque()
        self.devices = Counter()
        self.addresses = Counter()
        self.pending = Counter()

    @contextmanager
    def reserve(self, device, address, table, fingerprint, confirm_duplicate):
        cutoff = self.clock() - RATE_WINDOW
        while self.accepted and self.accepted[0][0] <= cutoff:
            _, expired_device, expired_address = self.accepted.popleft()
            self._remove(self.devices, expired_device)
            self._remove(self.addresses, expired_address)

        if self.devices[device] >= DEVICE_LIMIT:
            raise TableOrderLimit("Este dispositivo alcanzó el límite de 5 pedidos en 10 minutos.")
        if self.addresses[address] >= IP_LIMIT:
            raise TableOrderLimit(f"Esta conexión alcanzó el límite de {IP_LIMIT} pedidos en 10 minutos.")

        key = (device, table, fingerprint)
        if self.pending[key] and not confirm_duplicate:
            raise DuplicateTableOrder(DUPLICATE_MESSAGE)
        self.pending[key] += 1
        self.devices[device] += 1
        self.addresses[address] += 1
        try:
            yield
        except BaseException:
            self._remove(self.devices, device)
            self._remove(self.addresses, address)
            raise
        else:
            self.accepted.append((self.clock(), device, address))
        finally:
            self._remove(self.pending, key)

    @staticmethod
    def _remove(counter, key):
        counter[key] -= 1
        if not counter[key]:
            del counter[key]
