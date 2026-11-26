# user.py

import logging
import sys, os
from fastapi import (FastAPI, APIRouter, Body, status, Depends, HTTPException, Query,
                     Request, Form, Response as FastAPIResponse)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator, root_validator
from sqlalchemy import func as sql_func, exists, or_, and_, desc, asc, not_, update, select, literal_column, cast, Date
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload, Session
from sqlalchemy.exc import SQLAlchemyError, InvalidRequestError

import enum  # Стандартный модуль Python для Enum

current_dir = os.path.dirname(os.path.realpath(__file__))
project_root = os.path.abspath(os.path.join(current_dir, '..', '..', '..'))
src_root = os.path.join(project_root, 'src')
if project_root not in sys.path:
    sys.path.insert(0, project_root)
if src_root not in sys.path:
    sys.path.insert(0, src_root)

from secur import (templates, get_db,
                   get_current_user, USER_ACCESS_TOKEN_COOKIE_NAME)
import models
from typing import Dict, List, Optional, Any, Union, Tuple
from datetime import datetime, timedelta, date, time, timezone
import pytz  # Библиотека для работы с часовыми поясами

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

user_router = APIRouter()

# Определяем Московский часовой пояс
MOSCOW_TZ = pytz.timezone('Europe/Moscow')


# --- Enums (local to this file, as models.py is not changed) ---
class ScheduleRequestTypeEnum(str, enum.Enum):  # Теперь 'enum' определен
    TIME_CHANGE = "time_change"
    DAY_OFF = "day_off"
    SICK_LEAVE = "sick_leave"


# --- Helper Functions (Adapted for async) ---
async def parse_schedule_entry_async(entry_value: Optional[Any]) -> Tuple[models.UserDailyStatusEnum, Optional[str]]:
    if entry_value is None: return models.UserDailyStatusEnum.DAY_OFF, "Выходной"
    value_str = str(entry_value).strip().upper()
    if not value_str: return models.UserDailyStatusEnum.DAY_OFF, "Выходной"
    if value_str == "ВЫХ": return models.UserDailyStatusEnum.DAY_OFF, "Выходной"
    if value_str == "БОЛ": return models.UserDailyStatusEnum.SICK_LEAVE, "Больничный"
    if value_str == "ПРОПУСК": return models.UserDailyStatusEnum.ABSENT, "Пропуск"
    if ':' in value_str:
        time_part_for_parse = value_str.split()[0]
        parts = time_part_for_parse.split(':')
        if 2 <= len(parts) <= 3 and all(p.isdigit() for p in parts):
            try:
                hours = int(parts[0])
                minutes = int(parts[1])
                seconds = int(parts[2]) if len(parts) == 3 else 0
                if 0 <= hours <= 23 and 0 <= minutes <= 59 and 0 <= seconds <= 59:
                    return models.UserDailyStatusEnum.SCHEDULED, str(entry_value).strip().split()[0]
            except ValueError:
                pass
        logger.warning(f"Invalid time format/values in schedule entry '{entry_value}', treating as DAY_OFF.")
        return models.UserDailyStatusEnum.DAY_OFF, "Некорр. график"
    logger.warning(f"Unknown schedule entry value '{entry_value}', treating as DAY_OFF.")
    return models.UserDailyStatusEnum.DAY_OFF, "Некорр. график"


def format_duration_from_hhmmss(time_str: Optional[str]) -> str:
    if not time_str or ':' not in time_str: return ""
    parts = time_str.split(':')
    if not (2 <= len(parts) <= 3 and all(p.isdigit() for p in parts)): return " (некорр. длит.)"
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
        if hours == 0 and minutes == 0: return ""
        decimal_hours = hours + (minutes / 60)
        if minutes == 0:
            return f" ({hours} ч.)"
        else:
            return f" ({decimal_hours:.1f} ч.)".replace(".0", "")
    except ValueError:
        return " (ошибка длит.)"


async def get_schedule_details_for_day(
        user_fio: str, user_team_name: Optional[str], target_msk_date: date, db: AsyncSession
) -> str:
    """
    Получает и форматирует детали графика для пользователя на указанную МСК-дату.
    """
    if not user_team_name: return "Команда не найдена"
    day_of_month = target_msk_date.day
    try:
        stmt = select(models.Graphic).filter(models.Graphic.fio == user_fio, models.Graphic.team_name == user_team_name)
        graphic_entry = (await db.execute(stmt)).scalar_one_or_none()
        if not graphic_entry: return "График не назначен"

        start_attr, end_attr, duration_attr = f"_{day_of_month}_so_skolki", f"_{day_of_month}_do_skolki", f"_{day_of_month}_time"
        start_time_raw, end_time_raw, duration_raw = getattr(graphic_entry, start_attr, None), getattr(graphic_entry,
                                                                                                       end_attr,
                                                                                                       None), getattr(
            graphic_entry, duration_attr, None)

        status_start, time_start_str = await parse_schedule_entry_async(start_time_raw)
        _, time_end_str = await parse_schedule_entry_async(end_time_raw)

        if status_start != models.UserDailyStatusEnum.SCHEDULED: return time_start_str
        if not (time_start_str and ':' in time_start_str and time_end_str and ':' in time_end_str):
            logger.warning(
                f"Inconsistent schedule for user {user_fio}, date {target_msk_date}: start='{time_start_str}', end='{time_end_str}' with SCHEDULED status.")
            return "Неполный график"
        duration_formatted = format_duration_from_hhmmss(str(duration_raw) if duration_raw else None)
        return f"{time_start_str} - {time_end_str}{duration_formatted}"
    except Exception as e:
        logger.error(f"Error fetching schedule details for user {user_fio}, date {target_msk_date}: {e}", exc_info=True)
        return "Ошибка загрузки графика"


async def get_schedule_start_time_for_msk_date(user: models.User, target_msk_date: date, db: AsyncSession) -> Optional[
    time]:
    """
    Возвращает время начала смены (объект time МСК) для указанной МСК-даты или None.
    """
    user_team_name = user.team.name if user.team else None
    if not user_team_name and user.team_id:  # Попытка загрузить, если есть team_id, но user.team не загружен
        team_from_db = await db.get(models.Command, user.team_id)
        if team_from_db: user_team_name = team_from_db.name

    if not user_team_name:
        logger.warning(f"get_schedule_start_time_for_msk_date: Team not found for user {user.id}")
        return None

    day_of_month = target_msk_date.day
    try:
        stmt = select(models.Graphic).filter(models.Graphic.fio == user.fio, models.Graphic.team_name == user_team_name)
        graphic_entry = (await db.execute(stmt)).scalar_one_or_none()
        if not graphic_entry: return None

        start_time_raw = getattr(graphic_entry, f"_{day_of_month}_so_skolki", None)
        status_enum, time_str_from_parse = await parse_schedule_entry_async(start_time_raw)

        if status_enum == models.UserDailyStatusEnum.SCHEDULED and time_str_from_parse and ':' in time_str_from_parse:
            try:
                time_parts = time_str_from_parse.split(':')
                hours, minutes = int(time_parts[0]), int(time_parts[1])
                seconds = int(time_parts[2]) if len(time_parts) > 2 and time_parts[2].isdigit() else 0
                return time(hours, minutes, seconds)  # Это время по МСК, как оно в графике
            except (ValueError, IndexError) as e:
                logger.error(
                    f"Failed to parse time string '{time_str_from_parse}' from graphic for user {user.id} on {target_msk_date}. Error: {e}")
        return None
    except Exception as e:
        logger.error(f"Error fetching schedule start time for user {user.id} on {target_msk_date}: {e}", exc_info=True)
        return None


async def get_or_create_daily_status_for_msk_date(user_id: int, target_msk_date: date, db: AsyncSession,
                                                  create_if_not_exists: bool = True) -> Optional[
    models.UserDailyStatus]:
    """
    Получает или, если create_if_not_exists=True, создает UserDailyStatus. Поле UserDailyStatus.status_date будет = target_msk_date.
    """
    stmt_existing = select(models.UserDailyStatus).filter(models.UserDailyStatus.user_id == user_id,
                                                          models.UserDailyStatus.status_date == target_msk_date)
    existing_status = (await db.execute(stmt_existing)).scalar_one_or_none()

    if existing_status: return existing_status
    if not create_if_not_exists: return None

    user = await db.get(models.User, user_id, options=[selectinload(models.User.team)])
    initial_db_status = models.UserDailyStatusEnum.DAY_OFF
    user_team_name = user.team.name if user and user.team else None
    if user and user.team_id and not user_team_name:
        team_from_db = await db.get(models.Command, user.team_id)
        if team_from_db: user_team_name = team_from_db.name

    if user and user_team_name:
        try:
            graphic_entry = (await db.execute(select(models.Graphic).filter(models.Graphic.fio == user.fio,
                                                                            models.Graphic.team_name == user_team_name))).scalar_one_or_none()
            if graphic_entry:
                start_time_raw = getattr(graphic_entry, f"_{target_msk_date.day}_so_skolki", None)
                initial_db_status, _ = await parse_schedule_entry_async(start_time_raw)
        except Exception as e:
            logger.error(f"Error reading graphic for user {user_id} on status creation for {target_msk_date}: {e}",
                         exc_info=True)
    else:
        logger.warning(
            f"Cannot determine initial status for user {user_id} for {target_msk_date}: User or team name not available.")

    new_status = models.UserDailyStatus(user_id=user_id, status_date=target_msk_date, status=initial_db_status)
    db.add(new_status)  # Добавляем в сессию, коммит будет сделан вызывающей функцией при необходимости
    logger.info(
        f"Prepared new daily status for user {user_id} for MSK date {target_msk_date}: {initial_db_status.value}")
    return new_status


# --- Pydantic Models ---
class SimpleSuccessResponse(BaseModel): success: bool = True; message: Optional[str] = None; data: Optional[
    Dict[str, Any]] = None


class DetailResponse(BaseModel): detail: str


class UpdateTaskStatusRequest(BaseModel):
    task_id: int = Field(..., ge=1, le=3);
    action: str

    @field_validator('action')
    def action_must_be_valid(cls, v):
        if v not in ['take', 'complete']: raise ValueError('action must be "take" or "complete"'); return v


class UpdateCommentStatusRequest(BaseModel):
    action: str

    @field_validator('action')
    def action_must_be_valid(cls, v):
        if v not in ['acknowledged', 'questions']: raise ValueError(
            'action must be "acknowledged" or "questions"'); return v


class ScheduleRequestCreateExtended(BaseModel):
    request_type: ScheduleRequestTypeEnum;
    time_from: Optional[str] = None;
    time_to: Optional[str] = None;
    reason: str = Field(..., min_length=1)

    @root_validator(pre=False, skip_on_failure=True)
    def check_times_for_time_change(cls, values):
        request_type, time_from, time_to = values.get('request_type'), values.get('time_from'), values.get('time_to')
        if request_type == ScheduleRequestTypeEnum.TIME_CHANGE:
            if not time_from or not time_to: raise ValueError(
                "Для изменения времени поля 'С какого времени' и 'До какого времени' обязательны.")
            try:
                parsed_time_from = time.fromisoformat(time_from);
                parsed_time_to = time.fromisoformat(time_to)
                if not (len(time_from) == 5 and time_from[2] == ':' and time_from[:2].isdigit() and time_from[
                                                                                                    3:].isdigit() and len(
                        time_to) == 5 and time_to[2] == ':' and time_to[:2].isdigit() and time_to[3:].isdigit()):
                    raise ValueError("Неверный формат времени, используйте ЧЧ:ММ")
                if parsed_time_from >= parsed_time_to: raise ValueError("Время 'С' должно быть раньше времени 'ПО'.")
            except ValueError as e:
                raise ValueError(str(e))
        elif request_type in [ScheduleRequestTypeEnum.DAY_OFF, ScheduleRequestTypeEnum.SICK_LEAVE]:
            if time_from is not None and time_from != "": values['time_from'] = None
            if time_to is not None and time_to != "": values['time_to'] = None
        return values


class MeetingInfo(BaseModel): id: int; name: str; start_time: datetime; end_time: Optional[
    datetime] = None; meeting_link: Optional[str] = None; attended: bool; left_on_time: bool; model_config = {
    "from_attributes": True}


# --- User Dashboard Route ---
@user_router.get("/dashboard", response_class=HTMLResponse)
async def user_dashboard(request: Request, db: AsyncSession = Depends(get_db),
                         current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    user_id = current_user_from_dependency.id
    current_user = (await db.execute(select(models.User).options(selectinload(models.User.mentor_admin),
                                                                 selectinload(models.User.team).options(
                                                                     selectinload(models.Command.supervisors),
                                                                     selectinload(models.Command.admins),
                                                                     selectinload(models.Command.assigned_experts),
                                                                     selectinload(
                                                                         models.Command.assigned_zavodchiki))).filter(
        models.User.id == user_id))).scalar_one_or_none()
    if not current_user: response = RedirectResponse(url="/",
                                                     status_code=status.HTTP_303_SEE_OTHER); response.delete_cookie(
        USER_ACCESS_TOKEN_COOKIE_NAME, path="/"); return response
    pending_exists = (await db.execute(select(exists().where(models.UserTrainingTaskStatus.user_id == user_id,
                                                             models.UserTrainingTaskStatus.status == models.TrainingTaskStatusEnum.PENDING)))).scalar_one()
    completed_exists = (await db.execute(select(exists().where(models.UserTrainingTaskStatus.user_id == user_id,
                                                               models.UserTrainingTaskStatus.status == models.TrainingTaskStatusEnum.COMPLETED)))).scalar_one()
    uncalled_exists = (await db.execute(select(exists().where(models.CallResourceNumber.user_id == user_id,
                                                              models.CallResourceNumber.status == models.CallStatusEnum.NOT_CALLED)))).scalar_one()
    not_acknowledged = (current_user.task1 and not current_user.task1_getted) or (
                current_user.task2 and not current_user.task2_getted) or (
                                   current_user.task3 and not current_user.task3_getted)
    not_completed = False
    if not not_acknowledged: not_completed = (
                                                         current_user.task1 and current_user.task1_getted and not current_user.task1_succes) or (
                                                         current_user.task2 and current_user.task2_getted and not current_user.task2_succes) or (
                                                         current_user.task3 and current_user.task3_getted and not current_user.task3_succes)
    general_comment_not_interacted = bool(
        current_user.general_comment and not current_user.general_comment_getted and not current_user.general_comment_questions)
    team_name = current_user.team.name if current_user.team else "N/A"
    mentor_fio = current_user.mentor_admin.fio if current_user.mentor_admin else (
                current_user.admin_fio or "Не назначен")
    team_supervisors_ctx, team_admins_ctx, team_experts_ctx, team_zavodchiki_ctx = [], [], [], []
    if current_user.team:
        team_obj = current_user.team
        team_supervisors_ctx = [{"fio": s.fio, "telegram": s.telegram, "phone": s.phone_number} for s in
                                team_obj.supervisors]
        team_admins_ctx = [{"fio": a.fio, "telegram": a.telegram, "phone": a.phone_number} for a in team_obj.admins]
        team_experts_ctx = [{"fio": e.fio, "telegram": e.telegram, "phone": e.phone_number} for e in
                            team_obj.assigned_experts]
        team_zavodchiki_ctx = [{"fio": z.fio, "telegram": z.telegram, "phone": z.phone_number} for z in
                               team_obj.assigned_zavodchiki]
    context = {"request": request, "user_fio": current_user.fio, "mentor_fio": mentor_fio, "team_name": team_name,
               "is_intern": current_user.is_intern, "adaptation_task_pending": pending_exists,
               "adaptation_task_awaiting_confirmation": completed_exists, "resource_has_uncalled": uncalled_exists,
               "daily_tasks_not_acknowledged": not_acknowledged, "daily_tasks_not_completed": not_completed,
               "general_comment_not_interacted": general_comment_not_interacted,
               "USER_ACCESS_TOKEN_COOKIE_NAME": USER_ACCESS_TOKEN_COOKIE_NAME,
               "team_supervisors_ctx": team_supervisors_ctx, "team_admins_ctx": team_admins_ctx,
               "team_experts_ctx": team_experts_ctx, "team_zavodchiki_ctx": team_zavodchiki_ctx,
               "current_user_for_template": current_user}
    return templates.TemplateResponse("user_dashboard.html", context)


# --- Personal Cabinet Route ---
@user_router.get("/personal", response_class=HTMLResponse)
async def personal_cab(request: Request,
                       current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user),
                       db: AsyncSession = Depends(get_db)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user = await db.get(models.User, current_user_from_dependency.id, options=[selectinload(models.User.team)])
    if not current_user: response = RedirectResponse(url="/",
                                                     status_code=status.HTTP_303_SEE_OTHER); response.delete_cookie(
        USER_ACCESS_TOKEN_COOKIE_NAME, path="/"); return response

    now_msk_dt = datetime.now(MOSCOW_TZ)
    today_msk_date = now_msk_dt.date()
    tomorrow_msk_date = today_msk_date + timedelta(days=1)
    user_team_name = current_user.team.name if current_user.team else None

    schedule_today_str = await get_schedule_details_for_day(current_user.fio, user_team_name, today_msk_date, db)
    schedule_tomorrow_str = await get_schedule_details_for_day(current_user.fio, user_team_name, tomorrow_msk_date, db)

    shift_start_time_today_msk = await get_schedule_start_time_for_msk_date(current_user, today_msk_date, db)
    shift_start_time_today_str = shift_start_time_today_msk.strftime('%H:%M:%S') if shift_start_time_today_msk else None

    daily_status_entry_today = await get_or_create_daily_status_for_msk_date(current_user.id, today_msk_date, db,
                                                                             create_if_not_exists=True)
    if daily_status_entry_today and not daily_status_entry_today.id:
        try:
            await db.commit(); await db.refresh(daily_status_entry_today)
        except Exception as e:
            await db.rollback(); logger.error(
                f"Failed to commit new daily status for user {current_user.id} (today) in /personal: {e}"); daily_status_entry_today = None
    current_daily_status_value = daily_status_entry_today.status.value if daily_status_entry_today else models.UserDailyStatusEnum.DAY_OFF.value

    calculator_entry = (await db.execute(
        select(models.Calculator).filter(models.Calculator.user_id == current_user.id))).scalar_one_or_none()
    itogovaya_summa_kopecks, zp_waiting_kopecks = (calculator_entry.itogovaya_summa if calculator_entry else 0), (
        current_user.zp_waiting if current_user.zp_waiting else 0)

    can_request_change = True
    tomorrow_daily_status_entry = await get_or_create_daily_status_for_msk_date(current_user.id, tomorrow_msk_date, db,
                                                                                create_if_not_exists=False)
    if tomorrow_daily_status_entry and tomorrow_daily_status_entry.can_request_schedule_change is False: can_request_change = False

    data = {
        "request": request, "user": current_user.fio, "top": current_user.top,
        "schedule_today_formatted": schedule_today_str, "schedule_tomorrow_formatted": schedule_tomorrow_str,
        "realizations": current_user.realizations, "nowd_hours": current_user.now_hours,
        "pland_hours": current_user.plan_hours,
        "plan_shpd_": current_user.plan_shpd, "plan_tv_": current_user.plan_tv, "plan_kpp_": current_user.plan_kpp,
        "pol_date": current_user.date_polevogo, "pol_time": current_user.time_polevogo,
        "gen_comment": current_user.general_comment,
        "general_comment_getted": current_user.general_comment_getted,
        "general_comment_questions": current_user.general_comment_questions,
        "task1": current_user.task1, "task1_getted": current_user.task1_getted,
        "task1_succes": current_user.task1_succes,
        "task2": current_user.task2, "task2_getted": current_user.task2_getted,
        "task2_succes": current_user.task2_succes,
        "task3": current_user.task3, "task3_getted": current_user.task3_getted,
        "task3_succes": current_user.task3_succes,
        "is_zam_general": current_user.is_zam_general, "zp_waiting": zp_waiting_kopecks,
        "itogovaya_summa": itogovaya_summa_kopecks,
        "shift_start_time": shift_start_time_today_str, "user_daily_status": current_daily_status_value,
        "can_request_schedule_change": can_request_change
    }
    top_val = 36;
    try:
        top_val = int(str(current_user.top)) if current_user.top is not None and str(current_user.top).isdigit() else 36
    except (ValueError, TypeError):
        pass; data["motivator"] = int((36 - top_val) / 36 * 100) if top_val <= 36 else 0
    if current_user.is_zam_general:
        try:
            data["zam"] = jsonable_encoder((await db.execute(select(models.General_zam).filter(
                models.General_zam.fio == current_user.fio))).scalar_one_or_none()) or {}
        except Exception as e:
            logger.error(f"Error fetching zam data for user {current_user.id}: {e}", exc_info=True); data["zam"] = {
                'error': 'Could not load zam data'}
    return templates.TemplateResponse("personal_cab.html", data)


# --- API Endpoints ---
async def _distribute_user_shift_async(user: models.User, db: AsyncSession, now_utc: datetime,
                                       msk_date_for_status: date) -> Dict[str, Any]:
    target_system_override = user.work_mode_override;
    team_id = user.team_id
    team_for_distribution = user.team or (await db.get(models.Command, team_id) if team_id else None)
    if not team_for_distribution: raise HTTPException(status_code=500, detail="Конфигурация команды не найдена.")
    initial_target_system_enum_val = None
    if target_system_override == models.UserWorkModeEnum.AUTODISTRIBUTION:
        is_topchik = False
        try:
            user_rank_str = str(user.top) if user.top is not None else "999";
            user_rank = int(user_rank_str) if user_rank_str.isdigit() else 999
            all_ranks_res = await db.execute(
                select(models.User.top).filter(models.User.team_id == team_id, models.User.is_intern == False,
                                               models.User.top.isnot(None)))
            valid_ranks = [int(str(r)) for r in all_ranks_res.scalars().all() if str(r).isdigit()]
            if valid_ranks:
                total_users_in_team = len(valid_ranks);
                top_percent_decimal = team_for_distribution.autodistribution_top_percent / 100.0
                top_count = max(1, int(total_users_in_team * top_percent_decimal)) if top_percent_decimal > 0 else 0
                if top_count > 0: top_users_threshold_ranks = sorted(valid_ranks)[
                                                              :top_count];_ = top_users_threshold_ranks and user_rank <= \
                                                                              top_users_threshold_ranks[-1] and (
                                                                                  is_topchik := True)
        except Exception as e:
            logger.error(f"Error determining topchik status for user {user.id}: {e}", exc_info=True)
        initial_target_system_enum_val = team_for_distribution.autodistribution_priority if is_topchik else (
            models.AutodistributionPriorityEnum.JUSTCALL if team_for_distribution.autodistribution_priority == models.AutodistributionPriorityEnum.NAUMEN else models.AutodistributionPriorityEnum.NAUMEN)
        try:
            target_system_from_auto = models.UserWorkModeEnum(initial_target_system_enum_val.value)
        except ValueError:
            logger.warning(
                f"Cannot map AutodistributionPriority {initial_target_system_enum_val}. Defaulting."); target_system_from_auto = models.UserWorkModeEnum.NAUMEN
    else:
        target_system_from_auto = target_system_override
    check_order = []
    if target_system_from_auto == models.UserWorkModeEnum.NAUMEN:
        check_order = [models.UserWorkModeEnum.NAUMEN, models.UserWorkModeEnum.JUSTCALL,
                       models.UserWorkModeEnum.RESOURCES]
    elif target_system_from_auto == models.UserWorkModeEnum.JUSTCALL:
        check_order = [models.UserWorkModeEnum.JUSTCALL, models.UserWorkModeEnum.NAUMEN,
                       models.UserWorkModeEnum.RESOURCES]
    elif target_system_from_auto == models.UserWorkModeEnum.RESOURCES:
        check_order = [models.UserWorkModeEnum.RESOURCES]
    else:
        logger.error(f"Unexpected target_system_from_auto: {target_system_from_auto}. Defaulting."); check_order = [
            models.UserWorkModeEnum.NAUMEN, models.UserWorkModeEnum.JUSTCALL, models.UserWorkModeEnum.RESOURCES]
    assigned_data, assigned_status_enum, assigned_cp_account_obj, assigned_jc_account_obj, assigned_ip_obj = None, None, None, None, None
    other_users_cp_logins_res = await db.execute(
        select(models.User.login_pass_checkpoint).filter(models.User.team_id == team_id, models.User.id != user.id,
                                                         models.User.login_pass_checkpoint.isnot(None),
                                                         models.User.login_pass_checkpoint != "не создана уз"))
    other_users_cp_logins = {login for login in other_users_cp_logins_res.scalars().all()}
    other_users_jc_logins_res = await db.execute(
        select(models.User.login_pass_justcall).filter(models.User.team_id == team_id, models.User.id != user.id,
                                                       models.User.login_pass_justcall.isnot(None),
                                                       models.User.login_pass_justcall != "не создана уз"))
    other_users_jc_logins = {login for login in other_users_jc_logins_res.scalars().all()}
    for system_to_try in check_order:
        if system_to_try == models.UserWorkModeEnum.NAUMEN:
            user_cp_login = user.login_pass_checkpoint
            if user_cp_login and user_cp_login != "не создана уз":
                own_cp_account = (await db.execute(
                    select(models.CheckpointAccount).filter_by(team_id=team_id, login=user_cp_login,
                                                               is_occupied=False).with_for_update(
                        skip_locked=True).limit(1))).scalar_one_or_none()
                if own_cp_account:
                    free_ip = (await db.execute(
                        select(models.IPAddress).filter_by(team_id=team_id, is_occupied=False).order_by(
                            sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
                    if free_ip: own_cp_account.is_occupied, own_cp_account.assigned_user_id, own_cp_account.assigned_at = True, user.id, now_utc; free_ip.is_occupied, free_ip.assigned_user_id = True, user.id; assigned_status_enum, assigned_cp_account_obj, assigned_ip_obj = models.UserDailyStatusEnum.ACTIVE_NAUMEN, own_cp_account, free_ip; assigned_data = {
                        "type": "naumen", "checkpoint_login": own_cp_account.login,
                        "checkpoint_password": own_cp_account.password, "ip_address": free_ip.ip_address}; break
            if assigned_data: continue
            common_cp_account = (await db.execute(
                select(models.CheckpointAccount).filter(models.CheckpointAccount.team_id == team_id,
                                                        models.CheckpointAccount.is_occupied == False, not_(
                        models.CheckpointAccount.login.in_(other_users_cp_logins))).order_by(
                    sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
            if common_cp_account:
                free_ip = (await db.execute(
                    select(models.IPAddress).filter_by(team_id=team_id, is_occupied=False).order_by(
                        sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
                if free_ip: common_cp_account.is_occupied, common_cp_account.assigned_user_id, common_cp_account.assigned_at = True, user.id, now_utc; free_ip.is_occupied, free_ip.assigned_user_id = True, user.id; assigned_status_enum, assigned_cp_account_obj, assigned_ip_obj = models.UserDailyStatusEnum.ACTIVE_NAUMEN, common_cp_account, free_ip; assigned_data = {
                    "type": "naumen", "checkpoint_login": common_cp_account.login,
                    "checkpoint_password": common_cp_account.password, "ip_address": free_ip.ip_address}; break
            if assigned_data: continue
            any_cp_account = (await db.execute(
                select(models.CheckpointAccount).filter_by(team_id=team_id, is_occupied=False).order_by(
                    sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
            if any_cp_account:
                free_ip = (await db.execute(
                    select(models.IPAddress).filter_by(team_id=team_id, is_occupied=False).order_by(
                        sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
                if free_ip: any_cp_account.is_occupied, any_cp_account.assigned_user_id, any_cp_account.assigned_at = True, user.id, now_utc; free_ip.is_occupied, free_ip.assigned_user_id = True, user.id; assigned_status_enum, assigned_cp_account_obj, assigned_ip_obj = models.UserDailyStatusEnum.ACTIVE_NAUMEN, any_cp_account, free_ip; assigned_data = {
                    "type": "naumen", "checkpoint_login": any_cp_account.login,
                    "checkpoint_password": any_cp_account.password, "ip_address": free_ip.ip_address}; break
        elif system_to_try == models.UserWorkModeEnum.JUSTCALL:
            user_jc_login = user.login_pass_justcall
            if user_jc_login and user_jc_login != "не создана уз":
                own_jc_account = (await db.execute(
                    select(models.JustCallAccount).filter_by(team_id=team_id, login=user_jc_login,
                                                             is_occupied=False).with_for_update(skip_locked=True).limit(
                        1))).scalar_one_or_none()
                if own_jc_account: own_jc_account.is_occupied, own_jc_account.assigned_user_id, own_jc_account.assigned_at = True, user.id, now_utc; assigned_status_enum, assigned_jc_account_obj = models.UserDailyStatusEnum.ACTIVE_JUSTCALL, own_jc_account; assigned_data = {
                    "type": "justcall", "justcall_login": own_jc_account.login,
                    "justcall_password": own_jc_account.password}; break
            if assigned_data: continue
            common_jc_account = (await db.execute(
                select(models.JustCallAccount).filter(models.JustCallAccount.team_id == team_id,
                                                      models.JustCallAccount.is_occupied == False, not_(
                        models.JustCallAccount.login.in_(other_users_jc_logins))).order_by(
                    sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
            if common_jc_account: common_jc_account.is_occupied, common_jc_account.assigned_user_id, common_jc_account.assigned_at = True, user.id, now_utc; assigned_status_enum, assigned_jc_account_obj = models.UserDailyStatusEnum.ACTIVE_JUSTCALL, common_jc_account; assigned_data = {
                "type": "justcall", "justcall_login": common_jc_account.login,
                "justcall_password": common_jc_account.password}; break
            if assigned_data: continue
            any_jc_account = (await db.execute(
                select(models.JustCallAccount).filter_by(team_id=team_id, is_occupied=False).order_by(
                    sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
            if any_jc_account: any_jc_account.is_occupied, any_jc_account.assigned_user_id, any_jc_account.assigned_at = True, user.id, now_utc; assigned_status_enum, assigned_jc_account_obj = models.UserDailyStatusEnum.ACTIVE_JUSTCALL, any_jc_account; assigned_data = {
                "type": "justcall", "justcall_login": any_jc_account.login,
                "justcall_password": any_jc_account.password}; break
        elif system_to_try == models.UserWorkModeEnum.RESOURCES:
            assigned_status_enum, assigned_data = models.UserDailyStatusEnum.ACTIVE_RESOURCES, {
                "type": "resources"}; break
    if assigned_status_enum and assigned_data:
        daily_status_instance = await get_or_create_daily_status_for_msk_date(user.id, msk_date_for_status, db,
                                                                              create_if_not_exists=True)
        if not daily_status_instance: raise HTTPException(status_code=500,
                                                          detail="Ошибка получения/создания дневного статуса при распределении.")
        daily_status_instance.status = assigned_status_enum
        if assigned_data["type"] == "naumen":
            daily_status_instance.assigned_account_type = models.AutodistributionPriorityEnum.NAUMEN
        elif assigned_data["type"] == "justcall":
            daily_status_instance.assigned_account_type = models.AutodistributionPriorityEnum.JUSTCALL
        else:
            daily_status_instance.assigned_account_type = None
        daily_status_instance.assigned_checkpoint_account_id = assigned_cp_account_obj.id if assigned_cp_account_obj else None
        daily_status_instance.assigned_justcall_account_id = assigned_jc_account_obj.id if assigned_jc_account_obj else None
        daily_status_instance.status_updated_at = now_utc
        return assigned_data
    raise HTTPException(status_code=500, detail="Не удалось распределить пользователя. Нет свободных УЗ или IP.")


@user_router.post("/api/user/start_shift", response_model=SimpleSuccessResponse)
async def start_shift(request: Request, db: AsyncSession = Depends(get_db),
                      current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user = await db.get(models.User, current_user_from_dependency.id, options=[selectinload(models.User.team)])
    if not current_user: raise HTTPException(status_code=403, detail="Пользователь не найден.")
    if not current_user.team_id: raise HTTPException(status_code=500, detail="Пользователь не привязан к команде.")

    now_utc = datetime.now(timezone.utc)
    now_msk_dt = now_utc.astimezone(MOSCOW_TZ)
    current_msk_date = now_msk_dt.date()

    daily_status = await get_or_create_daily_status_for_msk_date(current_user.id, current_msk_date, db,
                                                                 create_if_not_exists=True)
    if not daily_status: raise HTTPException(status_code=500, detail="Ошибка получения/создания дневного статуса.")
    if daily_status.status.value.startswith('active_'): raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                                                            detail="Смена уже начата.")

    shift_start_time_msk = await get_schedule_start_time_for_msk_date(current_user, current_msk_date, db)
    if not shift_start_time_msk:
        if daily_status.status != models.UserDailyStatusEnum.SCHEDULED: raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Сегодня не ваш рабочий день по графику (статус: {daily_status.status.value}).")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Ошибка данных графика на сегодня (МСК).")

    shift_start_dt_msk_aware = MOSCOW_TZ.localize(datetime.combine(current_msk_date, shift_start_time_msk))
    start_window_end_msk_aware = shift_start_dt_msk_aware + timedelta(minutes=40)

    if not (now_msk_dt >= shift_start_dt_msk_aware and now_msk_dt < start_window_end_msk_aware):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Выйти на смену можно c {shift_start_dt_msk_aware.strftime('%H:%M')} до {start_window_end_msk_aware.strftime('%H:%M')} МСК. Текущее время МСК: {now_msk_dt.strftime('%H:%M')}.")
    try:
        assigned_data = await _distribute_user_shift_async(current_user, db, now_utc, current_msk_date)
        # Если _distribute_user_shift_async создал новый UserDailyStatus через get_or_create..., он уже в сессии.
        # Явный commit здесь сохранит все изменения: UserDailyStatus, Accounts, IP.
        await db.commit()
        logger.info(f"Shift started for user {current_user.id}. Data: {assigned_data}")
        return SimpleSuccessResponse(success=True, message="Смена успешно начата!", data=assigned_data)
    except HTTPException as http_exc:
        await db.rollback(); raise http_exc
    except SQLAlchemyError as db_err:
        await db.rollback(); logger.error(f"DB error start_shift user {current_user.id}: {db_err}",
                                          exc_info=True); raise HTTPException(status_code=500, detail="Ошибка БД.")
    except Exception as e:
        await db.rollback(); logger.error(f"Error start_shift user {current_user.id}: {e}",
                                          exc_info=True); raise HTTPException(status_code=500,
                                                                              detail=f"Внутренняя ошибка: {str(e)}")


@user_router.get("/api/user/get_shift_data", response_model=SimpleSuccessResponse)
async def get_shift_data(request: Request, db: AsyncSession = Depends(get_db),
                         current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user = await db.get(models.User, current_user_from_dependency.id, options=[selectinload(models.User.team)])
    if not current_user: raise HTTPException(status_code=403, detail="Пользователь не найден.")
    if not current_user.team_id: raise HTTPException(status_code=500, detail="Пользователь не привязан к команде.")

    current_msk_date = datetime.now(MOSCOW_TZ).date()
    daily_status = (await db.execute(
        select(models.UserDailyStatus).filter_by(user_id=current_user.id, status_date=current_msk_date).options(
            selectinload(models.UserDailyStatus.assigned_checkpoint_account),
            selectinload(models.UserDailyStatus.assigned_justcall_account)))).scalar_one_or_none()
    if not daily_status or not daily_status.status.value.startswith('active_'): raise HTTPException(status_code=404,
                                                                                                    detail="Активная смена не найдена.")
    data = {"type": daily_status.status.value.replace('active_', '')}
    try:
        if daily_status.status == models.UserDailyStatusEnum.ACTIVE_NAUMEN:
            if not daily_status.assigned_checkpoint_account_id: raise HTTPException(status_code=500,
                                                                                    detail="Ошибка: УЗ Checkpoint ID не найдена.")
            cp_account = daily_status.assigned_checkpoint_account or await db.get(models.CheckpointAccount,
                                                                                  daily_status.assigned_checkpoint_account_id)
            if not cp_account: raise HTTPException(status_code=500, detail="Ошибка: УЗ Checkpoint не загружена.")
            assigned_ip_obj = (await db.execute(
                select(models.IPAddress).filter_by(assigned_user_id=current_user.id, is_occupied=True,
                                                   team_id=current_user.team_id))).scalar_one_or_none()
            if not assigned_ip_obj: raise HTTPException(status_code=500, detail="Ошибка: IP адрес не найден.")
            data.update({"checkpoint_login": cp_account.login, "checkpoint_password": cp_account.password,
                         "ip_address": assigned_ip_obj.ip_address})
        elif daily_status.status == models.UserDailyStatusEnum.ACTIVE_JUSTCALL:
            if not daily_status.assigned_justcall_account_id: raise HTTPException(status_code=500,
                                                                                  detail="Ошибка: УЗ JustCall ID не найдена.")
            jc_account = daily_status.assigned_justcall_account or await db.get(models.JustCallAccount,
                                                                                daily_status.assigned_justcall_account_id)
            if not jc_account: raise HTTPException(status_code=500, detail="Ошибка: УЗ JustCall не загружена.")
            data.update({"justcall_login": jc_account.login, "justcall_password": jc_account.password})
        elif daily_status.status != models.UserDailyStatusEnum.ACTIVE_RESOURCES:
            raise HTTPException(status_code=500, detail="Неожиданный активный статус.")
        return SimpleSuccessResponse(success=True, data=data)
    except SQLAlchemyError as db_err:
        logger.error(f"DB error get_shift_data user {current_user.id}: {db_err}", exc_info=True); raise HTTPException(
            status_code=500, detail="Ошибка БД.")
    except Exception as e:
        logger.error(f"Error get_shift_data user {current_user.id}: {e}", exc_info=True); isinstance(e,
                                                                                                     HTTPException) and (
                                                                                              _ := e) or (
                                                                                              _ := HTTPException(
                                                                                                  status_code=500,
                                                                                                  detail=f"Внутренняя ошибка: {str(e)}")); raise _


@user_router.post("/api/user/request_new_ip", response_model=SimpleSuccessResponse)
async def request_new_ip(request: Request, db: AsyncSession = Depends(get_db),
                         current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user = await db.get(models.User, current_user_from_dependency.id, options=[selectinload(models.User.team)])
    if not current_user or not current_user.team_id: raise HTTPException(status_code=403,
                                                                         detail="Пользователь или команда не найдены.")
    team_id, user_id = current_user.team_id, current_user.id
    now_utc = datetime.now(timezone.utc);
    current_msk_date = datetime.now(MOSCOW_TZ).date()
    try:
        daily_status = (await db.execute(
            select(models.UserDailyStatus).filter_by(user_id=user_id, status_date=current_msk_date).options(
                selectinload(
                    models.UserDailyStatus.assigned_checkpoint_account)).with_for_update())).scalar_one_or_none()
        if not daily_status or daily_status.status != models.UserDailyStatusEnum.ACTIVE_NAUMEN: await db.rollback(); raise HTTPException(
            status_code=400, detail="Смена IP возможна только в статусе Активен (Наумен).")
        old_ip_obj = (await db.execute(select(models.IPAddress).filter_by(assigned_user_id=user_id, is_occupied=True,
                                                                          team_id=team_id).with_for_update())).scalar_one_or_none()
        old_ip_id = None
        if old_ip_obj: old_ip_id = old_ip_obj.id; old_ip_obj.is_occupied, old_ip_obj.assigned_user_id = False, None; logger.info(
            f"Released old IP {old_ip_obj.ip_address} for user {user_id}")
        new_ip_obj = (await db.execute(
            select(models.IPAddress).filter(models.IPAddress.team_id == team_id, models.IPAddress.is_occupied == False,
                                            (
                                                models.IPAddress.id != old_ip_id if old_ip_id is not None else True)).order_by(
                sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
        if new_ip_obj:
            new_ip_obj.is_occupied, new_ip_obj.assigned_user_id = True, user_id;
            daily_status.status_updated_at = now_utc
            logger.info(f"Assigned new IP {new_ip_obj.ip_address} to user {user_id}");
            response_data = {"type": "naumen", "ip_address": new_ip_obj.ip_address}
            cp_account = daily_status.assigned_checkpoint_account
            if cp_account:
                response_data["checkpoint_login"], response_data[
                    "checkpoint_password"] = cp_account.login, cp_account.password
            else:
                logger.error(f"request_new_ip: CP Account not found for user {user_id}."); response_data[
                    "checkpoint_login"], response_data["checkpoint_password"] = "Ошибка: УЗ не найдена", "N/A"
            await db.commit();
            return SimpleSuccessResponse(success=True, message="Новый IP назначен.", data=response_data)
        logger.info(f"No free IP. Fallback for user {user_id}.")
        if daily_status.assigned_checkpoint_account_id:
            cp_acc_to_release = await db.get(models.CheckpointAccount, daily_status.assigned_checkpoint_account_id,
                                             with_for_update=True)
            if cp_acc_to_release and cp_acc_to_release.assigned_user_id == user_id: cp_acc_to_release.is_occupied, cp_acc_to_release.assigned_user_id, cp_acc_to_release.assigned_at = False, None, None; logger.info(
                f"Released CP account {cp_acc_to_release.login} for user {user_id}")
            daily_status.assigned_checkpoint_account_id = None
        other_users_jc_logins = {login for login in (await db.execute(
            select(models.User.login_pass_justcall).filter(models.User.team_id == team_id, models.User.id != user_id,
                                                           models.User.login_pass_justcall.isnot(None),
                                                           models.User.login_pass_justcall != "не создана уз"))).scalars().all()}
        free_jc_account = None;
        user_jc_login = current_user.login_pass_justcall
        if user_jc_login and user_jc_login != "не создана уз": free_jc_account = (await db.execute(
            select(models.JustCallAccount).filter_by(team_id=team_id, login=user_jc_login,
                                                     is_occupied=False).with_for_update(skip_locked=True).limit(
                1))).scalar_one_or_none()
        if not free_jc_account: free_jc_account = (await db.execute(
            select(models.JustCallAccount).filter(models.JustCallAccount.team_id == team_id,
                                                  models.JustCallAccount.is_occupied == False, not_(
                    models.JustCallAccount.login.in_(other_users_jc_logins))).order_by(
                sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
        if not free_jc_account: free_jc_account = (await db.execute(
            select(models.JustCallAccount).filter_by(team_id=team_id, is_occupied=False).order_by(
                sql_func.random()).with_for_update(skip_locked=True).limit(1))).scalar_one_or_none()
        if free_jc_account:
            free_jc_account.is_occupied, free_jc_account.assigned_user_id, free_jc_account.assigned_at = True, user_id, now_utc
            daily_status.status, daily_status.assigned_account_type, daily_status.assigned_justcall_account_id = models.UserDailyStatusEnum.ACTIVE_JUSTCALL, models.AutodistributionPriorityEnum.JUSTCALL, free_jc_account.id
            daily_status.status_updated_at = now_utc
            await db.commit();
            return SimpleSuccessResponse(success=True, message="Свободных IP нет. Переведены на JustCall.",
                                         data={"type": "justcall", "justcall_login": free_jc_account.login,
                                               "justcall_password": free_jc_account.password})
        logger.info(f"No free JustCall. Fallback to Resources for user {user_id}.")
        daily_status.status, daily_status.assigned_account_type, daily_status.assigned_justcall_account_id = models.UserDailyStatusEnum.ACTIVE_RESOURCES, None, None
        daily_status.status_updated_at = now_utc
        await db.commit();
        return SimpleSuccessResponse(success=True, message="Свободных IP и УЗ JustCall нет. Переведены на Ресурсы.",
                                     data={"type": "resources"})
    except HTTPException as http_exc:
        await db.rollback(); raise http_exc
    except SQLAlchemyError as db_err:
        await db.rollback(); logger.error(f"DB error request_new_ip user {user_id}: {db_err}",
                                          exc_info=True); raise HTTPException(status_code=500, detail="Ошибка БД.")
    except Exception as e:
        await db.rollback(); logger.error(f"Error request_new_ip user {user_id}: {e}",
                                          exc_info=True); raise HTTPException(status_code=500,
                                                                              detail=f"Внутренняя ошибка: {str(e)}")


@user_router.get("/api/user/meetings/today", response_model=List[MeetingInfo])
async def get_user_meetings_today(request: Request, db: AsyncSession = Depends(get_db),
                                  current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(
                                      get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user_id = current_user_from_dependency.id
    now_utc_val = datetime.now(timezone.utc);
    today_utc_date_val = now_utc_val.date()
    relevant_time_limit_utc_val = now_utc_val - timedelta(hours=1)
    try:
        stmt = select(models.Meeting.id, models.Meeting.name, models.Meeting.start_time, models.Meeting.end_time,
                      models.Meeting.meeting_link, models.meeting_attendance.c.attended,
                      models.meeting_attendance.c.left_on_time).join(models.meeting_attendance,
                                                                     models.Meeting.id == models.meeting_attendance.c.meeting_id).filter(
            models.meeting_attendance.c.user_id == current_user_id,
            sql_func.date(models.Meeting.start_time) == today_utc_date_val,
            or_(models.Meeting.end_time.is_(None), models.Meeting.end_time > relevant_time_limit_utc_val)).order_by(
            models.Meeting.start_time)
        meetings_list = [MeetingInfo.model_validate(row) for row in (await db.execute(stmt)).mappings().all()]
        return meetings_list
    except Exception as e:
        logger.error(f"Error fetching today's meetings for user {current_user_id}: {e}",
                     exc_info=True); raise HTTPException(status_code=500,
                                                         detail=f"Ошибка получения списка планерок: {str(e)}")


@user_router.post("/api/user/meetings/{meeting_id}/attend", response_model=SimpleSuccessResponse)
async def attend_meeting(meeting_id: int, request: Request, db: AsyncSession = Depends(get_db),
                         current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user_id = current_user_from_dependency.id;
    now_utc = datetime.now(timezone.utc)
    try:
        meeting = await db.get(models.Meeting, meeting_id);
        if not meeting: raise HTTPException(status_code=404, detail="Планерка не найдена.")
        att_row = (await db.execute(select(models.meeting_attendance.c.attended).filter_by(meeting_id=meeting_id,
                                                                                           user_id=current_user_id))).first()
        if not att_row: raise HTTPException(status_code=404, detail="Вы не назначены на эту планерку.")
        if att_row.attended: return SimpleSuccessResponse(success=True, message="Посещение уже отмечено.")
        start_time_utc = meeting.start_time.replace(
            tzinfo=timezone.utc) if meeting.start_time.tzinfo is None else meeting.start_time.astimezone(timezone.utc)
        if not (now_utc >= start_time_utc and now_utc < start_time_utc + timedelta(minutes=10)):
            start_time_msk_display = start_time_utc.astimezone(MOSCOW_TZ);
            end_window_msk_display = (start_time_utc + timedelta(minutes=10)).astimezone(MOSCOW_TZ)
            raise HTTPException(status_code=400,
                                detail=f"Зайти на планерку можно c {start_time_msk_display.strftime('%H:%M')} до {end_window_msk_display.strftime('%H:%M')} МСК.")
        await db.execute(update(models.meeting_attendance).where(models.meeting_attendance.c.meeting_id == meeting_id,
                                                                 models.meeting_attendance.c.user_id == current_user_id).values(
            attended=True))
        await db.commit();
        logger.info(f"User {current_user_id} attended meeting {meeting_id}.")
        return SimpleSuccessResponse(success=True, message="Посещение отмечено.")
    except HTTPException as http_exc:
        await db.rollback(); raise http_exc
    except SQLAlchemyError as db_err:
        await db.rollback(); logger.error(f"DB error attend_meeting {meeting_id} user {current_user_id}: {db_err}",
                                          exc_info=True); raise HTTPException(status_code=500, detail="Ошибка БД.")
    except Exception as e:
        await db.rollback(); logger.error(f"Error attend_meeting {meeting_id} user {current_user_id}: {e}",
                                          exc_info=True); raise HTTPException(status_code=500,
                                                                              detail=f"Внутренняя ошибка: {str(e)}")


@user_router.post("/api/user/meetings/{meeting_id}/leave", response_model=SimpleSuccessResponse)
async def leave_meeting(meeting_id: int, request: Request, db: AsyncSession = Depends(get_db),
                        current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user_id = current_user_from_dependency.id;
    now_utc = datetime.now(timezone.utc)
    try:
        att_info = (await db.execute(select(models.Meeting.end_time, models.meeting_attendance.c.attended,
                                            models.meeting_attendance.c.left_on_time).join(models.Meeting,
                                                                                           models.Meeting.id == models.meeting_attendance.c.meeting_id).filter(
            models.meeting_attendance.c.meeting_id == meeting_id,
            models.meeting_attendance.c.user_id == current_user_id))).first()
        if not att_info: raise HTTPException(status_code=404, detail="Планерка/назначение не найдены.")
        meeting_end_time_db_utc, attended, left_on_time = att_info
        if not attended: raise HTTPException(status_code=400, detail="Сначала отметьте посещение.")
        if left_on_time: return SimpleSuccessResponse(success=True, message="Выход вовремя уже отмечен.")
        if not meeting_end_time_db_utc: raise HTTPException(status_code=400, detail="Планерка еще не завершена.")
        end_time_utc = meeting_end_time_db_utc.replace(
            tzinfo=timezone.utc) if meeting_end_time_db_utc.tzinfo is None else meeting_end_time_db_utc.astimezone(
            timezone.utc)
        if not (now_utc >= end_time_utc and now_utc < end_time_utc + timedelta(minutes=10)):
            end_time_msk_display = end_time_utc.astimezone(MOSCOW_TZ);
            end_window_msk_display = (end_time_utc + timedelta(minutes=10)).astimezone(MOSCOW_TZ)
            raise HTTPException(status_code=400,
                                detail=f"Отметить выход можно с {end_time_msk_display.strftime('%H:%M')} до {end_window_msk_display.strftime('%H:%M')} МСК.")
        await db.execute(update(models.meeting_attendance).where(models.meeting_attendance.c.meeting_id == meeting_id,
                                                                 models.meeting_attendance.c.user_id == current_user_id).values(
            left_on_time=True))
        await db.commit();
        logger.info(f"User {current_user_id} left meeting {meeting_id} on time.")
        return SimpleSuccessResponse(success=True, message="Выход вовремя отмечен.")
    except HTTPException as http_exc:
        await db.rollback(); raise http_exc
    except SQLAlchemyError as db_err:
        await db.rollback(); logger.error(f"DB error leave_meeting {meeting_id} user {current_user_id}: {db_err}",
                                          exc_info=True); raise HTTPException(status_code=500, detail="Ошибка БД.")
    except Exception as e:
        await db.rollback(); logger.error(f"Error leave_meeting {meeting_id} user {current_user_id}: {e}",
                                          exc_info=True); raise HTTPException(status_code=500,
                                                                              detail=f"Внутренняя ошибка: {str(e)}")


@user_router.post("/api/user/schedule_request", response_model=SimpleSuccessResponse)
async def create_schedule_request_extended(payload: ScheduleRequestCreateExtended, request: Request,
                                           db: AsyncSession = Depends(get_db),
                                           current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(
                                               get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user_id = current_user_from_dependency.id;
    now_msk_dt = datetime.now(MOSCOW_TZ)
    request_target_msk_date = now_msk_dt.date() + timedelta(days=1)
    if not (12 <= now_msk_dt.hour < 18): raise HTTPException(status_code=403,
                                                             detail="Подача заявок доступна с 12:00 до 18:00 МСК.")
    target_daily_status_entry = await get_or_create_daily_status_for_msk_date(current_user_id, request_target_msk_date,
                                                                              db, create_if_not_exists=True)
    if not target_daily_status_entry: raise HTTPException(status_code=500,
                                                          detail="Ошибка получения/создания статуса дня для заявки.")
    if not target_daily_status_entry.id:
        try:
            await db.commit(); await db.refresh(target_daily_status_entry)
        except Exception as e:
            await db.rollback(); logger.error(
                f"Failed to commit new daily status for {request_target_msk_date} for user {current_user_id}: {e}"); raise HTTPException(
                status_code=500, detail="Ошибка сохранения статуса дня.")
    if target_daily_status_entry.can_request_schedule_change is False: raise HTTPException(status_code=403,
                                                                                           detail="Подача новых заявок на эту дату запрещена администратором.")
    try:
        if (await db.execute(select(models.ScheduleChangeRequest.id).filter_by(user_id=current_user_id,
                                                                               request_date=request_target_msk_date,
                                                                               status=models.ScheduleChangeRequestStatusEnum.PENDING))).scalar_one_or_none():
            raise HTTPException(status_code=409, detail="Активная заявка на завтра уже существует.")
        final_time_from, final_time_to, reason_prefix = payload.time_from, payload.time_to, ""
        if payload.request_type == ScheduleRequestTypeEnum.DAY_OFF:
            final_time_from, final_time_to, reason_prefix = "00:00:00", "00:00:00", "[ВЫХОДНОЙ] "
        elif payload.request_type == ScheduleRequestTypeEnum.SICK_LEAVE:
            final_time_from, final_time_to, reason_prefix = "00:00:00", "00:00:00", "[БОЛЬНИЧНЫЙ] "
        elif payload.request_type == ScheduleRequestTypeEnum.TIME_CHANGE:
            if final_time_from and len(final_time_from) == 5: final_time_from += ":00"
            if final_time_to and len(final_time_to) == 5: final_time_to += ":00"
            reason_prefix = "[ИЗМ.ВРЕМЕНИ] "
        db.add(models.ScheduleChangeRequest(user_id=current_user_id, request_date=request_target_msk_date,
                                            reason=f"{reason_prefix}{payload.reason}",
                                            requested_start_time=final_time_from, requested_end_time=final_time_to,
                                            status=models.ScheduleChangeRequestStatusEnum.PENDING))
        await db.commit();
        logger.info(
            f"User {current_user_id} created schedule request for {request_target_msk_date}, type {payload.request_type.value}")
        return SimpleSuccessResponse(success=True, message="Заявка успешно отправлена.")
    except HTTPException as http_exc:
        await db.rollback(); raise http_exc
    except SQLAlchemyError as db_err:
        await db.rollback(); logger.error(f"DB error create_schedule_request user {current_user_id}: {db_err}",
                                          exc_info=True); raise HTTPException(status_code=500, detail="Ошибка БД.")
    except Exception as e:
        await db.rollback(); logger.error(f"Error create_schedule_request user {current_user_id}: {e}",
                                          exc_info=True); isinstance(e, HTTPException) and (_ := e) or (
            _ := HTTPException(status_code=500, detail=f"Внутренняя ошибка: {str(e)}")); raise _


@user_router.post("/api/user/update_task_status", response_model=SimpleSuccessResponse)
async def update_task_status(payload: UpdateTaskStatusRequest, request: Request, db: AsyncSession = Depends(get_db),
                             current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(
                                 get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user_id = current_user_from_dependency.id
    try:
        user_to_update = await db.get(models.User, current_user_id)
        if not user_to_update: raise HTTPException(status_code=404, detail="Пользователь не найден.")
        task_id, action = payload.task_id, payload.action;
        getted_attr, succes_attr, content_attr = f"task{task_id}_getted", f"task{task_id}_succes", f"task{task_id}"
        if not all(
            hasattr(user_to_update, attr) for attr in [content_attr, getted_attr, succes_attr]): raise HTTPException(
            status_code=500, detail=f"Ошибка модели: нет атрибутов для задачи {task_id}.")
        if not getattr(user_to_update, content_attr): raise HTTPException(status_code=404,
                                                                          detail=f"Задача {task_id} не назначена.")
        msg, changed = "", False
        if action == "take":
            if getattr(user_to_update, getted_attr): return SimpleSuccessResponse(success=True,
                                                                                  message="Задача уже взята.")
            setattr(user_to_update, getted_attr, True);
            msg, changed = f"Задача {task_id} взята в работу.", True
        elif action == "complete":
            if not getattr(user_to_update, getted_attr): raise HTTPException(status_code=400,
                                                                             detail=f"Сначала возьмите задачу {task_id}.")
            if getattr(user_to_update, succes_attr): return SimpleSuccessResponse(success=True,
                                                                                  message="Задача уже завершена.")
            setattr(user_to_update, succes_attr, True);
            msg, changed = f"Задача {task_id} завершена.", True
        else:
            raise HTTPException(status_code=400, detail="Недопустимое действие.")
        if changed: await db.commit()
        logger.info(f"Task {task_id} status updated to '{action}' for user {current_user_id}.")
        return SimpleSuccessResponse(success=True, message=msg)
    except HTTPException as http_exc:
        await db.rollback(); raise http_exc
    except SQLAlchemyError as db_err:
        await db.rollback(); logger.error(
            f"DB error update_task_status user {current_user_id}, task {payload.task_id}: {db_err}",
            exc_info=True); raise HTTPException(status_code=500, detail="Ошибка БД.")
    except Exception as e:
        await db.rollback(); logger.error(
            f"Error update_task_status user {current_user_id}, task {payload.task_id}: {e}",
            exc_info=True); raise HTTPException(status_code=500, detail=f"Внутренняя ошибка: {str(e)}")


@user_router.post("/api/user/update_comment_status", response_model=SimpleSuccessResponse)
async def update_comment_status(payload: UpdateCommentStatusRequest, request: Request,
                                db: AsyncSession = Depends(get_db),
                                current_user_from_dependency: Union[models.User, HTMLResponse] = Depends(
                                    get_current_user)):
    if not isinstance(current_user_from_dependency, models.User): return current_user_from_dependency
    current_user_id = current_user_from_dependency.id
    try:
        user_to_update = await db.get(models.User, current_user_id)
        if not user_to_update: raise HTTPException(status_code=404, detail="Пользователь не найден.")
        if not hasattr(user_to_update, 'general_comment_getted') or not hasattr(user_to_update,
                                                                                'general_comment_questions'): raise HTTPException(
            status_code=500, detail="Ошибка модели: нет атрибутов статуса комментария.")
        if not user_to_update.general_comment: logger.warning(
            f"User {current_user_id} updated status for empty comment.")
        action, msg, changed = payload.action, "", False
        if action == "acknowledged":
            if user_to_update.general_comment_getted and not user_to_update.general_comment_questions: return SimpleSuccessResponse(
                success=True, message="Комментарий уже 'Ознакомлен'.")
            if user_to_update.general_comment_questions: raise HTTPException(status_code=400,
                                                                             detail="Нельзя 'Ознакомлен', если 'Есть вопросы'.")
            user_to_update.general_comment_getted, user_to_update.general_comment_questions = True, False;
            msg, changed = "Статус комментария 'Ознакомлен'.", True
        elif action == "questions":
            if user_to_update.general_comment_questions: return SimpleSuccessResponse(success=True,
                                                                                      message="Комментарий уже 'Есть вопросы'.")
            if user_to_update.general_comment_getted: raise HTTPException(status_code=400,
                                                                          detail="Нельзя 'Есть вопросы', если 'Ознакомлен'.")
            user_to_update.general_comment_questions, user_to_update.general_comment_getted = True, False;
            msg, changed = "Статус комментария 'Есть вопросы'.", True
        else:
            raise HTTPException(status_code=400, detail="Недопустимое действие.")
        if changed: await db.commit()
        logger.info(f"General comment status updated to '{action}' for user {current_user_id}.")
        return SimpleSuccessResponse(success=True, message=msg)
    except HTTPException as http_exc:
        await db.rollback(); raise http_exc
    except SQLAlchemyError as db_err:
        await db.rollback(); logger.error(f"DB error update_comment_status user {current_user_id}: {db_err}",
                                          exc_info=True); raise HTTPException(status_code=500, detail="Ошибка БД.")
    except Exception as e:
        await db.rollback(); logger.error(f"Error update_comment_status user {current_user_id}: {e}",
                                          exc_info=True); raise HTTPException(status_code=500,
                                                                              detail=f"Внутренняя ошибка: {str(e)}")