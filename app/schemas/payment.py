from pydantic import BaseModel
from typing import Any, Dict, Optional

class CulqiClientDetails(BaseModel):
    first_name: str = "Cliente"
    last_name: str = "Miski Wasi"
    email: str
    phone_number: str

class CulqiCreateOrderIn(BaseModel):
    amount: int
    currency_code: str = "PEN"
    description: str = "Pedido Miski Wasi"
    order_number: str
    client_details: CulqiClientDetails

class CulqiCreateChargeIn(BaseModel):
    amount: int
    currency_code: str = "PEN"
    email: str
    source_id: str
    description: str = "Pedido Miski Wasi"
    metadata: Optional[Dict[str, Any]] = None