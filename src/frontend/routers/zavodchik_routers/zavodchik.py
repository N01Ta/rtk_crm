import logging
from fastapi.encoders import jsonable_encoder
from typing import List, Optional, Dict, Any, Union
from fastapi import APIRouter, Request, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import delete, update, desc, asc, or_, and_, extract, cast, String, JSON, select
from sqlalchemy.dialects.postgresql import JSONB
from datetime import datetime, date, timezone

# --- Add path and Import dependencies ---
import os, sys

sys.path.append(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__))))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__)))))))

from secur import (
    templates,
    get_db,
    get_current_zavodchik
)
import models
from ..admin_routers.admin_requsets import (
    AdminConnectionRequestResponse,
    UpdateRequestStatusPayload,
    UpdateIncludedStatusPayload
)

logger = logging.getLogger(__name__)
zavodchik_router = APIRouter(
    prefix="/zavodchik",
    tags=["Zavodchik Panel"]
)

# --- Constants for copy template keys (used by backend to form the response for JS) ---
# Эти ключи будут использованы в JS для доступа к данным из /copy_details
JS_COPY_KEY_COMPLETION_ID = "ID заведенной заявки"
JS_COPY_KEY_COMPLETION_CONTENT = "Наполнение"
JS_COPY_KEY_CONNECTION_DATE_INTERVAL = "Дата1 временной промежуток 1"
JS_COPY_KEY_OPERATOR_FIO = "АП"


# --- HTML Page Route ---
@zavodchik_router.get("/panel", response_class=HTMLResponse)
async def get_zavodchik_panel(
        request: Request,
        current_zavodchik: models.Zavodchik = Depends(get_current_zavodchik),
        db: AsyncSession = Depends(get_db)
):
    stmt_assigned_teams = select(models.Command) \
        .join(models.zavodchik_team_assignment) \
        .filter(models.zavodchik_team_assignment.c.zavodchik_id == current_zavodchik.id) \
        .order_by(models.Command.name)
    result_teams = await db.execute(stmt_assigned_teams)
    assigned_teams = result_teams.scalars().all()

    status_options = [{"value": e.value, "text": t} for e, t in
                      [(models.ConnectionRequestStatusEnum.NEW, "На рассмотрении"),
                       (models.ConnectionRequestStatusEnum.PROCESSING, "В обработке"),
                       (models.ConnectionRequestStatusEnum.NEEDS_REWORK, "Требует доработки"),
                       (models.ConnectionRequestStatusEnum.COMPLETED, "Заведена"),
                       (models.ConnectionRequestStatusEnum.CANCELLED, "Не заведена / Отменена")]]
    cancel_reasons = [{"value": e.value, "text": e.value} for e in models.CancelStatus_adm]
    completion_contents = [{"value": e.value, "text": e.value} for e in models.ConnectionCompletionContentEnum]
    included_status_options = [
        {"value": models.ConnectionIncludedStatusEnum.INCLUDED.value, "text": "Включена"},
        {"value": models.ConnectionIncludedStatusEnum.NOT_INCLUDED.value, "text": "Не включена"}
    ]

    context = {
        "request": request,
        "zavodchik_name": current_zavodchik.fio,
        "assigned_teams": [{"id": team.id, "name": team.name} for team in assigned_teams],
        "status_filter_options": status_options,
        "cancel_reason_options": cancel_reasons,
        "completion_content_options": completion_contents,
        "included_status_filter_options": included_status_options,
        # Pass JS constants to template for JS to use (optional, JS can define them too)
        "JS_COPY_KEY_COMPLETION_ID": JS_COPY_KEY_COMPLETION_ID,
        "JS_COPY_KEY_COMPLETION_CONTENT": JS_COPY_KEY_COMPLETION_CONTENT,
        "JS_COPY_KEY_CONNECTION_DATE_INTERVAL": JS_COPY_KEY_CONNECTION_DATE_INTERVAL,
        "JS_COPY_KEY_OPERATOR_FIO": JS_COPY_KEY_OPERATOR_FIO,
    }
    return templates.TemplateResponse("zavodchik_panel.html", context)


# --- API Route for Getting Connection Requests ---
@zavodchik_router.get("/api/connection_requests", response_model=List[AdminConnectionRequestResponse])
async def list_zavodchik_connection_requests(
        team_id: Optional[int] = Query(None, description="Фильтр по ID команды"),
        client_fio: Optional[str] = Query(None),
        operator_fio: Optional[str] = Query(None),
        day: Optional[int] = Query(None, ge=1, le=31),
        statuses: Optional[List[models.ConnectionRequestStatusEnum]] = Query(None),
        completion_id: Optional[str] = Query(None),
        completion_content_filter: Optional[List[models.ConnectionCompletionContentEnum]] = Query(None,
                                                                                                  alias="completion_content"),
        included_status_filter: Optional[models.ConnectionIncludedStatusEnum] = Query(None, alias="included_status"),
        sort_by: str = Query("created_at_desc"),
        db: AsyncSession = Depends(get_db),
        current_zavodchik: models.Zavodchik = Depends(get_current_zavodchik)
):
    try:
        assigned_team_ids_query = select(models.zavodchik_team_assignment.c.team_id).where(
            models.zavodchik_team_assignment.c.zavodchik_id == current_zavodchik.id
        )
        result_team_ids = await db.execute(assigned_team_ids_query)
        assigned_team_ids = [id_tuple[0] for id_tuple in result_team_ids.all()]

        if not assigned_team_ids:
            return []

        # Ensure User.team is loaded for operator_team_name in the response
        stmt = select(models.ConnectionRequest).options(
            selectinload(models.ConnectionRequest.supervisor),
            selectinload(models.ConnectionRequest.operator).selectinload(models.User.team)  # Crucial for team name
        ).join(models.User, models.ConnectionRequest.operator_id == models.User.id) \
            .filter(models.User.team_id.in_(assigned_team_ids))

        if team_id is not None:
            if team_id not in assigned_team_ids:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет доступа к указанной команде")
            stmt = stmt.filter(models.User.team_id == team_id)

        if client_fio: stmt = stmt.filter(models.ConnectionRequest.fio.ilike(f"%{client_fio}%"))
        if operator_fio: stmt = stmt.filter(models.User.fio.ilike(f"%{operator_fio}%"))
        if day: stmt = stmt.filter(extract('day', models.ConnectionRequest.created_at) == day)
        if statuses: stmt = stmt.filter(models.ConnectionRequest.status.in_(statuses))
        if completion_id: stmt = stmt.filter(
            models.ConnectionRequest.completion_id.ilike(f"%{completion_id}%"))  # Using ilike

        if included_status_filter:
            apply_included_filter = not statuses or models.ConnectionRequestStatusEnum.COMPLETED in statuses
            if apply_included_filter:
                stmt = stmt.filter(models.ConnectionRequest.included_status == included_status_filter)

        sort_column = models.ConnectionRequest.created_at
        if sort_by == "created_at_asc":
            stmt = stmt.order_by(asc(sort_column))
        else:
            stmt = stmt.order_by(desc(sort_column))

        result_requests = await db.execute(stmt)
        requests_db = result_requests.scalars().all()

        if completion_content_filter and (not statuses or models.ConnectionRequestStatusEnum.COMPLETED in statuses):
            filtered_requests_py = []
            content_values_to_check = {c.value for c in completion_content_filter}
            for req_db_item in requests_db:
                if req_db_item.status == models.ConnectionRequestStatusEnum.COMPLETED and \
                        req_db_item.completion_content and isinstance(req_db_item.completion_content, list):
                    if content_values_to_check.issubset(set(req_db_item.completion_content)):
                        filtered_requests_py.append(req_db_item)
                elif not completion_content_filter:
                    filtered_requests_py.append(req_db_item)
            if completion_content_filter:
                requests_db = filtered_requests_py

        response_list = []
        for r_db in requests_db:
            try:
                # Ensure that operator and their team are loaded before validation
                # This should be handled by selectinload, but an explicit check or refresh can be added if issues persist.
                # if r_db.operator and not hasattr(r_db.operator, 'team'): await db.refresh(r_db.operator, ['team'])
                response_list.append(AdminConnectionRequestResponse.model_validate(r_db))
            except ValidationError as e:
                logger.error(
                    f"Pydantic validation error for request ID {r_db.id} by zavodchik {current_zavodchik.fio}: {e.errors()}",
                    exc_info=True)
        return response_list

    except Exception as e:
        logger.error(
            f"Error listing connection requests for zavodchik {current_zavodchik.id} ({current_zavodchik.fio}): {e}",
            exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка получения списка заявок")


# --- API Route for Updating Request Status ---
@zavodchik_router.put("/api/connection_requests/{request_id}/status", response_model=AdminConnectionRequestResponse)
async def update_zavodchik_connection_request_status(
        request_id: int,
        payload: UpdateRequestStatusPayload,
        db: AsyncSession = Depends(get_db),
        current_zavodchik: models.Zavodchik = Depends(get_current_zavodchik)
):
    req = await db.get(models.ConnectionRequest, request_id, options=[
        selectinload(models.ConnectionRequest.operator).selectinload(models.User.team),
        selectinload(models.ConnectionRequest.supervisor)
    ])

    if not req: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Заявка не найдена")
    if not req.operator or not req.operator.team_id:
        logger.error(f"Request {request_id} has no operator or operator team assigned.")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Невозможно определить команду заявки.")

    assigned_team_ids_query = select(models.zavodchik_team_assignment.c.team_id).where(
        models.zavodchik_team_assignment.c.zavodchik_id == current_zavodchik.id
    )
    result_assigned_ids = await db.execute(assigned_team_ids_query)
    assigned_team_ids = {id_tuple[0] for id_tuple in result_assigned_ids.all()}

    if req.operator.team_id not in assigned_team_ids:
        logger.warning(
            f"Zavodchik {current_zavodchik.id} tried to update request {request_id} from team {req.operator.team_id}, but is only assigned to {assigned_team_ids}.")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Нет доступа к изменению статуса этой заявки.")

    original_status = req.status
    try:
        req.status = payload.new_status
        req.processed_at = datetime.now(timezone.utc)

        if payload.new_status == models.ConnectionRequestStatusEnum.NEEDS_REWORK:
            req.admin_notes = payload.admin_notes
            req.cancel_reason, req.completion_id, req.completion_content, req.completion_admin_notes, req.included_status, req.included_status_updated_at = None, None, None, None, None, None
        elif payload.new_status == models.ConnectionRequestStatusEnum.CANCELLED:
            req.cancel_reason = payload.cancel_reason.value if payload.cancel_reason else None
            req.admin_notes = payload.admin_notes
            req.completion_id, req.completion_content, req.completion_admin_notes, req.included_status, req.included_status_updated_at = None, None, None, None, None
        elif payload.new_status == models.ConnectionRequestStatusEnum.COMPLETED:
            req.completion_id = payload.completion_id
            req.completion_content = [item.value for item in
                                      payload.completion_content] if payload.completion_content else None
            req.completion_admin_notes = payload.completion_admin_notes
            req.admin_notes, req.cancel_reason = None, None
            if req.completion_id:
                existing_stmt = select(models.ConnectionRequest.id).filter(
                    models.ConnectionRequest.completion_id == req.completion_id,
                    models.ConnectionRequest.id != req.id
                )
                existing_result = await db.execute(existing_stmt)
                existing = existing_result.scalar_one_or_none()
                if existing: raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                                 detail=f"ID '{req.completion_id}' уже используется в заявке №{existing}.")
        else:
            req.admin_notes, req.cancel_reason, req.completion_id, req.completion_content, req.completion_admin_notes = None, None, None, None, None
            if original_status == models.ConnectionRequestStatusEnum.COMPLETED:
                req.included_status, req.included_status_updated_at = None, None

        await db.commit()
        await db.refresh(req)  # Refresh req itself
        # Explicitly refresh related objects if they were loaded and might be stale for the response
        if req.operator:
            await db.refresh(req.operator)
            if req.operator.team:  # Check if team was loaded (it should be due to selectinload)
                await db.refresh(req.operator.team)
        if req.supervisor:
            await db.refresh(req.supervisor)

        return AdminConnectionRequestResponse.model_validate(req)
    except ValidationError as ve:
        await db.rollback()
        logger.warning(
            f"Validation error updating status for req {request_id} by zavodchik {current_zavodchik.fio}: {ve.errors()}",
            exc_info=True)
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=jsonable_encoder(ve.errors()))
    except HTTPException as he:
        await db.rollback();
        raise he
    except Exception as e:
        await db.rollback()
        logger.error(
            f"Error updating status for request {request_id} by zavodchik {current_zavodchik.id} ({current_zavodchik.fio}): {e}",
            exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка БД при обновлении статуса заявки")


# --- API Route for Updating Included Status ---
@zavodchik_router.put("/api/connection_requests/{request_id}/included_status",
                      response_model=AdminConnectionRequestResponse)
async def update_zavodchik_connection_request_included_status(
        request_id: int,
        payload: UpdateIncludedStatusPayload,
        db: AsyncSession = Depends(get_db),
        current_zavodchik: models.Zavodchik = Depends(get_current_zavodchik)
):
    req = await db.get(models.ConnectionRequest, request_id, options=[
        selectinload(models.ConnectionRequest.operator).selectinload(models.User.team),
        selectinload(models.ConnectionRequest.supervisor)
    ])

    if not req: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Заявка не найдена")
    if not req.operator or not req.operator.team_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Невозможно определить команду заявки.")

    assigned_team_ids_query = select(models.zavodchik_team_assignment.c.team_id).where(
        models.zavodchik_team_assignment.c.zavodchik_id == current_zavodchik.id
    )
    result_assigned_ids = await db.execute(assigned_team_ids_query)
    assigned_team_ids = {id_tuple[0] for id_tuple in result_assigned_ids.all()}
    if req.operator.team_id not in assigned_team_ids:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет доступа к изменению этой заявки.")

    if req.status != models.ConnectionRequestStatusEnum.COMPLETED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Статус 'Включена'/'Не включена' можно установить только для заведенных заявок.")

    try:
        req.included_status = payload.new_included_status
        req.included_status_updated_at = datetime.now(timezone.utc)

        await db.commit()
        await db.refresh(req)
        if req.operator:
            await db.refresh(req.operator)
            if req.operator.team:
                await db.refresh(req.operator.team)
        if req.supervisor:
            await db.refresh(req.supervisor)

        return AdminConnectionRequestResponse.model_validate(req)
    except Exception as e:
        await db.rollback()
        logger.error(
            f"Error updating included status for request {request_id} by zavodchik {current_zavodchik.id} ({current_zavodchik.fio}): {e}",
            exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка БД при обновлении статуса включения")


# --- API Route for Copying Request Details ---
@zavodchik_router.get("/api/connection_requests/{request_id}/copy_details", response_model=Dict[str, str])
async def get_request_details_for_copy(
        request_id: int,
        db: AsyncSession = Depends(get_db),
        current_zavodchik: models.Zavodchik = Depends(get_current_zavodchik)
):
    req = await db.get(models.ConnectionRequest, request_id, options=[
        selectinload(models.ConnectionRequest.operator)  # Operator is needed for FIO
    ])

    if not req: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Заявка не найдена")
    if not req.operator or not req.operator.team_id:
        logger.error(f"Request {request_id} for copy has no operator or operator team assigned.")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Невозможно определить команду заявки или данные оператора.")

    assigned_team_ids_query = select(models.zavodchik_team_assignment.c.team_id).where(
        models.zavodchik_team_assignment.c.zavodchik_id == current_zavodchik.id
    )
    result_assigned_ids = await db.execute(assigned_team_ids_query)
    assigned_team_ids = {id_tuple[0] for id_tuple in result_assigned_ids.all()}
    if req.operator.team_id not in assigned_team_ids:
        logger.warning(
            f"Zavodchik {current_zavodchik.id} tried to copy request {request_id} from team {req.operator.team_id}, but is not assigned.")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Нет доступа к копированию данных этой заявки.")

    if req.status != models.ConnectionRequestStatusEnum.COMPLETED:
        logger.info(
            f"Attempt to copy request {request_id} with status {req.status} by zavodchik {current_zavodchik.fio}. Denied.")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Копирование доступно только для заведенных заявок.")

    try:
        details_to_copy = {}
        details_to_copy[JS_COPY_KEY_COMPLETION_ID] = req.completion_id if req.completion_id else "Ошибка данных"

        if req.completion_content and isinstance(req.completion_content, list) and len(req.completion_content) > 0:
            details_to_copy[JS_COPY_KEY_COMPLETION_CONTENT] = "+".join(req.completion_content)
        elif req.completion_content:  # if it's a string already (though shouldn't be based on model)
            details_to_copy[JS_COPY_KEY_COMPLETION_CONTENT] = str(req.completion_content)
        else:
            details_to_copy[JS_COPY_KEY_COMPLETION_CONTENT] = "Ошибка данных"

        if req.connection_date1 and req.connection_interval1:
            date_str = req.connection_date1.strftime("%d.%m.%Y")
            interval_str = req.connection_interval1
            details_to_copy[JS_COPY_KEY_CONNECTION_DATE_INTERVAL] = f"{date_str} {interval_str}"
        else:
            details_to_copy[JS_COPY_KEY_CONNECTION_DATE_INTERVAL] = "Ошибка данных"

        # FIO оператора (АП)
        operator_fio_value = "Не загружено"  # Default if operator or FIO is missing
        if req.operator and req.operator.fio:
            operator_fio_value = req.operator.fio
        details_to_copy[JS_COPY_KEY_OPERATOR_FIO] = operator_fio_value

        return details_to_copy
    except Exception as e:
        logger.error(
            f"Error preparing copy details for request {request_id} by zavodchik {current_zavodchik.id} ({current_zavodchik.fio}): {e}",
            exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка при подготовке данных для копирования.")