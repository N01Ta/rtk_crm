# --- START OF FILE admin_schedule_requests.py ---

import os
import sys
from typing import List, Optional, Union, Tuple
from datetime import datetime, date, timedelta, timezone, time as time_obj

from fastapi import (APIRouter, Depends, HTTPException, status, Query)
from pydantic import BaseModel, Field, field_validator, ConfigDict, root_validator

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import desc, update, select

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from secur import get_db, get_current_admin
import models
# ScheduleRequestTypeEnum больше не импортируем, будем использовать строки

import logging

logger = logging.getLogger(__name__)

admin_schedule_requests_router = APIRouter()


# --- Pydantic Models ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True
    message: Optional[str] = None


class ScheduleChangeRequestItem(BaseModel):
    id: int
    user_id: int
    user_fio: Optional[str] = None
    request_date: date
    requested_start_time: Optional[str] = None
    requested_end_time: Optional[str] = None
    reason: str
    status: models.ScheduleChangeRequestStatusEnum
    created_at: datetime
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


class ProcessScheduleRequestPayload(BaseModel):
    decision: models.ScheduleChangeRequestStatusEnum
    admin_notes: Optional[str] = Field(None, max_length=500)
    block_resubmit: bool = False

    request_type: str  # Принимаем как строку
    requested_start_time: Optional[str] = None
    requested_end_time: Optional[str] = None

    @field_validator('decision')
    @classmethod
    def decision_must_be_final(cls,
                               v: models.ScheduleChangeRequestStatusEnum) -> models.ScheduleChangeRequestStatusEnum:
        if v not in [models.ScheduleChangeRequestStatusEnum.APPROVED, models.ScheduleChangeRequestStatusEnum.REJECTED]:
            raise ValueError('Решение должно быть либо APPROVED, либо REJECTED')
        return v

    @field_validator('request_type')
    @classmethod
    def request_type_must_be_valid(cls, v: str) -> str:
        allowed_types = ["time_change", "day_off", "sick_leave"]
        if v not in allowed_types:
            raise ValueError(f"Недопустимый тип заявки. Допустимые значения: {', '.join(allowed_types)}")
        return v

    @root_validator(pre=False, skip_on_failure=True)
    @classmethod
    def check_times_based_on_type(cls, values):
        req_type, start_time, end_time = values.get('request_type'), values.get('requested_start_time'), values.get(
            'requested_end_time')
        if req_type == "time_change":  # Сравниваем со строкой
            if not start_time or not end_time:
                raise ValueError("Для 'time_change' время начала и конца обязательны в payload.")
            try:
                time_obj.fromisoformat(start_time[:5])
                time_obj.fromisoformat(end_time[:5])
            except ValueError:
                raise ValueError("Неверный формат времени для 'time_change' в payload. Ожидается ЧЧ:ММ.")
        elif req_type in ["day_off", "sick_leave"]:  # Сравниваем со строками
            pass  # Время может быть None
        return values


# --- Helper Functions (остаются без изменений) ---
def _format_time_to_hhmmss(time_str: Optional[str]) -> Optional[str]:
    """Приводит время из 'ЧЧ:ММ' или 'ЧЧ:ММ:СС' к 'ЧЧ:ММ:СС'. Возвращает None при ошибке."""
    if not time_str:
        return None
    parts = time_str.split(':')
    try:
        h = int(parts[0])
        m = int(parts[1])
        s = int(parts[2]) if len(parts) > 2 else 0
        if not (0 <= h <= 23 and 0 <= m <= 59 and 0 <= s <= 59):
            return None
        return f"{h:02d}:{m:02d}:{s:02d}"
    except (ValueError, IndexError):
        return None


def _calculate_duration_hh_mm_ss(start_time_str: Optional[str], end_time_str: Optional[str]) -> Optional[str]:
    """Рассчитывает длительность между двумя временными строками и возвращает в формате ЧЧ:ММ:СС."""
    start_t_formatted = _format_time_to_hhmmss(start_time_str)
    end_t_formatted = _format_time_to_hhmmss(end_time_str)

    if not start_t_formatted or not end_t_formatted:
        return None

    try:
        start_t = time_obj.fromisoformat(start_t_formatted)
        end_t = time_obj.fromisoformat(end_t_formatted)

        start_dt = datetime.combine(date.min, start_t)
        end_dt = datetime.combine(date.min, end_t)

        if end_dt <= start_dt:
            if end_t == start_t and start_t != time_obj(0, 0, 0):
                delta = timedelta(hours=24)
            elif end_dt < start_dt:
                end_dt += timedelta(days=1)
                delta = end_dt - start_dt
            else:
                delta = timedelta(seconds=0)
        else:
            delta = end_dt - start_dt

        total_seconds = int(delta.total_seconds())
        if total_seconds < 0: total_seconds = 0

        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    except ValueError:
        return None


# --- API Endpoints ---
@admin_schedule_requests_router.get(
    "/api/admin/schedule_change_requests",
    response_model=List[ScheduleChangeRequestItem],
    summary="Получить список заявок на изменение графика"
)
async def get_pending_schedule_requests(
        status_filter: Optional[models.ScheduleChangeRequestStatusEnum] = Query(None, alias="status"),
        db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTTPException] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен.")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    if current_admin.permission_level < 1:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав")
    if not current_admin.team_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Администратор не привязан к команде.")

    try:
        target_status = status_filter if status_filter is not None else models.ScheduleChangeRequestStatusEnum.PENDING

        stmt = select(models.ScheduleChangeRequest).join(
            models.User, models.ScheduleChangeRequest.user_id == models.User.id
        ).filter(
            models.User.team_id == current_admin.team_id,
            models.ScheduleChangeRequest.status == target_status
        ).options(
            selectinload(models.ScheduleChangeRequest.user)
        ).order_by(models.ScheduleChangeRequest.request_date.asc(), models.ScheduleChangeRequest.created_at.asc())

        result = await db.execute(stmt)
        requests_db = result.scalars().all()

        result_list = []
        for req_db in requests_db:
            user_fio_val = req_db.user.fio if req_db.user else "Пользователь удален"
            result_list.append(ScheduleChangeRequestItem(
                id=req_db.id, user_id=req_db.user_id, user_fio=user_fio_val,
                request_date=req_db.request_date,
                requested_start_time=req_db.requested_start_time,
                requested_end_time=req_db.requested_end_time,
                reason=req_db.reason,
                status=req_db.status, created_at=req_db.created_at
            ))

        logger.info(
            f"Returning {len(result_list)} schedule requests for admin {admin_fio_for_log}, status: {target_status.value}")
        return result_list

    except Exception as e:
        logger.error(f"Error fetching schedule change requests for admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка получения заявок на изменение графика")


@admin_schedule_requests_router.put(
    "/api/admin/schedule_change_requests/{request_id}/process",
    response_model=SimpleSuccessResponse,
    summary="Обработать заявку и применить изменения к детальному графику (Graphic)"
)
async def process_schedule_change_request(
        request_id: int, payload: ProcessScheduleRequestPayload, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTTPException] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен.")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    if current_admin.permission_level < 1: raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав")
    if not current_admin.team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                                      detail="Администратор не привязан к команде.")

    stmt_req = select(models.ScheduleChangeRequest).options(
        selectinload(models.ScheduleChangeRequest.user).selectinload(models.User.team)
    ).filter(models.ScheduleChangeRequest.id == request_id)
    req_db_obj = (await db.execute(stmt_req)).scalar_one_or_none()

    if not req_db_obj: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Заявка не найдена")
    if not req_db_obj.user or req_db_obj.user.team_id != current_admin.team_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Заявка не принадлежит вашей команде или пользователь удален")
    if req_db_obj.status != models.ScheduleChangeRequestStatusEnum.PENDING:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Заявка уже обработана (статус: {req_db_obj.status.value})")
    if not req_db_obj.user.team:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Не удалось определить команду пользователя для обновления графика.")

    target_graphic_date = req_db_obj.request_date
    apply_graphic_change = True

    try:
        req_db_obj.status = payload.decision
        req_db_obj.admin_id = current_admin.id
        req_db_obj.processed_at = datetime.now(timezone.utc)
        req_db_obj.admin_notes = payload.admin_notes

        if payload.decision == models.ScheduleChangeRequestStatusEnum.APPROVED and apply_graphic_change:
            logger.info(
                f"Applying approved schedule change for request {request_id} to Graphic table for user {req_db_obj.user.fio}, date {target_graphic_date}")

            graphic_stmt = select(models.Graphic).filter_by(fio=req_db_obj.user.fio,
                                                            team_name=req_db_obj.user.team.name)
            graphic_entry = (await db.execute(graphic_stmt)).scalar_one_or_none()

            if not graphic_entry:
                logger.warning(
                    f"Graphic entry not found for {req_db_obj.user.fio} / {req_db_obj.user.team.name} for date {target_graphic_date}. Creating new one.")
                graphic_entry = models.Graphic(fio=req_db_obj.user.fio, team_name=req_db_obj.user.team.name)
                db.add(graphic_entry)

            day_num = target_graphic_date.day
            start_attr, end_attr, time_attr = f"_{day_num}_so_skolki", f"_{day_num}_do_skolki", f"_{day_num}_time"

            new_start_val, new_end_val, new_time_val = None, None, None

            if payload.request_type == "time_change":  # Сравнение со строкой
                if payload.requested_start_time and payload.requested_end_time:
                    new_start_val = _format_time_to_hhmmss(payload.requested_start_time)
                    new_end_val = _format_time_to_hhmmss(payload.requested_end_time)
                    new_time_val = _calculate_duration_hh_mm_ss(new_start_val, new_end_val)
                    if not new_start_val or not new_end_val or new_time_val is None:
                        logger.error(
                            f"Could not format or calculate duration for request {request_id}. Start: {payload.requested_start_time}, End: {payload.requested_end_time}. Graphic not updated for time.")
                        apply_graphic_change = False
                    else:
                        logger.info(
                            f"Calculated for TIME_CHANGE: Start='{new_start_val}', End='{new_end_val}', Total='{new_time_val}'")
                else:
                    logger.error(
                        f"TIME_CHANGE request {request_id} has missing start/end times in payload. Graphic not updated.")
                    apply_graphic_change = False

            elif payload.request_type == "day_off":  # Сравнение со строкой
                new_start_val, new_end_val, new_time_val = "ВЫХ", "ВЫХ", "ВЫХ"

            elif payload.request_type == "sick_leave":  # Сравнение со строкой
                new_start_val, new_end_val, new_time_val = "БОЛ", "БОЛ", "БОЛ"

            else:
                logger.error(
                    f"Unknown request_type '{payload.request_type}' for request {request_id}. Graphic not updated.")
                apply_graphic_change = False

            if apply_graphic_change:
                if hasattr(graphic_entry, start_attr):
                    setattr(graphic_entry, start_attr, new_start_val)
                else:
                    logger.error(f"Attribute '{start_attr}' not found on Graphic model for day {day_num}.")

                if hasattr(graphic_entry, end_attr):
                    setattr(graphic_entry, end_attr, new_end_val)
                else:
                    logger.error(f"Attribute '{end_attr}' not found on Graphic model for day {day_num}.")

                if hasattr(graphic_entry, time_attr):
                    setattr(graphic_entry, time_attr, new_time_val)
                else:
                    logger.error(f"Attribute '{time_attr}' not found on Graphic model for day {day_num}.")
            else:
                logger.warning(f"Graphic for request {request_id} was NOT updated due to previous errors or logic.")

        if payload.block_resubmit:
            target_block_date = req_db_obj.request_date
            logger.info(
                f"Blocking resubmit for user {req_db_obj.user_id} on date {target_block_date} by admin {admin_fio_for_log}")

            # Используем helper функцию get_or_create_daily_status_async из user.py,
            # если она доступна и корректно работает с созданием/обновлением.
            # Если нет, то копируем/адаптируем логику сюда:
            daily_status_to_block_stmt = select(models.UserDailyStatus).filter_by(
                user_id=req_db_obj.user_id, status_date=target_block_date
            )
            daily_status_to_block = (await db.execute(daily_status_to_block_stmt)).scalar_one_or_none()

            if daily_status_to_block:
                if not daily_status_to_block.can_request_schedule_change:
                    logger.info(f"Resubmit already blocked for user {req_db_obj.user_id} on {target_block_date}.")
                else:
                    daily_status_to_block.can_request_schedule_change = False
            else:
                logger.warning(
                    f"No UserDailyStatus for user {req_db_obj.user_id} on {target_block_date} to block. Creating one.")
                # Статус по умолчанию, если записи нет, должен быть определен бизнес-логикой.
                # Если это просто блокировка, то можно поставить DAY_OFF или SCHEDULED,
                # но важно, чтобы это не конфликтовало с реальным графиком, если он будет позже установлен.
                # get_or_create_daily_status_async из user.py уже имеет логику определения initial_db_status.
                # Для простоты здесь, если записи нет, создаем с дефолтным статусом и блокировкой.
                # Правильнее было бы вызвать get_or_create_daily_status_async.
                new_daily_status_to_block = models.UserDailyStatus(
                    user_id=req_db_obj.user_id,
                    status_date=target_block_date,
                    status=models.UserDailyStatusEnum.DAY_OFF,  # Безопасный дефолт
                    can_request_schedule_change=False
                )
                db.add(new_daily_status_to_block)

        await db.commit()

        applied_msg = ""
        if payload.decision == models.ScheduleChangeRequestStatusEnum.APPROVED:
            applied_msg = " График обновлен." if apply_graphic_change else " График НЕ обновлен (ошибка данных или тип заявки не обработан)."

        logger.info(
            f"Schedule change request {request_id} processed as {payload.decision.value} by admin {admin_fio_for_log}. Block resubmit: {payload.block_resubmit}. Applied to Graphic: {apply_graphic_change}")
        return SimpleSuccessResponse(message=f"Заявка '{payload.decision.value}' успешно обработана.{applied_msg}")

    except HTTPException as he:
        await db.rollback()
        raise he
    except Exception as e:
        await db.rollback()
        logger.error(f"Error processing schedule change request {request_id} by admin {admin_fio_for_log}: {e}",
                     exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка обработки заявки")

# --- END OF FILE admin_schedule_requests.py ---