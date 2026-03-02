from pydantic import BaseModel, Field
from typing import Any, Dict, List, Optional

# ✅ 1. Nuevo esquema para los datos principales del cliente
class CustomerInfo(BaseModel):
    firstName: str
    lastName: str
    email: str 
    phone: str

class OrderTotals(BaseModel):
    menusSubtotal: float = 0
    cartaSubtotal: float = 0
    total: float = 0

class OrderCheckout(BaseModel):
    deliveryMethod: str = "delivery"
    address: str = ""
    coordinates: Optional[Dict[str, float]] = None
    paymentMethod: str = "efectivo"
    granTotal: float = 0
    payment: Optional[Dict[str, Any]] = None

class SubmitOrderIn(BaseModel):
    # ✅ 2. Lo agregamos aquí para que sea obligatorio al crear el pedido
    customer: CustomerInfo  
    cartMenus: List[Dict[str, Any]] = Field(default_factory=list)
    cart: List[Dict[str, Any]] = Field(default_factory=list)
    totals: OrderTotals = Field(default_factory=OrderTotals)
    checkout: OrderCheckout = Field(default_factory=OrderCheckout)
    createdAt: Optional[str] = None

class SubmitOrderOut(BaseModel):
    success: bool = True
    orderId: str