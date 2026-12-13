import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator


ComplaintStatus = Literal["pendiente", "respondido"]
ComplaintKind = Literal["reclamo", "queja"]
DocumentType = Literal["DNI", "CE", "pasaporte"]
Name = Annotated[str, StringConstraints(min_length=1, max_length=120)]
LongText = Annotated[str, StringConstraints(min_length=1, max_length=3000)]
DocumentNumber = Annotated[str, StringConstraints(min_length=1, max_length=12, to_upper=True)]

DOCUMENT_PATTERNS = {
    "DNI": r"[0-9]{8}",
    "CE": r"[0-9]{9}",
    "pasaporte": r"[A-Za-z0-9-]{3,12}",
}


class ComplaintIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    firstName: Name
    lastName: Name
    documentType: DocumentType
    documentNumber: DocumentNumber
    address: str = Field(min_length=1, max_length=250)
    phone: str = Field(min_length=7, max_length=24, pattern=r"^\+?[0-9 ()-]+$")
    email: EmailStr = Field(max_length=254)
    isMinor: bool = Field(default=False, strict=True)
    guardianName: Name | None = Field(default=None, validate_default=True)
    goodType: Literal["producto", "servicio"]
    goodDescription: str = Field(min_length=1, max_length=500)
    claimedAmount: Decimal | None = Field(default=None, ge=0, max_digits=9, decimal_places=2)
    orderNumber: str | None = Field(default=None, max_length=40)
    kind: ComplaintKind
    details: LongText
    consumerRequest: LongText
    privacyAccepted: bool = Field(strict=True)
    website: str = Field(default="", max_length=200)

    @field_validator("documentNumber")
    @classmethod
    def validate_document(cls, value, info):
        document_type = info.data.get("documentType")
        if document_type and (
            not re.fullmatch(DOCUMENT_PATTERNS[document_type], value) or not value.strip("-")
        ):
            raise ValueError("El número de documento no coincide con el tipo elegido.")
        return value

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value):
        if not 7 <= sum(character in "0123456789" for character in value) <= 15:
            raise ValueError("Ingresa un teléfono de 7 a 15 dígitos.")
        return value

    @field_validator("guardianName")
    @classmethod
    def require_guardian(cls, value, info):
        if info.data.get("isMinor"):
            if not value:
                raise ValueError("Indica el nombre del padre, la madre o el apoderado.")
            return value
        return None

    @field_validator("privacyAccepted")
    @classmethod
    def require_privacy_acceptance(cls, value):
        if not value:
            raise ValueError("Debes aceptar la política de privacidad.")
        return value


class ComplaintResponseIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    responseText: LongText


class ComplaintProvider(BaseModel):
    businessName: str
    tradeName: str
    ruc: str
    address: str
    email: str
    phone: str


class ComplaintReceiptOut(BaseModel):
    number: str
    createdAt: str
    dueDate: str
    emailSent: bool
    provider: ComplaintProvider
    privacyPolicyVersion: str
