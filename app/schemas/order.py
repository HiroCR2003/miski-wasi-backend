import re
from typing import Annotated, Any, Dict, List, Optional
from unicodedata import normalize

from email_validator import EmailNotValidError, validate_email
from pydantic import UUID4, AfterValidator, BaseModel, BeforeValidator, Field, StringConstraints, field_validator


def normalize_customer_name(value):
    return " ".join(normalize("NFC", value).split()) if isinstance(value, str) else value


def normalize_customer_phone(value: str) -> str:
    phone = value.strip().replace(" ", "").replace("-", "").removeprefix("+51")
    if not re.fullmatch(r"9[0-9]{8}", phone):
        raise ValueError("Ingresa 9 dígitos que empiecen con 9.")
    return phone


CUSTOMER_NAME_PATTERN = r"^\p{L}[\p{L}\p{M}]*(?:[ '’ʼ-]\p{L}[\p{L}\p{M}]*)*$"
CustomerName = Annotated[str, StringConstraints(min_length=1, max_length=60, pattern=CUSTOMER_NAME_PATTERN),
                         BeforeValidator(normalize_customer_name)]
LinkedCustomerName = Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=CUSTOMER_NAME_PATTERN),
                               BeforeValidator(normalize_customer_name)]
CustomerPhone = Annotated[str, AfterValidator(normalize_customer_phone)]


class CustomerInfo(BaseModel):
    firstName: CustomerName
    lastName: CustomerName
    email: str | None = None
    phone: CustomerPhone

    @field_validator("email")
    @classmethod
    def validate_customer_email(cls, value):
        email = (value or "").strip()
        if not email:
            return None
        if len(email) > 254:
            raise ValueError("Ingresa un correo válido de hasta 254 caracteres.")
        try:
            return validate_email(email, check_deliverability=False).normalized
        except EmailNotValidError as error:
            raise ValueError("Ingresa un correo válido.") from error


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
