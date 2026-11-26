# --- START OF FILE routers/admin_routers/admin_chat_router.py ---

import os
import sys
# import json # json не используется напрямую
from typing import List, Optional, Union, Any
from datetime import datetime, timezone  # Добавил timezone

from fastapi import (APIRouter, Depends, HTTPException, status, Body, Query, Path, Request)
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator, ValidationError, ConfigDict  # Убрал Json

from sqlalchemy.ext.asyncio import AsyncSession  # Замена Session
from sqlalchemy.orm import selectinload
from sqlalchemy import desc, delete, select, func  # func не используется напрямую здесь

# --- Add path and Import dependencies ---
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.append(project_root)

from secur import get_db, get_current_admin, templates, ADMIN_ACCESS_TOKEN_COOKIE_NAME  # SessionLocal убран
import models
from models import ChatAuthorRoleEnum, ChatMessage, ChatMute, Command, User, Admin, Creator, Zavodchik, Supervisor, \
    Expert

import logging

logger = logging.getLogger(__name__)

admin_chat_router = APIRouter(
    prefix="/admin/chat",
    tags=["Admin Chat"]
)


# --- Pydantic Models ---
class ChatMessageResponse(BaseModel):
    id: int;
    team_id: int;
    content: str;
    timestamp: datetime;
    author_id: int
    author_display_name: str;
    author_role_enum: ChatAuthorRoleEnum
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


class ChatMutePayload(BaseModel):
    user_to_mute_id: int = Field(..., description="ID пользователя для мьюта", ge=1)
    user_to_mute_role: ChatAuthorRoleEnum = Field(..., description="Роль пользователя для мьюта")
    reason: Optional[str] = Field(None, max_length=255, description="Причина мьюта")

    @field_validator('user_to_mute_role')
    @classmethod
    def role_cannot_be_admin_or_creator(cls, v: ChatAuthorRoleEnum):
        if v in [ChatAuthorRoleEnum.ADMIN, ChatAuthorRoleEnum.CREATOR]:
            raise ValueError('Администраторы не могут мьютить других администраторов или создателя.')
        return v


class ChatUnmutePayload(BaseModel):
    user_to_unmute_id: int = Field(..., description="ID пользователя для размьюта", ge=1)
    user_to_unmute_role: ChatAuthorRoleEnum = Field(..., description="Роль пользователя для размьюта")


class MutedUserInfo(BaseModel):
    team_id: int;
    muted_author_id: int;
    muted_author_role_enum: ChatAuthorRoleEnum
    muted_author_display_name: Optional[str] = "Неизвестно";
    muted_at: datetime
    reason: Optional[str] = None;
    muted_by_id: int;
    muted_by_role_enum: ChatAuthorRoleEnum
    muted_by_display_name: Optional[str] = "Неизвестно"
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


class SimpleSuccessResponse(BaseModel):
    success: bool = True;
    message: Optional[str] = None


# --- Helper function to get display name ---
async def get_display_name_async(db: AsyncSession, author_id: int, author_role: ChatAuthorRoleEnum) -> Optional[str]:
    obj: Any = None  # Для типизации
    try:
        if author_role == ChatAuthorRoleEnum.USER:
            obj = await db.get(models.User, author_id)
        elif author_role == ChatAuthorRoleEnum.ADMIN:
            obj = await db.get(models.Admin, author_id)
        elif author_role == ChatAuthorRoleEnum.CREATOR:
            obj = await db.get(models.Creator, author_id); return obj.username if obj else None
        elif author_role == ChatAuthorRoleEnum.ZAVODCHIK:
            obj = await db.get(models.Zavodchik, author_id)
        elif author_role == ChatAuthorRoleEnum.SUPERVISOR:
            obj = await db.get(models.Supervisor, author_id)
        elif author_role == ChatAuthorRoleEnum.EXPERT:
            obj = await db.get(models.Expert, author_id)
        return obj.fio if obj and hasattr(obj, 'fio') else None
    except Exception as e:
        logger.error(f"Async error in get_display_name for id={author_id}, role={author_role}: {e}", exc_info=True)
    return None


# --- Helper function to check team membership ---
async def check_author_team_membership_async(db: AsyncSession, author_id: int, author_role: ChatAuthorRoleEnum,
                                             expected_team_id: int) -> bool:
    if not expected_team_id: return False
    obj: Any = None
    try:
        if author_role == ChatAuthorRoleEnum.USER:
            obj = await db.get(models.User, author_id)
        elif author_role == ChatAuthorRoleEnum.ADMIN:
            obj = await db.get(models.Admin, author_id)
        elif author_role == ChatAuthorRoleEnum.SUPERVISOR:
            obj = await db.get(models.Supervisor, author_id)
        if obj and hasattr(obj, 'team_id'):
            return obj.team_id == expected_team_id

        elif author_role == ChatAuthorRoleEnum.ZAVODCHIK:
            zav_stmt = select(models.Zavodchik).options(selectinload(models.Zavodchik.assigned_teams)).filter_by(
                id=author_id)
            zav = (await db.execute(zav_stmt)).scalar_one_or_none()
            return zav and any(team.id == expected_team_id for team in zav.assigned_teams)
        elif author_role == ChatAuthorRoleEnum.EXPERT:
            exp_stmt = select(models.Expert).options(selectinload(models.Expert.assigned_teams)).filter_by(id=author_id)
            exp = (await db.execute(exp_stmt)).scalar_one_or_none()
            return exp and any(team.id == expected_team_id for team in exp.assigned_teams)
        elif author_role == ChatAuthorRoleEnum.CREATOR:
            return True
    except Exception as e:
        logger.error(
            f"Async error checking team membership for id={author_id}, role={author_role}, team={expected_team_id}: {e}",
            exc_info=True)
    return False


# --- Template Rendering Route ---
@admin_chat_router.get("/page", response_class=HTMLResponse, name="admin_chat_page")
async def get_admin_shoutbox_page(
        request: Request,
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin),
        db: AsyncSession = Depends(get_db)
):
    if not isinstance(admin_dependency, models.Admin): return admin_dependency  # Это HTMLResponse
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    if not current_admin.team_id:
        logger.error(f"Admin {admin_fio_for_log} (ID: {current_admin.id}) tried to access chat page without team_id.")
        # Можно вернуть шаблон ошибки
        return HTMLResponse(content="<h1>Ошибка: Вы не привязаны к команде. Чат недоступен.</h1>", status_code=400)

    # get_current_admin должен загружать current_admin.team
    team_obj = current_admin.team
    if not team_obj: team_obj = await db.get(models.Command, current_admin.team_id)  # Загружаем, если не было

    if not team_obj:
        logger.error(f"Team not found for admin {admin_fio_for_log} (team_id: {current_admin.team_id}).")
        return HTMLResponse(content=f"<h1>Ошибка: Команда с ID {current_admin.team_id} не найдена.</h1>",
                            status_code=404)

    auth_token = request.cookies.get(ADMIN_ACCESS_TOKEN_COOKIE_NAME)
    if not auth_token:  # Эта проверка дублирует логику get_current_admin, но на всякий случай
        logger.error(
            f"Admin {admin_fio_for_log} chat page: Auth token cookie '{ADMIN_ACCESS_TOKEN_COOKIE_NAME}' not found.")
        # Редирект на логин, если get_current_admin не сделал этого
        login_url = request.url_for('admin_login_page') if 'admin_login_page' in request.app.router.routes else "/admin"
        return RedirectResponse(url=login_url, status_code=status.HTTP_303_SEE_OTHER)

    admin_chat_data = {
        "id": current_admin.id, "fio": admin_fio_for_log, "role": ChatAuthorRoleEnum.ADMIN.value,
        "team_id": current_admin.team_id, "team_name": team_obj.name, "auth_token": auth_token,
    }
    context = {"request": request, "admin_chat_data": admin_chat_data}
    logger.info(f"Rendering chat page for admin {admin_fio_for_log}, team {current_admin.team_id}")
    return templates.TemplateResponse("admin_shoutbox.html", context)


# --- API Endpoints for Admin Chat Actions ---
@admin_chat_router.get("/messages", response_model=List[ChatMessageResponse],
                       summary="Получить историю сообщений чата команды")
async def get_chat_messages_admin(
        limit: int = Query(50, ge=1, le=200),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin),
        db: AsyncSession = Depends(get_db)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                           detail="Not authenticated")
    current_admin: models.Admin = admin_dependency
    if not current_admin.team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                                      detail="Администратор не привязан к команде.")

    messages_stmt = select(models.ChatMessage).filter_by(team_id=current_admin.team_id) \
        .order_by(desc(models.ChatMessage.timestamp)).limit(limit)
    messages_db = (await db.execute(messages_stmt)).scalars().all()
    return [ChatMessageResponse.model_validate(msg) for msg in messages_db[::-1]]  # Переворачиваем для отображения


@admin_chat_router.post("/mute", response_model=SimpleSuccessResponse, status_code=status.HTTP_201_CREATED,
                        summary="Замьютить пользователя")
async def mute_chat_user_admin(
        payload: ChatMutePayload,
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin),
        db: AsyncSession = Depends(get_db)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                           detail="Not authenticated")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Администратор не привязан к команде.")

    target_role, target_id = payload.user_to_mute_role, payload.user_to_mute_id
    if target_role == ChatAuthorRoleEnum.ADMIN and target_id == current_admin.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Вы не можете замьютить самого себя.")

    target_display_name = await get_display_name_async(db, target_id, target_role)
    if not target_display_name:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            f"Целевой пользователь (Роль: {target_role.value}, ID: {target_id}) не найден.")
    if not await check_author_team_membership_async(db, target_id, target_role, team_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Нельзя замьютить пользователя не из вашей команды.")

    existing_mute_stmt = select(models.ChatMute).filter_by(team_id=team_id, muted_author_id=target_id,
                                                           muted_author_role_enum=target_role)
    if (await db.execute(existing_mute_stmt)).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Этот пользователь уже замьючен.")

    new_mute_db = models.ChatMute(
        team_id=team_id, muted_author_id=target_id, muted_author_role_enum=target_role,
        muted_by_id=current_admin.id, muted_by_role_enum=ChatAuthorRoleEnum.ADMIN,
        reason=payload.reason, muted_at=datetime.now(timezone.utc)  # Явно устанавливаем время
    )
    db.add(new_mute_db)
    try:
        await db.commit()
        logger.info(
            f"Admin {admin_fio_for_log} muted {target_role.value} {target_display_name} (ID:{target_id}) in team {team_id}.")
        return SimpleSuccessResponse(
            message=f"Пользователь '{target_display_name}' ({target_role.value}) успешно замьючен.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Failed to mute user by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка базы данных при мьюте.")


@admin_chat_router.post("/unmute", response_model=SimpleSuccessResponse, summary="Размьютить пользователя")
async def unmute_chat_user_admin(
        payload: ChatUnmutePayload,
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin),
        db: AsyncSession = Depends(get_db)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                           detail="Not authenticated")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Администратор не привязан к команде.")

    target_role, target_id = payload.user_to_unmute_role, payload.user_to_unmute_id

    mute_stmt = select(models.ChatMute).filter_by(team_id=team_id, muted_author_id=target_id,
                                                  muted_author_role_enum=target_role)
    mute_record_db = (await db.execute(mute_stmt)).scalar_one_or_none()

    if not mute_record_db:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            detail="Пользователь не найден в списке замьюченных или уже размьючен.")

    # Доп. проверка: админ не может размьютить того, кого замьютил CREATOR, если сам не CREATOR
    if mute_record_db.muted_by_role_enum == ChatAuthorRoleEnum.CREATOR and current_admin.permission_level != 0:  # Предполагаем, что 0 - уровень Creator-а
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Только Создатель может снять этот мьют.")

    await db.delete(mute_record_db)
    try:
        await db.commit()
        target_display_name = await get_display_name_async(db, target_id, target_role) or f"ID:{target_id}"
        logger.info(f"Admin {admin_fio_for_log} unmuted {target_role.value} {target_display_name} in team {team_id}.")
        return SimpleSuccessResponse(
            message=f"Пользователь '{target_display_name}' ({target_role.value}) успешно размьючен.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Failed to unmute user by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка базы данных при размьюте.")


@admin_chat_router.get("/muted_users", response_model=List[MutedUserInfo],
                       summary="Получить список замьюченных пользователей")
async def get_muted_users_admin(
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin),
        db: AsyncSession = Depends(get_db)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                           detail="Not authenticated")
    current_admin: models.Admin = admin_dependency
    if not current_admin.team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                                      detail="Администратор не привязан к команде.")

    mutes_stmt = select(models.ChatMute).filter_by(team_id=current_admin.team_id).order_by(
        desc(models.ChatMute.muted_at))
    mutes_db = (await db.execute(mutes_stmt)).scalars().all()

    response_list = []
    if not mutes_db: return response_list

    # Собираем ID и роли для пакетного получения имен
    authors_to_fetch = set()
    for m_db in mutes_db:
        authors_to_fetch.add((m_db.muted_author_id, m_db.muted_author_role_enum))
        authors_to_fetch.add((m_db.muted_by_id, m_db.muted_by_role_enum))

    display_names_cache = {}
    for author_id_val, author_role_val in authors_to_fetch:
        display_names_cache[(author_id_val, author_role_val)] = await get_display_name_async(db, author_id_val,
                                                                                             author_role_val)

    for mute_db_obj in mutes_db:
        muted_info_resp = MutedUserInfo.model_validate(mute_db_obj)  # Pydantic V2
        muted_info_resp.muted_author_display_name = display_names_cache.get(
            (mute_db_obj.muted_author_id, mute_db_obj.muted_author_role_enum),
            f"ID:{mute_db_obj.muted_author_id} ({mute_db_obj.muted_author_role_enum.value})"
        )
        muted_info_resp.muted_by_display_name = display_names_cache.get(
            (mute_db_obj.muted_by_id, mute_db_obj.muted_by_role_enum),
            f"ID:{mute_db_obj.muted_by_id} ({mute_db_obj.muted_by_role_enum.value})"
        )
        response_list.append(muted_info_resp)
    return response_list


@admin_chat_router.delete("/message/{message_id}", response_model=SimpleSuccessResponse, summary="Удалить сообщение")
async def delete_chat_message_admin(
        message_id: int = Path(..., ge=1),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin),
        db: AsyncSession = Depends(get_db)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                           detail="Not authenticated")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Администратор не привязан к команде.")

    message_db_obj = await db.get(models.ChatMessage, message_id)
    if not message_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Сообщение не найдено.")
    if message_db_obj.team_id != team_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Нельзя удалить сообщение из другой команды.")

    can_delete = False
    if message_db_obj.author_role_enum == ChatAuthorRoleEnum.USER:
        can_delete = True
    elif message_db_obj.author_role_enum == ChatAuthorRoleEnum.ADMIN and message_db_obj.author_id == current_admin.id:
        can_delete = True
    # Расширить права, если админы L3+ могут удалять сообщения других админов L1/2 в своей команде (осторожно!)
    # elif current_admin.permission_level >= 3 and message_db_obj.author_role_enum == ChatAuthorRoleEnum.ADMIN: can_delete = True

    if not can_delete:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="У вас нет прав на удаление этого сообщения.")

    await db.delete(message_db_obj)
    try:
        await db.commit()
        logger.info(f"Admin {admin_fio_for_log} deleted message {message_id} from team {team_id}.")
        return SimpleSuccessResponse(message="Сообщение успешно удалено.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Failed to delete message {message_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка базы данных при удалении сообщения.")

# --- END OF FILE routers/admin_routers/admin_chat_router.py ---