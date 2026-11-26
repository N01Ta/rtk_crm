from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, Query)
import os
import sys
import traceback
import io
import csv
import pandas as pd
import urllib.parse
from typing import List, Dict, Any, Optional, Union
from datetime import datetime, date, timezone
import asyncio
import pytz
import enum
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import func as sql_func, desc, asc, or_, and_, case, update, delete, select

from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator, EmailStr, ValidationError

import logging

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from secur import (templates, get_db, get_current_admin)
import models

admin_interviews_router = APIRouter()
logger = logging.getLogger(__name__)


# --- Pydantic Models ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True
    message: Optional[str] = None


class RecruiterBase(BaseModel):
    fio: str = Field(..., min_length=1)


class RecruiterCreate(RecruiterBase): pass


class RecruiterUpdate(RecruiterBase): pass


class RecruiterResponse(RecruiterBase):
    id: int
    team_id: int
    model_config = {"from_attributes": True}


class RecruiterDeleteCheckResponse(BaseModel):
    has_interviews: bool
    recruiter_id: int
    recruiter_name: str


class RecruiterDeleteStrategyRequest(BaseModel):
    strategy: str = Field(..., pattern="^(delete_interviews|reassign)$")
    new_recruiter_id: Optional[int] = Field(None, ge=1)


class InterviewBase(BaseModel):  # Обновлено в соответствии с новыми полями Interview
    agent_fio: str = Field(..., min_length=1)
    kt: Optional[str] = None
    telegram: Optional[str] = None
    age: Optional[int] = Field(None, ge=16)  # Сделал nullable, т.к. в модели оно nullable
    employment_type: Optional[models.EmploymentTypeEnum] = None
    schedule_type: Optional[models.ScheduleTypeEnum] = None
    expected_salary_min: Optional[int] = Field(None, ge=0, comment="ЗП min в копейках")
    expected_salary_max: Optional[int] = Field(None, ge=0, comment="ЗП max в копейках")
    sales_experience_years: Optional[float] = Field(None, ge=0)  # Сделал nullable
    comment: Optional[str] = None

    result: Optional[models.InterviewResultEnum] = None  # Результат собеседования
    status: Optional[models.InterviewStatusEnum] = None  # Статус (жизненного цикла)

    online_university_date: Optional[date] = None  # Дата ОУ
    training_date_1: Optional[date] = None  # Дата 1 обучения
    training_date_2: Optional[date] = None  # Дата 2 обучения

    docs_status: Optional[models.InterviewDocsStatusEnum] = None  # Трудоустройство / Статус документов

    first_day_date: Optional[date] = None
    first_application_date: Optional[date] = None

    recruiter_id: Optional[int] = Field(None, ge=1)
    supervisor_id: Optional[int] = Field(None, ge=1)  # Сделал nullable, но в JS обязательно
    expert_id: Optional[int] = Field(None, ge=1)  # Сделал nullable, но в JS обязательно
    mentor_admin_id: Optional[int] = Field(None, ge=1)

    model_config = {"use_enum_values": True, "from_attributes": True}


class InterviewCreate(InterviewBase):
    interview_date: Optional[datetime] = None
    # По умолчанию status и result будут None, если не переданы
    status: Optional[models.InterviewStatusEnum] = None  # По умолчанию None, будет ставиться по логике или вручную
    # interviewer_admin_id будет установлен автоматически из current_admin


class InterviewUpdate(BaseModel):  # Обновлено в соответствии с новыми полями Interview
    agent_fio: Optional[str] = Field(None, min_length=1)
    interview_date: Optional[datetime] = None
    kt: Optional[str] = None
    telegram: Optional[str] = None
    age: Optional[int] = Field(None, ge=16)
    employment_type: Optional[models.EmploymentTypeEnum] = None
    schedule_type: Optional[models.ScheduleTypeEnum] = None
    expected_salary_min: Optional[int] = Field(None, ge=0)
    expected_salary_max: Optional[int] = Field(None, ge=0)
    sales_experience_years: Optional[float] = Field(None, ge=0)
    comment: Optional[str] = None

    result: Optional[models.InterviewResultEnum] = None
    status: Optional[models.InterviewStatusEnum] = None

    online_university_date: Optional[date] = None
    training_date_1: Optional[date] = None
    training_date_2: Optional[date] = None

    docs_status: Optional[models.InterviewDocsStatusEnum] = None

    first_day_date: Optional[date] = None
    first_application_date: Optional[date] = None

    recruiter_id: Optional[int] = Field(None, ge=1)
    supervisor_id: Optional[int] = Field(None, ge=1)
    expert_id: Optional[int] = Field(None, ge=1)
    mentor_admin_id: Optional[int] = Field(None, ge=1)
    interviewer_admin_id: Optional[int] = Field(None, ge=1)

    model_config = {"use_enum_values": True}

    @field_validator('interview_date', mode='before')
    @classmethod
    def ensure_timezone_awareness(cls, v: Any) -> Any:
        if isinstance(v, str):
            try:
                v_dt = datetime.fromisoformat(v.replace('Z', '+00:00'))
                if v_dt.tzinfo is None: return v_dt.replace(tzinfo=timezone.utc)
                return v_dt.astimezone(timezone.utc)
            except ValueError:
                raise ValueError("Invalid datetime format for interview_date")
        if isinstance(v, datetime) and v.tzinfo is None: return v.replace(tzinfo=timezone.utc)
        if isinstance(v, datetime): return v.astimezone(timezone.utc)
        return v


class SimpleAdminResponse(BaseModel): id: int; fio: str; model_config = {"from_attributes": True}


class SimpleRecruiterResponse(BaseModel): id: int; fio: str; model_config = {"from_attributes": True}


class SimpleSupervisorResponse(BaseModel): id: int; fio: str; model_config = {"from_attributes": True}


class SimpleExpertResponse(BaseModel): id: int; fio: str; model_config = {"from_attributes": True}


class InterviewResponse(InterviewBase):  # Обновлено
    id: int
    team_id: int
    interview_date: Optional[
        datetime]  # В базе данных это поле not nullable, но для Pydantic может быть Optional, если создается до interview_date

    # Поля, добавленные согласно ТЗ, уже есть в InterviewBase
    expected_salary_min: Optional[int] = None
    expected_salary_max: Optional[int] = None
    result: Optional[models.InterviewResultEnum] = None
    status: Optional[models.InterviewStatusEnum] = None  # Новый enum
    online_university_date: Optional[date] = None
    training_date_1: Optional[date] = None
    training_date_2: Optional[date] = None
    docs_status: Optional[models.InterviewDocsStatusEnum] = None  # Используется для "Трудоустройство"

    interviewer_admin_id: Optional[int] = None  # Кто проводил (ID)

    created_at: datetime
    updated_at: datetime

    recruiter: Optional[SimpleRecruiterResponse] = None
    supervisor: Optional[SimpleSupervisorResponse] = None
    expert: Optional[SimpleExpertResponse] = None
    interviewer_admin: Optional[SimpleAdminResponse] = None  # Кто проводил (объект)
    mentor_admin: Optional[SimpleAdminResponse] = None

    model_config = {"from_attributes": True, "use_enum_values": True}


class DropdownItem(BaseModel): id: int; name: str


class InterviewDropdownsResponse(BaseModel):
    recruiters: List[DropdownItem] = []
    supervisors: List[DropdownItem] = []
    experts: List[DropdownItem] = []
    admins: List[DropdownItem] = []


class InterviewReportRequest(BaseModel):
    selected_fields: List[str] = Field(..., min_length=1)


_report_fields_map_cache: Dict[str, str] = {}


def get_report_fields_map() -> Dict[str, str]:
    global _report_fields_map_cache
    if not _report_fields_map_cache:
        _report_fields_map_cache = {
            "interview_date": "Дата",
            "recruiter.fio": "Рекрутер",
            "agent_fio": "ФИО",
            "kt": "КТ",
            "telegram": "Телеграмм",
            "age": "Возраст",
            "employment_type": "Вид занятости",  # Частичная/Полная
            "schedule_type": "График",
            "expected_salary_min": "ЗП min",
            "expected_salary_max": "ЗП max",
            "sales_experience_years": "Опыт (лет)",
            "comment": "Комментарий",
            "interviewer_admin.fio": "Кто проводил",
            "result": "Результат собеседования",  # Согласен/Подумает/Отказ кандидата/Отказ работодателя
            "status": "Статус",  # Проходит обучение/Обучение приостановлено/Работает...
            "online_university_date": "Дата ОУ",
            "training_date_1": "Дата 1 обучения",
            "training_date_2": "Дата 2 обучения",
            "first_day_date": "Дата 1 дня",
            "first_application_date": "Дата 1 заявки",
            "docs_status": "Трудоустройство",
            # В процессе сбора/Проблемы с документами/Собраны и отправлены/Договор подписан
            "mentor_admin.fio": "Наставник",
            "supervisor.fio": "Супервайзер",  # Было СВ
            "expert.fio": "Эксперт",
            "created_at": "Создано",
            "updated_at": "Обновлено"
        }
    return _report_fields_map_cache


async def _fetch_interview_dropdown_data(db: AsyncSession, current_admin: models.Admin) -> InterviewDropdownsResponse:
    team_id = current_admin.team_id
    if not team_id:
        logger.warning(f"Admin {current_admin.fio} has no team_id for dropdowns.")
        return InterviewDropdownsResponse()
    try:
        recruiters_stmt = select(models.Recruiter.id, models.Recruiter.fio.label("name")).filter(
            models.Recruiter.team_id == team_id).order_by(models.Recruiter.fio)
        supervisors_stmt = select(models.Supervisor.id, models.Supervisor.fio.label("name")).filter(
            models.Supervisor.team_id == team_id).order_by(models.Supervisor.fio)
        admins_stmt = select(models.Admin.id, models.Admin.fio.label("name")).filter(
            models.Admin.team_id == team_id).order_by(models.Admin.fio)
        experts_stmt = select(models.Expert.id, models.Expert.fio.label("name")) \
            .join(models.expert_team_assignment, models.Expert.id == models.expert_team_assignment.c.expert_id) \
            .filter(models.expert_team_assignment.c.team_id == team_id).order_by(models.Expert.fio).distinct()

        results = await asyncio.gather(
            db.execute(recruiters_stmt), db.execute(supervisors_stmt),
            db.execute(admins_stmt), db.execute(experts_stmt)
        )
        r_res, s_res, a_res, e_res = results[0], results[1], results[2], results[3]

        return InterviewDropdownsResponse(
            recruiters=[DropdownItem(id=r.id, name=r.name) for r in r_res.mappings().all()],
            supervisors=[DropdownItem(id=s.id, name=s.name) for s in s_res.mappings().all()],
            experts=[DropdownItem(id=e.id, name=e.name) for e in e_res.mappings().all()],
            admins=[DropdownItem(id=a.id, name=a.name) for a in a_res.mappings().all()],
        )
    except Exception as e:
        logger.error(f"Error in _fetch_dropdown_data for team {team_id} (admin: {current_admin.fio}): {e}",
                     exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка загрузки данных для списков.")


@admin_interviews_router.get("/admin/interviews_panel", response_class=HTMLResponse)
async def interviews_panel_page(
        request: Request, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): return admin_dependency
    current_admin: models.Admin = admin_dependency

    try:
        team_id = current_admin.team_id
        if not team_id:
            raise HTTPException(status_code=400, detail="Администратор не привязан к команде.")

        interviews_stmt = select(models.Interview).options(
            selectinload(models.Interview.recruiter), selectinload(models.Interview.supervisor),
            selectinload(models.Interview.expert), selectinload(models.Interview.interviewer_admin),
            selectinload(models.Interview.mentor_admin)
        ).filter(models.Interview.team_id == team_id).order_by(desc(models.Interview.interview_date))
        interviews_db = (await db.execute(interviews_stmt)).scalars().all()

        recruiters_stmt = select(models.Recruiter).filter(models.Recruiter.team_id == team_id).order_by(
            models.Recruiter.fio)
        recruiters_db = (await db.execute(recruiters_stmt)).scalars().all()

        interviews_response = [InterviewResponse.model_validate(i) for i in interviews_db]
        recruiters_response = [RecruiterResponse.model_validate(r) for r in recruiters_db]

        dropdown_data = await _fetch_interview_dropdown_data(db=db, current_admin=current_admin)
        report_fields = get_report_fields_map()

        context = {
            "request": request,
            "current_admin": current_admin,
            "interviews_data": jsonable_encoder(interviews_response),
            "recruiters_data": jsonable_encoder(recruiters_response),
            "dropdowns": dropdown_data.model_dump(),
            "employment_types": [e.value for e in models.EmploymentTypeEnum],  # Вид занятости
            "schedule_types": [e.value for e in models.ScheduleTypeEnum],  # График
            "interview_statuses": [e.value for e in models.InterviewStatusEnum],  # Статус (жизненного цикла)
            "interview_results": [e.value for e in models.InterviewResultEnum],  # Результат собеседования
            "docs_statuses": [e.value for e in models.InterviewDocsStatusEnum],  # Трудоустройство
            "report_fields": report_fields,
        }
        return templates.TemplateResponse("admin_interviews_panel.html", context)
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error loading interviews panel for admin {current_admin.fio}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка загрузки панели собеседований.")


@admin_interviews_router.get("/admin/api/interview_dropdowns", response_model=InterviewDropdownsResponse)
async def get_interview_dropdown_data_api(
        db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен.")
    current_admin: models.Admin = admin_dependency
    return await _fetch_interview_dropdown_data(db=db, current_admin=current_admin)


@admin_interviews_router.post("/admin/recruiters", response_model=RecruiterResponse,
                              status_code=status.HTTP_201_CREATED)
async def add_recruiter(
        recruiter_data: RecruiterCreate, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    if not current_admin.team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                                      detail="Администратор не привязан к команде.")

    existing_stmt = select(models.Recruiter.id).filter_by(fio=recruiter_data.fio, team_id=current_admin.team_id)
    if (await db.execute(existing_stmt)).scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Рекрутер с таким ФИО уже существует в этой команде.")

    new_recruiter_db = models.Recruiter(fio=recruiter_data.fio, team_id=current_admin.team_id)
    try:
        db.add(new_recruiter_db);
        await db.commit();
        await db.refresh(new_recruiter_db)
        return RecruiterResponse.model_validate(new_recruiter_db)
    except Exception as e:
        await db.rollback();
        logger.error(f"Err creating recruiter '{recruiter_data.fio}' by admin {current_admin.fio}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка БД (создание рекрутера).")


@admin_interviews_router.delete("/admin/recruiters/{recruiter_id}",
                                response_model=Union[RecruiterDeleteCheckResponse, SimpleSuccessResponse])
async def check_or_delete_recruiter(
        recruiter_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency

    recruiter_db = await db.get(models.Recruiter, recruiter_id)
    if not recruiter_db: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Рекрутер не найден.")
    if recruiter_db.team_id != current_admin.team_id: raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                          detail="Нет прав на удаление этого рекрутера.")

    has_interviews = (await db.execute(
        select(select(models.Interview.id).filter_by(recruiter_id=recruiter_id).exists()))).scalar_one()
    if has_interviews:
        return RecruiterDeleteCheckResponse(has_interviews=True, recruiter_id=recruiter_db.id,
                                            recruiter_name=recruiter_db.fio)
    else:
        try:
            await db.delete(recruiter_db);
            await db.commit()
            return Response(status_code=status.HTTP_204_NO_CONTENT)  # Успешное удаление без зависимостей
        except Exception as e:
            await db.rollback();
            logger.error(f"Err deleting recruiter {recruiter_id} by admin {current_admin.fio}: {e}", exc_info=True)
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                                detail="Ошибка БД (удаление рекрутера).")


@admin_interviews_router.post("/admin/recruiters/{recruiter_id}/delete_strategy", response_model=SimpleSuccessResponse)
async def execute_recruiter_delete_strategy(
        recruiter_id: int, payload: RecruiterDeleteStrategyRequest, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency

    recruiter_to_delete = await db.get(models.Recruiter, recruiter_id)
    if not recruiter_to_delete: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                                    detail="Удаляемый рекрутер не найден.")
    if recruiter_to_delete.team_id != current_admin.team_id: raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                                 detail="Нет прав на управление.")
    try:
        message_response = ""
        if payload.strategy == "delete_interviews":
            res = await db.execute(delete(models.Interview).where(models.Interview.recruiter_id == recruiter_id))
            logger.info(f"Admin {current_admin.fio} deleted {res.rowcount} interviews for recruiter {recruiter_id}.")
            await db.delete(recruiter_to_delete)
            message_response = "Рекрутер и связанные собеседования удалены."
        elif payload.strategy == "reassign":
            if not payload.new_recruiter_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                                                 detail="Не указан ID нового рекрутера.")
            if payload.new_recruiter_id == recruiter_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                                                             detail="Нельзя переназначить на себя.")
            new_rec = await db.get(models.Recruiter, payload.new_recruiter_id)
            if not new_rec or new_rec.team_id != current_admin.team_id: raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Новый рекрутер не найден/не в команде.")
            res = await db.execute(update(models.Interview).where(models.Interview.recruiter_id == recruiter_id).values(
                recruiter_id=payload.new_recruiter_id))
            logger.info(
                f"Admin {current_admin.fio} reassigned {res.rowcount} interviews from rec {recruiter_id} to {new_rec.id}.")
            await db.delete(recruiter_to_delete)
            message_response = f"Собеседования переназначены на '{new_rec.fio}', старый рекрутер удален."
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неверная стратегия.")

        await db.commit()
        return SimpleSuccessResponse(success=True, message=message_response)
    except HTTPException as he:
        await db.rollback();
        raise he
    except Exception as e:
        await db.rollback();
        logger.error(f"Err exec delete strategy for rec {recruiter_id} by admin {current_admin.fio}: {e}",
                     exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка БД (стратегия удаления).")


@admin_interviews_router.post("/admin/interviews", response_model=InterviewResponse,
                              status_code=status.HTTP_201_CREATED)
async def create_interview(
        interview_data: InterviewCreate, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                        detail="Администратор не привязан к команде.")

    async def validate_fk(model_class, fk_id, entity_name: str):
        if fk_id is None: return
        entity = await db.get(model_class, fk_id)
        # Для эксперта проверка на команду другая
        if model_class == models.Expert:
            if fk_id:
                res = await db.execute(select(models.Expert.id).join(models.expert_team_assignment).filter(
                    models.Expert.id == fk_id, models.expert_team_assignment.c.team_id == team_id))
                if not res.scalar_one_or_none():
                    raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                        detail=f"{entity_name} с ID {fk_id} не найден или не назначен вашей команде.")
        elif not entity or (hasattr(entity, 'team_id') and entity.team_id != team_id):  # type: ignore
            # Added type: ignore because hasattr(entity, 'team_id') might be true for models without team_id directly (e.g. Admin where team_id is present)
            # This logic is okay as it first checks if entity exists.
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                detail=f"{entity_name} с ID {fk_id} не найден или не принадлежит вашей команде.")

    await validate_fk(models.Recruiter, interview_data.recruiter_id, "Рекрутер")
    await validate_fk(models.Supervisor, interview_data.supervisor_id, "Супервайзер")
    await validate_fk(models.Admin, interview_data.mentor_admin_id, "Наставник (админ)")
    await validate_fk(models.Expert, interview_data.expert_id, "Эксперт")

    # Установка interviewer_admin_id и team_id
    new_data = interview_data.model_dump(exclude_none=True)
    new_data['team_id'] = team_id
    new_data['interviewer_admin_id'] = current_admin.id  # Кто проводил = текущий админ

    current_time_utc = datetime.now(timezone.utc)
    if new_data.get('interview_date') is None:
        new_data['interview_date'] = current_time_utc
    elif isinstance(new_data['interview_date'], datetime):
        new_data['interview_date'] = new_data['interview_date'].astimezone(timezone.utc)

    new_data['created_at'] = current_time_utc
    new_data['updated_at'] = current_time_utc

    # Убедимся, что status не устанавливается в None по умолчанию, если не передан
    if 'status' not in new_data or new_data['status'] is None:
        # Здесь можно установить дефолтный статус, если нужно, например, TRAINING_IN_PROGRESS
        # или оставить None, чтобы заполнялось вручную.
        # new_data['status'] = models.InterviewStatusEnum.TRAINING_IN_PROGRESS
        pass  # Оставляем None, если не передано

    new_db_item = models.Interview(**new_data)
    try:
        db.add(new_db_item);
        await db.commit();
        await db.refresh(new_db_item)
        # Явно загружаем связанные объекты для корректного ответа
        await db.refresh(new_db_item,
                         attribute_names=['recruiter', 'supervisor', 'expert', 'interviewer_admin', 'mentor_admin'])
        return InterviewResponse.model_validate(new_db_item)
    except Exception as e:
        await db.rollback();
        logger.error(f"Err creating interview by admin {current_admin.fio}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка БД (создание собеседования).")


@admin_interviews_router.put("/admin/interviews/{interview_id}", response_model=InterviewResponse)
async def update_interview(
        interview_id: int, interview_data: InterviewUpdate, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    team_id = current_admin.team_id

    db_item = await db.get(models.Interview, interview_id, options=[
        selectinload(models.Interview.recruiter),
        selectinload(models.Interview.supervisor),
        selectinload(models.Interview.expert),
        selectinload(models.Interview.interviewer_admin),
        selectinload(models.Interview.mentor_admin)
    ])
    if not db_item: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Собеседование не найдено.")
    if db_item.team_id != team_id: raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                       detail="Нет прав на редактирование.")

    payload = interview_data.model_dump(exclude_unset=True)
    if not payload: return InterviewResponse.model_validate(db_item)

    async def validate_fk_upd(model_class, fk_id_in_payload, key_from_payload, name):
        if fk_id_in_payload is None and key_from_payload in payload: return  # Allow unsetting FK to NULL
        if fk_id_in_payload is not None:  # Only validate if a new FK ID is provided
            if model_class == models.Expert:
                res = await db.execute(select(models.Expert.id).join(models.expert_team_assignment).filter(
                    models.Expert.id == fk_id_in_payload, models.expert_team_assignment.c.team_id == team_id))
                if not res.scalar_one_or_none():
                    raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                        detail=f"Новый {name} {fk_id_in_payload} не найден/не назначен.")
            else:
                entity = await db.get(model_class, fk_id_in_payload)
                if not entity or (hasattr(entity, 'team_id') and entity.team_id != team_id):  # type: ignore
                    raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                        detail=f"Новый {name} {fk_id_in_payload} не найден/не в команде.")

    for key, value in payload.items():
        if key == 'recruiter_id':
            await validate_fk_upd(models.Recruiter, value, key, "рекрутер")
        elif key == 'supervisor_id':
            await validate_fk_upd(models.Supervisor, value, key, "супервайзер")
        elif key == 'mentor_admin_id':
            await validate_fk_upd(models.Admin, value, key, "наставник")
        elif key == 'interviewer_admin_id':
            await validate_fk_upd(models.Admin, value, key, "проводящий")
        elif key == 'expert_id':
            await validate_fk_upd(models.Expert, value, key, "эксперт")

        if hasattr(db_item, key):
            current_value = getattr(db_item, key)
            new_value = value
            if isinstance(new_value, datetime) and new_value.tzinfo is None:
                new_value = new_value.replace(tzinfo=timezone.utc)
            elif isinstance(new_value, datetime):
                new_value = new_value.astimezone(timezone.utc)

            if isinstance(current_value, datetime) and current_value.tzinfo is None:
                current_value = current_value.replace(tzinfo=timezone.utc)
            elif isinstance(current_value, datetime):
                current_value = current_value.astimezone(timezone.utc)

            # Compare after ensuring timezone awareness for datetimes
            if current_value != new_value:
                setattr(db_item, key, new_value)

    db_item.updated_at = datetime.now(timezone.utc)
    try:
        await db.commit();
        await db.refresh(db_item)
        # Refresh related objects again after commit as their state might have changed or need eager loading for response
        await db.refresh(db_item,
                         attribute_names=['recruiter', 'supervisor', 'expert', 'interviewer_admin', 'mentor_admin'])
        return InterviewResponse.model_validate(db_item)
    except Exception as e:
        await db.rollback();
        logger.error(f"Err updating interview {interview_id} by admin {current_admin.fio}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка БД (обновление собеседования).")


@admin_interviews_router.delete("/admin/interviews/{interview_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_interview(
        interview_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency

    db_item = await db.get(models.Interview, interview_id)
    if not db_item: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Собеседование не найдено.")
    if db_item.team_id != current_admin.team_id: raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                     detail="Нет прав на удаление.")
    try:
        await db.delete(db_item);
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback();
        logger.error(f"Err deleting interview {interview_id} by admin {current_admin.fio}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка БД (удаление собеседования).")


def _generate_excel_report_sync(interviews_db: List[models.Interview], team_name_for_file: str) -> io.BytesIO:
    data_for_df = []
    report_map = get_report_fields_map()  # Получаем маппинг один раз

    for i in interviews_db:
        row = {}
        # Проходим по ключам из report_map, чтобы гарантировать порядок и наличие всех колонок
        for field_key, human_name in report_map.items():
            value = None
            if '.' in field_key:  # Обработка вложенных полей
                parts = field_key.split('.')
                obj = i
                try:
                    for part_idx, part in enumerate(parts):
                        if obj is None: break # Stop if any part of the chain is None
                        obj = getattr(obj, part)
                    value = obj
                except AttributeError: # This might occur if an intermediate object exists but lacks the attribute
                    value = None
            elif hasattr(i, field_key):
                value = getattr(i, field_key)

            # Форматирование
            if isinstance(value, datetime):
                row[human_name] = value.astimezone(pytz.timezone('Europe/Moscow')).strftime(
                    '%Y-%m-%d %H:%M') if value else None
            elif isinstance(value, date):
                row[human_name] = value.strftime('%Y-%m-%d') if value else None
            elif isinstance(value, enum.Enum):
                row[human_name] = value.value if value else None
            elif field_key in ["expected_salary_min", "expected_salary_max"] and value is not None:
                 row[human_name] = value / 100 # Convert kopecks to rubles for report
            else:
                row[human_name] = value
        data_for_df.append(row)

    df = pd.DataFrame(data_for_df)
    # Устанавливаем порядок колонок как в report_map keys, mapped to human names
    ordered_human_names = [report_map[key] for key in report_map.keys() if report_map[key] in df.columns]
    if ordered_human_names: # Проверяем, что список не пуст, чтобы избежать ошибки с пустым списком колонок
        df = df[ordered_human_names]
    else: # Если список колонок пуст (например, report_map пуст или не совпадает с данными), создаем пустой DataFrame
        df = pd.DataFrame()


    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Собеседования')
    output.seek(0)
    return output


@admin_interviews_router.get("/admin/interviews/download/excel")
async def download_interviews_excel(
        db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                        detail="Администратор не привязан к команде.")

    team_obj = current_admin.team
    if not team_obj: # Eager load team if not already loaded on current_admin
        admin_with_team = await db.get(models.Admin, current_admin.id, options=[selectinload(models.Admin.team)])
        if admin_with_team: team_obj = admin_with_team.team

    team_name_for_file = team_obj.name if team_obj else f"Team_{team_id}"


    try:
        stmt = select(models.Interview).options(
            selectinload(models.Interview.recruiter), selectinload(models.Interview.supervisor),
            selectinload(models.Interview.expert), selectinload(models.Interview.interviewer_admin),
            selectinload(models.Interview.mentor_admin)
        ).filter(models.Interview.team_id == team_id).order_by(desc(models.Interview.interview_date))

        interviews_db_result = await db.execute(stmt)
        interviews_db = interviews_db_result.scalars().all()

        if not interviews_db: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                                  detail="Нет собеседований для выгрузки.")

        from fastapi.concurrency import run_in_threadpool
        # ИЗМЕНЕНО: Вызываем синхронную функцию _generate_excel_report_sync
        excel_output_bytesio = await run_in_threadpool(_generate_excel_report_sync, interviews_db, team_name_for_file)

        timestamp = datetime.now(pytz.timezone('Europe/Moscow')).strftime("%Y%m%d_%H%M%S")
        filename_utf8 = f"Собеседования_{team_name_for_file}_{timestamp}.xlsx"
        headers = {'Content-Disposition': f"attachment; filename*=UTF-8''{urllib.parse.quote(filename_utf8)}"}
        return StreamingResponse(excel_output_bytesio, # excel_output_bytesio теперь это корректный BytesIO объект
                                 media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 headers=headers)
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Err generating Excel for team {team_id} (admin: {current_admin.fio}): {e}", exc_info=True)
        traceback.print_exc() # Добавлено для более детального вывода ошибки в консоль сервера
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка генерации Excel отчета.")


def _generate_csv_data_sync(results_db_interviews: List[models.Interview], header_row_for_csv: List[str],
                            selected_fields_keys_from_payload: List[str]) -> str:
    output = io.StringIO()
    output.write('\ufeff')  # BOM для Excel
    writer = csv.writer(output, delimiter=';', quotechar='"', quoting=csv.QUOTE_MINIMAL)
    writer.writerow(header_row_for_csv)  # Используем уже подготовленный header_row_for_csv

    for interview_obj in results_db_interviews:
        row_data = []
        for field_key in selected_fields_keys_from_payload:  # Используем selected_fields_keys для порядка
            value = None
            if '.' in field_key:
                parts = field_key.split('.')
                obj = interview_obj
                try:
                    for part_idx, part in enumerate(parts):
                        if obj is None: break
                        obj = getattr(obj, part)
                    value = obj
                except AttributeError:
                    value = None
            elif hasattr(interview_obj, field_key):
                value = getattr(interview_obj, field_key)

            # Форматирование
            if isinstance(value, datetime):
                formatted_value = value.astimezone(pytz.timezone('Europe/Moscow')).strftime(
                    '%Y-%m-%d %H:%M:%S') if value else ''
            elif isinstance(value, date):
                formatted_value = value.strftime('%Y-%m-%d') if value else ''
            elif isinstance(value, enum.Enum):
                formatted_value = value.value if value else ''
            elif field_key in ["expected_salary_min", "expected_salary_max"] and value is not None:
                formatted_value = str(value / 100)  # Convert kopecks to rubles for report
            else:
                formatted_value = str(value) if value is not None else ''
            row_data.append(formatted_value)
        writer.writerow(row_data)
    output.seek(0)
    return output.getvalue()


@admin_interviews_router.post("/admin/interviews/report/csv")
async def generate_interviews_report_csv(
        payload: InterviewReportRequest, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                        detail="Администратор не привязан к команде.")

    selected_fields_keys = payload.selected_fields
    report_fields_human_map = get_report_fields_map()

    # Формируем заголовки на основе выбранных полей и их порядка
    header_row_final = [report_fields_human_map.get(key, key) for key in selected_fields_keys if
                        key in report_fields_human_map]

    if not header_row_final:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Не выбрано ни одного допустимого поля для отчета.")

    stmt_interviews_full = select(models.Interview).options(
        selectinload(models.Interview.recruiter), selectinload(models.Interview.supervisor),
        selectinload(models.Interview.expert), selectinload(models.Interview.interviewer_admin),
        selectinload(models.Interview.mentor_admin)
    ).filter(models.Interview.team_id == team_id).order_by(desc(models.Interview.interview_date))

    try:
        results_db_interviews = (await db.execute(stmt_interviews_full)).scalars().all()
        if not results_db_interviews: raise HTTPException(status_code=404, detail="Нет собеседований для отчета.")

        from fastapi.concurrency import run_in_threadpool
        # Передаем selected_fields_keys для сохранения порядка
        csv_data_str = await run_in_threadpool(_generate_csv_data_sync, results_db_interviews, header_row_final,
                                               selected_fields_keys)

        team_obj = current_admin.team
        if not team_obj:  # Eager load team if not already loaded on current_admin
            admin_with_team = await db.get(models.Admin, current_admin.id, options=[selectinload(models.Admin.team)])
            if admin_with_team: team_obj = admin_with_team.team
        team_name_for_file = team_obj.name if team_obj else f"Team_{team_id}"
        timestamp = datetime.now(pytz.timezone('Europe/Moscow')).strftime("%Y%m%d_%H%M%S")
        filename_utf8 = f"Отчет_Собеседования_{team_name_for_file}_{timestamp}.csv"

        headers = {'Content-Disposition': f"attachment; filename*=UTF-8''{urllib.parse.quote(filename_utf8)}",
                   'Content-Type': 'text/csv; charset=utf-8'}  # Указываем charset
        return Response(content=csv_data_str.encode('utf-8'), headers=headers, media_type='text/csv; charset=utf-8')
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Err generating CSV for team {team_id} (admin: {current_admin.fio}): {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка генерации CSV отчета.")