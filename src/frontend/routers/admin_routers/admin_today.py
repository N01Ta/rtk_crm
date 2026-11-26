# --- START OF FILE admin_today.py ---

import os
import sys
from typing import List, Dict, Any, Optional, Tuple, Union
from datetime import datetime, date, time, timedelta, timezone
import asyncio

from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, Query)
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, field_validator, ConfigDict
import pytz
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import func as sql_func, desc, asc, update, delete, and_, cast, Float as SQLFloat, select

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from secur import (templates, get_db, get_current_admin)
import models
from models import UserDailyStatusEnum, UserWorkModeEnum, AutodistributionPriorityEnum

import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

admin_today_router = APIRouter()


# --- Pydantic Models ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True;
    message: Optional[str] = None


class UserTodayStatusResponse(BaseModel):
    id: int;
    fio: str;
    team_name: str
    # Эти поля теперь будут содержать время ЧЧ:ММ:СС или None
    today_schedule_start: Optional[str] = None;
    today_schedule_end: Optional[str] = None
    today_schedule_total: Optional[str] = None  # Это будет кол-во часов как строка "X" или "X.Y" или None

    # Это поле будет содержать "ВЫХ", "БОЛ" или "ЧЧ:ММ:СС - ЧЧ:ММ:СС (Xч)"
    # Для обратной совместимости с JS, который может ожидать schedule_start/end/total,
    # лучше передавать их раздельно, а JS пусть сам форматирует отображение.
    # Поэтому убираем schedule_display_text из API ответа и формируем его в JS.
    # schedule_display_text: Optional[str] = None

    current_status: models.UserDailyStatusEnum
    work_mode_override: models.UserWorkModeEnum
    assigned_account_login: Optional[str] = None
    assigned_account_type: Optional[models.AutodistributionPriorityEnum] = None
    rate: Optional[str] = None;
    now_hours: Optional[str] = None
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


class UserTomorrowScheduleResponse(BaseModel):
    fio: str
    # Также ЧЧ:ММ:СС или None
    tomorrow_schedule_start: Optional[str] = None
    tomorrow_schedule_end: Optional[str] = None
    tomorrow_schedule_total: Optional[str] = None  # Кол-во часов как строка "X" или "X.Y" или None
    # schedule_display_text: Optional[str] = None # Убираем, формируем в JS
    model_config = ConfigDict(from_attributes=True)


class TeamAutoDistSettingsUpdate(BaseModel):
    autodistribution_priority: models.AutodistributionPriorityEnum
    autodistribution_top_percent: int = Field(..., ge=0, le=100)


class UserWorkModeUpdateRequest(BaseModel):
    work_mode_override: models.UserWorkModeEnum


class BulkWorkModeUpdateRequest(BaseModel):
    work_mode_override: models.UserWorkModeEnum


# --- Helper Functions ---

def parse_time_from_string(time_str: Optional[str]) -> Optional[time]:
    """Парсит строку времени ЧЧ:ММ или ЧЧ:ММ:СС в объект time."""
    if not time_str or ':' not in time_str:
        return None
    try:
        parts = time_str.split(':')
        h = int(parts[0])
        m = int(parts[1])
        s = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        if 0 <= h <= 23 and 0 <= m <= 59 and 0 <= s <= 59:
            return time(h, m, s)
    except (ValueError, IndexError):
        pass
    return None


def format_time_obj_to_hh_mm_ss(time_obj: Optional[time]) -> Optional[str]:
    if time_obj is None:
        return None
    return time_obj.strftime("%H:%M:%S")


def calculate_schedule_duration(
        start_time_str: Optional[str], end_time_str: Optional[str]
) -> Tuple[Optional[time], Optional[time], Optional[str]]:
    """
    Рассчитывает длительность. Возвращает start_time_obj, end_time_obj, duration_hours_str.
    Время на входе и выходе (в объектах time) - без секунд, если не было.
    Строка длительности - "X" или "X.Y".
    """
    start_t = parse_time_from_string(start_time_str)
    end_t = parse_time_from_string(end_time_str)

    if start_t and end_t:
        if end_t <= start_t:  # Если смена пересекает полночь или указано некорректно
            # Для простоты считаем, что такие смены невалидны для расчета длительности тут
            return start_t, end_t, None

        start_dt = datetime.combine(date.min, start_t)
        end_dt = datetime.combine(date.min, end_t)

        duration_seconds = (end_dt - start_dt).total_seconds()
        duration_hours = duration_seconds / 3600

        if duration_hours == int(duration_hours):
            return start_t, end_t, str(int(duration_hours))
        else:
            return start_t, end_t, f"{duration_hours:.1f}".replace(',', '.')  # "X.Y"
    return start_t, end_t, None


async def parse_schedule_entry_admin_today(entry_value: Optional[Any]) -> Tuple[UserDailyStatusEnum, Optional[str]]:
    """
    Возвращает (UserDailyStatusEnum, Optional[str] raw_value_if_not_time)
    raw_value_if_not_time будет содержать "ВЫХ", "БОЛ" и т.д., если это не время.
    Если это время, то raw_value_if_not_time будет None.
    """
    if entry_value is None:
        return UserDailyStatusEnum.DAY_OFF, None  # или "Н/Д" если нужно отличать от пустого ВЫХ
    value_str = str(entry_value).strip().upper()
    if not value_str: return UserDailyStatusEnum.DAY_OFF, None

    if value_str == "ВЫХ": return UserDailyStatusEnum.DAY_OFF, "ВЫХ"
    if value_str == "БОЛ": return UserDailyStatusEnum.SICK_LEAVE, "БОЛ"
    if value_str == "ПРОПУСК": return UserDailyStatusEnum.ABSENT, "ПРОПУСК"

    parsed_time = parse_time_from_string(value_str)
    if parsed_time:
        return UserDailyStatusEnum.SCHEDULED, None  # Время распознано, raw_value не нужен

    logger.debug(
        f"Unknown schedule entry value '{entry_value}' in parse_schedule_entry_admin_today, treating as DAY_OFF.")
    return UserDailyStatusEnum.DAY_OFF, value_str  # Возвращаем исходное значение, если не распознано как стандартное


async def get_schedule_display_for_day_async(
        user_fio: str, team_name: str, target_date: date, db: AsyncSession
) -> Tuple[UserDailyStatusEnum, Optional[str], Optional[str], Optional[str], Optional[str]]:
    """
    Возвращает:
    - UserDailyStatusEnum: определенный статус по графику (SCHEDULED, DAY_OFF, SICK_LEAVE, ABSENT)
    - schedule_display_raw_value: "ВЫХ", "БОЛ", "ПРОПУСК" или исходная строка если не распознано, ИЛИ None если это время.
    - start_time_str (HH:MM:SS): время начала (если есть, иначе None)
    - end_time_str (HH:MM:SS): время конца (если есть, иначе None)
    - total_hours_str ("X" or "X.Y"): общее кол-во часов (если есть, иначе None)
    """
    if not user_fio or not team_name:
        return UserDailyStatusEnum.DAY_OFF, "Н/Д", None, None, None

    day_of_month = target_date.day
    try:
        stmt = select(models.Graphic).filter_by(fio=user_fio, team_name=team_name)
        graphic_entry = (await db.execute(stmt)).scalar_one_or_none()
        if not graphic_entry:
            return UserDailyStatusEnum.DAY_OFF, "График не найден", None, None, None

        start_raw_db = getattr(graphic_entry, f"_{day_of_month}_so_skolki", None)
        end_raw_db = getattr(graphic_entry, f"_{day_of_month}_do_skolki", None)
        # total_raw_db больше не используем напрямую для UserTodayStatusResponse, он будет "ВЫХ" или рассчитан

        status_enum, schedule_display_raw_val_start = await parse_schedule_entry_admin_today(start_raw_db)

        if status_enum == UserDailyStatusEnum.SCHEDULED:
            # Если parse_schedule_entry_admin_today вернул SCHEDULED, значит start_raw_db - это время
            # и schedule_display_raw_val_start будет None.
            # Теперь нужно получить end_raw_db и total_raw_db

            # Парсим время начала и конца для расчета
            start_t_obj, end_t_obj, total_h_str = calculate_schedule_duration(
                str(start_raw_db) if start_raw_db else None,
                str(end_raw_db) if end_raw_db else None
            )

            start_time_hh_mm_ss = format_time_obj_to_hh_mm_ss(start_t_obj)
            end_time_hh_mm_ss = format_time_obj_to_hh_mm_ss(end_t_obj)

            return UserDailyStatusEnum.SCHEDULED, None, start_time_hh_mm_ss, end_time_hh_mm_ss, total_h_str
        else:
            # Статус не SCHEDULED (ВЫХ, БОЛ, ПРОПУСК или нераспознанное значение)
            # schedule_display_raw_val_start содержит "ВЫХ", "БОЛ", etc.
            return status_enum, schedule_display_raw_val_start, None, None, None

    except Exception as e:
        logger.error(f"Error fetching schedule for user {user_fio} ({team_name}) for date {target_date}: {e}",
                     exc_info=True)
        return UserDailyStatusEnum.DAY_OFF, "Ошибка чтения графика", None, None, None


async def get_today_schedule_details_async(user_fio: str, team_name: str, db: AsyncSession) -> Tuple[
    Optional[str], Optional[str], Optional[str], Optional[str]]:
    """
    Возвращает:
    - schedule_display_text: Отображаемый текст для UI ("ВЫХ", "БОЛ", "ЧЧ:ММ:СС - ЧЧ:ММ:СС (Xч)" или "Н/Д")
    - start_time_api: Время начала для API (ЧЧ:ММ:СС или None)
    - end_time_api: Время конца для API (ЧЧ:ММ:СС или None)
    - total_hours_api: Всего часов для API (строка "X" или "X.Y", или None)
    """
    today = date.today()
    status_enum, schedule_raw_val, start_t_str, end_t_str, total_h_str = await get_schedule_display_for_day_async(
        user_fio, team_name, today, db)

    display_text = "Н/Д"  # По умолчанию
    if schedule_raw_val:  # Если это "ВЫХ", "БОЛ", "ПРОПУСК" или др. нераспознанное
        display_text = schedule_raw_val
    elif start_t_str and end_t_str and total_h_str:  # Если это рабочая смена
        display_text = f"{start_t_str} - {end_t_str} ({total_h_str}ч)"
    elif start_t_str and end_t_str:  # Рабочая, но без total_h_str (маловероятно с calculate_schedule_duration)
        display_text = f"{start_t_str} - {end_t_str}"
    elif start_t_str:  # Только начало (маловероятно)
        display_text = start_t_str

    return display_text, start_t_str, end_t_str, total_h_str


async def get_or_create_daily_status_bulk_async(
        user_ids: List[int], target_date: date,  # target_date это дата, для которой получаем/создаем статус
        users_map: Dict[int, models.User], db: AsyncSession
) -> Dict[int, models.UserDailyStatus]:
    # status_date в UserDailyStatus хранится как date без таймзоны.
    # Будем считать, что это дата по МСК, если бизнес-логика так построена.
    # Или это UTC дата, если так решено глобально.
    # Для get_schedule_display_for_day_async мы передаем target_date,
    # и он читает график для этой даты.

    existing_stmt = select(models.UserDailyStatus).filter(
        models.UserDailyStatus.user_id.in_(user_ids), models.UserDailyStatus.status_date == target_date
    ).options(
        selectinload(models.UserDailyStatus.assigned_checkpoint_account),
        selectinload(models.UserDailyStatus.assigned_justcall_account)
    )
    existing_statuses_db = (await db.execute(existing_stmt)).scalars().all()
    existing_statuses_map = {status.user_id: status for status in existing_statuses_db}
    new_statuses_to_add = [];
    final_statuses_map = {}

    all_fios_in_map = [user.fio for user_id, user in users_map.items() if user and user.team]
    all_team_names_in_map = list(set(user.team.name for user_id, user in users_map.items() if user and user.team))

    graphics_map: Dict[Tuple[str, str], models.Graphic] = {}
    if all_fios_in_map and all_team_names_in_map:
        graphics_stmt = select(models.Graphic).filter(
            models.Graphic.fio.in_(all_fios_in_map), models.Graphic.team_name.in_(all_team_names_in_map)
        )
        graphics_db = (await db.execute(graphics_stmt)).scalars().all()
        graphics_map = {(g.fio, g.team_name): g for g in graphics_db}

    for user_id in user_ids:
        if user_id in existing_statuses_map:
            final_statuses_map[user_id] = existing_statuses_map[user_id]
        else:
            user = users_map.get(user_id)
            if not user or not user.team:
                logger.warning(f"Cannot create status for user {user_id}: User or team not preloaded/found.")
                continue

            # Получаем статус из графика для target_date
            initial_db_status_from_graphic, _, _, _, _ = await get_schedule_display_for_day_async(
                user.fio, user.team.name, target_date, db
            )
            # initial_db_status_from_graphic это UserDailyStatusEnum (SCHEDULED, DAY_OFF, SICK_LEAVE, ABSENT)

            new_daily_status = models.UserDailyStatus(
                user_id=user_id,
                status_date=target_date,
                status=initial_db_status_from_graphic  # Используем статус, полученный из графика
            )
            new_statuses_to_add.append(new_daily_status)
            final_statuses_map[user_id] = new_daily_status
            logger.info(
                f"Prepared new daily status for user {user_id} ({user.fio}) for {target_date}: {initial_db_status_from_graphic.value}")

    if new_statuses_to_add:
        db.add_all(new_statuses_to_add)
        # Коммит будет сделан выше, если этот вызов является частью более крупной транзакции
    return final_statuses_map


# --- Mappings for Enum display names ---
USER_DAILY_STATUS_DISPLAY_MAP_RU = {
    UserDailyStatusEnum.SCHEDULED: "Запланирован",
    UserDailyStatusEnum.ACTIVE_NAUMEN: "Активен (Naumen)",
    UserDailyStatusEnum.ACTIVE_JUSTCALL: "Активен (JustCall)",
    UserDailyStatusEnum.ACTIVE_RESOURCES: "Активен (Ресурсы)",
    UserDailyStatusEnum.DAY_OFF: "Выходной",
    UserDailyStatusEnum.SICK_LEAVE: "Больничный",
    UserDailyStatusEnum.ABSENT: "Пропуск/Неявка",
    UserDailyStatusEnum.WORKED: "Отработал смену"
}
USER_WORK_MODE_DISPLAY_MAP_RU = {
    UserWorkModeEnum.AUTODISTRIBUTION: "Автораспределение",
    UserWorkModeEnum.NAUMEN: "Только Naumen",
    UserWorkModeEnum.JUSTCALL: "Только JustCall",
    UserWorkModeEnum.RESOURCES: "Только Ресурсы"
}
AUTODISTRIBUTION_PRIORITY_DISPLAY_MAP_RU = {
    AutodistributionPriorityEnum.NAUMEN: "Naumen",
    AutodistributionPriorityEnum.JUSTCALL: "JustCall"
}


# --- Main Panel Endpoint ---
@admin_today_router.get("/admin/today_panel", response_class=HTMLResponse)
async def get_admin_today_panel(
        request: Request, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): return admin_dependency
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    if current_admin.permission_level < 1: raise HTTPException(status_code=403, detail="Нет прав")
    try:
        team_id = current_admin.team_id
        team_db_obj = current_admin.team
        if not team_db_obj: team_db_obj = await db.get(models.Command, team_id)
        if not team_db_obj: raise HTTPException(status_code=404, detail=f"Команда с ID {team_id} не найдена.")

        team_settings_resp = TeamAutoDistSettingsUpdate(
            autodistribution_priority=team_db_obj.autodistribution_priority,
            autodistribution_top_percent=team_db_obj.autodistribution_top_percent
        )

        users_data_for_template: List[Dict] = []

        context = {
            "request": request, "admin_name": admin_fio_for_log,
            "users_data": users_data_for_template,
            "team_settings": team_settings_resp.model_dump(),
            "status_enum_options": [{"value": e.value, "text": USER_DAILY_STATUS_DISPLAY_MAP_RU.get(e, e.value)} for e
                                    in UserDailyStatusEnum if e != UserDailyStatusEnum.WORKED],
            "work_mode_enum_options": [{"value": e.value, "text": USER_WORK_MODE_DISPLAY_MAP_RU.get(e, e.value)} for e
                                       in UserWorkModeEnum],
            "autodistribution_priority_options": [
                {"value": e.value, "text": AUTODISTRIBUTION_PRIORITY_DISPLAY_MAP_RU.get(e, e.value)} for e in
                AutodistributionPriorityEnum],
            "sort_options": [
                {"value": "fio_asc", "text": "ФИО (А-Я)"}, {"value": "fio_desc", "text": "ФИО (Я-А)"},
                {"value": "status_asc", "text": "Статус (А-Я)"}, {"value": "status_desc", "text": "Статус (Я-А)"},
                {"value": "work_mode_asc", "text": "Режим (А-Я)"}, {"value": "work_mode_desc", "text": "Режим (Я-А)"},
                {"value": "rate_asc", "text": "Рейтинг (возр.)"}, {"value": "rate_desc", "text": "Рейтинг (убыв.)"},
                {"value": "hours_asc", "text": "Часы (возр.)"}, {"value": "hours_desc", "text": "Часы (убыв.)"},
                {"value": "schedule_start_asc", "text": "Начало смены (раньше)"},
                {"value": "schedule_start_desc", "text": "Начало смены (позже)"},
                # Сортировка по концу смены и общему времени также полезна
                # {"value": "schedule_end_asc", "text": "Конец смены (раньше)"},
                # {"value": "schedule_end_desc", "text": "Конец смены (позже)"},
                # {"value": "schedule_total_asc", "text": "Длительность (возр.)"},
                # {"value": "schedule_total_desc", "text": "Длительность (убыв.)"},
            ],
            "USER_DAILY_STATUS_DISPLAY_MAP_RU_JSON": jsonable_encoder(
                {k.value: v for k, v in USER_DAILY_STATUS_DISPLAY_MAP_RU.items()}
            )
        }
        return templates.TemplateResponse("admin_today_panel.html", context)
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error loading Admin Today Panel for admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Внутренняя ошибка сервера при загрузке панели статусов.")


@admin_today_router.get("/api/admin/today/statuses", response_model=List[UserTodayStatusResponse])
async def get_today_statuses_api(
        name_filter: Optional[str] = Query(None, alias="fio"),
        status_filter_api: Optional[models.UserDailyStatusEnum] = Query(None, alias="status"),
        work_mode_filter_api: Optional[models.UserWorkModeEnum] = Query(None, alias="work_mode"),
        sort_by_api: Optional[str] = Query("fio_asc", alias="sort"),
        db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    if current_admin.permission_level < 1: raise HTTPException(status_code=403, detail="Нет прав")
    try:
        # Используем МСК дату для определения "сегодня" для графика
        today_msk = datetime.now(pytz.timezone('Europe/Moscow')).date()
        # Используем UTC дату для UserDailyStatus.status_date, если так хранится в БД
        today_utc_for_daily_status = datetime.now(timezone.utc).date()

        team_id = current_admin.team_id
        team_db_obj = current_admin.team
        if not team_db_obj: team_db_obj = await db.get(models.Command, team_id)
        if not team_db_obj:
            logger.warning(f"Team {team_id} not found for API statuses by admin {admin_fio_for_log}.")
            return []

        user_stmt = select(models.User).options(selectinload(models.User.team)).filter(
            models.User.team_id == team_id, models.User.is_intern == False
        )
        if name_filter: user_stmt = user_stmt.filter(models.User.fio.ilike(f"%{name_filter}%"))
        if work_mode_filter_api: user_stmt = user_stmt.filter(models.User.work_mode_override == work_mode_filter_api)

        users_list_db = (await db.execute(user_stmt)).scalars().all()
        if not users_list_db: return []

        user_ids_list = [user.id for user in users_list_db]
        users_map_for_status = {user.id: user for user in users_list_db}

        # get_or_create_daily_status_bulk_async теперь использует today_utc_for_daily_status
        # для поля status_date в UserDailyStatus.
        # А для чтения графика он использует today_msk.
        daily_statuses_map_result = await get_or_create_daily_status_bulk_async(
            user_ids_list, today_utc_for_daily_status, users_map_for_status, db
        )
        if db.new:
            try:
                await db.commit();
                logger.info(f"API: Committed new UserDailyStatus by {admin_fio_for_log}.")
            except Exception as commit_err:
                await db.rollback();
                logger.error(f"API Err commit NEW status by {admin_fio_for_log}: {commit_err}", exc_info=True)
                raise HTTPException(status_code=500, detail="Ошибка сохр. новых статусов.")

        full_user_data_list = []
        schedule_tasks_with_ids = []
        for uid_val in user_ids_list:
            user_for_schedule = users_map_for_status.get(uid_val)
            if user_for_schedule and user_for_schedule.team:
                # get_today_schedule_details_async использует today_msk для чтения графика
                schedule_tasks_with_ids.append(
                    (uid_val, get_today_schedule_details_async(user_for_schedule.fio, user_for_schedule.team.name, db))
                )

        raw_schedules_results = await asyncio.gather(*(task for _, task in schedule_tasks_with_ids))
        schedules_map = {}
        for i, (uid_val, _) in enumerate(schedule_tasks_with_ids):
            schedules_map[uid_val] = raw_schedules_results[i]

        for user_id_val in user_ids_list:
            user_obj = users_map_for_status.get(user_id_val)
            daily_status_obj = daily_statuses_map_result.get(user_id_val)
            if not user_obj or not daily_status_obj:
                logger.warning(f"API: Missing user or daily status for user {user_id_val}, skipping.")
                continue

            current_status_enum_val = daily_status_obj.status
            if status_filter_api and current_status_enum_val != status_filter_api: continue

            # schedule_display_text_val больше не нужен в API ответе
            _, schedule_start_api, schedule_end_api, schedule_total_api = schedules_map.get(user_id_val,
                                                                                            (None, None, None, None))

            assigned_login, assigned_type_enum = None, None
            if current_status_enum_val in [UserDailyStatusEnum.ACTIVE_NAUMEN, UserDailyStatusEnum.ACTIVE_JUSTCALL]:
                if daily_status_obj.assigned_checkpoint_account:
                    assigned_login = daily_status_obj.assigned_checkpoint_account.login
                    assigned_type_enum = models.AutodistributionPriorityEnum.NAUMEN
                elif daily_status_obj.assigned_justcall_account:
                    assigned_login = daily_status_obj.assigned_justcall_account.login
                    assigned_type_enum = models.AutodistributionPriorityEnum.JUSTCALL

            full_user_data_list.append(UserTodayStatusResponse(
                id=user_id_val, fio=user_obj.fio, team_name=team_db_obj.name,
                today_schedule_start=schedule_start_api,
                today_schedule_end=schedule_end_api,
                today_schedule_total=schedule_total_api,
                current_status=current_status_enum_val,
                work_mode_override=user_obj.work_mode_override,
                assigned_account_login=assigned_login,
                assigned_account_type=assigned_type_enum,
                rate=user_obj.rate,
                now_hours=user_obj.now_hours
            ))

        # --- Сортировка ---
        sort_key_final, reverse_sort_final = "fio", False
        if sort_by_api:
            parts = sort_by_api.split('_');
            sort_key_param = "_".join(parts[:-1]) if len(parts) > 1 and parts[-1] in ['asc', 'desc'] else sort_by_api
            direction_str = parts[-1] if len(parts) > 1 and parts[-1] in ['asc', 'desc'] else 'asc'
            reverse_sort_final = direction_str == 'desc'
            key_map_sort = {
                "fio": "fio", "status": "current_status", "work_mode": "work_mode_override",
                "rate": "rate", "hours": "now_hours",
                "schedule_start": "today_schedule_start",
                # "schedule_end": "today_schedule_end", # Пока убраны, можно добавить
                # "schedule_total": "today_schedule_total"
            }
            sort_key_final = key_map_sort.get(sort_key_param, "fio")

        def sort_numeric_str(item_resp: UserTodayStatusResponse, key: str):
            val = getattr(item_resp, key, "0");
            try:
                return float(str(val or "0").replace(",", "."))
            except:
                return float('-inf') if reverse_sort_final else float('inf')

        if sort_key_final in ["rate", "now_hours", "today_schedule_total"]:  # Добавили today_schedule_total
            full_user_data_list.sort(key=lambda x: sort_numeric_str(x, sort_key_final), reverse=reverse_sort_final)
        elif sort_key_final in ["current_status", "work_mode_override"]:
            full_user_data_list.sort(key=lambda x: getattr(x, sort_key_final).value.lower(), reverse=reverse_sort_final)
        elif sort_key_final in ["today_schedule_start", "today_schedule_end"]:  # Добавили today_schedule_end
            # parse_time_from_string ожидает ЧЧ:ММ или ЧЧ:ММ:СС
            default_time_for_none = time.max if not reverse_sort_final else time.min
            full_user_data_list.sort(
                key=lambda x: parse_time_from_string(getattr(x, sort_key_final)) or default_time_for_none,
                reverse=reverse_sort_final
            )
        else:  # fio
            full_user_data_list.sort(key=lambda x: str(getattr(x, sort_key_final, '') or '').lower(),
                                     reverse=reverse_sort_final)

        return full_user_data_list
    except Exception as e:
        logger.error(f"API Error fetching today statuses by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Ошибка получения статусов пользователей")


@admin_today_router.get("/api/admin/tomorrow/schedule", response_model=List[UserTomorrowScheduleResponse])
async def get_tomorrow_schedule_api(
        db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    if current_admin.permission_level < 1:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет прав")

    try:
        # График на завтра по МСК
        tomorrow_msk = datetime.now(pytz.timezone('Europe/Moscow')).date() + timedelta(days=1)
        team_id = current_admin.team_id

        team_db_obj = current_admin.team
        if not team_db_obj: team_db_obj = await db.get(models.Command, team_id)
        if not team_db_obj:
            logger.warning(f"Team {team_id} not found for API tomorrow's schedule by admin {admin_fio_for_log}.")
            return []

        user_stmt = select(models.User).options(selectinload(models.User.team)).filter(
            models.User.team_id == team_id, models.User.is_intern == False
        )
        users_list_db = (await db.execute(user_stmt)).scalars().all()
        if not users_list_db: return []

        scheduled_users_for_tomorrow = []
        tasks_with_users = []
        for user_obj_iter in users_list_db:
            if user_obj_iter.team:
                # get_schedule_display_for_day_async использует tomorrow_msk для чтения графика
                tasks_with_users.append(
                    (user_obj_iter,
                     get_schedule_display_for_day_async(user_obj_iter.fio, user_obj_iter.team.name, tomorrow_msk, db))
                )

        raw_schedule_results = await asyncio.gather(*(task for _, task in tasks_with_users))

        for i, (user_obj_iter, _) in enumerate(tasks_with_users):
            status_enum_val, schedule_disp_raw_val, start_t_api, end_t_api, total_h_api = raw_schedule_results[i]

            # Включаем только тех, у кого статус SCHEDULED и есть время начала
            if status_enum_val == UserDailyStatusEnum.SCHEDULED and start_t_api:
                scheduled_users_for_tomorrow.append(
                    UserTomorrowScheduleResponse(
                        fio=user_obj_iter.fio,
                        tomorrow_schedule_start=start_t_api,
                        tomorrow_schedule_end=end_t_api,
                        tomorrow_schedule_total=total_h_api
                    )
                )

        # Сортировка по времени начала (ЧЧ:ММ:СС)
        default_time_for_sort = time.max
        scheduled_users_for_tomorrow.sort(
            key=lambda x: parse_time_from_string(x.tomorrow_schedule_start) or default_time_for_sort
        )
        return scheduled_users_for_tomorrow

    except Exception as e:
        logger.error(f"API Error fetching tomorrow's schedule by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка получения графика на завтра")


@admin_today_router.put("/api/admin/today/team/autodistribution_settings", response_model=SimpleSuccessResponse)
async def update_team_autodistribution_settings(
        settings: TeamAutoDistSettingsUpdate, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio
    if current_admin.permission_level < 2: raise HTTPException(status_code=403, detail="Недостаточно прав")

    team_db_obj = await db.get(models.Command, current_admin.team_id)
    if not team_db_obj: raise HTTPException(status_code=404, detail="Команда не найдена")
    try:
        team_db_obj.autodistribution_priority = settings.autodistribution_priority
        team_db_obj.autodistribution_top_percent = settings.autodistribution_top_percent
        await db.commit()
        logger.info(f"Team {team_db_obj.id} settings updated by admin {admin_fio_for_log}")
        return SimpleSuccessResponse(message="Настройки автораспределения обновлены.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Error updating team settings {team_db_obj.id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Ошибка БД при обновлении настроек команды")


@admin_today_router.put("/api/admin/today/user/{user_id}/work_mode", response_model=SimpleSuccessResponse)
async def update_user_work_mode(
        user_id: int, update_request: UserWorkModeUpdateRequest, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio
    if current_admin.permission_level < 1: raise HTTPException(status_code=403, detail="Нет прав")

    user_db_obj = await db.get(models.User, user_id)
    if not user_db_obj: raise HTTPException(status_code=404, detail="Пользователь не найден")
    if user_db_obj.team_id != current_admin.team_id: raise HTTPException(status_code=403,
                                                                         detail="Пользователь не в вашей команде")
    if user_db_obj.is_intern: raise HTTPException(status_code=400, detail="Нельзя изменить режим стажеру")
    try:
        user_db_obj.work_mode_override = update_request.work_mode_override
        await db.commit()
        logger.info(
            f"User {user_id} work_mode updated to {update_request.work_mode_override.value} by admin {admin_fio_for_log}")
        return SimpleSuccessResponse(message="Режим работы пользователя обновлен.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Error updating user {user_id} work mode by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Ошибка БД при обновлении режима пользователя")


@admin_today_router.put("/api/admin/today/team/bulk_work_mode", response_model=SimpleSuccessResponse)
async def update_team_bulk_work_mode(
        update_request: BulkWorkModeUpdateRequest, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                        detail="Администратор не привязан к команде.")
    if current_admin.permission_level < 1: raise HTTPException(status_code=403, detail="Нет прав")

    new_mode = update_request.work_mode_override
    try:
        stmt = update(models.User).where(models.User.team_id == team_id, models.User.is_intern == False).values(
            work_mode_override=new_mode)
        result = await db.execute(stmt)
        await db.commit()
        logger.info(
            f"Bulk updated work_mode to {new_mode.value} for {result.rowcount} agents in team {team_id} by admin {admin_fio_for_log}")
        return SimpleSuccessResponse(message=f"Режим работы обновлен для {result.rowcount} агентов.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Error bulk updating work mode for team {team_id} by admin {admin_fio_for_log}: {e}",
                     exc_info=True)
        raise HTTPException(status_code=500, detail="Ошибка БД при массовом обновлении режима")

# --- END OF FILE admin_today.py ---