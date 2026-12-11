def is_drink(item):
    category = str(item.get("category") or "").lower()
    return "bebida" in category or "refresco" in category


def offers_menu(item):
    return str(item.get("menuType") or "").lower() != "carta"


def offers_carta(item):
    menu_type = str(item.get("menuType") or "").lower()
    return menu_type in ("carta", "ambos") or str(item.get("category") or "").lower() == "carta"


def offers_carta_drink(item):
    # Drinks created before the sales channel field can still accompany a dish.
    return is_drink(item) and (not item.get("menuType") or offers_carta(item))
