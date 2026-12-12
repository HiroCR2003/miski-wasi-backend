from pydantic import BaseModel, Field, model_validator
from typing import Annotated, Dict, List, Optional, Literal

Category = Literal["entrada", "fondo", "bebida", "refresco", "carta"]
MenuType = Literal["menu_diario", "carta", "ambos"]
ExtraChannel = Literal["both", "mesa", "takeout"]
ClockTime = Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]


class MenuServiceWindow(BaseModel):
    start: ClockTime = Field(alias="from")
    until: ClockTime

    @model_validator(mode="after")
    def check_window(self):
        if self.start >= self.until:
            raise ValueError("La hora de cierre debe ser posterior a la de inicio.")
        return self


class MenuServiceHours(BaseModel):
    mesa: MenuServiceWindow
    delivery: MenuServiceWindow
    pickup: MenuServiceWindow


class MenuTimePrice(BaseModel):
    before: ClockTime
    earlyPrice: float = Field(ge=0, allow_inf_nan=False)
    regularPrice: float = Field(ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_amounts(self):
        if self.earlyPrice > self.regularPrice:
            raise ValueError("El precio antes del corte debe ser menor o igual al precio regular.")
        if any(round(price, 2) != price for price in (self.earlyPrice, self.regularPrice)):
            raise ValueError("Usa hasta dos decimales en los precios del menú.")
        return self


MenuTimePrices = dict[Literal["mesa", "pickup", "delivery"], MenuTimePrice]


class ItemStats(BaseModel):
    numRequests: int = 0

class ExtraStats(BaseModel):
    numRequests: int = 0

class MenuStats(BaseModel):
    numOrders: int = 0

class ItemOut(BaseModel):
    id: str
    name: str
    price: float
    category: Category
    menuType: MenuType
    imageUrl: Optional[str] = ""
    description: Optional[str] = ""
    allowedExtras: List[str] = Field(default_factory=list)

    # ✅ recargo (solo aplica a bebidas del menú)
    surcharge: float = 0

    createdAt: Optional[int] = None
    stats: ItemStats = Field(default_factory=ItemStats)

class ExtraOut(BaseModel):
    id: str
    name: str
    price: float
    imageUrl: Optional[str] = ""
    description: Optional[str] = ""
    channel: ExtraChannel = "both"
    freeAtTable: bool | None = None
    createdAt: Optional[int] = None
    stats: ExtraStats = Field(default_factory=ExtraStats)

class MenuOut(BaseModel):
    id: str
    name: str
    date: str                    # "YYYY-MM-DD"
    price: float
    isActive: bool = False
    createdAt: Optional[int] = None
    updatedAt: Optional[int] = None
    courses: Dict[str, List[str]]  # entrada/fondo/bebida -> [itemIds]
    defaultDrinkId: str | None = None
    stats: MenuStats = Field(default_factory=MenuStats)
