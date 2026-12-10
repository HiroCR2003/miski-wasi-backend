import logging

from fastapi import WebSocket, WebSocketDisconnect

from app.core.admin_auth import ORDER_ROLES, get_session


class RedactOrderStreamQuery(logging.Filter):
    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple(
                value.partition("?")[0]
                if isinstance(value, str) and "/ws/admin/orders/stream?" in value
                else value
                for value in record.args
            )
        return True


class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[WebSocket, str] = {}

    async def connect(self, websocket: WebSocket, token: str):
        await websocket.accept()
        self.active_connections[websocket] = token

    def disconnect(self, websocket: WebSocket):
        return self.active_connections.pop(websocket, None)

    async def authorize(self, websocket: WebSocket, token: str) -> bool:
        session = await get_session(token)
        if session and session["role"] in ORDER_ROLES:
            return websocket in self.active_connections
        if self.disconnect(websocket) is not None:
            try:
                await websocket.close(code=1008)
            except (RuntimeError, WebSocketDisconnect):
                pass
        return False

    async def broadcast_new_order(self, order_data: dict):
        await self.broadcast({"type": "order_created", **order_data})

    async def broadcast(self, message: dict):
        for connection, token in list(self.active_connections.items()):
            try:
                if await self.authorize(connection, token):
                    await connection.send_json(message)
            except (RuntimeError, OSError, WebSocketDisconnect):
                self.disconnect(connection)

manager = ConnectionManager()
