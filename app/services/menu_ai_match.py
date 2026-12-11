import re
import unicodedata
from difflib import SequenceMatcher

from app.services.catalog_channels import is_drink, offers_carta, offers_menu

PLURALS = {
    "frejoles": "frejol", "frijoles": "frejol", "frijol": "frejol",
    "tequenos": "tequeno", "tamales": "tamal", "papas": "papa",
    "pollos": "pollo", "pescados": "pescado", "marisco": "mariscos",
    "higados": "higado", "lomitos": "lomito", "lomos": "lomo",
    "filetes": "filete", "pechugas": "pechuga", "chuletas": "chuleta",
}
CONNECTORS = frozenset("a al con de del e el en la las los y".split())
INGREDIENTS = frozenset(
    "pollo cordero carne res cerdo chancho pescado mariscos pavo lomo lomito pato "
    "cabrito mondongo higado camarones langostinos atun bonito trucha anchoveta "
    "calamar pulpo cangrejo bistec tocino jamon salchicha chorizo "
    "frejol garbanzos lentejas quinoa papa yuca queso huevo".split()
)


def normalize_name(name: str) -> str:
    name = "".join(
        character for character in unicodedata.normalize("NFKD", name.casefold())
        if not unicodedata.combining(character)
    )
    name = re.sub(r"\bc\s*/\s*", "con ", name)
    return " ".join(PLURALS.get(word, word) for word in re.findall(r"[^\W_]+", name))


def catalog_categories(item: dict) -> tuple[str, ...]:
    category = "bebida" if is_drink(item) else str(item.get("category") or "").lower()
    groups = (category,) if offers_menu(item) and category in ("entrada", "fondo", "bebida") else ()
    return (*groups, "carta") if offers_carta(item) else groups


def _similarity(name: str, candidate: str) -> tuple[float, str]:
    words = set(name.split()) - CONNECTORS
    other_words = set(candidate.split()) - CONNECTORS
    ingredients, other_ingredients = words & INGREDIENTS, other_words & INGREDIENTS
    ratio = SequenceMatcher(None, name, candidate, autojunk=False).ratio()

    # En el uso del catálogo, «pechuga» sin otra carne identifica pechuga de pollo.
    if not (ingredients | other_ingredients) - {"pollo"} and "pechuga" in words & other_words:
        if (name + " ").replace(" de pollo ", " ") == (candidate + " ").replace(" de pollo ", " "):
            return 0.99, "same"

    if ingredients != other_ingredients:
        core = words - (ingredients - other_ingredients)
        other_core = other_words - (other_ingredients - ingredients)
        if words & other_words and (core == other_core or ratio >= 0.84):
            return max(ratio, 0.90), "new"
        return 0, "new"

    if words and words == other_words:
        return 0.97, "same"
    left_only, right_only = sorted(words - other_words), sorted(other_words - words)
    if ratio >= 0.83 and len(left_only) == len(right_only) and all(
        SequenceMatcher(None, left, right, autojunk=False).ratio() >= 0.76
        for left, right in zip(left_only, right_only)
    ):
        return ratio, "same"
    if (words & other_words) - INGREDIENTS and ratio >= 0.84:
        return ratio, "new"
    return 0, "new"


class CatalogMatcher:
    def __init__(self, items: list[dict], aliases: list[dict]):
        self.exact = {}
        self.names = {}
        self.items_by_id = {}
        self.aliases = {alias["aliasNormalized"]: alias["itemId"] for alias in aliases}
        for item in sorted(items, key=lambda item: item["id"]):
            name = normalize_name(item["name"])
            self.items_by_id[item["id"]] = item
            for category in catalog_categories(item):
                self.names.setdefault(category, []).append((name, item))
                self.exact.setdefault((category, name), item)

    def match(self, name: str, category: str) -> dict:
        normalized = normalize_name(name)
        item = self.exact.get((category, normalized))
        alias_item = self.items_by_id.get(self.aliases.get(normalized))
        if not item and alias_item and category in catalog_categories(alias_item):
            item = alias_item
        if item:
            return {"status": "existing", "itemId": item["id"]}

        best_score = 0
        result = {"status": "new"}
        for candidate_name, candidate in self.names.get(category, []):
            score, choice = _similarity(normalized, candidate_name)
            if score > best_score:
                best_score = score
                result = {
                    "status": "similar", "candidateId": candidate["id"],
                    "candidateName": candidate["name"], "defaultChoice": choice,
                }
        return result
