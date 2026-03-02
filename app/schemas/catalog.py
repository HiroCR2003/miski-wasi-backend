from pydantic import BaseModel, Field
from typing import Dict, List, Optional, Literal

Category = Literal["entrada", "fondo", "bebida", "refresco", "carta"]
MenuType = Literal["menu_diario", "carta"]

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
    isGlobal: bool = True
    isActive: bool = True
    disabledDates: List[str] = Field(default_factory=list)  # ✅ bajas por día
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
    stats: MenuStats = Field(default_factory=MenuStats)