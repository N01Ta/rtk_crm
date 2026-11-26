# --- START OF FILE creator.py ---

from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, File, UploadFile, BackgroundTasks, Query, Path)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator, ConfigDict, \
    ValidationError
from typing import List, Optional, Dict, Any, Union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker, selectinload, Session as SyncSession # Added SyncSession for type hint
from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy import func as sql_func, exists, delete, insert, desc, select
import os
import sys
import pandas as pd
import logging
import shutil
from datetime import timedelta, datetime, timezone
import asyncio
import enum

# --- Add path and Import dependencies ---
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Assuming models.py is in the same directory or accessible via sys.path
import models

# Stubs for admin_chat_router imports if they are not available in this context
try:
    from admin_routers.admin_chat_router import (
        ChatMessageResponse as AdminChatMessageResponse, # Alias to avoid conflict
        # ChatMutePayload, # Not directly used here, CreatorChatMutePayload is defined
        SimpleSuccessResponse as AdminChatSimpleSuccessResponse, # Alias
        get_display_name_async as get_chat_user_display_name_async # Alias
    )
except ImportError as e:
    logging.warning(f"Could not import from admin_chat_router, using stubs: {e}")

    class AdminChatMessageResponse(BaseModel): # Renamed from ChatMessageResponse
        id: int; content: str; timestamp: datetime; author_id: int; author_display_name: str; author_role_enum: str; team_id: int; model_config = ConfigDict(from_attributes=True)

    class AdminChatSimpleSuccessResponse(BaseModel): # Renamed from SimpleSuccessResponse
        success: bool = True; message: Optional[str] = None

    async def get_chat_user_display_name_async(db_session: AsyncSession, author_id: int, author_role: models.ChatAuthorRoleEnum) -> str:
        # Fallback display name logic if actual function is not available
        # This should ideally query the respective tables based on role
        name_map = {
            models.ChatAuthorRoleEnum.USER: (models.User, "fio"),
            models.ChatAuthorRoleEnum.ADMIN: (models.Admin, "fio"),
            models.ChatAuthorRoleEnum.CREATOR: (models.Creator, "username"),
            models.ChatAuthorRoleEnum.EXPERT: (models.Expert, "fio"),
            models.ChatAuthorRoleEnum.SUPERVISOR: (models.Supervisor, "fio"),
            models.ChatAuthorRoleEnum.ZAVODCHIK: (models.Zavodchik, "fio"),
        }
        if author_role in name_map:
            model_class, field_name = name_map[author_role]
            obj = await db_session.get(model_class, author_id)
            if obj:
                return getattr(obj, field_name, f"Unknown {author_role.value}")
        return f"Unknown {author_role.value} {author_id}"


from secur import (
    templates,
    get_db,
    create_access_token,
    get_current_creator,
    ACCESS_TOKEN_EXPIRE_MINUTES,
    ensure_creator_exists,
    CREATOR_ACCESS_TOKEN_COOKIE_NAME,
    ADMIN_ACCESS_TOKEN_COOKIE_NAME,
    USER_ACCESS_TOKEN_COOKIE_NAME
)


try:
    from database import URL_DATABASE
except ImportError:
    URL_DATABASE = "postgresql+psycopg2://user:password@host:port/database" # Fallback
    logging.warning("WARN: Could not import URL_DATABASE from database.py, using fallback for background task.")

logger = logging.getLogger(__name__)
creator_router = APIRouter()


# --- Pydantic Models ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True
    message: Optional[str] = None


class TeamBase(BaseModel): name: str = Field(..., min_length=1)
class TeamCreate(TeamBase): pass
class TeamUpdate(TeamBase): pass
class TeamResponse(TeamBase): id: int; model_config = ConfigDict(from_attributes=True)


class AdminBase(BaseModel):
    fio: str = Field(..., min_length=1)
    team_id: int
    permission_level: int = Field(default=1, ge=1, le=3)
    phone_number: Optional[str] = Field(None)
    telegram: Optional[str] = Field(None)

    @field_validator('phone_number', mode='before')
    @classmethod
    def format_phone_number(cls, v: Any) -> Optional[str]:
        if v is None or str(v).strip() == "": return None
        digits = "".join(filter(str.isdigit, str(v)))
        if len(digits) == 11 and (digits.startswith('8') or digits.startswith('7')): return '+7' + digits[1:]
        if len(digits) == 10: return '+7' + digits
        if digits.startswith('7') and len(digits) > 10: return '+' + digits # For numbers like +77...
        return str(v) # Fallback if format is unexpected

class AdminCreate(AdminBase):
    password: str = Field(..., min_length=4)
    phone_number: str = Field(..., description="Номер телефона обязателен при создании")
    telegram: str = Field(..., description="Telegram обязателен при создании")

class AdminUpdate(BaseModel): # Allows partial updates
    fio: Optional[str] = Field(None, min_length=1)
    team_id: Optional[int] = Field(None, ge=1)
    permission_level: Optional[int] = Field(None, ge=1, le=3)
    phone_number: Optional[str] = None
    telegram: Optional[str] = None
    password: Optional[str] = Field(None, min_length=4, description="Оставьте пустым, чтобы не менять")

    @field_validator('phone_number', mode='before')
    @classmethod
    def format_update_phone_number(cls, v: Any) -> Optional[str]:
        return AdminBase.format_phone_number(v)

class AdminResponse(AdminBase):
    id: int
    team: Optional[TeamResponse] = None
    model_config = ConfigDict(from_attributes=True)


class SupervisorBase(BaseModel):
    fio: str = Field(..., min_length=1)
    phone_number: Optional[str] = Field(None)
    telegram: Optional[str] = Field(None)
    team_id: int = Field(..., ge=1)

    @field_validator('phone_number', mode='before')
    @classmethod
    def format_phone_number(cls, v: Any) -> Optional[str]:
        return AdminBase.format_phone_number(v)

class SupervisorCreate(SupervisorBase):
    password: str = Field(..., min_length=4)
    phone_number: str = Field(..., description="Номер телефона обязателен при создании")
    telegram: str = Field(..., description="Telegram обязателен при создании")

class SupervisorUpdate(BaseModel):
    fio: Optional[str] = Field(None, min_length=1)
    phone_number: Optional[str] = None
    telegram: Optional[str] = None
    team_id: Optional[int] = Field(None, ge=1)
    password: Optional[str] = Field(None, min_length=4, description="Оставьте пустым, чтобы не менять")

    @field_validator('phone_number', mode='before')
    @classmethod
    def format_update_phone_number(cls, v: Any) -> Optional[str]:
        return SupervisorBase.format_phone_number(v)

class SupervisorResponse(SupervisorBase):
    id: int
    team: Optional[TeamResponse] = None
    model_config = ConfigDict(from_attributes=True)


class ExpertBase(BaseModel):
    fio: str = Field(..., min_length=1)
    phone_number: Optional[str] = Field(None)
    telegram: Optional[str] = Field(None)

    @field_validator('phone_number', mode='before')
    @classmethod
    def format_phone_number(cls, v: Any) -> Optional[str]:
        return AdminBase.format_phone_number(v)

class ExpertCreate(ExpertBase):
    password: str = Field(..., min_length=4)
    phone_number: str = Field(..., description="Номер телефона обязателен при создании")
    telegram: str = Field(..., description="Telegram обязателен при создании")

class ExpertUpdate(BaseModel):
    fio: Optional[str] = Field(None, min_length=1)
    phone_number: Optional[str] = None
    telegram: Optional[str] = None
    password: Optional[str] = Field(None, min_length=4, description="Оставьте пустым, чтобы не менять")

    @field_validator('phone_number', mode='before')
    @classmethod
    def format_update_phone_number(cls, v: Any) -> Optional[str]:
        return ExpertBase.format_phone_number(v)

class ExpertResponse(ExpertBase):
    id: int
    model_config = ConfigDict(from_attributes=True)


class ExpertTeamAssignmentRequest(BaseModel): expert_id: int = Field(..., ge=1); team_ids: List[int] = Field(default_factory=list)
class ExpertAssignmentResponse(BaseModel): expert_id: int; assigned_team_ids: List[int]


class ZavodchikBase(BaseModel):
    fio: str = Field(..., min_length=1)
    phone_number: Optional[str] = Field(None)
    telegram: Optional[str] = Field(None)

    @field_validator('phone_number', mode='before')
    @classmethod
    def format_phone_number(cls, v: Any) -> Optional[str]:
         return AdminBase.format_phone_number(v)

class ZavodchikCreate(ZavodchikBase): password: str = Field(..., min_length=4)
# No phone/telegram requirement for Zavodchik on creation as per original HTML form

class ZavodchikUpdate(BaseModel):
    fio: Optional[str] = Field(None, min_length=1)
    phone_number: Optional[str] = None
    telegram: Optional[str] = None
    password: Optional[str] = Field(None, min_length=4, description="Оставьте пустым, чтобы не менять") # Added password update

    @field_validator('phone_number', mode='before')
    @classmethod
    def format_update_phone_number(cls, v: Any) -> Optional[str]:
        return ZavodchikBase.format_phone_number(v)

class ZavodchikResponse(ZavodchikBase): id: int; model_config = ConfigDict(from_attributes=True)


class ZavodchikTeamAssignmentRequest(BaseModel): zavodchik_id: int = Field(..., ge=1); team_ids: List[int] = Field(default_factory=list)
class ZavodchikAssignmentResponse(BaseModel): zavodchik_id: int; assigned_team_ids: List[int]


# Pydantic models for Creator Chat
class ChatMessageResponse(BaseModel): # This is for Creator's panel, distinct from AdminChatMessageResponse if needed
    id: int
    content: str
    timestamp: datetime
    author_id: int
    author_display_name: str
    author_role_enum: str # Value from models.ChatAuthorRoleEnum
    team_id: int
    model_config = ConfigDict(from_attributes=True)

class CreatorChatMutePayload(BaseModel):
    team_id: int = Field(..., description="ID команды, в которой нужно замьютить", ge=1)
    user_to_mute_id: int = Field(..., description="ID пользователя/роли для мьюта", ge=1)
    user_to_mute_role: str = Field(..., description="Роль для мьюта (должна быть значением из ChatAuthorRoleEnum)")
    reason: Optional[str] = Field(None, max_length=255, description="Причина мьюта")

    @field_validator('user_to_mute_role')
    def validate_role_enum_value(cls, v):
        try:
            # Ensure v is a valid value from the enum
            return models.ChatAuthorRoleEnum(v).value
        except ValueError:
            raise ValueError(f"Invalid role: {v}. Must be one of {', '.join([e.value for e in models.ChatAuthorRoleEnum])}")

# --- Login / Panel Routes ---
@creator_router.get("/creator", response_class=HTMLResponse, name="creator_login_page")
async def creator_login_page(request: Request, db: AsyncSession = Depends(get_db)):
    try:
        creator_username = os.getenv("CREATOR_USERNAME", "creator")
        creator_password = os.getenv("CREATOR_PASSWORD")
        if creator_password:
            await ensure_creator_exists(db, creator_username, creator_password)
            await db.commit()
        else:
            logger.warning("CREATOR_PASSWORD is not set; skipping creator bootstrap")
    except Exception as e:
        await db.rollback()
        logger.error(f"Failed to ensure creator exists on login page load: {e}", exc_info=True)

    response = templates.TemplateResponse("login_creator.html", {"request": request, "msg": "Введите данные Создателя"})
    response.delete_cookie(CREATOR_ACCESS_TOKEN_COOKIE_NAME, path="/")
    response.delete_cookie(ADMIN_ACCESS_TOKEN_COOKIE_NAME, path="/")
    response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
    return response


@creator_router.post("/creator/login", name="creator_login_action")
async def creator_login_action(
        request: Request, username: str = Form(...), password: str = Form(...),
        db: AsyncSession = Depends(get_db)
):
    stmt = select(models.Creator).filter(models.Creator.username == username)
    creator = (await db.execute(stmt)).scalar_one_or_none()

    if creator and creator.password == password: # In a real app, use hashed passwords
        access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
        token = create_access_token(data={"sub": creator.username, "id": creator.id, "role": "creator"},
                                    expires_delta=access_token_expires)
        try:
            redirect_url = request.url_for('creator_panel_page')
        except Exception:
            redirect_url = "/creator/panel"
        final_response = RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)
        final_response.set_cookie(key=CREATOR_ACCESS_TOKEN_COOKIE_NAME, value=token, httponly=True,
                                  max_age=int(access_token_expires.total_seconds()), path="/", samesite="Lax")
        logger.info(f"Creator {username} logged in successfully.")
        return final_response
    else:
        logger.warning(f"Failed login attempt for creator: {username}")
        return templates.TemplateResponse("login_creator.html",
                                          {"request": request, "msg": "Неверный логин или пароль"},
                                          status_code=status.HTTP_401_UNAUTHORIZED)


@creator_router.get("/creator/panel", response_class=HTMLResponse, name="creator_panel_page")
async def creator_panel_page(
        request: Request,
        creator_dependency: Union[models.Creator, HTMLResponse] = Depends(get_current_creator),
        db: AsyncSession = Depends(get_db)
):
    if not isinstance(creator_dependency, models.Creator): return creator_dependency
    current_creator: models.Creator = creator_dependency

    auth_token = request.cookies.get(CREATOR_ACCESS_TOKEN_COOKIE_NAME)
    if not auth_token:
        logger.warning("Creator auth token cookie missing on panel page. Redirecting.")
        try: login_url = request.url_for('creator_login_page')
        except: login_url = "/creator"
        response = RedirectResponse(url=login_url, status_code=status.HTTP_303_SEE_OTHER)
        response.delete_cookie(CREATOR_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return response

    try:
        teams_stmt = select(models.Command).order_by(models.Command.name)
        admins_stmt = select(models.Admin).options(selectinload(models.Admin.team)).order_by(models.Admin.fio)
        supervisors_stmt = select(models.Supervisor).options(selectinload(models.Supervisor.team)).order_by(models.Supervisor.fio)
        experts_stmt = select(models.Expert).options(selectinload(models.Expert.assigned_teams)).order_by(models.Expert.fio)
        zavodchiki_stmt = select(models.Zavodchik).options(selectinload(models.Zavodchik.assigned_teams)).order_by(models.Zavodchik.fio)

        results = await asyncio.gather(
            db.execute(teams_stmt), db.execute(admins_stmt), db.execute(supervisors_stmt),
            db.execute(experts_stmt), db.execute(zavodchiki_stmt)
        )
        teams_db = results[0].scalars().all()
        admins_db = results[1].scalars().all()
        supervisors_db = results[2].scalars().all()
        experts_db = results[3].scalars().all()
        zavodchiki_db = results[4].scalars().all()

        teams_resp = [TeamResponse.model_validate(t) for t in teams_db]
        admins_resp = [AdminResponse.model_validate(a) for a in admins_db]
        supervisors_resp = [SupervisorResponse.model_validate(s) for s in supervisors_db]
        experts_resp = [ExpertResponse.model_validate(e) for e in experts_db]
        zavodchiki_resp = [ZavodchikResponse.model_validate(z) for z in zavodchiki_db]

        expert_assignments = [{"expert_id": exp.id, "expert_fio": exp.fio, "assigned_team_ids": [t.id for t in exp.assigned_teams]} for exp in experts_db]
        zavodchik_assignments = [{"zavodchik_id": z.id, "zavodchik_fio": z.fio, "assigned_team_ids": [t.id for t in z.assigned_teams]} for z in zavodchiki_db]

        creator_chat_data = {
            "id": current_creator.id, "username": current_creator.username,
            "role": models.ChatAuthorRoleEnum.CREATOR.value, "auth_token": auth_token,
            "all_teams": [{"id": t.id, "name": t.name} for t in teams_resp]
        }

        context = {
            "request": request, "creator_name": current_creator.username,
            "teams_data": jsonable_encoder(teams_resp), "admins_data": jsonable_encoder(admins_resp),
            "supervisors_data": jsonable_encoder(supervisors_resp), "experts_data": jsonable_encoder(experts_resp),
            "expert_assignments_data": jsonable_encoder(expert_assignments),
            "zavodchiki_data": jsonable_encoder(zavodchiki_resp),
            "zavodchik_assignments_data": jsonable_encoder(zavodchik_assignments),
            "creator_chat_data": jsonable_encoder(creator_chat_data),
            "CREATOR_ACCESS_TOKEN_COOKIE_NAME": CREATOR_ACCESS_TOKEN_COOKIE_NAME,
            "ADMIN_ACCESS_TOKEN_COOKIE_NAME": ADMIN_ACCESS_TOKEN_COOKIE_NAME,
            "USER_ACCESS_TOKEN_COOKIE_NAME": USER_ACCESS_TOKEN_COOKIE_NAME,
        }
        return templates.TemplateResponse("creator-panel.html", context)
    except Exception as e:
        logger.error(f"Error loading creator panel for {current_creator.username}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка загрузки панели создателя.")


# --- API для чата Создателя ---
@creator_router.get("/creator/api/chat/messages", response_model=List[ChatMessageResponse])
async def get_chat_messages_for_creator(
        team_id: int = Query(..., ge=1), limit: int = Query(75, ge=1, le=300),
        creator: models.Creator = Depends(get_current_creator),
        db: AsyncSession = Depends(get_db)
):
    if not await db.get(models.Command, team_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Команда с ID {team_id} не найдена.")
    try:
        stmt = select(models.ChatMessage).filter_by(team_id=team_id).order_by(desc(models.ChatMessage.timestamp)).limit(limit)
        messages_db = (await db.execute(stmt)).scalars().all()
        return [ChatMessageResponse.model_validate(msg) for msg in reversed(messages_db)]
    except Exception as e:
        logger.error(f"Creator API: Error fetching chat history for team {team_id} by creator {creator.username}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка получения истории сообщений.")


@creator_router.post("/creator/api/chat/mute", response_model=SimpleSuccessResponse, status_code=status.HTTP_201_CREATED)
async def mute_chat_user_by_creator(
        payload: CreatorChatMutePayload,
        creator: models.Creator = Depends(get_current_creator),
        db: AsyncSession = Depends(get_db)
):
    team_db = await db.get(models.Command, payload.team_id)
    if not team_db:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Команда с ID {payload.team_id} не найдена.")
    try:
        target_role_enum = models.ChatAuthorRoleEnum(payload.user_to_mute_role)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Некорректная роль: {payload.user_to_mute_role}")

    if target_role_enum == models.ChatAuthorRoleEnum.CREATOR and payload.user_to_mute_id == creator.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Вы не можете замьютить самого себя.")
    if target_role_enum == models.ChatAuthorRoleEnum.CREATOR or target_role_enum == models.ChatAuthorRoleEnum.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Создатели не могут мьютить других {target_role_enum.value}ов.")

    target_display_name = await get_chat_user_display_name_async(db, payload.user_to_mute_id, target_role_enum)
    if not target_display_name or target_display_name.startswith("Unknown"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Целевой пользователь ({target_role_enum.value} ID {payload.user_to_mute_id}) не найден.")

    existing_mute_stmt = select(models.ChatMute).filter_by(team_id=payload.team_id, muted_author_id=payload.user_to_mute_id, muted_author_role_enum=target_role_enum)
    if (await db.execute(existing_mute_stmt)).scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Этот пользователь уже замьючен в данной команде.")

    new_mute = models.ChatMute(
        team_id=payload.team_id, muted_author_id=payload.user_to_mute_id, muted_author_role_enum=target_role_enum,
        muted_by_id=creator.id, muted_by_role_enum=models.ChatAuthorRoleEnum.CREATOR,
        reason=payload.reason, muted_at=datetime.now(timezone.utc)
    )
    db.add(new_mute)
    try:
        await db.commit()
        logger.info(f"Creator {creator.username} (ID: {creator.id}) muted user {target_display_name} ({target_role_enum.value} ID: {payload.user_to_mute_id}) in team {team_db.name} (ID: {payload.team_id}). Reason: {payload.reason}")
        return SimpleSuccessResponse(message=f"Пользователь '{target_display_name}' ({target_role_enum.value}) успешно замьючен.")
    except Exception as e:
        await db.rollback()
        logger.error(f"Creator API: Database error muting user: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка базы данных при мьюте пользователя.")


@creator_router.delete("/creator/api/chat/message/{message_id}", response_model=SimpleSuccessResponse)
async def delete_chat_message_by_creator(
        message_id: int = Path(..., ge=1),
        creator: models.Creator = Depends(get_current_creator),
        db: AsyncSession = Depends(get_db)
):
    message_db = await db.get(models.ChatMessage, message_id)
    if not message_db:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Сообщение не найдено.")
    team_id_for_log, author_id_for_log, author_role_for_log = message_db.team_id, message_db.author_id, message_db.author_role_enum.value
    try:
        await db.delete(message_db); await db.commit()
        logger.info(f"Creator {creator.username} (ID: {creator.id}) deleted message ID {message_id} (Author: {author_role_for_log} ID {author_id_for_log}) from team ID {team_id_for_log}.")
        return SimpleSuccessResponse(message="Сообщение успешно удалено.")
    except Exception as e:
        await db.rollback(); logger.error(f"Creator API: Database error deleting message {message_id}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка базы данных при удалении сообщения.")


# --- Teams (Command) CRUD ---
@creator_router.post("/creator/teams", response_model=TeamResponse, status_code=status.HTTP_201_CREATED)
async def create_team(team_data: TeamCreate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    existing_stmt = select(models.Command.id).filter_by(name=team_data.name)
    if (await db.execute(existing_stmt)).scalar_one_or_none(): raise HTTPException(status.HTTP_409_CONFLICT, "Команда с таким именем уже существует")
    new_team_db = models.Command(name=team_data.name)
    try:
        db.add(new_team_db); await db.commit(); await db.refresh(new_team_db)
        # Assuming an Admin ID is needed for creator_id, or it can be NULL.
        # If a Creator is also an Admin or has an associated Admin ID, use that.
        # For simplicity, let's assume creator_id can be NULL or linked to an admin if creators can create these.
        # If creator_id must be an Admin, this logic needs adjustment or an Admin should be passed/found.
        admin_creator_id = None # Placeholder: determine how to get an admin ID if needed
        # if creator.role == 'admin_equivalent_for_programs': admin_creator_id = creator.id
        adaptation_program = models.TrainingProgram(
            name='Адаптация', description='Базовая программа адаптации',
            category=models.ProgramCategoryEnum.INTERN, team_id=new_team_db.id, creator_id=admin_creator_id
        )
        db.add(adaptation_program); await db.commit()
        logger.info(f"Creator {creator.username} created team '{new_team_db.name}' (ID: {new_team_db.id}) and default 'Адаптация' program.")
        return TeamResponse.model_validate(new_team_db)
    except Exception as e:
        await db.rollback(); logger.error(f"Error creating team '{team_data.name}': {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД при создании команды")

@creator_router.put("/creator/teams/{team_id}", response_model=TeamResponse)
async def update_team(team_id: int, team_data: TeamUpdate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    team_db_obj = await db.get(models.Command, team_id)
    if not team_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Команда не найдена")
    changed = False
    if team_data.name != team_db_obj.name:
        existing_stmt = select(models.Command.id).filter_by(name=team_data.name).filter(models.Command.id != team_id)
        if (await db.execute(existing_stmt)).scalar_one_or_none(): raise HTTPException(status.HTTP_409_CONFLICT, "Команда с таким именем уже существует")
        team_db_obj.name = team_data.name; changed = True
    if not changed: return TeamResponse.model_validate(team_db_obj)
    try:
        await db.commit(); await db.refresh(team_db_obj); return TeamResponse.model_validate(team_db_obj)
    except Exception as e:
        await db.rollback(); logger.error(f"Error updating team {team_id} by creator {creator.username}: {e}", exc_info=True);
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД при обновлении команды")


@creator_router.delete("/creator/teams/{team_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team(
        team_id: int,
        db: AsyncSession = Depends(get_db),
        creator: models.Creator = Depends(get_current_creator)
        # Используем 'creator' как имя переменной для текущего создателя
):
    # Проверка авторизации уже выполнена через Depends(get_current_creator)
    # Если токен невалидный или отсутствует, get_current_creator вызовет HTTPException или вернет HTMLResponse (редирект)
    # В этом эндпоинте мы ожидаем, что creator - это объект models.Creator

    team_db_obj = await db.get(
        models.Command,
        team_id,
        options=[
            selectinload(models.Command.assigned_experts),
            selectinload(models.Command.assigned_zavodchiki)
        ]
    )
    if not team_db_obj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Команда с ID {team_id} не найдена.")

    # Словарь зависимостей: "Описание для пользователя": (Модель, поле внешнего ключа в этой модели)
    # Этот словарь определяет, какие связанные сущности будут проверяться перед удалением команды.
    dependencies = {
        "администраторы": (models.Admin, "team_id"),
        "супервайзеры": (models.Supervisor, "team_id"),
        "рекрутеры": (models.Recruiter, "team_id"),
        "собеседования": (models.Interview, "team_id"),
        "пользователи": (models.User, "team_id"),
        #"программы обучения": (models.TrainingProgram, "team_id"),
        "IP адреса": (models.IPAddress, "team_id"),
        "учетки Checkpoint": (models.CheckpointAccount, "team_id"),
        "учетки JustCall": (models.JustCallAccount, "team_id"),
        "планерки": (models.Meeting, "team_id"),
        "статьи Базы Знаний (командные)": (models.KnowledgeBaseArticle, "team_id"),
        "сообщения чата": (models.ChatMessage, "team_id"),
        "мьюты чата": (models.ChatMute, "team_id")
        # Добавьте другие модели, если они ссылаются на Command.team_id и должны блокировать удаление
    }

    for dep_name, (dep_model, field_name) in dependencies.items():
        if hasattr(dep_model, field_name):
            # Запрос для подсчета количества связанных записей
            count_stmt = select(sql_func.count(dep_model.id)).filter(getattr(dep_model, field_name) == team_id)
            count_result = (await db.execute(
                count_stmt)).scalar_one()  # .scalar_one() безопасен, count всегда вернет одну строку (0 или больше)

            if count_result > 0:
                # Если найдены связанные записи, запрещаем удаление команды
                logger.warning(
                    f"Attempt to delete team '{team_db_obj.name}' (ID: {team_id}) by creator {creator.username} failed due to dependency: {dep_name} (count: {count_result}).")
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Нельзя удалить команду '{team_db_obj.name}', т.к. к ней привязаны {dep_name} (количество: {count_result}). Сначала удалите или переназначьте эти записи."
                )
        else:
            logger.warning(
                f"Model {dep_model.__name__} does not have attribute {field_name} for dependency check on team deletion. Skipping check for '{dep_name}'.")

    # Если все проверки зависимостей пройдены, можно приступать к удалению
    try:
        # Очистка связей многие-ко-многим (если они не удаляются каскадно через БД)
        # SQLAlchemy автоматически управляет таблицами связей при изменении коллекций.
        if team_db_obj.assigned_experts:
            team_db_obj.assigned_experts.clear()
            logger.info(f"Cleared expert assignments for team ID {team_id} before deletion.")
        if team_db_obj.assigned_zavodchiki:
            team_db_obj.assigned_zavodchiki.clear()
            logger.info(f"Cleared zavodchik assignments for team ID {team_id} before deletion.")

        # Может потребоваться await db.flush() здесь, если есть сложные каскадные операции или триггеры,
        # которые должны сработать до фактического DELETE. В большинстве случаев это не обязательно.
        # await db.flush()

        await db.delete(team_db_obj)
        await db.commit()
        logger.info(
            f"Creator {creator.username} (ID: {creator.id}) successfully deleted team '{team_db_obj.name}' (ID: {team_id}).")
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback()
        logger.error(
            f"Database error while creator {creator.username} attempted to delete team ID {team_id} ('{team_db_obj.name}'): {e}",
            exc_info=True)

        # Более специфичная проверка на ошибку внешнего ключа, если предыдущие проверки не все покрыли
        # (например, если есть зависимости, не перечисленные в словаре `dependencies`)
        error_str = str(e).lower()
        if "violates foreign key constraint" in error_str or \
                "foreign key constraint fails" in error_str or \
                "constraint failed" in error_str:  # SQLite
            logger.warning(
                f"Deletion of team ID {team_id} by {creator.username} ultimately failed due to an unhandled foreign key constraint from the database.")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Не удалось удалить команду '{team_db_obj.name}'. Она все еще используется другой частью системы (непредусмотренная зависимость). Обратитесь к администратору."
            )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Внутренняя ошибка сервера при попытке удаления команды."
        )

# --- Admin CRUD ---
@creator_router.post("/creator/admins", response_model=AdminResponse, status_code=status.HTTP_201_CREATED)
async def create_admin(admin_data: AdminCreate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    if not await db.get(models.Command, admin_data.team_id): raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Команда ID {admin_data.team_id} не найдена")
    if admin_data.phone_number and (await db.execute(select(models.Admin.id).filter_by(phone_number=admin_data.phone_number))).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "Администратор с таким номером телефона уже существует.")
    if admin_data.telegram and (await db.execute(select(models.Admin.id).filter_by(telegram=admin_data.telegram))).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "Администратор с таким Telegram уже существует.")

    # In a real app, hash the password: from secur import get_password_hash; hashed_password = get_password_hash(admin_data.password)
    new_admin_db = models.Admin(
        fio=admin_data.fio, team_id=admin_data.team_id, password=admin_data.password, # Store hashed_password
        permission_level=admin_data.permission_level, phone_number=admin_data.phone_number, telegram=admin_data.telegram
    )
    try:
        db.add(new_admin_db); await db.commit(); await db.refresh(new_admin_db)
        await db.refresh(new_admin_db, attribute_names=['team'])
        logger.info(f"Creator {creator.username} created admin '{new_admin_db.fio}' for team ID {new_admin_db.team_id}.")
        return AdminResponse.model_validate(new_admin_db)
    except Exception as e:
        await db.rollback(); logger.error(f"Error creating admin by creator {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (создание администратора)")

@creator_router.put("/creator/admins/{admin_id}", response_model=AdminResponse)
async def update_admin(admin_id: int, admin_data: AdminUpdate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    admin_db_obj = await db.get(models.Admin, admin_id, options=[selectinload(models.Admin.team)])
    if not admin_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Администратор не найден")

    update_fields = admin_data.model_dump(exclude_unset=True)
    changed_fields = {}

    if "fio" in update_fields and update_fields["fio"] != admin_db_obj.fio:
        changed_fields["fio"] = update_fields["fio"]
    if "team_id" in update_fields and update_fields["team_id"] != admin_db_obj.team_id:
        if not await db.get(models.Command, update_fields["team_id"]):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Новая команда ID {update_fields['team_id']} не найдена")
        changed_fields["team_id"] = update_fields["team_id"]
    if "permission_level" in update_fields and update_fields["permission_level"] != admin_db_obj.permission_level:
        changed_fields["permission_level"] = update_fields["permission_level"]
    if "phone_number" in update_fields and update_fields["phone_number"] != admin_db_obj.phone_number:
        if update_fields["phone_number"] and (await db.execute(select(models.Admin.id).filter_by(phone_number=update_fields["phone_number"]).filter(models.Admin.id != admin_id))).scalar_one_or_none():
            raise HTTPException(status.HTTP_409_CONFLICT, "Администратор с таким номером телефона уже существует.")
        changed_fields["phone_number"] = update_fields["phone_number"]
    if "telegram" in update_fields and update_fields["telegram"] != admin_db_obj.telegram:
        if update_fields["telegram"] and (await db.execute(select(models.Admin.id).filter_by(telegram=update_fields["telegram"]).filter(models.Admin.id != admin_id))).scalar_one_or_none():
            raise HTTPException(status.HTTP_409_CONFLICT, "Администратор с таким Telegram уже существует.")
        changed_fields["telegram"] = update_fields["telegram"]
    if "password" in update_fields and update_fields["password"]: # Password update
        # In a real app, hash the password: from secur import get_password_hash; hashed_password = get_password_hash(update_fields["password"])
        changed_fields["password"] = update_fields["password"] # Store hashed_password

    if not changed_fields: return AdminResponse.model_validate(admin_db_obj)

    for key, value in changed_fields.items():
        setattr(admin_db_obj, key, value)
    try:
        await db.commit(); await db.refresh(admin_db_obj)
        if "team_id" in changed_fields: await db.refresh(admin_db_obj, attribute_names=['team'])
        logger.info(f"Creator {creator.username} updated admin ID {admin_id}. Changed fields: {list(changed_fields.keys())}")
        return AdminResponse.model_validate(admin_db_obj)
    except Exception as e:
        await db.rollback(); logger.error(f"Error updating admin {admin_id} by creator {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (обновление администратора)")

@creator_router.delete("/creator/admins/{admin_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_admin(admin_id: int, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    admin_db_obj = await db.get(models.Admin, admin_id)
    if not admin_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"Администратор с ID {admin_id} не найден.")

    # Placeholder for dependency checks - IMPLEMENT THESE BASED ON YOUR MODELS
    # Example: if (await db.execute(select(models.User.id).filter(models.User.mentor_admin_id == admin_id).exists())).scalar():
    # raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Cannot delete admin '{admin_db_obj.fio}', assigned as mentor.")
    admin_related_checks = {
        "наставник пользователей": (models.User, "mentor_admin_id"),
        "наставник собеседований": (models.Interview, "mentor_admin_id"),
        "наставник калькуляций": (models.Calculator, "mentor_admin_id"),
        "создатель программ обучения": (models.TrainingProgram, "creator_id"), # Assuming creator_id links to Admin
        "создатель задач обучения": (models.TrainingTask, "creator_id"),
        "создатель статей БЗ": (models.KnowledgeBaseArticle, "creator_admin_id"),
        "проводил собеседования": (models.Interview, "interviewer_admin_id"),
        "создатель учетных записей Checkpoint": (models.CheckpointAccount, "creator_admin_id"),
        "создатель учетных записей JustCall": (models.JustCallAccount, "creator_admin_id"),
        "создатель IP-адресов": (models.IPAddress, "creator_admin_id"),
        "создатель планерок": (models.Meeting, "creator_admin_id"),
        "обработчик заявок на смену графика": (models.ScheduleChangeRequest, "admin_id"),
    }
    for dep_name, (dep_model, field_name) in admin_related_checks.items():
        if hasattr(dep_model, field_name): # Ensure field exists before querying
            stmt = select(select(dep_model.id).filter(getattr(dep_model, field_name) == admin_id).exists())
            if (await db.execute(stmt)).scalar_one():
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail=f"Нельзя удалить администратора '{admin_db_obj.fio}', т.к. он '{dep_name}'.")
    try:
        await db.delete(admin_db_obj); await db.commit()
        logger.info(f"Creator {creator.username} deleted admin '{admin_db_obj.fio}' (ID: {admin_id}).")
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback(); logger.error(f"Error deleting admin {admin_id} by creator {creator.username}: {e}", exc_info=True)
        if "violates foreign key constraint" in str(e).lower(): raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Не удалось удалить администратора '{admin_db_obj.fio}' из-за оставшихся зависимостей.")
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка БД при удалении администратора")


# --- Supervisor CRUD ---
@creator_router.post("/creator/supervisors", response_model=SupervisorResponse, status_code=status.HTTP_201_CREATED)
async def create_supervisor(supervisor_data: SupervisorCreate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    if not await db.get(models.Command, supervisor_data.team_id): raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Команда ID {supervisor_data.team_id} не найдена")
    if supervisor_data.phone_number and (await db.execute(select(models.Supervisor.id).filter_by(phone_number=supervisor_data.phone_number))).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "Супервайзер с таким номером телефона уже существует")
    if supervisor_data.telegram and (await db.execute(select(models.Supervisor.id).filter_by(telegram=supervisor_data.telegram))).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "Супервайзер с таким Telegram уже существует.")
    # Hash password: hashed_password = get_password_hash(supervisor_data.password)
    new_supervisor_db = models.Supervisor(
        fio=supervisor_data.fio, team_id=supervisor_data.team_id, password=supervisor_data.password, # use hashed_password
        phone_number=supervisor_data.phone_number, telegram=supervisor_data.telegram
    )
    try:
        db.add(new_supervisor_db); await db.commit(); await db.refresh(new_supervisor_db)
        await db.refresh(new_supervisor_db, attribute_names=['team'])
        logger.info(f"Creator {creator.username} created supervisor '{new_supervisor_db.fio}' for team ID {new_supervisor_db.team_id}.")
        return SupervisorResponse.model_validate(new_supervisor_db)
    except Exception as e:
        await db.rollback(); logger.error(f"Error creating supervisor by {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (создание супервайзера)")

@creator_router.put("/creator/supervisors/{supervisor_id}", response_model=SupervisorResponse)
async def update_supervisor(supervisor_id: int, supervisor_data: SupervisorUpdate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    sv_db_obj = await db.get(models.Supervisor, supervisor_id, options=[selectinload(models.Supervisor.team)])
    if not sv_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Супервайзер не найден")

    update_fields = supervisor_data.model_dump(exclude_unset=True)
    changed_fields = {}

    if "fio" in update_fields and update_fields["fio"] != sv_db_obj.fio: changed_fields["fio"] = update_fields["fio"]
    if "team_id" in update_fields and update_fields["team_id"] != sv_db_obj.team_id:
        if not await db.get(models.Command, update_fields["team_id"]): raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Новая команда ID {update_fields['team_id']} не найдена")
        changed_fields["team_id"] = update_fields["team_id"]
    if "phone_number" in update_fields and update_fields["phone_number"] != sv_db_obj.phone_number:
        if update_fields["phone_number"] and (await db.execute(select(models.Supervisor.id).filter_by(phone_number=update_fields["phone_number"]).filter(models.Supervisor.id != supervisor_id))).scalar_one_or_none():
            raise HTTPException(status.HTTP_409_CONFLICT, "Супервайзер с таким номером телефона уже существует.")
        changed_fields["phone_number"] = update_fields["phone_number"]
    if "telegram" in update_fields and update_fields["telegram"] != sv_db_obj.telegram:
        if update_fields["telegram"] and (await db.execute(select(models.Supervisor.id).filter_by(telegram=update_fields["telegram"]).filter(models.Supervisor.id != supervisor_id))).scalar_one_or_none():
            raise HTTPException(status.HTTP_409_CONFLICT, "Супервайзер с таким Telegram уже существует.")
        changed_fields["telegram"] = update_fields["telegram"]
    if "password" in update_fields and update_fields["password"]:
        # Hash password: hashed_password = get_password_hash(update_fields["password"])
        changed_fields["password"] = update_fields["password"] # use hashed_password

    if not changed_fields: return SupervisorResponse.model_validate(sv_db_obj)
    for key, value in changed_fields.items(): setattr(sv_db_obj, key, value)
    try:
        await db.commit(); await db.refresh(sv_db_obj)
        if "team_id" in changed_fields: await db.refresh(sv_db_obj, attribute_names=['team'])
        logger.info(f"Creator {creator.username} updated supervisor ID {supervisor_id}. Changed: {list(changed_fields.keys())}")
        return SupervisorResponse.model_validate(sv_db_obj)
    except Exception as e:
        await db.rollback(); logger.error(f"Error updating supervisor {supervisor_id} by {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (обновление супервайзера)")

@creator_router.delete("/creator/supervisors/{supervisor_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_supervisor(supervisor_id: int, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    sv_db_obj = await db.get(models.Supervisor, supervisor_id)
    if not sv_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Супервайзер не найден")
    # Placeholder for dependency checks
    # if (await db.execute(select(models.ConnectionRequest.id).filter(models.ConnectionRequest.supervisor_id == supervisor_id).exists())).scalar():
    # raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Cannot delete supervisor '{sv_db_obj.fio}', has connection requests.")
    # if (await db.execute(select(models.Interview.id).filter(models.Interview.supervisor_id == supervisor_id).exists())).scalar():
    # raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Cannot delete supervisor '{sv_db_obj.fio}', assigned to interviews.")
    try:
        await db.delete(sv_db_obj); await db.commit()
        logger.info(f"Creator {creator.username} deleted supervisor '{sv_db_obj.fio}' (ID: {supervisor_id}).")
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback(); logger.error(f"Error deleting supervisor {supervisor_id} by {creator.username}: {e}", exc_info=True)
        if "violates foreign key constraint" in str(e).lower(): raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Не удалось удалить супервайзера '{sv_db_obj.fio}' из-за оставшихся зависимостей.")
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка БД при удалении супервайзера")


# --- Expert CRUD ---
@creator_router.post("/creator/experts", response_model=ExpertResponse, status_code=status.HTTP_201_CREATED)
async def create_expert(expert_data: ExpertCreate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    if (await db.execute(select(models.Expert.id).filter_by(fio=expert_data.fio))).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "Эксперт с таким ФИО уже существует")
    # Phone/Telegram are not unique for Experts based on model, so no unique check here.
    # Hash password: hashed_password = get_password_hash(expert_data.password)
    new_expert_db = models.Expert(
        fio=expert_data.fio, password=expert_data.password, # use hashed_password
        phone_number=expert_data.phone_number, telegram=expert_data.telegram
    )
    try:
        db.add(new_expert_db); await db.commit(); await db.refresh(new_expert_db)
        logger.info(f"Creator {creator.username} created expert '{new_expert_db.fio}'.")
        return ExpertResponse.model_validate(new_expert_db)
    except Exception as e:
        await db.rollback(); logger.error(f"Error creating expert by {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (создание эксперта)")

@creator_router.put("/creator/experts/{expert_id}", response_model=ExpertResponse)
async def update_expert(expert_id: int, expert_data: ExpertUpdate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    expert_db_obj = await db.get(models.Expert, expert_id)
    if not expert_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Эксперт не найден")

    update_fields = expert_data.model_dump(exclude_unset=True)
    changed_fields = {}

    if "fio" in update_fields and update_fields["fio"] != expert_db_obj.fio:
        if (await db.execute(select(models.Expert.id).filter_by(fio=update_fields["fio"]).filter(models.Expert.id != expert_id))).scalar_one_or_none():
            raise HTTPException(status.HTTP_409_CONFLICT, "Эксперт с таким ФИО уже существует")
        changed_fields["fio"] = update_fields["fio"]
    if "phone_number" in update_fields and update_fields["phone_number"] != expert_db_obj.phone_number:
        changed_fields["phone_number"] = update_fields["phone_number"]
    if "telegram" in update_fields and update_fields["telegram"] != expert_db_obj.telegram:
        changed_fields["telegram"] = update_fields["telegram"]
    if "password" in update_fields and update_fields["password"]:
        # Hash password: hashed_password = get_password_hash(update_fields["password"])
        changed_fields["password"] = update_fields["password"] # use hashed_password

    if not changed_fields: return ExpertResponse.model_validate(expert_db_obj)
    for key, value in changed_fields.items(): setattr(expert_db_obj, key, value)
    try:
        await db.commit(); await db.refresh(expert_db_obj)
        logger.info(f"Creator {creator.username} updated expert ID {expert_id}. Changed: {list(changed_fields.keys())}")
        return ExpertResponse.model_validate(expert_db_obj)
    except Exception as e:
        await db.rollback(); logger.error(f"Error updating expert {expert_id} by {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (обновление эксперта)")

@creator_router.delete("/creator/experts/{expert_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_expert(expert_id: int, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    expert_db_obj = await db.get(models.Expert, expert_id, options=[selectinload(models.Expert.assigned_teams)])
    if not expert_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Эксперт не найден")
    # Placeholder for dependency checks
    # if (await db.execute(select(models.Interview.id).filter(models.Interview.expert_id == expert_id).exists())).scalar():
    # raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Cannot delete expert '{expert_db_obj.fio}', assigned to interviews.")
    try:
        expert_db_obj.assigned_teams.clear() # Clear M2M relationship before deleting
        await db.flush()
        await db.delete(expert_db_obj); await db.commit()
        logger.info(f"Creator {creator.username} deleted expert '{expert_db_obj.fio}' (ID: {expert_id}).")
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback(); logger.error(f"Error deleting expert {expert_id} by {creator.username}: {e}", exc_info=True)
        if "violates foreign key constraint" in str(e).lower(): raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Не удалось удалить эксперта '{expert_db_obj.fio}' из-за оставшихся зависимостей.")
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка БД при удалении эксперта")

@creator_router.post("/creator/expert_assignments", response_model=ExpertAssignmentResponse)
async def assign_teams_to_expert(assignment_data: ExpertTeamAssignmentRequest, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    expert = await db.get(models.Expert, assignment_data.expert_id, options=[selectinload(models.Expert.assigned_teams)])
    if not expert: raise HTTPException(status.HTTP_404_NOT_FOUND, "Эксперт не найден")
    valid_teams = []
    if assignment_data.team_ids:
        teams_stmt = select(models.Command).filter(models.Command.id.in_(assignment_data.team_ids))
        valid_teams_result = await db.execute(teams_stmt)
        valid_teams = valid_teams_result.scalars().all()
        if len(valid_teams) != len(set(assignment_data.team_ids)): # Check if all provided team_ids are valid
             raise HTTPException(status.HTTP_400_BAD_REQUEST, "Одна или несколько указанных команд не существуют.")
    expert.assigned_teams = valid_teams
    try:
        await db.commit(); await db.refresh(expert, ["assigned_teams"])
        logger.info(f"Creator {creator.username} updated team assignments for expert '{expert.fio}'. Assigned IDs: {[t.id for t in valid_teams]}")
        return ExpertAssignmentResponse(expert_id=expert.id, assigned_team_ids=[team.id for team in expert.assigned_teams])
    except Exception as e:
        await db.rollback(); logger.error(f"Error assigning teams to expert {expert.id} by {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (назначение команд эксперту)")


# --- Zavodchik CRUD ---
@creator_router.post("/creator/zavodchiki", response_model=ZavodchikResponse, status_code=status.HTTP_201_CREATED)
async def create_zavodchik(zavodchik_data: ZavodchikCreate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    if (await db.execute(select(models.Zavodchik.id).filter_by(fio=zavodchik_data.fio))).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "Заводчик с таким ФИО уже существует")
    # Hash password: hashed_password = get_password_hash(zavodchik_data.password)
    new_obj = models.Zavodchik(
        fio=zavodchik_data.fio, password=zavodchik_data.password, # use hashed_password
        phone_number=zavodchik_data.phone_number, telegram=zavodchik_data.telegram
    )
    try:
        db.add(new_obj); await db.commit(); await db.refresh(new_obj)
        logger.info(f"Creator {creator.username} created zavodchik '{new_obj.fio}'.")
        return ZavodchikResponse.model_validate(new_obj)
    except Exception as e:
        await db.rollback(); logger.error(f"Error creating zavodchik by {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (создание заводчика)")

@creator_router.put("/creator/zavodchiki/{zavodchik_id}", response_model=ZavodchikResponse)
async def update_zavodchik(zavodchik_id: int, zavodchik_data: ZavodchikUpdate, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    db_obj = await db.get(models.Zavodchik, zavodchik_id)
    if not db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Заводчик не найден")

    update_fields = zavodchik_data.model_dump(exclude_unset=True)
    changed_fields = {}

    if "fio" in update_fields and update_fields["fio"] != db_obj.fio:
        if (await db.execute(select(models.Zavodchik.id).filter_by(fio=update_fields["fio"]).filter(models.Zavodchik.id != zavodchik_id))).scalar_one_or_none():
            raise HTTPException(status.HTTP_409_CONFLICT, "Заводчик с таким ФИО уже существует")
        changed_fields["fio"] = update_fields["fio"]
    if "phone_number" in update_fields and update_fields["phone_number"] != db_obj.phone_number:
        changed_fields["phone_number"] = update_fields["phone_number"]
    if "telegram" in update_fields and update_fields["telegram"] != db_obj.telegram:
        changed_fields["telegram"] = update_fields["telegram"]
    if "password" in update_fields and update_fields["password"]:
        # Hash password: hashed_password = get_password_hash(update_fields["password"])
        changed_fields["password"] = update_fields["password"] # use hashed_password

    if not changed_fields: return ZavodchikResponse.model_validate(db_obj)
    for key, value in changed_fields.items(): setattr(db_obj, key, value)
    try:
        await db.commit(); await db.refresh(db_obj)
        logger.info(f"Creator {creator.username} updated zavodchik ID {zavodchik_id}. Changed: {list(changed_fields.keys())}")
        return ZavodchikResponse.model_validate(db_obj)
    except Exception as e:
        await db.rollback(); logger.error(f"Error updating zavodchik {zavodchik_id} by {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (обновление заводчика)")

@creator_router.delete("/creator/zavodchiki/{zavodchik_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_zavodchik(zavodchik_id: int, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    db_obj = await db.get(models.Zavodchik, zavodchik_id, options=[selectinload(models.Zavodchik.assigned_teams)])
    if not db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Заводчик не найден")
    # Placeholder for dependency checks
    try:
        db_obj.assigned_teams.clear()
        await db.flush()
        await db.delete(db_obj); await db.commit()
        logger.info(f"Creator {creator.username} deleted zavodchik '{db_obj.fio}' (ID: {zavodchik_id}).")
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback(); logger.error(f"Error deleting zavodchik {zavodchik_id} by {creator.username}: {e}", exc_info=True)
        if "violates foreign key constraint" in str(e).lower(): raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Не удалось удалить заводчика '{db_obj.fio}' из-за оставшихся зависимостей.")
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка БД при удалении заводчика")

@creator_router.post("/creator/zavodchik_assignments", response_model=ZavodchikAssignmentResponse)
async def assign_teams_to_zavodchik(assignment_data: ZavodchikTeamAssignmentRequest, db: AsyncSession = Depends(get_db), creator: models.Creator = Depends(get_current_creator)):
    zavodchik = await db.get(models.Zavodchik, assignment_data.zavodchik_id, options=[selectinload(models.Zavodchik.assigned_teams)])
    if not zavodchik: raise HTTPException(status.HTTP_404_NOT_FOUND, "Заводчик не найден")
    valid_teams = []
    if assignment_data.team_ids:
        teams_stmt = select(models.Command).filter(models.Command.id.in_(assignment_data.team_ids))
        valid_teams_result = await db.execute(teams_stmt)
        valid_teams = valid_teams_result.scalars().all()
        if len(valid_teams) != len(set(assignment_data.team_ids)): raise HTTPException(status.HTTP_400_BAD_REQUEST, "Одна или несколько указанных команд не существуют.")
    zavodchik.assigned_teams = valid_teams
    try:
        await db.commit(); await db.refresh(zavodchik, ["assigned_teams"])
        logger.info(f"Creator {creator.username} updated team assignments for zavodchik '{zavodchik.fio}'. Assigned IDs: {[t.id for t in valid_teams]}")
        return ZavodchikAssignmentResponse(zavodchik_id=zavodchik.id, assigned_team_ids=[team.id for team in zavodchik.assigned_teams])
    except Exception as e:
        await db.rollback(); logger.error(f"Error assigning teams to zavodchik {zavodchik.id} by {creator.username}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (назначение команд заводчику)")


# --- TXV Management API ---
TEMP_UPLOAD_DIR = "temp_txv_uploads";
os.makedirs(TEMP_UPLOAD_DIR, exist_ok=True)

def process_txv_upload(file_path: str, original_filename: str, txv_type: str, db_sync_url: str):
    sync_engine_instance = create_sync_engine(db_sync_url, echo=False)
    SessionLocalSyncBG = sessionmaker(autocommit=False, autoflush=False, bind=sync_engine_instance)
    db_sync: SyncSession = SessionLocalSyncBG()
    pid = os.getpid(); logger.info(f"[BG Task {pid}] Started TXV: type={txv_type}, file={original_filename}")
    target_model_class: Any = None; expected_headers, col_map = [], {}
    if txv_type == 'moscow': target_model_class, expected_headers, col_map = models.TechPossibilityMoscow, ['Адрес', 'Порты ШПД'], {'адрес': 'address', 'порты шпд': 'ports'}
    elif txv_type == 'mo': target_model_class, expected_headers, col_map = models.TechPossibilityMO, ['СЦ', 'Адрес', 'Порты ШПД', 'Наличие коммутаторов 1 ГБ'], {'сц': 'city', 'адрес': 'address', 'порты шпд': 'ports', 'наличие коммутаторов 1 гб': 'switch_1gb'}
    elif txv_type == 'qwerty': target_model_class, expected_headers, col_map = models.TechPossibilityQwerty, ['ГОРОД', 'УЛИЦА ДОМ'], {'город': 'city', 'улица дом': 'address'}
    else: logger.error(f"[BG Task {pid}] Invalid TXV type '{txv_type}'"); os.remove(file_path) if os.path.exists(file_path) else None; return
    task_status = "FAILED_INIT"
    try:
        df = pd.DataFrame()
        try:
            try: df = pd.read_csv(file_path, delimiter=';', encoding='utf-8', keep_default_na=False, na_values=[''], low_memory=False)
            except UnicodeDecodeError: df = pd.read_csv(file_path, delimiter=';', encoding='windows-1251', keep_default_na=False, na_values=[''], low_memory=False)
        except pd.errors.EmptyDataError: logger.warning(f"[BG Task {pid}] CSV {original_filename} is empty.")
        if not df.empty:
            df.columns = [str(col).strip().lower() for col in df.columns]
            expected_headers_lower = [h.lower() for h in expected_headers]
            if not all(h in df.columns for h in expected_headers_lower): raise ValueError(f"Неверные заголовки CSV. Ожидались: {expected_headers}. Отсутствуют: {[h for h in expected_headers_lower if h not in df.columns]}.")
            data_to_insert = []
            for index, row in df.iterrows():
                record, is_valid_row = {}, True
                for csv_header, db_field in col_map.items():
                    raw_value = row.get(csv_header, None); value = str(raw_value).strip() if raw_value is not None else ''
                    if db_field in ['address', 'city'] and not value: is_valid_row = False; break
                    if db_field in ['address', 'city']: record[db_field] = value.lower()
                    elif db_field == 'ports': record[db_field] = int(float(value if value and value.replace('.', '', 1).isdigit() else 0))
                    elif db_field == 'switch_1gb': record[db_field] = (value.lower() == 'да')
                    else: record[db_field] = value
                if is_valid_row: data_to_insert.append(record)
            logger.info(f"[BG Task {pid}] Deleting old data from {target_model_class.__tablename__}...")
            db_sync.query(target_model_class).delete(synchronize_session=False); db_sync.flush()
            if data_to_insert:
                logger.info(f"[BG Task {pid}] Bulk inserting {len(data_to_insert)} new rows into {target_model_class.__tablename__}...")
                db_sync.execute(target_model_class.__table__.insert(), data_to_insert); db_sync.commit(); task_status = "SUCCESS"
            else: db_sync.commit(); task_status = "SUCCESS (no data to insert)"
        else: db_sync.query(target_model_class).delete(synchronize_session=False); db_sync.commit(); task_status = "SUCCESS (empty file, table cleared)"
    except ValueError as val_err: logger.error(f"[BG Task {pid}] Input Error for {original_filename}: {val_err}"); db_sync.rollback(); task_status = f"FAILED_INPUT_ERR: {val_err}"
    except Exception as e: logger.error(f"[BG Task {pid}] General Error for {original_filename}: {e}", exc_info=True); db_sync.rollback(); task_status = f"FAILED_GENERAL_ERR: {e}"
    finally:
        db_sync.close()
        if os.path.exists(file_path):
            try: os.remove(file_path); logger.info(f"[BG Task {pid}] Removed temp file: {file_path}")
            except Exception as rm_err: logger.error(f"[BG Task {pid}] Error removing temp file {file_path}: {rm_err}")
        logger.info(f"[BG Task {pid}] Finished processing {original_filename}. Status: {task_status}")

@creator_router.post("/creator/txv/upload")
async def upload_txv_file(
        background_tasks: BackgroundTasks, txv_type: str = Form(...), file: UploadFile = File(...),
        creator: models.Creator = Depends(get_current_creator)
):
    if txv_type not in ['moscow', 'mo', 'qwerty']: raise HTTPException(status.HTTP_400_BAD_REQUEST, "Неверный тип ТХВ")
    if not file.filename or not file.filename.lower().endswith('.csv'): raise HTTPException(status.HTTP_400_BAD_REQUEST, "Неверный формат файла. Требуется CSV.")
    safe_filename = f"upload_txv_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}.csv"
    temp_file_path = os.path.join(TEMP_UPLOAD_DIR, safe_filename)
    try:
        with open(temp_file_path, "wb") as buffer: shutil.copyfileobj(file.file, buffer)
    except Exception as e:
        logger.error(f"Failed to save temp TXV file {temp_file_path} by {creator.username}: {e}", exc_info=True)
        if os.path.exists(temp_file_path): os.remove(temp_file_path)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка сохранения временного файла")
    finally: await file.close()
    try:
        db_sync_url = URL_DATABASE
        if "+asyncpg" in db_sync_url: db_sync_url = db_sync_url.replace("+asyncpg", "+psycopg2")
        elif "postgresql://" in db_sync_url and "+psycopg2" not in db_sync_url: db_sync_url = db_sync_url.replace("postgresql://", "postgresql+psycopg2://")
        if not db_sync_url or "asyncpg" in db_sync_url:
            logger.error(f"Background task for TXV by {creator.username} needs a SYNCHRONOUS database URL. Current: {db_sync_url}")
            if os.path.exists(temp_file_path): os.remove(temp_file_path)
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка конфигурации БД для фоновой задачи.")
        background_tasks.add_task(process_txv_upload, temp_file_path, file.filename, txv_type, db_sync_url)
        logger.info(f"Creator {creator.username} scheduled background task for TXV upload: type={txv_type}, file={file.filename}")
    except Exception as schedule_err:
        logger.error(f"Failed to schedule background TXV task for {file.filename} by {creator.username}: {schedule_err}", exc_info=True)
        if os.path.exists(temp_file_path): os.remove(temp_file_path)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка запуска фоновой обработки файла.")
    return JSONResponse(content={"message": f"Файл '{file.filename}' для ТХВ типа '{txv_type}' принят в обработку."}, status_code=status.HTTP_202_ACCEPTED)

# --- END OF FILE creator.py ---