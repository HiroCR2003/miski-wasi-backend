from typing import Any, Dict, List, Optional

# Documento order guardado en Mongo
def build_order_doc(payload: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    return {
        "orderId": order_id,
        "status": "created",
        "createdAt": payload.get("createdAt"),
        "payload": payload,
    }