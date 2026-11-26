# --- START OF FILE routers/chat_router.py ---

import asyncio
import json  # Для сериализации сообщений перед бродкастом
import logging
import os
import sys
from typing import List, Dict, Set, Optional, Tuple, Any
from datetime import datetime, timezone  # Добавлен timezone

from fastapi import (APIRouter, Depends, WebSocket, WebSocketDisconnect, HTTPException,
                     status, Query)
from jose import JWTError, jwt

# --- Добавляем путь к корневой папке проекта ---
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(project_root)

from sqlalchemy.ext.asyncio import AsyncSession  # Используем AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import desc, delete, select, func  # func не используется напрямую здесь

import models
from models import ChatMessage, ChatMute, ChatAuthorRoleEnum, Command, User, Admin, Creator, Zavodchik, Supervisor, \
    Expert
from secur import ALGORITHM, SECRET_KEY, get_db  # Используем get_db для AsyncSession

logging.basicConfig(level=logging.INFO)  # Лучше настроить один раз в app.py
logger = logging.getLogger(__name__)

chat_router = APIRouter()


# --- Информация о пользователе чата (остается без изменений) ---
class ChatUserInfo:
    def __init__(self, author_id: int, display_name: str, role: ChatAuthorRoleEnum, team_ids: List[int]):
        self.author_id = author_id;
        self.display_name = display_name;
        self.role = role;
        self.team_ids = team_ids


# --- Менеджер WebSocket соединений (методы connect, broadcast, send_personal_message уже async) ---
class ConnectionManager:
    def __init__(self):
        self.active_connections: Dict[int, Set[WebSocket]] = {}
        self.user_info: Dict[WebSocket, ChatUserInfo] = {}

    async def connect(self, websocket: WebSocket, team_id: int, user: ChatUserInfo):
        await websocket.accept()
        if team_id not in self.active_connections: self.active_connections[team_id] = set()
        self.active_connections[team_id].add(websocket)
        self.user_info[websocket] = user
        logger.info(
            f"WS connected: User {user.author_id} ({user.role.value}) to team {team_id}. Total in team: {len(self.active_connections[team_id])}")

    def disconnect(self, websocket: WebSocket, team_id: int):  # Остается синхронным
        user_disconnected_info = "Unknown user"
        if websocket in self.user_info:
            user_disconnected = self.user_info.pop(websocket)
            user_disconnected_info = f"User {user_disconnected.author_id} ({user_disconnected.role.value})"

        if team_id in self.active_connections:
            if websocket in self.active_connections[team_id]:
                self.active_connections[team_id].remove(websocket)
                logger.info(
                    f"WS disconnected: {user_disconnected_info} from team {team_id}. Remaining in team: {len(self.active_connections[team_id])}")
                if not self.active_connections[team_id]:
                    del self.active_connections[team_id]
                    logger.info(f"Team {team_id} chat room now empty.")
            else:
                logger.warning(
                    f"WS disconnect: Socket not found in active connections for team {team_id} for {user_disconnected_info}.")
        else:
            logger.warning(
                f"WS disconnect: Team {team_id} not found in active_connections for {user_disconnected_info}.")

    async def send_personal_message(self, message: dict, websocket: WebSocket):
        try:
            await websocket.send_json(message)
        except Exception as e:
            logger.error(f"Error sending personal WS message to {self.user_info.get(websocket, 'Unknown')}: {e}")

    async def broadcast(self, message: dict, team_id: int, exclude_websocket: Optional[WebSocket] = None):
        if team_id in self.active_connections:
            disconnected_clients_in_broadcast = set()
            message_str = ""
            try:
                message_str = json.dumps(message)
            except TypeError as e:
                logger.error(f"Broadcast: Failed to serialize message: {e} - Message: {message}"); return

            # Копируем список соединений для безопасной итерации
            connections_to_broadcast = list(self.active_connections.get(team_id, set()))
            # logger.debug(f"Broadcasting to {len(connections_to_broadcast)} clients in team {team_id}")

            for connection in connections_to_broadcast:
                if connection == exclude_websocket: continue
                try:
                    await connection.send_text(message_str)
                except Exception as e:
                    user_info_str = "Unknown user"
                    user = self.user_info.get(connection)
                    if user: user_info_str = f"User {user.author_id} ({user.role.value})"
                    logger.error(f"Broadcast error to {user_info_str} in team {team_id}: {e}. Marking for disconnect.")
                    disconnected_clients_in_broadcast.add(connection)

            for client_to_remove in disconnected_clients_in_broadcast:
                if team_id in self.active_connections and client_to_remove in self.active_connections.get(team_id,
                                                                                                          set()):
                    self.disconnect(client_to_remove, team_id)


manager = ConnectionManager()


# --- Асинхронная функция для получения информации о пользователе из токена ---
async def get_current_chat_user_info_async(token: str, db: AsyncSession) -> Optional[ChatUserInfo]:
    if not token: logger.warning("get_current_chat_user_info_async: No token provided."); return None
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])  # jwt.decode синхронный
        subject: Optional[str] = payload.get("sub");
        user_id: Optional[int] = payload.get("id")
        role_str: Optional[str] = payload.get("role")
        if not subject or not user_id or not role_str:
            logger.error(f"Invalid token payload: Missing fields. sub={subject}, id={user_id}, role={role_str}");
            return None
        try:
            role_enum = ChatAuthorRoleEnum(role_str.lower())
        except ValueError:
            logger.error(f"Invalid role in token: '{role_str}'"); return None

        display_name, team_ids, found = subject, [], False
        obj: Any = None

        if role_enum == ChatAuthorRoleEnum.USER:
            obj = await db.get(models.User, user_id)
        elif role_enum == ChatAuthorRoleEnum.ADMIN:
            obj = await db.get(models.Admin, user_id)
        elif role_enum == ChatAuthorRoleEnum.CREATOR:
            obj = await db.get(models.Creator, user_id)
        elif role_enum == ChatAuthorRoleEnum.ZAVODCHIK:
            obj = (await db.execute(
                select(models.Zavodchik).options(selectinload(models.Zavodchik.assigned_teams)).filter_by(
                    id=user_id))).scalar_one_or_none()
        elif role_enum == ChatAuthorRoleEnum.SUPERVISOR:
            obj = await db.get(models.Supervisor, user_id)
        elif role_enum == ChatAuthorRoleEnum.EXPERT:
            obj = (await db.execute(select(models.Expert).options(selectinload(models.Expert.assigned_teams)).filter_by(
                id=user_id))).scalar_one_or_none()

        if obj:
            current_sub_val = obj.username if role_enum == ChatAuthorRoleEnum.CREATOR else (
                obj.fio if hasattr(obj, 'fio') else None)
            if current_sub_val == subject:  # Проверка соответствия 'sub'
                display_name = current_sub_val
                if role_enum == ChatAuthorRoleEnum.CREATOR:
                    team_ids = [t_id for t_id, in (await db.execute(select(models.Command.id))).all()]
                elif hasattr(obj, 'team_id') and obj.team_id:
                    team_ids = [obj.team_id]
                elif hasattr(obj, 'assigned_teams'):
                    team_ids = [t.id for t in obj.assigned_teams]
                found = True

        if not found: logger.warning(
            f"User/Role not in DB or 'sub' mismatch: id={user_id}, role={role_enum.value}, sub='{subject}'"); return None
        logger.debug(f"Token validated (async): id={user_id}, role={role_enum.value}, name='{display_name}'")
        return ChatUserInfo(author_id=user_id, display_name=display_name, role=role_enum, team_ids=team_ids)
    except JWTError as e:
        logger.error(f"JWT Error (async): {e}"); return None
    except Exception as e:
        logger.error(f"Unexpected error in token validation (async): {e}", exc_info=True); return None


# --- Асинхронная функция для проверки мьюта ---
async def is_user_muted_async(db: AsyncSession, team_id: int, author_id: int, author_role: ChatAuthorRoleEnum) -> bool:
    try:
        stmt = select(ChatMute.id).filter_by(team_id=team_id, muted_author_id=author_id,
                                             muted_author_role_enum=author_role)
        mute_record_id = (await db.execute(stmt)).scalar_one_or_none()
        return mute_record_id is not None
    except Exception as e:
        logger.error(f"DB Error checking mute (async) for {author_role.value} {author_id} in team {team_id}: {e}",
                     exc_info=True)
        return False


# --- WebSocket Эндпоинт ---
@chat_router.websocket("/ws/chat/{team_id}")
async def websocket_endpoint(
        websocket: WebSocket,
        team_id: int,
        token: str = Query(..., description="Токен аутентификации"),
        db: AsyncSession = Depends(get_db)  # Используем AsyncSession через Depends
):
    chat_user: Optional[ChatUserInfo] = None  # Инициализируем
    try:
        chat_user = await get_current_chat_user_info_async(token, db)
        if not chat_user:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid token or user data");
            return
        if chat_user.role != ChatAuthorRoleEnum.CREATOR and team_id not in chat_user.team_ids:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Access denied to this team chat");
            return

        await manager.connect(websocket, team_id, chat_user)

        while True:
            try:
                data = await websocket.receive_text()
                message_data = json.loads(data)
                content_raw = message_data.get("content")
                if not isinstance(content_raw, str):  # Проверка типа
                    await manager.send_personal_message({"type": "error", "detail": "Неверный тип контента сообщения."},
                                                        websocket);
                    continue

                content = content_raw.strip()
                if not content: await manager.send_personal_message(
                    {"type": "error", "detail": "Сообщение не может быть пустым."}, websocket); continue
                if len(content) > 500: await manager.send_personal_message(
                    {"type": "error", "detail": "Сообщение слишком длинное (макс. 500 симв.)."}, websocket); continue

                if await is_user_muted_async(db, team_id, chat_user.author_id, chat_user.role):
                    await manager.send_personal_message(
                        {"type": "error", "detail": "Вы не можете отправлять сообщения (замьючены)."}, websocket);
                    continue

                new_message_db = ChatMessage(
                    team_id=team_id, content=content, author_id=chat_user.author_id,
                    author_display_name=chat_user.display_name, author_role_enum=chat_user.role,
                    timestamp=datetime.now(timezone.utc)  # Явно устанавливаем timestamp
                )
                db.add(new_message_db)
                try:
                    await db.commit();
                    await db.refresh(new_message_db)
                    logger.info(
                        f"Message saved: ID {new_message_db.id} by {chat_user.author_id} ({chat_user.role.value}) in team {team_id}")
                except Exception as db_error:
                    await db.rollback()
                    logger.error(f"WS DB error saving message from user {chat_user.author_id}: {db_error}",
                                 exc_info=True)
                    await manager.send_personal_message({"type": "error", "detail": "Ошибка сохранения сообщения."},
                                                        websocket);
                    continue

                message_to_broadcast = {
                    "id": new_message_db.id, "team_id": new_message_db.team_id, "content": new_message_db.content,
                    "timestamp": new_message_db.timestamp.isoformat(), "author_id": new_message_db.author_id,
                    "author_display_name": new_message_db.author_display_name,
                    "author_role_enum": new_message_db.author_role_enum.value
                }
                await manager.broadcast(message_to_broadcast, team_id)

            except WebSocketDisconnect:
                logger.info(f"WS clean disconnect in loop for user {chat_user.author_id}."); break
            except json.JSONDecodeError:
                await manager.send_personal_message({"type": "error", "detail": "Неверный формат сообщения (JSON)."},
                                                    websocket)
            except Exception as e_loop:
                logger.error(f"WS error during message processing for user {chat_user.author_id}: {e_loop}",
                             exc_info=True)
                try:
                    await manager.send_personal_message(
                        {"type": "error", "detail": f"Внутренняя ошибка сервера: {str(e_loop)[:100]}"}, websocket)
                except:
                    logger.error("WS: Failed to send error message back to client after loop error.")
                # Consider if break is needed here based on error severity

    except WebSocketDisconnect:
        logger.info(f"WS client disconnected (setup/outer) for user {chat_user.author_id if chat_user else 'Unknown'}.")
    except HTTPException as http_exc:
        logger.warning(f"WS connection failed (HTTPException): {http_exc.detail}")  # FastAPI handles closing
    except Exception as e_conn:
        logger.error(
            f"WS unexpected connection error for user {chat_user.author_id if chat_user else 'Unknown'}: {e_conn}",
            exc_info=True)
        if websocket.client_state.value == 3:  # STATE_CONNECTED from starlette.websockets
            try:
                await websocket.close(code=status.WS_1011_INTERNAL_ERROR, reason="Internal server error")
            except:
                pass  # Ignore errors during close on top of existing error
    finally:
        if chat_user and websocket in manager.user_info:  # Проверяем, что websocket еще в user_info
            manager.disconnect(websocket, team_id)
        # db сессия будет закрыта автоматически благодаря Depends(get_db)

# --- END OF FILE routers/chat_router.py ---