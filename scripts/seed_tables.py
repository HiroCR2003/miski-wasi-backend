"""Create the initial tables with python -m scripts.seed_tables."""

import asyncio

from pymongo.errors import DuplicateKeyError

from app.db.tables import indexed_tables, insert_table, is_code_conflict
from app.services.tables import MAIN_ZONE, code_key, range_codes

ZONES = (
    ("Zona A", "A", 13),
    ("Zona M", "M", 5),
    ("Zona B", "B", 6),
    ("Zona X", "X", 8),
    (MAIN_ZONE, "", 9),
)
SPECIALS = (("COOLER", "Cooler"), ("TV1", None), ("TV2", None))


async def main():
    tables = await indexed_tables()
    groups = [
        (zone, [(code, None) for code in range_codes(prefix, 1, end)])
        for zone, prefix, end in ZONES
    ]
    groups[-1][1].extend(SPECIALS)
    created = []
    for zone, entries in groups:
        for order, (code, name) in enumerate(entries, start=1):
            if await tables.find_one({"codeKey": code_key(code)}, {"_id": 1}):
                continue
            try:
                await insert_table(tables, zone=zone, code=code, name=name, sort_order=order)
            except DuplicateKeyError as error:
                if not is_code_conflict(error):
                    raise
            else:
                created.append(code)

    print(f"Mesas creadas ({len(created)}): {', '.join(created) or 'ninguna'}")


if __name__ == "__main__":
    asyncio.run(main())
