# --- START OF FILE admin_panel.py ---

from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, UploadFile, File, Query)
from fastapi.concurrency import run_in_threadpool  # <--- ДОБАВЛЕН ИМПОРТ
import os
import sys
import csv
import io
import traceback
import urllib.parse
import pandas as pd
import math
from typing import List, Dict, Any, Optional, Union
from datetime import datetime, timezone
import asyncio

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import func as sql_func, delete, update, desc, asc, or_, and_, extract, cast, String, JSON, select
from sqlalchemy.dialects.postgresql import JSONB

from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from pydantic import BaseModel, Field, ConfigDict, ValidationError

import pytz
import logging

# Настройка путей, если файлы в разных директориях
current_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(current_dir)
# Попытка добавить корень проекта и родительскую директорию корня проекта в sys.path
# Это может помочь с импортами, если структура нестандартная.
# Обычно лучше настраивать PYTHONPATH или использовать относительные импорты, если это пакет.
if project_root not in sys.path:
    sys.path.insert(0, project_root)
parent_of_project_root = os.path.dirname(project_root)
if parent_of_project_root not in sys.path:
    sys.path.insert(0, parent_of_project_root)

try:
    from secur import (templates, get_db, get_current_admin)
    import models
except ImportError as e:
    logging.basicConfig(level=logging.INFO)  # Убедимся, что логирование настроено для вывода ошибки
    logging.error(f"Критическая ошибка импорта secur или models: {e}. Проверьте пути и структуру проекта.")
    logging.error(f"Текущий sys.path: {sys.path}")
    raise SystemExit(f"Не удалось импортировать необходимые модули: {e}")

admin_panel_router = APIRouter()
logger = logging.getLogger(__name__)


# Если логгер не выводит ничего, можно настроить его здесь:
# logging.basicConfig(level=logging.DEBUG) # или INFO
# logger.setLevel(logging.DEBUG)


# --- Pydantic Models ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True
    message: Optional[str] = None
    updatedUser: Optional[Dict[str, Any]] = None


class UserUpdateRequest(BaseModel):
    id: int
    fio: Optional[str] = None
    mentor_admin_id: Optional[Union[int, str]] = None  # Может прийти как строка "" или число
    date_of_birth: Optional[str] = None
    tg_account: Optional[str] = None
    phone_number: Optional[str] = None
    mail: Optional[str] = None
    date_of_first_day: Optional[str] = None
    date_of_first_petition: Optional[str] = None
    now_graph: Optional[str] = None
    next_graph: Optional[str] = None
    now_hours: Optional[str] = None
    plan_hours: Optional[int] = Field(None, ge=0)
    realizations: Optional[int] = Field(None, ge=0)
    top: Optional[str] = None
    rate: Optional[str] = None
    task1: Optional[str] = None
    task2: Optional[str] = None
    task3: Optional[str] = None
    general_comment: Optional[str] = None
    date_polevogo: Optional[str] = None
    time_polevogo: Optional[str] = None
    plan_shpd: Optional[str] = None
    plan_tv: Optional[str] = None
    plan_kpp: Optional[str] = None
    sertificate: Optional[str] = None
    docs_status: Optional[str] = None
    GPH_status: Optional[str] = None
    login_pass_checkpoint: Optional[str] = None
    login_pass_justcall: Optional[str] = None
    model_config = ConfigDict(extra='ignore')


class UserStatusToggleRequest(BaseModel):
    user_id: int
    new_status: bool


class AssignTasksRequest(BaseModel):
    task1: Optional[str] = None
    task2: Optional[str] = None
    task3: Optional[str] = None
    general_comment: Optional[str] = None


# --- Constants / Mappings ---
USER_INFO_GRAPHIC_MAP = {"JustCall": "login_pass_justcall", "Наумен": "login_pass_checkpoint",
                         "Дата полевого": "date_polevogo", "Дата рождения": "date_of_birth", "ТГ Акк": "tg_account",
                         "Номер телефона": "phone_number", "Почта": "mail", "Первый день": "date_of_first_day",
                         "Первая заявка": "date_of_first_petition", "Документы": "docs_status",
                         "Сертификат": "sertificate", "ГПХ": "GPH_status", "ВКЛЮЧКИ": "realizations",
                         "ОТРАБОТАНО ЧАСОВ": "now_hours", "ПЛАН ЧАСОВ": "plan_hours", "ПЛАН ШПД": "plan_shpd",
                         "ПЛАН ТВ": "plan_tv", "ПЛАН КПП": "plan_kpp", "РЕЙТИНГ": "rate", "ТОП": "top",
                         "Комментарий наставника": "general_comment"}

REPORT_FIELDS_MAP_PANEL = {"fio": "ФИО", "is_intern": "Статус", "team.name": "Команда", "mentor_admin.fio": "Наставник",
                           "now_graph": "Смена сегодня", "next_graph": "Смена завтра", "now_hours": "Отработано часов",
                           "plan_hours": "План часов", "realizations": "Включки", "top": "Топ", "rate": "Рейтинг",
                           "task1": "Задача 1", "task1_getted": "Взял 1", "task1_succes": "Завершил 1",
                           "task2": "Задача 2", "task2_getted": "Взял 2", "task2_succes": "Завершил 2",
                           "task3": "Задача 3", "task3_getted": "Взял 3", "task3_succes": "Завершил 3",
                           "general_comment": "Комментарий", "general_comment_getted": "Комм. Ознак.",
                           "general_comment_questions": "Комм. Вопросы", "date_polevogo": "Дата полевого",
                           "time_polevogo": "Время полевого", "plan_shpd": "План ШПД", "plan_tv": "План ТВ",
                           "plan_kpp": "План КПП", "date_of_birth": "Дата рождения", "tg_account": "ТГ Аккаунт",
                           "phone_number": "Телефон", "mail": "Почта", "date_of_first_day": "Первый день",
                           "date_of_first_petition": "Первая заявка", "sertificate": "Сертификат",
                           "docs_status": "Документы", "GPH_status": "ГПХ",
                           "login_pass_checkpoint": "Чекпоинт (личная уз)",
                           "login_pass_justcall": "JustCall (личная уз)",
                           "mentor_admin_id": "Наставник (ID)"}  # Для отладки или экспорта ID

# Поля, которые safe_update_user_from_dict будет пытаться обновить напрямую, если они есть в data
# mentor_admin_id будет обработан отдельно в update_user_action
MODAL_EDITABLE_FIELDS_MAP = {
    "fio": "fio",
    "date_of_birth": "date_of_birth", "tg_account": "tg_account",
    "phone_number": "phone_number", "mail": "mail",
    "date_of_first_day": "date_of_first_day", "date_of_first_petition": "date_of_first_petition",
    "now_graph": "now_graph", "next_graph": "next_graph",
    "now_hours": "now_hours", "plan_hours": "plan_hours",
    "realizations": "realizations", "top": "top", "rate": "rate",
    "date_polevogo": "date_polevogo", "time_polevogo": "time_polevogo",
    "plan_shpd": "plan_shpd", "plan_tv": "plan_tv", "plan_kpp": "plan_kpp",
    "sertificate": "sertificate", "docs_status": "docs_status", "GPH_status": "GPH_status",
    "login_pass_checkpoint": "login_pass_checkpoint",
    "login_pass_justcall": "login_pass_justcall",
    "task1": "task1", "task2": "task2", "task3": "task3", "general_comment": "general_comment"
}

UNASSIGNED_ACCOUNT_DB_STRING = "не создана уз"
MENTOR_UNASSIGNED_DISPLAY_STRING = "Не назначен"


# --- Helper Functions ---
def get_report_fields_map() -> Dict[str, str]:
    return REPORT_FIELDS_MAP_PANEL.copy()


def _normalize_excel_value(excel_value: Any) -> Optional[str]:
    if pd.isna(excel_value): return None
    stripped_value = str(excel_value).strip()
    return stripped_value if stripped_value else None


def safe_update_user_from_excel_row(user: models.User, row: pd.Series, field_map: Dict[str, str],
                                    errors_list: List[str], row_index: int) -> bool:
    # ... (без изменений) ...
    changed_globally = False
    comment_excel_header = next((h for h, attr_name in field_map.items() if attr_name == 'general_comment'), None)
    if comment_excel_header and comment_excel_header in row:
        new_comment_text_excel = _normalize_excel_value(row[comment_excel_header])
        current_comment_db = user.general_comment
        if (new_comment_text_excel is None and current_comment_db is not None) or \
                (new_comment_text_excel is not None and current_comment_db is None) or \
                (
                        new_comment_text_excel is not None and current_comment_db is not None and new_comment_text_excel != current_comment_db):
            user.general_comment = new_comment_text_excel
            user.general_comment_getted = False;
            user.general_comment_questions = False
            changed_globally = True
    for excel_header, model_attr in field_map.items():
        if model_attr == 'general_comment' or excel_header not in row: continue
        excel_value_raw = row[excel_header];
        current_db_value = getattr(user, model_attr, None)
        new_value_for_db: Any = None;
        normalized_excel_str: Optional[str] = _normalize_excel_value(excel_value_raw)
        if normalized_excel_str is None:
            new_value_for_db = None
        else:
            try:
                if model_attr in ['plan_hours', 'realizations']:
                    val_float = float(normalized_excel_str);
                    new_value_for_db = int(val_float) if not math.isnan(val_float) else 0
                elif model_attr == 'rate' or model_attr == 'top':
                    new_value_for_db = normalized_excel_str
                else:
                    new_value_for_db = normalized_excel_str
            except (ValueError, TypeError) as e:
                errors_list.append(f"Стр {row_index + 2}, {user.fio}, {excel_header}: '{excel_value_raw}' ({e})");
                continue
        are_different = False
        if current_db_value is None and new_value_for_db is not None:
            are_different = True
        elif current_db_value is not None and new_value_for_db is None:
            are_different = True
        elif current_db_value is not None and new_value_for_db is not None:
            if isinstance(current_db_value, int) and isinstance(new_value_for_db, str):
                try:
                    are_different = current_db_value != int(new_value_for_db)
                except ValueError:
                    are_different = True
            elif isinstance(current_db_value, float) and isinstance(new_value_for_db, str):
                try:
                    are_different = current_db_value != float(new_value_for_db.replace(',', '.'))
                except ValueError:
                    are_different = True
            else:
                are_different = str(current_db_value) != str(new_value_for_db)
        if are_different:
            try:
                setattr(user, model_attr, new_value_for_db); changed_globally = True
            except Exception as e_set:
                errors_list.append(f"Стр {row_index + 2}, {user.fio}, {model_attr}: Ошибка установки ({e_set})")
    return changed_globally


def safe_update_user_from_dict(user: models.User, data: Dict[str, Any], field_map: Dict[str, str]) -> bool:
    # ... (без изменений, но убедитесь, что mentor_admin_id НЕ в field_map, если обрабатывается отдельно) ...
    changed = False
    for data_key, model_attr in field_map.items():
        # mentor_admin_id обрабатывается отдельно в роуте update_user_action
        if data_key == 'mentor_admin_id':
            continue

        if data_key in data:
            new_value_raw = data[data_key]
            current_value_db = getattr(user, model_attr, None)
            new_value_prepared: Any

            if data_key in ["login_pass_checkpoint", "login_pass_justcall"]:
                if new_value_raw == "" or new_value_raw is None:  # Пустая строка из select или None
                    new_value_prepared = UNASSIGNED_ACCOUNT_DB_STRING
                else:
                    new_value_prepared = str(new_value_raw).strip()
            elif new_value_raw is None or (isinstance(new_value_raw, str) and str(new_value_raw).strip() == ''):
                new_value_prepared = None
            else:
                try:
                    if model_attr in ['plan_hours', 'realizations']:
                        new_value_prepared = int(float(str(new_value_raw)))
                    elif model_attr == 'top':
                        try:
                            new_value_prepared = int(float(str(new_value_raw)))
                        except ValueError:
                            new_value_prepared = str(new_value_raw).strip()
                    elif model_attr == 'rate':
                        rate_str = str(new_value_raw).replace(',', '.').strip()
                        try:
                            float(rate_str); new_value_prepared = rate_str
                        except ValueError:
                            new_value_prepared = "0"
                    else:
                        new_value_prepared = str(new_value_raw).strip()
                except (ValueError, TypeError) as e:
                    logger.warning(
                        f"Ошибка конвертации при обновлении из словаря: поле '{data_key}' (атрибут '{model_attr}'), значение '{new_value_raw}'. Ошибка: {e}")
                    continue

            are_different_modal = False
            if current_value_db is None and new_value_prepared is not None:
                are_different_modal = True
            elif current_value_db is not None and new_value_prepared is None:
                are_different_modal = True
            elif current_value_db is not None and new_value_prepared is not None:
                are_different_modal = str(current_value_db) != str(new_value_prepared)

            if are_different_modal:
                try:
                    setattr(user, model_attr, new_value_prepared)
                    changed = True
                except Exception as e_set:
                    logger.error(
                        f"Ошибка установки атрибута '{model_attr}' для пользователя {user.id} из модального окна: {e_set}")

    task_fields = {"task1": ("task1_getted", "task1_succes"),
                   "task2": ("task2_getted", "task2_succes"),
                   "task3": ("task3_getted", "task3_succes")}
    comment_field = "general_comment"

    for task_attr, status_attrs in task_fields.items():
        if task_attr in data:
            new_task_val_raw = data[task_attr]
            new_task_val = str(new_task_val_raw).strip() if new_task_val_raw is not None and str(
                new_task_val_raw).strip() != "" else None
            current_task_val = getattr(user, task_attr, None)
            if new_task_val != (current_task_val or None):
                setattr(user, task_attr, new_task_val)
                setattr(user, status_attrs[0], False)
                setattr(user, status_attrs[1], False)
                changed = True

    if comment_field in data:
        new_comment_val_raw = data[comment_field]
        new_comment_val = str(new_comment_val_raw).strip() if new_comment_val_raw is not None and str(
            new_comment_val_raw).strip() != "" else None
        current_comment_val = getattr(user, comment_field, None)
        if new_comment_val != (current_comment_val or None):
            setattr(user, comment_field, new_comment_val)
            user.general_comment_getted = False
            user.general_comment_questions = False
            changed = True
    return changed


def format_user_for_frontend(user: models.User) -> Dict[str, Any]:
    # ... (без изменений, кроме mentor_admin_id/admin_fio) ...
    user_dict = jsonable_encoder(user, exclude={'password'})
    bool_fields = ['is_intern', 'task1_getted', 'task1_succes', 'task2_getted', 'task2_succes', 'task3_getted',
                   'task3_succes', 'general_comment_getted', 'general_comment_questions']
    for key in bool_fields: user_dict[key] = 'Да' if user_dict.get(key) else 'Нет'

    for key, value in list(user_dict.items()):
        if value is None: user_dict[key] = ''
        if key in ["login_pass_checkpoint", "login_pass_justcall"] and user_dict[key] == '':
            user_dict[key] = UNASSIGNED_ACCOUNT_DB_STRING

    user_dict['team_name'] = user.team.name if user.team else ""
    user_dict['team'] = {"name": user.team.name if user.team else ""}

    if user.mentor_admin_id is None:
        user_dict['mentor_admin_id'] = ''
        user_dict['admin_fio'] = MENTOR_UNASSIGNED_DISPLAY_STRING
    else:
        user_dict['mentor_admin_id'] = user.mentor_admin_id
        # Пытаемся взять ФИО из загруженного объекта связи, если он есть
        user_dict['admin_fio'] = user.mentor_admin.fio if user.mentor_admin else \
            (user.admin_fio or MENTOR_UNASSIGNED_DISPLAY_STRING)  # Fallback на старое admin_fio или дефолт

    numeric_defaults_int = {'realizations': 0, 'plan_hours': 0}
    for key, default_val in numeric_defaults_int.items():
        try:
            user_dict[key] = int(user_dict.get(key) or default_val) if user_dict.get(key) != '' else default_val
        except (ValueError, TypeError):
            user_dict[key] = default_val

    if user_dict.get('top') == '' or user_dict.get('top') is None: user_dict['top'] = '999'

    str_fields_with_def_0 = ['now_hours', 'plan_shpd', 'plan_tv', 'plan_kpp', 'rate']
    for key in str_fields_with_def_0: user_dict[key] = str(user_dict.get(key) or '0') if user_dict.get(
        key) != '' else '0'

    string_fields_empty_def = [
        'time_polevogo', 'GPH_status', 'sertificate', 'docs_status', 'date_polevogo', 'task1', 'task2', 'task3',
        'general_comment', 'now_graph', 'next_graph', 'date_of_birth', 'tg_account', 'phone_number', 'mail',
        'date_of_first_day', 'date_of_first_petition']
    for key in string_fields_empty_def: user_dict[key] = str(getattr(user, key, '') or '')
    return user_dict


# --- User Management Routes ---
@admin_panel_router.get("/admin/panel", response_class=HTMLResponse)
async def admin_panel_page(
        request: Request, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): return admin_dependency
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio
    data = {"request": request, "admin_name": admin_fio_for_log, "report_fields": get_report_fields_map()}

    try:
        team_id = current_admin.team_id
        if not team_id: raise HTTPException(status_code=400, detail="Администратор не привязан к команде.")

        # 1. Загрузка всех аккаунтов (ID и login)
        stmt_cp_accounts = select(models.CheckpointAccount.id, models.CheckpointAccount.login).filter(
            models.CheckpointAccount.team_id == team_id).order_by(models.CheckpointAccount.login)
        team_cp_accounts_raw = (await db.execute(stmt_cp_accounts)).mappings().all()
        all_team_cp_logins_set = {acc['login'] for acc in team_cp_accounts_raw}

        stmt_jc_accounts = select(models.JustCallAccount.id, models.JustCallAccount.login).filter(
            models.JustCallAccount.team_id == team_id).order_by(models.JustCallAccount.login)
        team_jc_accounts_raw = (await db.execute(stmt_jc_accounts)).mappings().all()
        all_team_jc_logins_set = {acc['login'] for acc in team_jc_accounts_raw}

        # 2. Загрузка пользователей с нужными связями
        team_users_stmt = select(models.User).options(
            selectinload(models.User.team),
            selectinload(models.User.mentor_admin)  # Важно для admin_fio
        ).filter(models.User.team_id == team_id).order_by(models.User.fio)
        team_users_db_list = (await db.execute(team_users_stmt)).scalars().all()

        # 3. Очистка "фантомных" логинов
        users_cleaned_count = 0
        for user_obj in team_users_db_list:
            cleaned_this_user = False
            cp_login = user_obj.login_pass_checkpoint
            if cp_login and cp_login != UNASSIGNED_ACCOUNT_DB_STRING and cp_login not in all_team_cp_logins_set:
                user_obj.login_pass_checkpoint = UNASSIGNED_ACCOUNT_DB_STRING;
                cleaned_this_user = True
            jc_login = user_obj.login_pass_justcall
            if jc_login and jc_login != UNASSIGNED_ACCOUNT_DB_STRING and jc_login not in all_team_jc_logins_set:
                user_obj.login_pass_justcall = UNASSIGNED_ACCOUNT_DB_STRING;
                cleaned_this_user = True
            if cleaned_this_user:
                db.add(user_obj);
                users_cleaned_count += 1

        if users_cleaned_count > 0:
            try:
                await db.commit()
                logger.info(f"{users_cleaned_count} users had phantom logins cleaned for team {team_id}.")
                # Перезагрузим измененных пользователей, чтобы связи (если они были) правильно отразились
                for user_obj in team_users_db_list:
                    if user_obj in db.dirty:  # Проверяем, был ли объект изменен в сессии
                        await db.refresh(user_obj,
                                         attribute_names=['mentor_admin'])  # Обновляем и наставника для консистентности
            except Exception as e_clean:
                await db.rollback()
                logger.error(f"Error committing phantom login cleanup for team {team_id}: {e_clean}", exc_info=True)

        # 4. Формирование списков используемых логинов
        used_cp_logins_in_team = {u.login_pass_checkpoint for u in team_users_db_list if
                                  u.login_pass_checkpoint and u.login_pass_checkpoint != UNASSIGNED_ACCOUNT_DB_STRING}
        used_jc_logins_in_team = {u.login_pass_justcall for u in team_users_db_list if
                                  u.login_pass_justcall and u.login_pass_justcall != UNASSIGNED_ACCOUNT_DB_STRING}

        # 5. Формирование списков доступных для выбора аккаунтов
        data["available_checkpoint_accounts"] = [{"id": acc['id'], "login": acc['login']} for acc in
                                                 team_cp_accounts_raw if acc['login'] not in used_cp_logins_in_team]
        data["available_justcall_accounts"] = [{"id": acc['id'], "login": acc['login']} for acc in team_jc_accounts_raw
                                               if acc['login'] not in used_jc_logins_in_team]

        data["users"] = [format_user_for_frontend(user) for user in team_users_db_list]

        team_admins_stmt = select(models.Admin.id, models.Admin.fio).filter(models.Admin.team_id == team_id).order_by(
            models.Admin.fio)
        data["team_admins"] = [{"id": ad['id'], "fio": ad['fio']} for ad in
                               (await db.execute(team_admins_stmt)).mappings().all()]  # Используем mappings().all()

    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error fetching data for admin panel (admin: {admin_fio_for_log}): {e}", exc_info=True)
        data.update(
            {"users": [], "team_admins": [], "available_checkpoint_accounts": [], "available_justcall_accounts": [],
             "error_message": "Ошибка загрузки данных."})

    return templates.TemplateResponse("admin-panel.html", data)


@admin_panel_router.post("/admin/generate_invite_code", response_model=SimpleSuccessResponse)
async def generate_invite_code_action(
        # ... (без изменений) ...
        request: Request, code: str = Form(...), db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio
    admin_db_obj = await db.get(models.Admin, current_admin.id)
    if not admin_db_obj: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Admin not found")
    existing_stmt = select(models.Admin.id).filter(models.Admin.one_time_code == code)
    if (await db.execute(existing_stmt)).scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Этот код уже используется или сгенерирован")
    admin_db_obj.one_time_code = code;
    admin_db_obj.used_code = False
    try:
        await db.commit();
        return {"success": True, "message": "Код приглашения сохранен"}
    except Exception as e:
        await db.rollback();
        logger.error(f"DB error gen code for admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Ошибка БД при сохранении кода")


@admin_panel_router.post("/admin/delete_user", response_model=SimpleSuccessResponse)
async def delete_user_action(
        # ... (без изменений) ...
        request: Request, user_id: int = Form(...), db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio
    user_db_obj = await db.get(models.User, user_id, options=[selectinload(models.User.team)])
    if not user_db_obj: raise HTTPException(status_code=404, detail="Пользователь не найден")
    if user_db_obj.team_id != current_admin.team_id: raise HTTPException(status_code=403,
                                                                         detail="Нет прав для удаления этого пользователя")
    user_fio_to_delete = user_db_obj.fio
    team_name_of_user = user_db_obj.team.name if user_db_obj.team else None
    try:
        if team_name_of_user and user_fio_to_delete:
            graphic_stmt = select(models.Graphic).filter_by(fio=user_fio_to_delete, team_name=team_name_of_user)
            graphic_to_delete = (await db.execute(graphic_stmt)).scalar_one_or_none()
            if graphic_to_delete: await db.delete(graphic_to_delete)
        await db.delete(user_db_obj);
        await db.commit()
        return {"success": True, "message": "Пользователь и связанный график удалены"}
    except Exception as e:
        await db.rollback();
        logger.error(f"DB error deleting user {user_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Ошибка БД при удалении пользователя")


@admin_panel_router.post("/admin/update_user", response_model=SimpleSuccessResponse)
async def update_user_action(
        request: Request, update_data_req: UserUpdateRequest, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    user_db_obj = await db.get(models.User, update_data_req.id, options=[
        selectinload(models.User.team), selectinload(models.User.mentor_admin)
    ])
    if not user_db_obj: raise HTTPException(status_code=404, detail="Пользователь не найден")
    if user_db_obj.team_id != current_admin.team_id: raise HTTPException(status_code=403,
                                                                         detail="Нет прав для редактирования этого пользователя")

    update_dict_payload = update_data_req.model_dump(
        exclude_unset=True)  # exclude_unset=True - не шлем None, если поле не было передано
    # exclude_none=False - если поле было передано как null, оно будет в словаре

    # --- Проверка конфликтов для УЗ ---
    new_cp_login = update_dict_payload.get("login_pass_checkpoint")
    if new_cp_login is not None:  # Если поле вообще пришло
        new_cp_login_str = str(new_cp_login).strip()
        if new_cp_login_str == "": new_cp_login_str = UNASSIGNED_ACCOUNT_DB_STRING  # Если пришла пустая строка (от "-не назначен-")

        if new_cp_login_str != UNASSIGNED_ACCOUNT_DB_STRING and new_cp_login_str != user_db_obj.login_pass_checkpoint:
            stmt_cp_conflict = select(models.User.id).filter(
                models.User.team_id == current_admin.team_id, models.User.id != user_db_obj.id,
                models.User.login_pass_checkpoint == new_cp_login_str)
            if (await db.execute(stmt_cp_conflict)).scalar_one_or_none():
                raise HTTPException(status_code=409,
                                    detail=f"Логин Checkpoint '{new_cp_login_str}' уже используется другим пользователем.")

    new_jc_login = update_dict_payload.get("login_pass_justcall")
    if new_jc_login is not None:
        new_jc_login_str = str(new_jc_login).strip()
        if new_jc_login_str == "": new_jc_login_str = UNASSIGNED_ACCOUNT_DB_STRING

        if new_jc_login_str != UNASSIGNED_ACCOUNT_DB_STRING and new_jc_login_str != user_db_obj.login_pass_justcall:
            stmt_jc_conflict = select(models.User.id).filter(
                models.User.team_id == current_admin.team_id, models.User.id != user_db_obj.id,
                models.User.login_pass_justcall == new_jc_login_str)
            if (await db.execute(stmt_jc_conflict)).scalar_one_or_none():
                raise HTTPException(status_code=409,
                                    detail=f"Логин JustCall '{new_jc_login_str}' уже используется другим пользователем.")
    # --- Конец проверки конфликтов ---

    changed_overall = False
    try:
        # 1. Обработка mentor_admin_id
        if 'mentor_admin_id' in update_dict_payload:
            new_mentor_id_val_raw = update_dict_payload.pop('mentor_admin_id')  # Удаляем, чтобы safe_update не трогал

            new_mentor_id_val = None
            if new_mentor_id_val_raw is not None and str(new_mentor_id_val_raw).strip() != "":
                try:
                    new_mentor_id_val = int(new_mentor_id_val_raw)
                except ValueError:
                    logger.warning(f"Некорректный формат mentor_admin_id: {new_mentor_id_val_raw}")
                    # Можно либо вернуть ошибку, либо проигнорировать это поле
                    # Пока проигнорируем, если формат неверный
                    new_mentor_id_val = user_db_obj.mentor_admin_id  # Оставляем старое значение

            if new_mentor_id_val is None:  # Снятие наставника
                if user_db_obj.mentor_admin_id is not None:
                    user_db_obj.mentor_admin_id = None
                    user_db_obj.admin_fio = MENTOR_UNASSIGNED_DISPLAY_STRING
                    user_db_obj.mentor_admin = None
                    changed_overall = True
            elif new_mentor_id_val != user_db_obj.mentor_admin_id:  # Назначение нового или смена
                new_mentor = await db.get(models.Admin, new_mentor_id_val)
                if new_mentor and new_mentor.team_id == user_db_obj.team_id:
                    user_db_obj.mentor_admin_id = new_mentor.id
                    user_db_obj.admin_fio = new_mentor.fio
                    user_db_obj.mentor_admin = new_mentor
                    changed_overall = True
                else:
                    logger.warning(
                        f"Admin {admin_fio_for_log} попытался назначить невалидного наставника (ID: {new_mentor_id_val}) для пользователя {user_db_obj.id}.")
                    # Не меняем, если наставник не найден или из другой команды

        # 2. Обновляем остальные поля через safe_update_user_from_dict
        if safe_update_user_from_dict(user_db_obj, update_dict_payload, MODAL_EDITABLE_FIELDS_MAP):
            changed_overall = True

        if not changed_overall:
            # Если не было изменений, все равно обновим объект на случай внешних изменений (например, ФИО наставника)
            if user_db_obj.mentor_admin_id and not user_db_obj.mentor_admin:  # Если есть ID, но нет объекта связи
                await db.refresh(user_db_obj, ['mentor_admin'])
            elif not user_db_obj.mentor_admin_id:  # Если нет ID, убедимся, что и объекта нет
                user_db_obj.mentor_admin = None
            return {"success": True, "message": "Нет фактических изменений данных.",
                    "updatedUser": format_user_for_frontend(user_db_obj)}

        db.add(user_db_obj)
        await db.commit()

        # После коммита, обновляем объект из БД
        await db.refresh(user_db_obj)
        # И явно обновляем связь с наставником, если она есть, для format_user_for_frontend
        if user_db_obj.mentor_admin_id:
            # Проверяем, нужно ли обновить объект mentor_admin
            # (selectinload в начале должен был его загрузить, если ID был,
            # но если ID только что изменился, объект связи может быть старым или отсутствовать)
            current_mentor_obj = getattr(user_db_obj, 'mentor_admin', None)
            if not current_mentor_obj or current_mentor_obj.id != user_db_obj.mentor_admin_id:
                await db.refresh(user_db_obj, ['mentor_admin'])
        else:  # Если ID наставника нет (был снят)
            user_db_obj.mentor_admin = None  # Убеждаемся, что объект связи None

        return {"success": True, "message": "Данные пользователя обновлены.",
                "updatedUser": format_user_for_frontend(user_db_obj)}
    except HTTPException as he:
        await db.rollback();
        raise he
    except Exception as e:
        await db.rollback()
        logger.error(f"DB error updating user {update_data_req.id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Ошибка БД при обновлении: {str(e)}")


@admin_panel_router.post("/admin/toggle_user_intern_status", response_model=SimpleSuccessResponse)
async def toggle_user_intern_status_action(
        # ... (без изменений) ...
        request: Request, status_data: UserStatusToggleRequest, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio
    user_db_obj = await db.get(models.User, status_data.user_id)
    if not user_db_obj: raise HTTPException(status_code=404, detail="Пользователь не найден")
    if user_db_obj.team_id != current_admin.team_id: raise HTTPException(status_code=403,
                                                                         detail="Нет прав для изменения статуса этого пользователя")
    user_db_obj.is_intern = status_data.new_status
    try:
        await db.commit();
        new_status_text = "Стажер" if user_db_obj.is_intern else "Агент"
        return {"success": True, "message": f"Статус пользователя '{user_db_obj.fio}' изменен на '{new_status_text}'."}
    except Exception as e:
        await db.rollback();
        logger.error(f"DB error toggling status for user {status_data.user_id} by admin {admin_fio_for_log}: {e}",
                     exc_info=True)
        raise HTTPException(status_code=500, detail="Ошибка БД при изменении статуса")


@admin_panel_router.post("/admin/assign_tasks", response_model=SimpleSuccessResponse)
async def assign_daily_tasks_action(
        # ... (без изменений) ...
        request: Request, tasks_data: AssignTasksRequest, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio;
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=400, detail="Администратор не привязан к команде.")
    users_stmt = select(models.User).filter(models.User.team_id == team_id)
    users_in_team = (await db.execute(users_stmt)).scalars().all()
    if not users_in_team: return {"success": False, "message": "В вашей команде нет пользователей."}
    task1 = tasks_data.task1.strip() if tasks_data.task1 and tasks_data.task1.strip() else None
    task2 = tasks_data.task2.strip() if tasks_data.task2 and tasks_data.task2.strip() else None
    task3 = tasks_data.task3.strip() if tasks_data.task3 and tasks_data.task3.strip() else None
    comment = tasks_data.general_comment.strip() if tasks_data.general_comment and tasks_data.general_comment.strip() else None
    if not any([task1, task2, task3, comment]): return {"success": False,
                                                        "message": "Не указаны задачи или комментарий."}
    updates_made = False
    for user in users_in_team:
        user_changed = False
        if task1 is not None and user.task1 != task1: user.task1, user.task1_getted, user.task1_succes, user_changed = task1, False, False, True
        if task2 is not None and user.task2 != task2: user.task2, user.task2_getted, user.task2_succes, user_changed = task2, False, False, True
        if task3 is not None and user.task3 != task3: user.task3, user.task3_getted, user.task3_succes, user_changed = task3, False, False, True
        if comment is not None and user.general_comment != comment: user.general_comment, user.general_comment_getted, user.general_comment_questions, user_changed = comment, False, False, True
        if user_changed: updates_made = True; db.add(user)
    if not updates_made: return {"success": True, "message": "Данные не изменились ни у одного пользователя."}
    try:
        await db.commit();
        return {"success": True, "message": "Задачи/комментарий успешно назначены."}
    except Exception as e:
        await db.rollback();
        logger.error(f"DB error assigning tasks by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Ошибка БД при назначении задач")


def _generate_schedule_excel_sync(users_in_team: List[models.User], graphic_map: Dict[tuple, models.Graphic],
                                  team_name_for_file: str) -> io.BytesIO:
    # ... (без изменений) ...
    data_for_excel = [];
    excel_headers = ["ФИО"] + list(USER_INFO_GRAPHIC_MAP.keys())
    for day in range(1, 32): excel_headers.extend([f"{day} со скольки", f"{day} до скольки", f"{day} сумма"])
    for user in users_in_team:
        row_data = {"ФИО": user.fio}
        for excel_header, model_attr in USER_INFO_GRAPHIC_MAP.items(): row_data[excel_header] = getattr(user,
                                                                                                        model_attr,
                                                                                                        '') or ''
        graphic_record = graphic_map.get((user.fio, team_name_for_file))
        if graphic_record:
            for day in range(1, 32):
                row_data[f"{day} со скольки"] = getattr(graphic_record, f"_{day}_so_skolki", '') or ''
                row_data[f"{day} до скольки"] = getattr(graphic_record, f"_{day}_do_skolki", '') or ''
                row_data[f"{day} сумма"] = getattr(graphic_record, f"_{day}_time", '') or ''
        else:
            for day in range(1, 32): row_data[f"{day} со скольки"], row_data[f"{day} до скольки"], row_data[
                f"{day} сумма"] = '', '', ''
        data_for_excel.append(row_data)
    df = pd.DataFrame(data_for_excel, columns=excel_headers)
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name=f'График_{team_name_for_file}')
    output.seek(0);
    return output


@admin_panel_router.get("/admin/download_chart")
async def download_detailed_schedule_excel(
        # ... (без изменений) ...
        request: Request, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): return admin_dependency
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio;
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=400, detail="Администратор не привязан к команде.")
    # Пытаемся получить объект команды из связи current_admin.team
    admin_team_obj = current_admin.team
    # Если связи нет (например, она не была загружена с admin_dependency), загружаем команду из БД
    if not admin_team_obj:
        admin_team_obj = await db.get(models.Command, team_id)  # Загружаем команду, если ее нет в current_admin
        if not admin_team_obj:  # Если и так не нашли команду (маловероятно, если team_id есть)
            raise HTTPException(status_code=404, detail=f"Команда с ID {team_id} не найдена.")
        current_admin.team = admin_team_obj  # Можно присвоить, чтобы в следующий раз была

    team_name_for_file = admin_team_obj.name if admin_team_obj else f"Team_{team_id}"
    users_stmt = select(models.User).options(selectinload(models.User.team)).filter(
        models.User.team_id == team_id).order_by(models.User.fio)
    users_in_team = (await db.execute(users_stmt)).scalars().all()
    if not users_in_team: raise HTTPException(status_code=404,
                                              detail="В вашей команде нет пользователей для выгрузки графика.")
    fios = [u.fio for u in users_in_team]
    graphics_stmt = select(models.Graphic).filter(models.Graphic.fio.in_(fios),
                                                  models.Graphic.team_name == team_name_for_file)
    graphics_db = (await db.execute(graphics_stmt)).scalars().all();
    graphic_map = {(g.fio, g.team_name): g for g in graphics_db}
    try:
        excel_output = await run_in_threadpool(_generate_schedule_excel_sync, users_in_team, graphic_map,
                                               team_name_for_file)
        filename = f"График_{team_name_for_file}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.xlsx"
        headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(filename)}"}
        return StreamingResponse(excel_output,
                                 media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 headers=headers)
    except Exception as e:
        logger.error(f"Error creating Excel for admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Ошибка при создании Excel файла.")


def _process_excel_upload_sync(content: bytes, admin_team_name: str) -> Dict:
    # ... (без изменений) ...
    try:
        df = pd.read_excel(io.BytesIO(content), engine='openpyxl', header=0)
    except Exception as e:
        return {"success": False, "errors": [f"Ошибка чтения Excel: {str(e)}"], "parsed_data": [], "rows_processed": 0,
                "rows_skipped": 0}
    rows_processed = df.shape[0]
    if "ФИО" not in df.columns: return {"success": False, "errors": ["Отсутствует столбец 'ФИО'."], "parsed_data": [],
                                        "rows_processed": rows_processed, "rows_skipped": rows_processed}
    parsed_data, errors, rows_skipped = [], [], 0
    for index, row in df.iterrows():
        fio_raw = row.get("ФИО")
        if pd.isna(fio_raw) or not str(fio_raw).strip(): errors.append(
            f"Строка {index + 2}: Пропущено (нет ФИО)."); rows_skipped += 1; continue
        fio = str(fio_raw).strip()
        user_updates, graphic_updates = {}, {"fio": fio, "team_name": admin_team_name, "days": {}}
        for excel_header, model_attr in USER_INFO_GRAPHIC_MAP.items():
            if excel_header in row and pd.notna(row[excel_header]):
                excel_value = row[excel_header]
                try:
                    if model_attr in ['plan_hours', 'realizations']:
                        val_f = float(excel_value);
                        user_updates[model_attr] = int(val_f) if not math.isnan(val_f) else 0
                    elif model_attr == 'rate' or model_attr == 'top':
                        user_updates[model_attr] = str(excel_value).strip()
                    else:
                        user_updates[model_attr] = str(excel_value).strip()
                except ValueError as ve:
                    errors.append(f"Стр {index + 2}, {fio}, {excel_header}: '{excel_value}' ({ve})")
        for day in range(1, 32):
            day_s, day_data = str(day), {}
            s, e, t = f"{day_s} со скольки", f"{day_s} до скольки", f"{day_s} сумма"
            if s in row and pd.notna(row[s]): day_data['start'] = str(row[s]).strip()
            if e in row and pd.notna(row[e]): day_data['end'] = str(row[e]).strip()
            if t in row and pd.notna(row[t]): day_data['sum'] = str(row[t]).strip()
            if day_data: graphic_updates["days"][day_s] = day_data
        parsed_data.append({"fio": fio, "user_data": user_updates, "graphic_data": graphic_updates})
    return {"success": not errors, "parsed_data": parsed_data, "errors": errors, "rows_processed": rows_processed,
            "rows_skipped": rows_skipped}


@admin_panel_router.post("/admin/upload_chart", response_model=SimpleSuccessResponse)
async def upload_detailed_schedule_excel(
        # ... (без изменений, кроме загрузки admin_team_obj) ...
        request: Request, chart: UploadFile = File(...), db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio;
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=400, detail="Администратор не привязан к команде.")

    admin_team_obj = current_admin.team
    if not admin_team_obj:
        admin_team_obj = await db.get(models.Command, team_id)
        if not admin_team_obj: raise HTTPException(status_code=404, detail=f"Команда с ID {team_id} не найдена.")
        current_admin.team = admin_team_obj

    admin_team_name = admin_team_obj.name if admin_team_obj else f"Team_{team_id}"
    if not chart.filename or not chart.filename.lower().endswith('.xlsx'): raise HTTPException(status_code=400,
                                                                                               detail="Неверный формат файла. Требуется .xlsx")
    content = await chart.read();
    await chart.close()
    if not content: raise HTTPException(status_code=400, detail="Загруженный файл пуст.")
    try:
        processing_result = await run_in_threadpool(_process_excel_upload_sync, content, admin_team_name)
    except Exception as e:
        logger.error(f"Err calling _process_excel via threadpool by admin {admin_fio_for_log}: {e}",
                     exc_info=True); raise HTTPException(status_code=400, detail=f"Ошибка обработки Excel: {str(e)}")
    if not processing_result["success"] and any(
        "Отсутствует столбец 'ФИО'" in err for err in processing_result["errors"]): raise HTTPException(status_code=400,
                                                                                                        detail="Отсутствует столбец 'ФИО'.")
    if not processing_result["success"] and any(
        "Ошибка чтения Excel" in err for err in processing_result["errors"]): raise HTTPException(status_code=400,
                                                                                                  detail=next(
                                                                                                      err for err in
                                                                                                      processing_result[
                                                                                                          "errors"] if
                                                                                                      "Ошибка чтения Excel" in err))
    users_upd_count, graphs_cr_count, graphs_upd_count = 0, 0, 0
    final_errors = list(processing_result["errors"])
    users_map_db = {u.fio: u for u in
                    (await db.execute(select(models.User).filter(models.User.team_id == team_id))).scalars().all()}
    graphs_map_db = {(g.fio, g.team_name): g for g in (
        await db.execute(select(models.Graphic).filter(models.Graphic.team_name == admin_team_name))).scalars().all()}
    try:
        for item_data in processing_result["parsed_data"]:
            fio = item_data["fio"];
            user_db = users_map_db.get(fio)
            if not user_db: final_errors.append(
                f"Пользователь '{fio}' из Excel не найден в команде. Пропущено."); continue
            if item_data["user_data"]:
                if safe_update_user_from_excel_row(user_db, pd.Series(item_data["user_data"]), USER_INFO_GRAPHIC_MAP,
                                                   final_errors, -1):
                    users_upd_count += 1;
                    db.add(user_db)
            graph_excel_data = item_data["graphic_data"];
            graph_db = graphs_map_db.get((fio, admin_team_name))
            graph_ch_loop, is_new_graph_loop = False, False
            if not graph_db: graph_db = models.Graphic(fio=fio, team_name=admin_team_name); db.add(graph_db);
            graphs_map_db[(fio, admin_team_name)] = graph_db; is_new_graph_loop = True; graph_ch_loop = True
            for day_s, day_v in graph_excel_data["days"].items():
                for k, v_val in day_v.items():
                    attr_name = f"_{day_s}_{'so_skolki' if k == 'start' else ('do_skolki' if k == 'end' else 'time')}"
                    current_attr_val = getattr(graph_db, attr_name, None);
                    new_attr_val = v_val
                    if (current_attr_val is None and new_attr_val is not None) or \
                            (current_attr_val is not None and new_attr_val is None) or \
                            (current_attr_val is not None and new_attr_val is not None and str(current_attr_val) != str(
                                new_attr_val)):
                        setattr(graph_db, attr_name, new_attr_val);
                        graph_ch_loop = True
            if is_new_graph_loop:
                graphs_cr_count += 1
            elif graph_ch_loop:
                graphs_upd_count += 1; db.add(graph_db)
        if users_upd_count > 0 or graphs_cr_count > 0 or graphs_upd_count > 0:
            await db.commit()
        else:
            logger.info(f"No DB changes from Excel by admin {admin_fio_for_log}.")
    except Exception as db_err:
        await db.rollback();
        logger.error(f"DB update error after Excel by admin {admin_fio_for_log}: {db_err}", exc_info=True)
        final_errors.append(f"Ошибка сохранения в БД: {str(db_err)}")
    msg = f"Обработано: {processing_result['rows_processed']}. Пользователей: {users_upd_count}. Графиков созд: {graphs_cr_count}, обн: {graphs_upd_count}. Пропущено: {processing_result['rows_skipped']}."
    if final_errors: msg += " Ошибки: " + " | ".join(final_errors[:3]) + ("..." if len(final_errors) > 3 else "")
    return {"success": not final_errors, "message": msg}


def _generate_report_csv_sync(users_db: List[models.User], valid_fields_keys: List[str],
                              report_fields_map_local: Dict[str, str]) -> str:
    # ... (без изменений) ...
    output = io.StringIO();
    output.write('\ufeff')  # BOM for Excel
    writer = csv.writer(output, delimiter=';', quotechar='"', quoting=csv.QUOTE_MINIMAL)
    header = [report_fields_map_local.get(f, f) for f in valid_fields_keys];
    writer.writerow(header)
    for user in users_db:
        row_data = []
        for field_key in valid_fields_keys:
            value = None;
            current_obj_for_attr = user
            if '.' in field_key:
                attr_parts = field_key.split('.')
                try:
                    for part in attr_parts: current_obj_for_attr = getattr(current_obj_for_attr, part,
                                                                           None) if current_obj_for_attr else None
                    value = current_obj_for_attr
                except AttributeError:
                    value = ''
            else:
                value = getattr(user, field_key, '')
            if isinstance(value, bool):
                value = 'Да' if value else 'Нет'
            elif isinstance(value, datetime):
                value = value.astimezone(pytz.timezone('Europe/Moscow')).strftime(
                    '%Y-%m-%d %H:%M:%S') if value.tzinfo else value.strftime('%Y-%m-%d %H:%M:%S')
            elif value is None:
                value = ''
            row_data.append(str(value))
        writer.writerow(row_data)
    output.seek(0);
    return output.getvalue()


@admin_panel_router.post("/admin/generate_report")
async def generate_user_report_action(
        # ... (без изменений, кроме загрузки admin_team_obj) ...
        request: Request, selected_fields: List[str] = Body(...), db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency;
    admin_fio_for_log = current_admin.fio;
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=400, detail="Администратор не привязан к команде.")
    if not selected_fields: raise HTTPException(status_code=400, detail="Не выбраны поля для отчета.")

    users_stmt = select(models.User).options(selectinload(models.User.team),
                                             selectinload(models.User.mentor_admin)).filter(
        models.User.team_id == team_id).order_by(models.User.fio)
    users_db = (await db.execute(users_stmt)).scalars().all()

    admin_team_name = MENTOR_UNASSIGNED_DISPLAY_STRING  # Default
    if users_db and users_db[0].team:
        admin_team_name = users_db[0].team.name
    elif current_admin.team:
        admin_team_name = current_admin.team.name
    else:
        admin_team_obj_fb = await db.get(models.Command, team_id)
        if admin_team_obj_fb:
            admin_team_name = admin_team_obj_fb.name
        else:
            admin_team_name = f"Team_{team_id}"  # Fallback if team object cannot be retrieved

    report_fields_map_local = get_report_fields_map()
    valid_fields_keys = [f for f in selected_fields if f in report_fields_map_local]
    if not valid_fields_keys: raise HTTPException(status_code=400, detail="Выбраны недопустимые поля.")

    if not users_db: raise HTTPException(status_code=404, detail="Нет пользователей в команде для отчета.")
    try:
        csv_data_str = await run_in_threadpool(_generate_report_csv_sync, users_db, valid_fields_keys,
                                               report_fields_map_local)
        filename = f"Отчет_{admin_team_name}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.csv"
        headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(filename)}",
                   "Content-Type": "text/csv; charset=utf-8"}
        return Response(content=csv_data_str.encode('utf-8'), headers=headers, media_type="text/csv; charset=utf-8")
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error generating CSV report by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Ошибка при генерации CSV отчета: {str(e)}")

# --- END OF FILE admin_panel.py ---