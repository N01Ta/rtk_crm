# --- START OF FILE user_resource.py ---

import os
import sys
from datetime import datetime, timezone  # Добавлен timezone
from typing import Union, List, Optional  # Добавлен List для response_model

from fastapi import (status, Depends, HTTPException, APIRouter, Request)  # Убраны неиспользуемые
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict  # Убраны Field, validator, Json, ValidationError, field_validator, root_validator

from sqlalchemy.ext.asyncio import AsyncSession  # Замена
from sqlalchemy import select, desc  # Добавлен select

# from sqlalchemy.orm import joinedload, selectinload # Не используются в этом файле
import logging
# --- Add path and Import dependencies ---
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))
# sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__)))))))

from secur import (templates, get_db, get_current_user)  # SessionLocal убран
import models

# user_router импортируется, но не используется напрямую для добавления роутов здесь.
# Если это сделано намеренно для другой цели, можно оставить.
# from user_routers.user import user_router 

user_resource_router = APIRouter()
logger = logging.getLogger(__name__)  # Добавляем логгер


# --- Pydantic Models ---
class UpdateCallStatusRequestUser(BaseModel):
    number_id: int
    new_status: models.CallStatusEnum  # Pydantic автоматически обработает строку в Enum


class CallResourceResponseItem(BaseModel):  # Модель для ответа в списке ресурсов
    id: int
    user_id: int
    phone_number: str
    status: models.CallStatusEnum
    status_changed_at: Optional[datetime] = None
    last_updated_at: datetime
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)  # Для ответа в JSON


class UpdateCallStatusResponseUser(BaseModel):  # Модель для ответа при обновлении статуса
    success: bool
    message: str
    status_changed_at: Optional[str] = None  # Возвращаем как ISO строки
    last_updated_at: Optional[str] = None  # Возвращаем как ISO строки


# --- Resource Distribution ---
@user_resource_router.get("/resource", response_class=HTMLResponse)
async def user_resource_page(
        request: Request,
        db: AsyncSession = Depends(get_db),  # AsyncSession
        user_dependency_obj: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency_obj, models.User):
        # get_current_user должен вернуть HTMLResponse (редирект), если не User
        if isinstance(user_dependency_obj, HTMLResponse): return user_dependency_obj
        # На случай, если get_current_user вернул что-то другое
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    current_user: models.User = user_dependency_obj
    admin_fio_for_log = current_user.fio  # Для логов

    try:
        stmt = select(models.CallResourceNumber) \
            .filter(models.CallResourceNumber.user_id == current_user.id) \
            .order_by(models.CallResourceNumber.id)  # Можно добавить desc, если нужны последние сверху

        result = await db.execute(stmt)
        resources_db = result.scalars().all()

        # Преобразуем в Pydantic модели для корректной сериализации Enum и datetime
        resources_data_pydantic = [CallResourceResponseItem.model_validate(res) for res in resources_db]

        call_statuses = [{"value": e.value, "text": e.name.replace("_", " ").capitalize()} for e in
                         models.CallStatusEnum]  # Для селекта

        context = {
            "request": request,
            "user_fio": admin_fio_for_log,
            "resources": jsonable_encoder(resources_data_pydantic),  # jsonable_encoder для Pydantic объектов
            "call_statuses": call_statuses
        }
        return templates.TemplateResponse("user_resource_page.html", context)
    except Exception as e:
        logger.error(f"Error loading user resource page for {admin_fio_for_log}: {e}", exc_info=True)
        # Можно вернуть шаблон ошибки или редирект
        # Для простоты, пока оставим так, FastAPI вернет 500, если не HTMLResponse
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка загрузки страницы ресурсов.")


@user_resource_router.post("/update_call_status", response_model=UpdateCallStatusResponseUser)
async def user_update_call_status_action(
        payload: UpdateCallStatusRequestUser,
        db: AsyncSession = Depends(get_db),  # AsyncSession
        user_dependency_obj: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency_obj, models.User):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Требуется авторизация пользователя")
    current_user: models.User = user_dependency_obj
    admin_fio_for_log = current_user.fio

    stmt = select(models.CallResourceNumber).filter_by(id=payload.number_id, user_id=current_user.id)
    call_record_db_obj = (await db.execute(stmt)).scalar_one_or_none()

    if not call_record_db_obj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Запись не найдена или не принадлежит вам.")

    original_status = call_record_db_obj.status
    new_status_enum = payload.new_status  # Pydantic уже преобразовал строку в Enum

    if original_status == new_status_enum:
        return UpdateCallStatusResponseUser(
            success=True, message="Статус не изменился.",
            status_changed_at=call_record_db_obj.status_changed_at.isoformat() if call_record_db_obj.status_changed_at else None,
            last_updated_at=call_record_db_obj.last_updated_at.isoformat()  # last_updated_at всегда есть
        )

    try:
        call_record_db_obj.status = new_status_enum
        # Обновляем status_changed_at только при первом изменении с NOT_CALLED
        if original_status == models.CallStatusEnum.NOT_CALLED and new_status_enum != models.CallStatusEnum.NOT_CALLED:
            call_record_db_obj.status_changed_at = datetime.now(timezone.utc)
        # last_updated_at обновляется автоматически через onupdate=func.now() в модели, но для консистентности можно и здесь
        call_record_db_obj.last_updated_at = datetime.now(timezone.utc)

        # db.add(call_record_db_obj) # SQLAlchemy отслеживает изменения
        await db.commit()
        await db.refresh(call_record_db_obj)  # Получаем обновленные last_updated_at из БД

        return UpdateCallStatusResponseUser(
            success=True, message="Статус обновлен.",
            status_changed_at=call_record_db_obj.status_changed_at.isoformat() if call_record_db_obj.status_changed_at else None,
            last_updated_at=call_record_db_obj.last_updated_at.isoformat()
        )
    except Exception as e:
        await db.rollback()
        logger.error(
            f"Error user update call status for number_id {payload.number_id} by user {admin_fio_for_log}: {e}",
            exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка БД при обновлении статуса звонка")

# --- END OF FILE user_resource.py ---