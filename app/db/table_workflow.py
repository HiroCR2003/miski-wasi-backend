import asyncio
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from app.core.ws_manager import manager
from app.db.mongo import col_orders, get_db
from app.services.staff_push import notify_staff, order_notice, table_notice


def table_sessions():
    return get_db()["table_sessions"]


def table_events():
    return get_db()["table_events"]


def table_workflows():
    return get_db()["table_workflows"]


def version_before(version):
    return {"$or": [{"workflowVersion": {"$exists": False}}, {"workflowVersion": {"$lt": version}}]}


class TableWorkflow:
    """Persist one operation per table so writes can be replayed on standalone MongoDB."""

    def __init__(self):
        self.index_ready = False

    async def ensure_indexes(self):
        if self.index_ready:
            return
        await table_sessions().create_index(
            "tableId", unique=True, partialFilterExpression={"status": "open"}
        )
        await table_sessions().create_index("id", unique=True)
        await col_orders().create_index([("tableId", 1), ("status", 1), ("sessionId", 1), ("createdAt", 1)])
        await col_orders().create_index([("channel", 1), ("status", 1), ("createdAt", 1)])
        await table_events().create_index([("tableId", 1), ("createdAt", 1)])
        self.index_ready = True

    async def settle(self, table_id):
        workflows = table_workflows()
        while row := await workflows.find_one({"_id": table_id}):
            if not row.get("operation"):
                return row["version"]
            await self.apply(row)
        return 0

    async def run(self, table_id, plan):
        await self.ensure_indexes()
        workflows = table_workflows()
        while True:
            version = await self.settle(table_id)
            try:
                result, operation = await plan()
            except (LookupError, ValueError, PermissionError):
                if await self.settle(table_id) != version:
                    continue
                raise
            if not operation:
                if await self.settle(table_id) == version:
                    return result
                continue

            row = {"_id": table_id, "version": version + 1, "operation": operation}
            if version:
                updated = await workflows.replace_one({"_id": table_id, "version": version}, row)
                if not updated.matched_count:
                    continue
            else:
                try:
                    await workflows.insert_one(row)
                except DuplicateKeyError:
                    continue
            await self.apply(row)
            return result

    async def apply(self, row):
        table_id, version, operation = row["_id"], row["version"], row["operation"]
        session = operation.get("session")
        if session:
            if operation.get("newSession"):
                await self.insert_once(table_sessions(), session["id"], {
                    **session, "workflowVersion": version,
                })
            else:
                await table_sessions().update_one(
                    {"id": session["id"], **version_before(version)},
                    {"$set": {**session, "workflowVersion": version}},
                )
        if order := operation.get("newOrder"):
            await self.insert_once(col_orders(), order["orderId"], {**order, "workflowVersion": version})
        for change in operation.get("orderChanges", []):
            await col_orders().update_one(
                {"orderId": change["orderId"], "channel": "mesa", "status": change["from"],
                 **version_before(version)},
                {"$set": {**change["fields"], "workflowVersion": version}},
            )
        for index, event in enumerate(operation.get("events", [])):
            await self.insert_once(table_events(), f"{table_id}:{version}:{index}", event)

        # Only the worker that clears the operation broadcasts it. Polling recovers missed notifications.
        cleared = await table_workflows().update_one(
            {"_id": table_id, "version": version, "operation": {"$exists": True}},
            {"$unset": {"operation": ""}},
        )
        if cleared.modified_count:
            asyncio.create_task(self.broadcast(table_id, operation.get("messages", [])))
            if notice := order_notice(operation.get("newOrder")):
                asyncio.create_task(notify_staff(notice))

    @staticmethod
    async def insert_once(collection, key, doc):
        try:
            await collection.update_one({"_id": key}, {"$setOnInsert": doc}, upsert=True)
        except DuplicateKeyError:
            if not await collection.find_one({"_id": key}, {"_id": 1}):
                raise

    @staticmethod
    async def broadcast(table_id, messages):
        for message in messages:
            await manager.broadcast(message)
            if message["type"] == "order_updated" and message["status"] == "anulado" and message.get("tableCode"):
                notice = table_notice(message, "Se anuló un pedido que ya estaba en cocina.")
                asyncio.create_task(notify_staff(notice))
        await manager.broadcast({"type": "table_updated", "tableId": table_id})
