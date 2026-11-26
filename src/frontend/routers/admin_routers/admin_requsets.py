# --- START OF FILE admin_requests.py ---

from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, Query)
import os
import sys
import traceback
from typing import List, Dict, Any, Optional, Union, Set
from datetime import datetime, timezone, date  # timedelta не используется в этом файле

from sqlalchemy.ext.asyncio import AsyncSession  # Замена
from sqlalchemy.orm import selectinload, aliased  # joinedload не используется в async, aliased добавлен
from sqlalchemy import func as sql_func, delete, update, desc, asc, or_, and_, extract, cast, String, JSON, \
    select  # Добавлен select
from sqlalchemy.dialects.postgresql import JSONB

from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse  # StreamingResponse не используется
from pydantic import BaseModel, Field, field_validator, root_validator, ValidationError, ConfigDict, \
    model_validator  # Добавлен model_validator

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from secur import (get_db, get_current_admin, templates)  # SessionLocal убран
import models # models will have VideoExternalTypeEnum and VideoInternalTypeEnum

import logging

logger = logging.getLogger(__name__)

admin_requests_router = APIRouter()


# --- Pydantic Models ---
class UpdateIncludedStatusPayload(BaseModel):
    new_included_status: models.ConnectionIncludedStatusEnum


class UpdateRequestStatusPayload(BaseModel):
    new_status: models.ConnectionRequestStatusEnum
    admin_notes: Optional[str] = None
    cancel_reason: Optional[models.CancelStatus_adm] = None
    completion_id: Optional[str] = Field(None, min_length=1)  # Добавим min_length для непустого ID
    completion_content: Optional[List[models.ConnectionCompletionContentEnum]] = Field(None,
                                                                                       min_length=1)  # Хотя бы 1 элемент
    completion_admin_notes: Optional[str] = Field(None)

    # Pydantic V2 style model_validator
    @model_validator(mode='after')  # mode='after' чтобы работать с уже преобразованными значениями Enum
    def check_and_clean_conditional_fields(self) -> 'UpdateRequestStatusPayload':
        if self.new_status == models.ConnectionRequestStatusEnum.NEEDS_REWORK and not (
                self.admin_notes and self.admin_notes.strip()):
            raise ValueError("Комментарий обязателен для 'Требует доработки'.")
        elif self.new_status == models.ConnectionRequestStatusEnum.CANCELLED and not self.cancel_reason:
            raise ValueError("Причина отмены обязательна для 'Не заведена / Отменена'.")
        elif self.new_status == models.ConnectionRequestStatusEnum.COMPLETED:
            if not (self.completion_id and self.completion_id.strip()): raise ValueError(
                "ID Заявки обязателен для 'Заведена'.")
            if not self.completion_content: raise ValueError("Наполнение обязательно для 'Заведена'.")

        # Очистка полей, которые нерелевантны для нового статуса
        if self.new_status != models.ConnectionRequestStatusEnum.NEEDS_REWORK: self.admin_notes = None
        if self.new_status != models.ConnectionRequestStatusEnum.CANCELLED: self.cancel_reason = None
        if self.new_status != models.ConnectionRequestStatusEnum.COMPLETED:
            self.completion_id = None
            self.completion_content = None
            self.completion_admin_notes = None
        return self


class ConnectionRequestBase(BaseModel):
    request_type: models.ConnectionRequestTypeEnum
    city: models.ConnectionCityEnum
    connection_type: Optional[models.ConnectionTechnologyEnum] = None # Made optional as per user_requests
    request_source: Optional[models.ConnectionSourceEnum] = None # Made optional as per user_requests
    fio: str = Field(..., min_length=1)
    phone_number: str = Field(..., min_length=5)
    phone_number2: Optional[str] = Field(None, min_length=5)
    connection_address: str = Field(..., min_length=5)
    connection_date1: date
    connection_interval1: str = Field(..., pattern=r"^\d{1,2}-\d{1,2}$")
    connection_date2: Optional[date] = None
    connection_interval2: Optional[str] = Field(None, pattern=r"^\d{1,2}-\d{1,2}$")
    tariff_name: str = Field(..., min_length=1)
    speed: Optional[int] = Field(None, ge=0)
    router_option: Optional[models.RouterOptionEnum] = models.RouterOptionEnum.NO
    settopbox_option: Optional[models.SetTopBoxOptionEnum] = models.SetTopBoxOptionEnum.NO
    settopbox_count: int = Field(default=0, ge=0, le=5)
    sim_option: Optional[models.SimOptionEnum] = models.SimOptionEnum.NO
    sim_count: int = Field(default=0, ge=0, le=5)
    video_external_count: int = Field(default=0, ge=0, le=6)
    video_internal_count: int = Field(default=0, ge=0, le=6)
    # --- NEW Video Surveillance Types for Admin Panel Display ---
    video_external_type: Optional[models.VideoExternalTypeEnum] = None
    video_internal_type: Optional[models.VideoInternalTypeEnum] = None
    # --- End NEW Fields ---
    speaker_neo_count: int = Field(default=0, ge=0, le=6)
    speaker_mini_count: int = Field(default=0, ge=0, le=6)
    speaker_bolshaya_count: int = Field(default=0, ge=0, le=6)
    speaker_pro_count: int = Field(default=0, ge=0, le=6)
    supervisor_id: Optional[int] = Field(None, ge=1)
    user_notes: Optional[str] = Field(None)
    model_config = ConfigDict(from_attributes=True, use_enum_values=True) # Added use_enum_values


class UserResponseForRequest(BaseModel):
    id: int
    fio: str
    model_config = ConfigDict(from_attributes=True)


class SupervisorResponseForRequest(BaseModel):
    id: int
    fio: str
    phone_number: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class AdminConnectionRequestResponse(ConnectionRequestBase):
    id: int
    status: models.ConnectionRequestStatusEnum
    created_at: datetime
    operator_id: Optional[int] = None
    processed_at: Optional[datetime] = None
    admin_notes: Optional[str] = None
    cancel_reason: Optional[str] = None

    operator: Optional[UserResponseForRequest] = None
    supervisor: Optional[SupervisorResponseForRequest] = None

    completion_id: Optional[str] = None
    completion_content: Optional[List[str]] = None # Assuming this is a list of strings in the DB
    completion_admin_notes: Optional[str] = None
    included_status: Optional[models.ConnectionIncludedStatusEnum] = None
    included_status_updated_at: Optional[datetime] = None
    # video_external_type and video_internal_type are inherited from ConnectionRequestBase
    model_config = ConfigDict(from_attributes=True, arbitrary_types_allowed=True, use_enum_values=True)


# --- Connection Request Management ---
@admin_requests_router.get("/admin/connection_requests_panel", response_class=HTMLResponse)
async def get_admin_connection_requests_panel(
        request: Request,
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): return admin_dependency
    current_admin: models.Admin = admin_dependency

    if current_admin.permission_level < 1: raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет прав")

    # These are fine, they are for filtering/modal options, not direct display of enum values in cards
    status_options = [{"value": e.value, "text": t} for e, t in
                      [(models.ConnectionRequestStatusEnum.NEW, "На рассмотрении"),
                       (models.ConnectionRequestStatusEnum.PROCESSING, "В обработке"),
                       (models.ConnectionRequestStatusEnum.NEEDS_REWORK, "Требует доработки"),
                       (models.ConnectionRequestStatusEnum.COMPLETED, "Заведена"),
                       (models.ConnectionRequestStatusEnum.CANCELLED, "Не заведена / Отменена")]]
    cancel_reasons = [{"value": e.value, "text": e.value} for e in models.CancelStatus_adm]
    completion_contents = [{"value": e.value, "text": e.value} for e in models.ConnectionCompletionContentEnum]
    included_status_options = [{"value": models.ConnectionIncludedStatusEnum.INCLUDED.value, "text": "Включена"},
                               {"value": models.ConnectionIncludedStatusEnum.NOT_INCLUDED.value, "text": "Не включена"}]

    return templates.TemplateResponse("admin_connection_requests.html", {
        "request": request, "admin_name": current_admin.fio,
        "status_filter_options": status_options, "cancel_reason_options": cancel_reasons,
        "completion_content_options": completion_contents,
        "included_status_filter_options": included_status_options
    })


@admin_requests_router.get("/api/admin/connection_requests", response_model=List[AdminConnectionRequestResponse])
async def list_admin_connection_requests(
        client_fio: Optional[str] = Query(None), operator_fio: Optional[str] = Query(None),
        day: Optional[int] = Query(None, ge=1, le=31),
        statuses: Optional[List[models.ConnectionRequestStatusEnum]] = Query(None),
        completion_id: Optional[str] = Query(None),
        completion_content_filter: Optional[List[models.ConnectionCompletionContentEnum]] = Query(None,
                                                                                                  alias="completion_content"),
        included_status_filter: Optional[models.ConnectionIncludedStatusEnum] = Query(None, alias="included_status"),
        sort_by: str = Query("created_at_desc"),
        db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    if current_admin.permission_level < 1: raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет прав")
    try:
        stmt = select(models.ConnectionRequest).options(
            selectinload(models.ConnectionRequest.supervisor),
            selectinload(models.ConnectionRequest.operator)
        )
        if client_fio: stmt = stmt.filter(models.ConnectionRequest.fio.ilike(f"%{client_fio}%"))
        if operator_fio:
            UserAlias = aliased(models.User)
            stmt = stmt.join(UserAlias, models.ConnectionRequest.operator_id == UserAlias.id) \
                .filter(UserAlias.fio.ilike(f"%{operator_fio}%"))
        if day: stmt = stmt.filter(extract('day', models.ConnectionRequest.created_at) == day)
        if statuses: stmt = stmt.filter(models.ConnectionRequest.status.in_(statuses))
        if completion_id: stmt = stmt.filter(models.ConnectionRequest.completion_id == completion_id)


        if included_status_filter:
            # Only apply included_status_filter if 'COMPLETED' is among the statuses, or if no status filter is active
            apply_included_filter = not statuses or models.ConnectionRequestStatusEnum.COMPLETED in statuses
            if apply_included_filter:
                 stmt = stmt.filter(models.ConnectionRequest.included_status == included_status_filter)
            elif statuses and models.ConnectionRequestStatusEnum.COMPLETED not in statuses :
                 # If COMPLETED is not in statuses, included_status filter is irrelevant, so effectively ignore it or ensure no results for it.
                 # One way is to add a condition that will always be false if included_status_filter is set but COMPLETED is not.
                 # However, SQLAlchemy might optimize this. Better to handle this logic in Python if it becomes complex.
                 # For now, we'll let it pass; if COMPLETED is not in `statuses`, the primary status filter will exclude them anyway.
                 pass


        sort_column = models.ConnectionRequest.created_at
        if sort_by == "created_at_asc":
            stmt = stmt.order_by(asc(sort_column))
        else:
            stmt = stmt.order_by(desc(sort_column))

        result = await db.execute(stmt)
        requests_db = result.scalars().all()

        # Python-side filtering for completion_content if it's complex for SQL
        if completion_content_filter and (not statuses or models.ConnectionRequestStatusEnum.COMPLETED in statuses):
            filtered_requests_py = []
            content_values_to_check = {c.value for c in completion_content_filter}
            for req_db_item in requests_db:
                if req_db_item.status == models.ConnectionRequestStatusEnum.COMPLETED and \
                   req_db_item.completion_content and isinstance(req_db_item.completion_content, list):
                    if content_values_to_check.issubset(set(req_db_item.completion_content)):
                        filtered_requests_py.append(req_db_item)
                elif not completion_content_filter : # if no content filter, include all that passed other filters
                    filtered_requests_py.append(req_db_item)

            # If completion_content_filter was active, requests_db becomes the Python-filtered list
            if completion_content_filter:
                 requests_db = filtered_requests_py
            # If no completion_content_filter, requests_db remains as fetched from DB (after other SQL filters)


        # Validate and return
        response_list = []
        for r_db in requests_db:
            try:
                response_list.append(AdminConnectionRequestResponse.model_validate(r_db))
            except ValidationError as e:
                logger.error(f"Pydantic validation error for request ID {r_db.id}: {e.errors()}", exc_info=True)
                # Decide how to handle: skip, log and return partial, or raise 500
                # For now, log and skip the problematic record
        return response_list

    except Exception as e:
        logger.error(f"Error listing connection requests for admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка получения списка заявок")


@admin_requests_router.put("/api/admin/connection_requests/{request_id}/status",
                           response_model=AdminConnectionRequestResponse)
async def update_connection_request_status(
        request_id: int, payload: UpdateRequestStatusPayload, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    req_db_obj = await db.get(models.ConnectionRequest, request_id, options=[
        selectinload(models.ConnectionRequest.operator), selectinload(models.ConnectionRequest.supervisor)
    ])
    if not req_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")

    original_status = req_db_obj.status
    try:
        req_db_obj.status = payload.new_status
        req_db_obj.processed_at = datetime.now(timezone.utc)

        if payload.new_status == models.ConnectionRequestStatusEnum.NEEDS_REWORK:
            req_db_obj.admin_notes = payload.admin_notes
            req_db_obj.cancel_reason, req_db_obj.completion_id, req_db_obj.completion_content, req_db_obj.completion_admin_notes, req_db_obj.included_status, req_db_obj.included_status_updated_at = None, None, None, None, None, None
        elif payload.new_status == models.ConnectionRequestStatusEnum.CANCELLED:
            req_db_obj.cancel_reason = payload.cancel_reason.value if payload.cancel_reason else None
            req_db_obj.admin_notes = payload.admin_notes
            req_db_obj.completion_id, req_db_obj.completion_content, req_db_obj.completion_admin_notes, req_db_obj.included_status, req_db_obj.included_status_updated_at = None, None, None, None, None
        elif payload.new_status == models.ConnectionRequestStatusEnum.COMPLETED:
            req_db_obj.completion_id = payload.completion_id
            req_db_obj.completion_content = [item.value for item in
                                             payload.completion_content] if payload.completion_content else None
            req_db_obj.completion_admin_notes = payload.completion_admin_notes
            req_db_obj.admin_notes, req_db_obj.cancel_reason = None, None
            if req_db_obj.completion_id:
                existing_stmt = select(models.ConnectionRequest.id).filter(
                    models.ConnectionRequest.completion_id == req_db_obj.completion_id,
                    models.ConnectionRequest.id != req_db_obj.id)
                if (await db.execute(existing_stmt)).scalar_one_or_none():
                    raise HTTPException(status.HTTP_409_CONFLICT, f"ID '{req_db_obj.completion_id}' уже используется.")
        else:  # NEW, PROCESSING
            req_db_obj.admin_notes, req_db_obj.cancel_reason, req_db_obj.completion_id, req_db_obj.completion_content, req_db_obj.completion_admin_notes = None, None, None, None, None
            if original_status == models.ConnectionRequestStatusEnum.COMPLETED:
                req_db_obj.included_status, req_db_obj.included_status_updated_at = None, None

        await db.commit()
        await db.refresh(req_db_obj)
        if req_db_obj.operator: await db.refresh(req_db_obj.operator)
        if req_db_obj.supervisor: await db.refresh(req_db_obj.supervisor)

        return AdminConnectionRequestResponse.model_validate(req_db_obj)
    except ValidationError as ve:
        await db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=ve.errors())
    except HTTPException as he:
        await db.rollback(); raise he
    except Exception as e:
        await db.rollback();
        logger.error(f"Error updating status for request {request_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД при обновлении статуса заявки")


@admin_requests_router.put("/api/admin/connection_requests/{request_id}/included_status",
                           response_model=AdminConnectionRequestResponse)
async def update_connection_request_included_status(
        request_id: int, payload: UpdateIncludedStatusPayload, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    req_db_obj = await db.get(models.ConnectionRequest, request_id, options=[
        selectinload(models.ConnectionRequest.operator), selectinload(models.ConnectionRequest.supervisor)
    ])
    if not req_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    if req_db_obj.status != models.ConnectionRequestStatusEnum.COMPLETED:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            detail="Статус 'Включена'/'Не включена' можно установить только для заведенных заявок.")

    try:
        req_db_obj.included_status = payload.new_included_status
        req_db_obj.included_status_updated_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(req_db_obj)
        if req_db_obj.operator: await db.refresh(req_db_obj.operator)
        if req_db_obj.supervisor: await db.refresh(req_db_obj.supervisor)
        return AdminConnectionRequestResponse.model_validate(req_db_obj)
    except Exception as e:
        await db.rollback();
        logger.error(f"Error updating included_status for request {request_id} by admin {admin_fio_for_log}: {e}",
                     exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД при обновлении статуса включения.")


@admin_requests_router.delete("/api/admin/connection_requests/{request_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection_request(
        request_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    if current_admin.permission_level < 2: raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет прав для удаления")

    req_db_obj = await db.get(models.ConnectionRequest, request_id)
    if not req_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    try:
        await db.delete(req_db_obj)
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback();
        logger.error(f"Error deleting request {request_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД при удалении заявки")

# --- END OF FILE admin_requests.py ---