from pydantic import UUID4, BaseModel, Field, field_validator
from typing import Any, Dict, List, Optional

# ✅ 1. Nuevo esquema para los datos principales del cliente
class CustomerInfo(BaseModel):
    firstName: str
    lastName: str
    email: str 
    phone: str


class OrderPaymentInfo(BaseModel):
    status: str | None = None
    method: str | None = None
    orderId: str | None = None
    chargeId: str | None = None
    message: str | None = None


class OrderCheckout(BaseModel):
    deliveryMethod: str = "delivery"
    address: str = ""
    coordinates: Optional[Dict[str, float]] = None
    paymentMethod: str = "efectivo"
    payment: OrderPaymentInfo | None = None
    expectedTotal: float | None = Field(default=None, ge=0, allow_inf_nan=False)

class SubmitOrderIn(BaseModel):
    # ✅ 2. Lo agregamos aquí para que sea obligatorio al crear el pedido
    customer: CustomerInfo  
    consentAccepted: bool = Field(strict=True)
    cartMenus: List[Dict[str, Any]] = Field(default_factory=list)
    cart: List[Dict[str, Any]] = Field(default_factory=list)
    checkout: OrderCheckout = Field(default_factory=OrderCheckout)
    createdAt: Optional[str] = None

    @field_validator("consentAccepted")
    @classmethod
    def require_consent(cls, accepted: bool) -> bool:
        if not accepted:
            raise ValueError("Debes aceptar los términos y la política de privacidad.")
        return accepted

class SubmitOrderOut(BaseModel):
    success: bool = True
    orderId: str
    total: float


class StaffTableOrderIn(BaseModel):
    customerName: str | None = Field(default=None, max_length=40)
    cartMenus: list[dict[str, Any]] = Field(default_factory=list)
    cart: list[dict[str, Any]] = Field(default_factory=list)
    note: str | None = Field(default=None, max_length=200)


class SubmitTableOrderIn(StaffTableOrderIn):
    deviceId: UUID4
    targetTableCode: str | None = Field(default=None, max_length=12)
    confirmDuplicate: bool = False
