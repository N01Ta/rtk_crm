# --- START OF FILE admin.py ---

from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, UploadFile, File, Query)
import os
import sys
import csv
import io
import traceback
import urllib.parse
# import pandas as pd # Раскомментируйте, если pandas действительно используется
from pydantic import BaseModel, Field, field_validator, ValidationError
from typing import List, Dict, Any, Optional, Union
from datetime import datetime, timedelta
import logging
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy import func as sql_func, delete, update, desc, asc, or_, and_, extract, cast, String, JSON
from sqlalchemy.dialects.postgresql import JSONB # Если используется

from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse

# --- Add path and Import dependencies ---
sys.path.append(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__))))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__)))))))

from secur import (templates, get_db, get_current_admin)
import models

admin_router = APIRouter()
logger = logging.getLogger(__name__) # Инициализируем логгер для этого модуля

# --- Pydantic Models ---
# Вам нужно будет определить или раскомментировать все используемые Pydantic модели
class SimpleSuccessResponse(BaseModel):
    success: bool = True
    message: Optional[str] = None

class DetailResponse(BaseModel):
    detail: str

# Пример других моделей, которые могли бы быть здесь:
class UserBase(BaseModel):
    fio: str
    team_id: int
    is_intern: bool = True

class UserResponse(UserBase):
    id: int
    team_name: Optional[str] = None # Для отображения имени команды

    model_config = {"from_attributes": True}

class TeamResponse(BaseModel):
    id: int
    name: str
    model_config = {"from_attributes": True}


@admin_router.get("/admin/dashboard", response_class=HTMLResponse)
async def admin_dashboard_page(
    request: Request,
    current_admin: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
    # db: AsyncSession = Depends(get_db) # Сессия здесь не нужна, если current_admin уже содержит все данные
):
    if not isinstance(current_admin, models.Admin):
        # Если get_current_admin вернул HTMLResponse (например, из-за ошибки токена),
        # просто возвращаем этот ответ.
        return current_admin

    # Предполагаем, что get_current_admin (в secur.py) уже загрузил current_admin.team, если это необходимо
    # для доступа к current_admin.team.name. Если нужен только current_admin.team_id,
    # то специальная загрузка current_admin.team не требуется, так как team_id - это просто поле.

    try:
        logger.info(f"Rendering admin dashboard for admin: {current_admin.fio} (ID: {current_admin.id})")

        context = {
            "request": request,
            "admin_name": current_admin.fio,
            "permission_level": current_admin.permission_level,
            "team_id": current_admin.team_id, # Это поле, доступ безопасен
            # "team_name": current_admin.team.name if current_admin.team else "Команда не назначена", # Если get_current_admin загружает .team
        }
        return templates.TemplateResponse("admin_dashboard.html", context)

    except AttributeError as ae:
        # Эта ошибка может возникнуть, если вы пытаетесь получить доступ к current_admin.team.name,
        # а current_admin.team равно None или не было загружено (ленивая загрузка).
        logger.error(f"AttributeError on admin dashboard for admin {current_admin.id} ({current_admin.fio}): {ae}", exc_info=True)
        logger.error(f"Make sure 'get_current_admin' in 'secur.py' eagerly loads 'admin.team' if 'team.name' is accessed.")
        error_context = {"request": request, "error_message": f"Ошибка атрибута: {ae}. Возможно, связанные данные не были загружены."}
        return templates.TemplateResponse("error_admin.html", error_context, status_code=500)
    except Exception as e:
        logger.error(f"Error rendering admin dashboard for admin {current_admin.id} ({current_admin.fio}): {e}", exc_info=True)
        error_context = {"request": request, "error_message": "Произошла внутренняя ошибка при загрузке панели администратора."}
        return templates.TemplateResponse("error_admin.html", error_context, status_code=500)


@admin_router.get("/admin/manage/teams", response_class=HTMLResponse)
async def manage_teams_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_admin: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(current_admin, models.Admin):
        return current_admin

    # Только Creator (уровень 0) или суперадмин (например, уровень > 3) может управлять командами
    # Подстройте уровни доступа под вашу систему
    if not (hasattr(current_admin, 'is_creator') and current_admin.is_creator) and current_admin.permission_level < 4:
         # Предположим, is_creator - это флаг для Creator-а
         # Или просто current_admin.permission_level != 0 для Creator-а
        logger.warning(f"Admin {current_admin.fio} (level {current_admin.permission_level}) attempted to access team management without sufficient rights.")
        # Можно вернуть страницу с ошибкой доступа или редирект
        return templates.TemplateResponse("error_admin_access_denied.html", {"request": request}, status_code=403)


    try:
        stmt = select(models.Command).options(
            selectinload(models.Command.admins), # Загружаем админов команды
            selectinload(models.Command.users)   # Загружаем пользователей команды
        ).order_by(models.Command.name)
        result = await db.execute(stmt)
        teams = result.scalars().all()

        context = {
            "request": request,
            "admin_name": current_admin.fio,
            "teams": teams,
            "permission_level": current_admin.permission_level
        }
        return templates.TemplateResponse("admin_manage_teams.html", context)
    except Exception as e:
        logger.error(f"Error loading team management page for admin {current_admin.fio}: {e}", exc_info=True)
        error_context = {"request": request, "error_message": "Ошибка при загрузке страницы управления командами."}
        return templates.TemplateResponse("error_admin.html", error_context, status_code=500)

# Другие роуты и Pydantic модели будут добавляться по мере необходимости.
# Важно, чтобы для каждого роута, где вы обращаетесь к связанным объектам (например, user.team.name),
# эти объекты были загружены либо в `get_current_admin/user/etc.`, либо явно в самом роуте с помощью
# `await db.get(..., options=[selectinload(...)])` или `await db.execute(select(...).options(selectinload(...)))`.

# --- END OF FILE admin.py ---