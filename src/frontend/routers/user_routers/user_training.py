# --- START OF FILE user_training.py ---

from fastapi import (APIRouter, Depends, HTTPException, status, Query, Request)  # Убраны FastAPI, Body, Form, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field, \
    ConfigDict  # Убраны validator, Json, ValidationError, field_validator, root_validator
from sqlalchemy.ext.asyncio import AsyncSession  # Замена
from sqlalchemy import func as sql_func, exists, or_, and_, desc, asc, select  # Убраны delete, update
from sqlalchemy.orm import selectinload  # joinedload не используется
from typing import Dict, List, Optional, Any, Union
from datetime import datetime, date, timezone  # Добавлен timezone, timedelta не используется

import sys
import os

# import json # Не используется напрямую

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))
# sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__)))))))

from secur import (templates, get_db, get_current_user)  # SessionLocal, create_access_token и др. не нужны
import models

import logging

logger = logging.getLogger(__name__)

user_training_router = APIRouter()

class ProgramBase(BaseModel): # Базовая модель, если нужна для создания/обновления в будущем
    name: str
    description: Optional[str] = None
    category: models.ProgramCategoryEnum # Категория обязательна
    model_config = ConfigDict(use_enum_values=True)

class ProgramResponse(ProgramBase): # Модель для ответа
    id: int
    team_id: int # Добавим, если нужно в шаблоне или для отладки
    creator_id: Optional[int] = None # Может быть None
    is_active: bool
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    # category уже есть из ProgramBase
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)
# --- Pydantic Models ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True;
    message: Optional[str] = None


class UserProgramTaskDataBase(BaseModel):  # Базовая модель для общих полей
    id: int
    name: str
    order_number: int
    status: models.TrainingTaskStatusEnum  # Отправляем Enum объект
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)  # Для корректной сериализации в JSON


class UserProgramTaskData(UserProgramTaskDataBase):  # Для видимых задач
    description: Optional[str] = None


class UserProgramStatusInfo(UserProgramTaskDataBase):  # Для всех статусов (без description)
    pass


class UserTrainingDataResponse(BaseModel):
    visible_tasks: List[UserProgramTaskData] = Field(default_factory=list)
    all_task_statuses: List[UserProgramStatusInfo] = Field(default_factory=list)


class MarkTaskCompleteRequest(BaseModel):
    task_id: int = Field(..., ge=1)


# --- Асинхронная логика получения данных программы ---
async def get_user_training_program_data_logic_async(
        program_id: int, db: AsyncSession, current_user: models.User
) -> Dict[str, List[Dict[str, Any]]]:  # Возвращаем словари для jsonable_encoder

    # Проверка, назначен ли пользователь на программу
    assignment_stmt = select(models.user_program_assignment.c.user_id).filter_by(
        user_id=current_user.id, program_id=program_id
    )
    if not (await db.execute(assignment_stmt)).scalar_one_or_none():
        logger.warning(f"User {current_user.id} not assigned to program {program_id}")
        return {"visible_tasks": [], "all_task_statuses": []}

    # Получение всех активных задач программы
    tasks_stmt = select(models.TrainingTask).filter_by(
        program_id=program_id, is_active=True
    ).order_by(models.TrainingTask.order_number)
    all_program_tasks_db = (await db.execute(tasks_stmt)).scalars().all()

    if not all_program_tasks_db:
        logger.info(f"No active tasks found for program {program_id}")
        return {"visible_tasks": [], "all_task_statuses": []}

    task_ids_list = [t.id for t in all_program_tasks_db]

    # Получение статусов пользователя для этих задач
    statuses_stmt = select(models.UserTrainingTaskStatus).filter(
        models.UserTrainingTaskStatus.user_id == current_user.id,
        models.UserTrainingTaskStatus.task_id.in_(task_ids_list)
    )
    user_statuses_db = (await db.execute(statuses_stmt)).scalars().all()
    user_statuses_dict = {status.task_id: status for status in user_statuses_db}

    visible_tasks_data_list: List[Dict[str, Any]] = []
    all_tasks_status_data_list: List[Dict[str, Any]] = []
    previous_task_confirmed = True

    for task_db in all_program_tasks_db:
        user_status_record = user_statuses_dict.get(task_db.id)
        current_status_enum = user_status_record.status if user_status_record else models.TrainingTaskStatusEnum.PENDING

        # Преобразуем в словари для jsonable_encoder, т.к. Pydantic модели выше (UserProgramTaskData, UserProgramStatusInfo)
        # можно использовать для ответа API, но для передачи в шаблон и jsonable_encoder лучше словари.
        # Или можно использовать .model_dump() если бы это были Pydantic объекты.

        task_status_info_dict = {
            "id": task_db.id, "name": task_db.name,
            "order_number": task_db.order_number, "status": current_status_enum.value
        }
        all_tasks_status_data_list.append(task_status_info_dict)

        if previous_task_confirmed:
            visible_task_dict = {
                "id": task_db.id, "name": task_db.name, "description": task_db.description,
                "order_number": task_db.order_number, "status": current_status_enum.value
            }
            visible_tasks_data_list.append(visible_task_dict)

        if current_status_enum != models.TrainingTaskStatusEnum.CONFIRMED:
            previous_task_confirmed = False

    # Сортировка не нужна, если запрос к БД уже был с order_by
    # all_tasks_status_data_list.sort(key=lambda x: x.get("order_number", 0))
    # visible_tasks_data_list.sort(key=lambda x: x.get("order_number", 0))

    return {"visible_tasks": visible_tasks_data_list, "all_task_statuses": all_tasks_status_data_list}


# --- Training Program Routes ---
@user_training_router.get("/training", response_class=HTMLResponse)
async def user_training_page(
        request: Request, db: AsyncSession = Depends(get_db),
        user_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency, models.User):
        # get_current_user должен вернуть HTMLResponse (редирект), если не User
        return user_dependency if isinstance(user_dependency, HTMLResponse) else RedirectResponse(url="/",
                                                                                                  status_code=status.HTTP_303_SEE_OTHER)

    current_user: models.User = user_dependency
    admin_fio_for_log = current_user.fio  # Для логов

    # get_current_user должен загружать user.team если он нужен для отображения (здесь не нужен)

    assigned_programs_stmt = select(models.TrainingProgram) \
        .join(models.user_program_assignment, models.TrainingProgram.id == models.user_program_assignment.c.program_id) \
        .filter(models.user_program_assignment.c.user_id == current_user.id) \
        .filter(models.TrainingProgram.is_active == True) \
        .options(selectinload(
        models.TrainingProgram.team))  # Загружаем команду, если нужна (здесь не нужна для логики, но может для шаблона)

    assigned_programs_db = (await db.execute(assigned_programs_stmt)).scalars().all()
    # Сортируем в Python
    assigned_programs_db.sort(key=lambda p: (0, p.name) if p.name.lower() == 'адаптация' else (1, p.name))

    # Преобразуем в Pydantic для jsonable_encoder
    assigned_programs_resp = [ProgramResponse.model_validate(p) for p in assigned_programs_db]

    initial_program_id = assigned_programs_db[0].id if assigned_programs_db else None
    visible_tasks_data_list = []
    all_tasks_status_data_list = []

    if initial_program_id:
        try:
            program_data_dict = await get_user_training_program_data_logic_async(
                program_id=initial_program_id, db=db, current_user=current_user
            )
            visible_tasks_data_list = program_data_dict.get("visible_tasks", [])
            all_tasks_status_data_list = program_data_dict.get("all_task_statuses", [])
        except Exception as e:
            logger.error(
                f"Error fetching initial training data for program {initial_program_id} by user {admin_fio_for_log}: {e}",
                exc_info=True)

    context = {
        "request": request, "user_fio": admin_fio_for_log,
        "assigned_programs": jsonable_encoder(assigned_programs_resp),
        "current_program_id": initial_program_id,
        "visible_tasks": visible_tasks_data_list,  # Уже список словарей
        "all_task_statuses": all_tasks_status_data_list,  # Уже список словарей
    }
    return templates.TemplateResponse("user_training_page.html", context)


@user_training_router.get("/training/{program_id}/data", response_model=UserTrainingDataResponse)
async def get_user_training_program_data_api(
        program_id: int, db: AsyncSession = Depends(get_db),
        user_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency, models.User):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Требуется авторизация пользователя")
    current_user: models.User = user_dependency
    admin_fio_for_log = current_user.fio

    try:
        # get_user_training_program_data_logic_async возвращает Dict, а модель ожидает списки Pydantic объектов
        # Поэтому нужно будет преобразовать результат.
        data_dict = await get_user_training_program_data_logic_async(program_id, db, current_user)

        # Преобразуем словари в Pydantic модели для ответа
        validated_visible_tasks = [UserProgramTaskData(**task_dict) for task_dict in data_dict.get("visible_tasks", [])]
        validated_all_statuses = [UserProgramStatusInfo(**status_dict) for status_dict in
                                  data_dict.get("all_task_statuses", [])]

        return UserTrainingDataResponse(
            visible_tasks=validated_visible_tasks,
            all_task_statuses=validated_all_statuses
        )
    except Exception as e:
        logger.error(f"API Error fetching training data for program {program_id}, user {admin_fio_for_log}: {e}",
                     exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка получения данных обучения")


@user_training_router.post("/mark_training_task_complete", response_model=SimpleSuccessResponse)
async def mark_training_task_completed_action(
        payload: MarkTaskCompleteRequest, db: AsyncSession = Depends(get_db),
        user_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency, models.User): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                         "Требуется авторизация пользователя")
    current_user: models.User = user_dependency
    admin_fio_for_log = current_user.fio  # Для логов
    task_id_to_mark = payload.task_id

    # Проверка, что задача активна и назначена пользователю через программу
    task_check_stmt = select(models.TrainingTask.id) \
        .join(models.TrainingProgram, models.TrainingTask.program_id == models.TrainingProgram.id) \
        .join(models.user_program_assignment, models.TrainingProgram.id == models.user_program_assignment.c.program_id) \
        .filter(models.TrainingTask.id == task_id_to_mark,
                models.TrainingTask.is_active == True,
                models.user_program_assignment.c.user_id == current_user.id)

    if not (await db.execute(task_check_stmt)).scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="Задача не найдена, неактивна или не назначена вам")

    # Получаем или создаем запись о статусе
    status_record_stmt = select(models.UserTrainingTaskStatus).filter_by(user_id=current_user.id,
                                                                         task_id=task_id_to_mark)
    status_record_db_obj = (await db.execute(status_record_stmt)).scalar_one_or_none()

    current_utc_time = datetime.now(timezone.utc)

    if not status_record_db_obj:  # Если статус не найден, создаем новый
        status_record_db_obj = models.UserTrainingTaskStatus(
            user_id=current_user.id, task_id=task_id_to_mark,
            status=models.TrainingTaskStatusEnum.COMPLETED,
            completed_at=current_utc_time
        )
        db.add(status_record_db_obj)
        logger.info(
            f"Created missing status record for user {admin_fio_for_log}, task {task_id_to_mark}, set to COMPLETED.")
    elif status_record_db_obj.status == models.TrainingTaskStatusEnum.PENDING:
        status_record_db_obj.status = models.TrainingTaskStatusEnum.COMPLETED
        status_record_db_obj.completed_at = current_utc_time
    elif status_record_db_obj.status == models.TrainingTaskStatusEnum.COMPLETED:
        return SimpleSuccessResponse(success=True, message="Задача уже отмечена как выполненная.")
    elif status_record_db_obj.status == models.TrainingTaskStatusEnum.CONFIRMED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Задача уже подтверждена администратором")
    else:  # Неожиданный статус
        logger.error(
            f"User {admin_fio_for_log} task {task_id_to_mark} has unexpected status: {status_record_db_obj.status}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неизвестный текущий статус задачи")

    try:
        await db.commit()
        return SimpleSuccessResponse(success=True, message="Задача отмечена как выполненная. Ожидайте подтверждения.")
    except Exception as e:
        await db.rollback()
        logger.error(f"Error mark task complete user {admin_fio_for_log}, task {task_id_to_mark}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка сохранения статуса задачи")

# --- END OF FILE user_training.py ---