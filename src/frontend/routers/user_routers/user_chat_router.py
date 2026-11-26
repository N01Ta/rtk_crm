# --- START OF FILE routers/user_chat_router.py ---

import os
import sys
from typing import List, Optional, Union, Any, Tuple, Dict
from datetime import datetime, timezone

from fastapi import (APIRouter, Depends, HTTPException, status, Query, Request)
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ValidationError, ConfigDict

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import desc, select

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(project_root)

import models
from models import ChatMessage, ChatMute, Command, User, Admin, Creator, Zavodchik, Supervisor, Expert,ChatAuthorRoleEnum

from secur import (

    templates, get_current_user, get_current_zavodchik,
    USER_ACCESS_TOKEN_COOKIE_NAME, ADMIN_ACCESS_TOKEN_COOKIE_NAME,
    CREATOR_ACCESS_TOKEN_COOKIE_NAME, get_token_payload, get_db,
    ALGORITHM, SECRET_KEY
    )

class ChatMessageResponse(BaseModel):
    id: int;
    team_id: int;
    content: str;
    timestamp: datetime;
    author_id: int
    author_display_name: str;
    author_role_enum: ChatAuthorRoleEnum
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


class MuteStatusResponse(BaseModel):
    is_muted: bool;
    reason: Optional[str] = None


import logging

logger = logging.getLogger(__name__)

user_chat_router = APIRouter(prefix="/chat", tags=["User/Zavodchik Chat"])


def get_user_role_and_id(
        current_entity: Union[
            models.User, models.Admin, models.Creator, models.Zavodchik, models.Supervisor, models.Expert]
) -> Tuple[Optional[ChatAuthorRoleEnum], Optional[int]]:
    if isinstance(current_entity, models.User):
        return ChatAuthorRoleEnum.USER, current_entity.id
    elif isinstance(current_entity, models.Admin):
        return ChatAuthorRoleEnum.ADMIN, current_entity.id
    elif isinstance(current_entity, models.Creator):
        return ChatAuthorRoleEnum.CREATOR, current_entity.id
    elif isinstance(current_entity, models.Zavodchik):
        return ChatAuthorRoleEnum.ZAVODCHIK, current_entity.id
    elif isinstance(current_entity, models.Supervisor):
        return ChatAuthorRoleEnum.SUPERVISOR, current_entity.id
    elif isinstance(current_entity, models.Expert):
        return ChatAuthorRoleEnum.EXPERT, current_entity.id
    else:
        logger.error(f"Unknown entity type in get_user_role_and_id: {type(current_entity)}"); return None, None


async def get_chat_api_user_dependency_async(
        request: Request, db: AsyncSession = Depends(get_db)
) -> Union[models.User, models.Admin, models.Zavodchik, models.Creator, models.Supervisor, models.Expert]:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials (chat API)", headers={"WWW-Authenticate": "Bearer"},
    )
    token_to_check = None
    authorization = request.headers.get("Authorization")
    admin_token = request.cookies.get(ADMIN_ACCESS_TOKEN_COOKIE_NAME)
    user_token = request.cookies.get(USER_ACCESS_TOKEN_COOKIE_NAME)
    creator_token = request.cookies.get(CREATOR_ACCESS_TOKEN_COOKIE_NAME)

    if authorization and authorization.startswith("Bearer "):
        token_to_check = authorization.split("Bearer ")[1]; logger.debug("Chat API Auth: Via Authorization header.")
    elif creator_token:
        token_to_check = creator_token; logger.debug("Chat API Auth: Via creator cookie.")
    elif admin_token:
        token_to_check = admin_token; logger.debug("Chat API Auth: Via admin cookie.")
    elif user_token:
        token_to_check = user_token; logger.debug("Chat API Auth: Via user/zavodchik cookie.")

    if token_to_check is None: logger.info("Chat API Auth: No token found."); raise credentials_exception

    payload = get_token_payload(token_to_check)
    if not payload: logger.warning("Chat API Auth: Invalid token payload."); raise credentials_exception

    role_str = payload.get("role");
    user_id = payload.get("id");
    subject = payload.get("sub")
    if not role_str or not user_id or not subject:
        logger.warning(f"Chat API Auth: Token payload missing. Role:{role_str}, ID:{user_id}, Sub:{subject}.");
        raise credentials_exception

    entity_object: Any = None
    try:
        role_enum = ChatAuthorRoleEnum(role_str.lower())
        expected_subject_attr = 'username' if role_enum == ChatAuthorRoleEnum.CREATOR else 'fio'

        # Загружаем с нужными связями, если они понадобятся дальше
        if role_enum == ChatAuthorRoleEnum.ADMIN:
            entity_object = await db.get(models.Admin, user_id, options=[selectinload(models.Admin.team)])
        elif role_enum == ChatAuthorRoleEnum.USER:
            entity_object = await db.get(models.User, user_id, options=[selectinload(models.User.team)])
        elif role_enum == ChatAuthorRoleEnum.ZAVODCHIK:
            entity_object = await db.get(models.Zavodchik, user_id,
                                         options=[selectinload(models.Zavodchik.assigned_teams)])
        elif role_enum == ChatAuthorRoleEnum.CREATOR:
            entity_object = await db.get(models.Creator, user_id)  # У создателя нет команды напрямую в его модели
        elif role_enum == ChatAuthorRoleEnum.SUPERVISOR:
            entity_object = await db.get(models.Supervisor, user_id, options=[selectinload(models.Supervisor.team)])
        elif role_enum == ChatAuthorRoleEnum.EXPERT:
            entity_object = await db.get(models.Expert, user_id, options=[selectinload(models.Expert.assigned_teams)])
        else:
            logger.warning(f"Chat API Auth: Unsupported role '{role_str}' in token."); raise credentials_exception

        if entity_object is None or not hasattr(entity_object, expected_subject_attr) or getattr(entity_object,
                                                                                                 expected_subject_attr) != subject:
            logger.warning(
                f"Chat API Auth: Entity not found or subject mismatch. ID:{user_id}, Role:{role_str}, Sub:{subject}.")
            raise credentials_exception

        logger.debug(f"Chat API Auth dependency successful (async): {subject} (ID:{user_id}, Role:{role_str})")
        return entity_object
    except ValueError:
        logger.warning(
            f"Chat API Auth: Invalid role string '{role_str}' in token payload."); raise credentials_exception
    except Exception as e:
        logger.error(f"Chat API Auth DB error fetching entity {user_id} ({role_str}): {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Database error during chat authentication")


@user_chat_router.get("/page", response_class=HTMLResponse, name="user_chat_page")
async def get_user_shoutbox_page(
        request: Request,
        user_from_dep: Optional[models.User] = Depends(get_current_user),
        zavodchik_from_dep: Optional[models.Zavodchik] = Depends(get_current_zavodchik),
        db: AsyncSession = Depends(get_db)
):
    current_entity: Union[models.User, models.Zavodchik, HTMLResponse]
    auth_token_cookie_to_use = USER_ACCESS_TOKEN_COOKIE_NAME

    if isinstance(user_from_dep, models.User):
        current_entity = user_from_dep
    elif isinstance(zavodchik_from_dep, models.Zavodchik):
        current_entity = zavodchik_from_dep
    elif isinstance(user_from_dep, HTMLResponse):
        return user_from_dep
    elif isinstance(zavodchik_from_dep, HTMLResponse):
        return zavodchik_from_dep
    else:
        logger.warning("Chat page: No valid user or zavodchik found. Redirecting to login.")
        try:
            login_url = request.url_for('user_login_page')
        except:
            login_url = "/"  # Fallback, если user_login_page не определен
        return RedirectResponse(url=login_url, status_code=status.HTTP_303_SEE_OTHER)

    auth_token = request.cookies.get(auth_token_cookie_to_use)
    if not auth_token:
        logger.warning(
            f"Auth token cookie '{auth_token_cookie_to_use}' missing for entity ID {current_entity.id}. Redirecting.")
        try:
            login_url = request.url_for('user_login_page')
        except:
            login_url = "/"
        return RedirectResponse(url=login_url, status_code=status.HTTP_303_SEE_OTHER)

    user_role, user_id = get_user_role_and_id(current_entity)
    if user_role is None or user_id is None:
        logger.error(f"Could not determine role/ID for type {type(current_entity)} for chat page.")
        # Не редиректим, а возвращаем ошибку, т.к. это уже после успешной аутентификации
        return HTMLResponse(content="<h1>Внутренняя ошибка: не удалось определить роль пользователя.</h1>",
                            status_code=500)

    team_id: Optional[int] = None;
    team_name: str = "Неизвестно"
    display_name = getattr(current_entity, 'fio', 'Пользователь')

    if user_role == ChatAuthorRoleEnum.USER and isinstance(current_entity, models.User):
        # get_current_user должен был загрузить current_entity.team
        if current_entity.team:
            team_id, team_name = current_entity.team.id, current_entity.team.name
        elif current_entity.team_id:  # Если team_id есть, но team не загружен
            team_obj = await db.get(models.Command, current_entity.team_id)
            if team_obj: team_id, team_name = team_obj.id, team_obj.name
    elif user_role == ChatAuthorRoleEnum.ZAVODCHIK and isinstance(current_entity, models.Zavodchik):
        # get_current_zavodchik должен был загрузить current_entity.assigned_teams
        if current_entity.assigned_teams:
            first_team = current_entity.assigned_teams[0]
            team_id, team_name = first_team.id, first_team.name
        else:  # Загружаем, если не было
            zav_with_teams = await db.get(models.Zavodchik, user_id,
                                          options=[selectinload(models.Zavodchik.assigned_teams)])
            if zav_with_teams and zav_with_teams.assigned_teams:
                first_team = zav_with_teams.assigned_teams[0]
                team_id, team_name = first_team.id, first_team.name
            else:
                logger.warning(f"Zavodchik {user_id} has no assigned teams for chat page.")
                return HTMLResponse(content="<h1>Ошибка: Заводчик не привязан ни к одной команде. Чат недоступен.</h1>",
                                    status_code=400)

    if not team_id:
        logger.error(f"User/Zavodchik {user_id} ({user_role.value}) without resolvable team_id for chat page.")
        return HTMLResponse(content="<h1>Ошибка: Не удалось определить команду для чата.</h1>", status_code=400)

    user_chat_data = {"id": user_id, "fio": display_name, "role": user_role.value, "team_id": team_id,
                      "team_name": team_name, "auth_token": auth_token}
    context = {"request": request, "user_chat_data": user_chat_data}
    logger.info(f"Rendering chat page for {user_role.value} {user_id}, team {team_id}")
    return templates.TemplateResponse("user_shoutbox.html", context)


@user_chat_router.get(
    "/api/chat/messages",  # <--- ИСПРАВЛЕН ПУТЬ
    response_model=List[ChatMessageResponse],
    summary="История сообщений своей команды"
)
async def get_chat_messages_user_api(
        limit: int = Query(50, ge=1, le=200),
        current_api_entity: Union[
            models.User, models.Admin, models.Zavodchik, models.Creator, models.Supervisor, models.Expert] = Depends(
            get_chat_api_user_dependency_async),
        db: AsyncSession = Depends(get_db)
):
    user_role, user_id = get_user_role_and_id(current_api_entity)
    if user_role is None or user_id is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Внутренняя ошибка определения пользователя.")

    team_id: Optional[int] = None
    if isinstance(current_api_entity, (models.User, models.Admin, models.Supervisor)):
        team_id = current_api_entity.team_id
    elif isinstance(current_api_entity, (models.Zavodchik, models.Expert)):
        # get_chat_api_user_dependency_async должен был загрузить assigned_teams
        if current_api_entity.assigned_teams: team_id = current_api_entity.assigned_teams[0].id
    elif isinstance(current_api_entity, models.Creator):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Создатель должен использовать другой эндпоинт с указанием team_id.")

    if not team_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Не удалось определить команду для запроса истории.")

    try:
        messages_stmt = select(models.ChatMessage).filter_by(team_id=team_id) \
            .order_by(desc(models.ChatMessage.timestamp)).limit(limit)
        messages_db = (await db.execute(messages_stmt)).scalars().all()
        return [ChatMessageResponse.model_validate(msg) for msg in messages_db[::-1]]
    except Exception as e:
        logger.error(f"API Error fetching/processing chat history for user {user_id}, team {team_id}: {e}",
                     exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка получения истории сообщений.")


@user_chat_router.get(
    "/api/chat/mute_status",  # <--- ИСПРАВЛЕН ПУТЬ
    response_model=MuteStatusResponse,
    summary="Проверить статус мьюта"
)
async def check_my_mute_status_api(
        current_api_entity: Union[
            models.User, models.Admin, models.Zavodchik, models.Creator, models.Supervisor, models.Expert] = Depends(
            get_chat_api_user_dependency_async),
        db: AsyncSession = Depends(get_db)
):
    user_role, user_id = get_user_role_and_id(current_api_entity)
    if user_role is None or user_id is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Внутренняя ошибка определения пользователя.")

    team_id: Optional[int] = None
    if isinstance(current_api_entity, (models.User, models.Admin, models.Supervisor)):
        team_id = current_api_entity.team_id
    elif isinstance(current_api_entity, (models.Zavodchik, models.Expert)):
        if current_api_entity.assigned_teams: team_id = current_api_entity.assigned_teams[0].id
    elif isinstance(current_api_entity, models.Creator):
        return MuteStatusResponse(is_muted=False)

    if not team_id:
        return MuteStatusResponse(is_muted=False)

    try:
        stmt = select(models.ChatMute).filter_by(team_id=team_id, muted_author_id=user_id,
                                                 muted_author_role_enum=user_role)
        mute_record_db = (await db.execute(stmt)).scalar_one_or_none()
        response_data = MuteStatusResponse(is_muted=mute_record_db is not None,
                                           reason=mute_record_db.reason if mute_record_db else None)
        logger.debug(
            f"API /api/chat/mute_status: Returning for user {user_id}, team {team_id}: muted={response_data.is_muted}")
        return response_data
    except Exception as e:
        logger.error(f"Error checking mute status for user {user_id}, team {team_id}: {e}", exc_info=True)
        return MuteStatusResponse(is_muted=False)  # В случае ошибки БД считаем, что не замьючен

# --- END OF FILE routers/user_chat_router.py ---