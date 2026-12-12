import re
from datetime import date as CalendarDate
from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.schemas.catalog import MenuServiceHours, MenuTimePrices

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=90)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=250)]
Money = Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]
Category = Literal["entrada", "fondo", "bebida", "carta"]
SECTIONS = {"entradas": "entrada", "fondos": "fondo", "bebidas": "bebida", "carta": "carta"}
MISSING_DRINK = "No se indicó la bebida del día"
LABEL = re.compile(r"^(?:sopa|entrada|plato (?:de )?fondo|segundo|bebida)\s*:\s*", re.I)


class MenuAIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExtractedDish(MenuAIModel):
    name: Name
    suggestedDescription: Description

    @field_validator("name", mode="before")
    @classmethod
    def remove_label(cls, name):
        return LABEL.sub("", name.strip()) if isinstance(name, str) else name


class ExtractedCartaDish(ExtractedDish):
    price: Money | None = None


class Promotion(MenuAIModel):
    price: Money
    note: Note


class ExtractedMenu(MenuAIModel):
    menuName: Name | None = None
    entradas: list[ExtractedDish] = Field(max_length=100)
    fondos: list[ExtractedDish] = Field(max_length=100)
    bebidas: list[ExtractedDish] = Field(max_length=100)
    carta: list[ExtractedCartaDish] = Field(max_length=100)
    price: Money | None
    promo: Promotion | None = None
    warnings: list[Note] = Field(max_length=20)

    @model_validator(mode="after")
    def check_menu(self):
        if not any(getattr(self, section) for section in SECTIONS):
            raise ValueError("No se encontraron platos o bebidas.")
        if not self.bebidas and MISSING_DRINK not in self.warnings:
            self.warnings.append(MISSING_DRINK)
        return self


class ExistingDish(MenuAIModel):
    itemId: Name
    imageUrl: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4096)] | None = None


class NewDish(MenuAIModel):
    name: Name
    category: Category
    description: Description = ""
    price: Money | None = None
    imageUrl: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4096)] = ""


class NewSelection(MenuAIModel):
    new: NewDish


Selection = ExistingDish | NewSelection


class ConfirmedAlias(MenuAIModel):
    alias: Name = Field(validation_alias=AliasChoices("alias", "aliasNormalized"))
    itemId: Name


class ApplyMenu(MenuAIModel):
    date: CalendarDate
    menuId: Name | None = None
    menuName: Name
    price: Money
    deliveryCost: Money | None = None
    promoNote: Note = ""
    serviceHours: MenuServiceHours | None = None
    timePrices: MenuTimePrices | None = None
    defaultDrinkId: Name | None = None
    extras: list[str] | None = None
    entradas: list[Selection] = Field(max_length=100)
    fondos: list[Selection] = Field(max_length=100)
    bebidas: list[Selection] = Field(max_length=100)
    carta: list[Selection] = Field(max_length=100)
    aliases: list[ConfirmedAlias] = Field(default_factory=list, max_length=400)
    activate: bool = False
