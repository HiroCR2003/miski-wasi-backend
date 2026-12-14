from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.db.mongo import col_dish_stock


class DishStockConflict(Exception):
    pass


async def daily_dish_stock(day):
    return {doc["itemId"]: doc async for doc in col_dish_stock().find(
        {"date": day}, {"_id": 0, "itemId": 1, "soldOut": 1, "showSoldOut": 1},
    )}


def hidden_dish_ids(stock):
    return {item_id for item_id, status in stock.items() if status["soldOut"] and not status["showSoldOut"]}


async def change_dish_stock(day, item_id, revision, sold_out, show_sold_out, actor, at):
    stock = col_dish_stock()
    record_id = f"{day}:{item_id}"
    event = {"soldOut": sold_out, "showSoldOut": show_sold_out, "actor": actor, "at": at}
    fields = {"soldOut": sold_out, "showSoldOut": show_sold_out}
    if revision == 0:
        record = {"_id": record_id, "date": day, "itemId": item_id, **fields, "revision": 1, "history": [event]}
        try:
            await stock.insert_one(record)
        except DuplicateKeyError as exc:
            raise DishStockConflict() from exc
        return {key: value for key, value in record.items() if key != "_id"}
    updated = await stock.find_one_and_update(
        {"_id": record_id, "revision": revision},
        {"$set": fields, "$inc": {"revision": 1}, "$push": {"history": event}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        raise DishStockConflict()
    return updated
