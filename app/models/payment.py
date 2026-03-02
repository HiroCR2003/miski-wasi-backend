import time
import secrets
from typing import Any, Dict

def demo_id(prefix: str) -> str:
    return f"{prefix}_demo_{secrets.token_hex(6)}"

def build_demo_pay_order(data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": demo_id("ord"),
        "state": "pending",
        "created_at": int(time.time()),
        **data,
    }

def build_demo_charge(data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": demo_id("chr"),
        "status": "paid",
        "created_at": int(time.time()),
        **data,
    }