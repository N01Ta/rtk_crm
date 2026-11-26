# --- START OF FILE admin_resource.py ---

from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, Query)  # UploadFile, File не используются здесь
import os
import sys
import csv
import io
import traceback  # Оставляем для отладки, если потребуется
import urllib.parse
# import pandas as pd # pandas не используется в этом файле
from typing import List, Dict, Any, Optional, Union
from datetime import datetime, timezone  # Добавил timezone
import asyncio  # Для run_in_threadpool

from sqlalchemy.ext.asyncio import AsyncSession  # Замена Session
from sqlalchemy.orm import selectinload  # joinedload не используется в async
from sqlalchemy import func as sql_func, delete, update, desc, asc, or_, and_, extract, cast, String, JSON, \
    select  # Добавлен select
# from sqlalchemy.dialects.postgresql import JSONB # Не используется здесь

from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse  # StreamingResponse не используется здесь
from pydantic import BaseModel, \
    Field  # Убраны неиспользуемые validator, Json, root_validator, ValidationError, field_validator

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from secur import (templates, get_db, get_current_admin)  # SessionLocal убран
import models
import logging
admin_resource_router = APIRouter()
logger = logging.getLogger(__name__)  # Инициализируем логгер


# --- Pydantic Models ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True
    message: Optional[str] = None


class UserIdsRequest(BaseModel):
    user_ids: List[int] = Field(..., min_length=1)  # Хотя бы один ID


class DistributeRequest(BaseModel):
    user_ids: List[int] = Field(..., min_length=1)
    phone_numbers: List[str] = Field(..., min_length=1)


# --- Resource Distribution ---
@admin_resource_router.get("/admin/resource_dashboard", response_class=HTMLResponse)
async def resource_dashboard_page(
        request: Request,
        db: AsyncSession = Depends(get_db),  # AsyncSession
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): return admin_dependency_obj
    current_admin: models.Admin = admin_dependency_obj
    admin_fio_for_log = current_admin.fio  # Сохраняем для логов

    team_id = current_admin.team_id
    if not team_id:
        logger.warning(f"Admin {admin_fio_for_log} has no team_id for resource dashboard.")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Администратор не привязан к команде.")

    try:
        users_stmt = select(models.User).options(selectinload(models.User.team)) \
            .filter(models.User.team_id == team_id).order_by(models.User.fio)
        users_result = await db.execute(users_stmt)
        users_db = users_result.scalars().all()

        users_data_for_template = []
        for u in users_db:
            if not u.is_intern:  # Отображаем только не-стажеров
                users_data_for_template.append({"id": u.id, "fio": u.fio, "team_name": u.team.name if u.team else ""})

        return templates.TemplateResponse("admin_resource_dashboard.html", {
            "request": request,
            "admin_name": admin_fio_for_log,
            "users": users_data_for_template
        })
    except Exception as e:
        logger.error(f"Error loading resource dashboard for admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка загрузки страницы.")


@admin_resource_router.post("/admin/distribute_resource", response_model=SimpleSuccessResponse)
async def distribute_resource_action(
        payload: DistributeRequest,
        db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    admin_fio_for_log = current_admin.fio

    if not payload.user_ids: raise HTTPException(status.HTTP_400_BAD_REQUEST, "Не выбраны пользователи")
    if not payload.phone_numbers: raise HTTPException(status.HTTP_400_BAD_REQUEST, "Не указаны номера")

    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Администратор не привязан к команде.")

    # Проверяем, что все выбранные пользователи принадлежат команде администратора
    selected_users_stmt = select(models.User).filter(
        models.User.id.in_(payload.user_ids),
        models.User.team_id == team_id,
        models.User.is_intern == False  # Распределяем только не-стажерам
    )
    selected_users_result = await db.execute(selected_users_stmt)
    selected_users_db = selected_users_result.scalars().all()

    if len(selected_users_db) != len(set(payload.user_ids)):  # set() для удаления дубликатов из payload
        # Некоторые пользователи либо не найдены, либо не из команды, либо стажеры
        # Для простоты, можно отфильтровать payload.user_ids или вернуть ошибку
        # Здесь мы будем использовать только тех, кто прошел проверку.
        valid_user_ids_for_distr = {u.id for u in selected_users_db}
        actual_users_for_distr = [u for u in selected_users_db if u.id in valid_user_ids_for_distr]
        if not actual_users_for_distr:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "Выбранные пользователи не найдены в вашей команде или являются стажерами.")
        logger.warning(
            f"Distributing resources only to valid users: {[u.id for u in actual_users_for_distr]} by admin {admin_fio_for_log}")
    else:
        actual_users_for_distr = selected_users_db

    users_count = len(actual_users_for_distr)
    assigned_count = 0
    new_resource_numbers = []
    # Убираем пустые строки и дубликаты номеров из payload
    unique_phone_numbers = sorted(list(set(n.strip() for n in payload.phone_numbers if n.strip())))

    try:
        for i, number_str in enumerate(unique_phone_numbers):
            assigned_user = actual_users_for_distr[i % users_count]
            # Проверка на дубликат номера для этого пользователя
            existing_number_stmt = select(models.CallResourceNumber.id).filter_by(user_id=assigned_user.id,
                                                                                  phone_number=number_str)
            if (await db.execute(existing_number_stmt)).scalar_one_or_none():
                logger.warning(f"Phone number {number_str} already exists for user {assigned_user.fio}. Skipping.")
                continue

            new_resource_numbers.append(
                models.CallResourceNumber(
                    user_id=assigned_user.id,
                    phone_number=number_str,
                    status=models.CallStatusEnum.NOT_CALLED
                )
            )
            assigned_count += 1

        if new_resource_numbers:
            db.add_all(new_resource_numbers)
            await db.commit()

        return {"success": True, "message": f"Распределено {assigned_count} уникальных номеров."}
    except Exception as e:
        await db.rollback()
        logger.error(f"DB error distributing resources by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"Ошибка БД: {str(e)}")


def _generate_resource_report_csv_sync(call_data_db: List[models.CallResourceNumber]) -> str:
    """Синхронная функция для генерации CSV строки."""
    output = io.StringIO()
    output.write('\ufeff')  # BOM for Excel
    writer = csv.writer(output, delimiter=';', quotechar='"', quoting=csv.QUOTE_MINIMAL)
    writer.writerow(["ФИО", "Номер", "Статус", "Время изм.", "Обновлено"])
    for item in call_data_db:
        status_changed_str = item.status_changed_at.strftime('%Y-%m-%d %H:%M') if item.status_changed_at else ''
        last_updated_str = item.last_updated_at.strftime('%Y-%m-%d %H:%M') if item.last_updated_at else ''
        writer.writerow([
            item.user.fio if item.user else 'N/A',  # item.user должен быть загружен
            item.phone_number,
            item.status.value if item.status else '',
            status_changed_str,
            last_updated_str
        ])
    output.seek(0)
    return output.getvalue()


@admin_resource_router.post("/admin/generate_resource_report")
async def generate_resource_report_action(
        payload: UserIdsRequest,
        db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Администратор не привязан к команде.")

    if not payload.user_ids: raise HTTPException(status.HTTP_400_BAD_REQUEST, "Не выбраны пользователи")

    # Проверяем, что все user_ids принадлежат команде администратора
    count_stmt = select(sql_func.count(models.User.id)).filter(models.User.id.in_(payload.user_ids),
                                                               models.User.team_id == team_id)
    user_count_in_team = (await db.execute(count_stmt)).scalar_one()
    if user_count_in_team != len(set(payload.user_ids)):  # set() для удаления дубликатов из payload
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Некоторые выбранные пользователи не принадлежат вашей команде.")

    call_data_stmt = select(models.CallResourceNumber).join(
        models.User, models.CallResourceNumber.user_id == models.User.id
    ).options(selectinload(models.CallResourceNumber.user)  # Явная загрузка user
              ).filter(
        models.CallResourceNumber.user_id.in_(payload.user_ids)
        # Фильтр по User.team_id уже не нужен, т.к. проверили выше
    ).order_by(models.User.fio, models.CallResourceNumber.phone_number)

    call_data_db = (await db.execute(call_data_stmt)).scalars().all()
    if not call_data_db: raise HTTPException(status.HTTP_404_NOT_FOUND, "Данные по выбранным пользователям не найдены")

    try:
        from fastapi.concurrency import run_in_threadpool
        csv_data_str = await run_in_threadpool(_generate_resource_report_csv_sync, call_data_db)
    except Exception as e_csv:
        logger.error(f"Error generating CSV resource report by admin {admin_fio_for_log}: {e_csv}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"Ошибка генерации CSV: {str(e_csv)}")

    # get_current_admin должен загружать current_admin.team
    admin_team_obj = current_admin.team
    if not admin_team_obj: admin_team_obj = await db.get(models.Command, team_id)  # Загружаем, если не было
    team_name_for_file = admin_team_obj.name if admin_team_obj else f"Team_{team_id}"

    filename = f"Отчет_Ресурс_{team_name_for_file}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M')}.csv"
    quoted_filename = urllib.parse.quote(filename)
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quoted_filename}"}
    return Response(content=csv_data_str.encode('utf-8'), headers=headers, media_type="text/csv; charset=utf-8")


@admin_resource_router.post("/admin/delete_resource_data", response_model=SimpleSuccessResponse)
async def delete_resource_data_action(
        payload: UserIdsRequest,
        db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Администратор не привязан к команде.")

    if not payload.user_ids: raise HTTPException(status.HTTP_400_BAD_REQUEST, "Не выбраны пользователи")

    # Проверка, что все user_ids принадлежат команде администратора
    count_stmt = select(sql_func.count(models.User.id)).filter(models.User.id.in_(payload.user_ids),
                                                               models.User.team_id == team_id)
    user_count_in_team = (await db.execute(count_stmt)).scalar_one()
    if user_count_in_team != len(set(payload.user_ids)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Не все выбранные пользователи принадлежат вашей команде.")

    try:
        stmt_to_delete = delete(models.CallResourceNumber).where(
            models.CallResourceNumber.user_id.in_(payload.user_ids))
        result = await db.execute(stmt_to_delete)
        await db.commit()
        deleted_count = result.rowcount
        return {"success": True, "message": f"Удалено {deleted_count} записей ресурсов для выбранных пользователей."}
    except Exception as e:
        await db.rollback()
        logger.error(f"DB error deleting resource data by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"Ошибка БД: {str(e)}")

# --- END OF FILE admin_resource.py ---