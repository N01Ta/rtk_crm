# --- START OF FILE admin_training.py ---

from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, UploadFile, File, Query)
import os
import sys
import traceback
from typing import List, Dict, Any, Optional, Union
from datetime import datetime, timezone, timedelta  # timedelta не используется, но оставим

from sqlalchemy.ext.asyncio import AsyncSession  # Замена
from sqlalchemy.orm import selectinload  # joinedload не используется
from sqlalchemy import func as sql_func, delete, update, desc, asc, or_, and_, extract, cast, String, JSON, select, \
    exists  # Добавлен select, exists

from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse  # StreamingResponse не используется
from pydantic import BaseModel, Field, field_validator, ConfigDict, ValidationError  # Убраны Json, root_validator

# --- Docx Conversion ---
from docx_parser_converter.docx_to_html.docx_to_html_converter import DocxToHtmlConverter

# from docx_parser_converter.docx_parsers.utils import read_binary_from_file_path # Не используется

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import logging
from datetime import timezone  # Уже импортировано выше

from secur import (templates, get_db, get_current_admin)  # SessionLocal убран
import models

admin_training_router = APIRouter()
logger = logging.getLogger(__name__)


# --- Pydantic Models ---
class ProgramBase(BaseModel):
    name: str = Field(..., min_length=1)
    description: Optional[str] = None
    category: models.ProgramCategoryEnum = models.ProgramCategoryEnum.INTERN
    model_config = ConfigDict(use_enum_values=True)  # Для корректной работы с Enum при запросе


class ProgramResponse(ProgramBase):
    id: int;
    team_id: int;
    creator_id: Optional[int] = None  # creator_id может быть None
    is_active: bool;
    created_at: Optional[datetime] = None;
    updated_at: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


class ProgramCreate(ProgramBase): pass


class ProgramUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1)
    description: Optional[str] = None
    category: Optional[models.ProgramCategoryEnum] = None
    model_config = ConfigDict(use_enum_values=True)


class TaskBase(BaseModel):
    name: str = Field(..., min_length=1)
    order_number: int = Field(..., ge=1)  # Порядок должен быть положительным
    description: Optional[str] = None


class TaskCreate(TaskBase):
    program_id: int = Field(..., ge=1)


class TaskUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1)
    order_number: Optional[int] = Field(None, ge=1)
    description: Optional[str] = None
    is_active: Optional[bool] = None


class TaskResponse(TaskBase):
    id: int;
    program_id: int;
    is_active: bool
    creator_id: Optional[int] = None  # creator_id может быть None
    model_config = ConfigDict(from_attributes=True)


class UserStatus(BaseModel):
    user_id: int;
    user_fio: str
    status: models.TrainingTaskStatusEnum  # Отправляем Enum объект
    model_config = ConfigDict(use_enum_values=True)  # Для корректной сериализации Enum в JSON


class UserStatusesResponse(BaseModel):
    success: bool = True;
    statuses: List[UserStatus]


class TaskConfirmRequest(BaseModel):
    user_id: int = Field(..., ge=1);
    task_id: int = Field(..., ge=1)


class HTMLContentResponse(BaseModel):
    success: bool = True;
    html_content: str;
    message: Optional[str] = None


class UserInfoForAssignment(BaseModel):
    id: int;
    fio: str;
    is_intern: bool
    model_config = ConfigDict(from_attributes=True)


class AssignmentDataResponse(BaseModel):
    program_category: models.ProgramCategoryEnum
    assigned_user_ids: List[int]
    team_users: List[UserInfoForAssignment]
    model_config = ConfigDict(use_enum_values=True)


class AssignmentUpdateRequest(BaseModel):
    user_ids: List[int] = Field(default_factory=list)  # Пустой список по умолчанию


# --- Initial Page Load ---
@admin_training_router.get("/admin/training_panel", response_class=HTMLResponse)
async def training_panel_page(
        request: Request, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): return admin_dependency
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio  # Для логов
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST, "Администратор не привязан к команде.")

    try:
        programs_stmt = select(models.TrainingProgram).filter(models.TrainingProgram.team_id == team_id).order_by(
            models.TrainingProgram.name)
        all_programs_db = (await db.execute(programs_stmt)).scalars().all()
        all_programs_db.sort(key=lambda p: (
            0, p.category.value != models.ProgramCategoryEnum.INTERN.value,
            p.name) if p.name.lower() == 'адаптация' else (
            1, p.category.value != models.ProgramCategoryEnum.INTERN.value, p.name))

        team_users_stmt = select(models.User.id, models.User.fio, models.User.is_intern).filter(
            models.User.team_id == team_id).order_by(models.User.fio)
        team_users_data = [{"id": uid, "fio": ufio, "is_intern": isint} for uid, ufio, isint in
                           (await db.execute(team_users_stmt)).mappings().all()]

        initial_program = next((p for p in all_programs_db if
                                p.category == models.ProgramCategoryEnum.INTERN and p.name.lower() == 'адаптация'),
                               None)
        if not initial_program: initial_program = next(
            (p for p in all_programs_db if p.category == models.ProgramCategoryEnum.INTERN), None)
        if not initial_program and all_programs_db: initial_program = all_programs_db[0]

        initial_program_id = initial_program.id if initial_program else None
        initial_tasks_db = []
        if initial_program_id:
            tasks_stmt = select(models.TrainingTask).filter(
                models.TrainingTask.program_id == initial_program_id).order_by(models.TrainingTask.order_number)
            initial_tasks_db = (await db.execute(tasks_stmt)).scalars().all()

        context = {
            "request": request, "admin_name": admin_fio_for_log,
            "programs": jsonable_encoder([ProgramResponse.model_validate(p) for p in all_programs_db]),
            "team_users": team_users_data,
            "tasks": jsonable_encoder([TaskResponse.model_validate(t) for t in initial_tasks_db]),
            "current_program_id": initial_program_id
        }
        return templates.TemplateResponse("admin_training_panel.html", context)
    except Exception as e:
        logger.error(f"Error loading training panel for admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка загрузки панели обучения.")


# --- Training Program CRUD ---
@admin_training_router.post("/admin/training_program", response_model=ProgramResponse,
                            status_code=status.HTTP_201_CREATED)
async def create_training_program(
        program_data: ProgramCreate, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status.HTTP_400_BAD_REQUEST, "Администратор не привязан к команде.")

    existing_stmt = select(models.TrainingProgram.id).filter_by(team_id=team_id, name=program_data.name)
    if (await db.execute(existing_stmt)).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, f"Программа '{program_data.name}' уже существует в команде.")

    program_category_to_set = program_data.category
    if program_data.name.lower() == 'адаптация':
        program_category_to_set = models.ProgramCategoryEnum.INTERN

    new_program_db = models.TrainingProgram(
        name=program_data.name, description=program_data.description, category=program_category_to_set,
        team_id=team_id, creator_id=current_admin.id,
        created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)
    )
    try:
        db.add(new_program_db);
        await db.commit();
        await db.refresh(new_program_db)
        return ProgramResponse.model_validate(new_program_db)
    except Exception as e:
        await db.rollback();
        logger.error(f"DB error creating program '{program_data.name}' by admin {admin_fio_for_log}: {e}",
                     exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"Ошибка БД (создание программы).")


@admin_training_router.put("/admin/training_program/{program_id}", response_model=ProgramResponse)
async def update_training_program(
        program_id: int, program_data: ProgramUpdate, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id

    program_db_obj = await db.get(models.TrainingProgram, program_id)
    if not program_db_obj or program_db_obj.team_id != team_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Программа не найдена или не принадлежит вашей команде.")

    update_payload = program_data.model_dump(exclude_unset=True)
    if not update_payload: return ProgramResponse.model_validate(program_db_obj)  # Нет изменений

    is_adaptation_program = program_db_obj.name.lower() == 'адаптация'
    if is_adaptation_program:
        if 'name' in update_payload and update_payload['name'].lower() != 'адаптация': raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Нельзя переименовать 'Адаптацию'.")
        if 'category' in update_payload and update_payload[
            'category'] != models.ProgramCategoryEnum.INTERN: raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                                                                  "Категория 'Адаптации' не может быть изменена.")
        update_payload.pop('category', None)  # Не пытаемся обновить категорию для Адаптации

    if 'name' in update_payload and update_payload['name'] != program_db_obj.name:
        existing_stmt = select(models.TrainingProgram.id).filter_by(team_id=team_id,
                                                                    name=update_payload['name']).filter(
            models.TrainingProgram.id != program_id)
        if (await db.execute(existing_stmt)).scalar_one_or_none():
            raise HTTPException(status.HTTP_409_CONFLICT, f"Программа '{update_payload['name']}' уже существует.")

    changed = False
    for key, value in update_payload.items():
        if hasattr(program_db_obj, key) and getattr(program_db_obj, key) != value:
            setattr(program_db_obj, key, value);
            changed = True

    if changed:
        program_db_obj.updated_at = datetime.now(timezone.utc)
        try:
            await db.commit();
            await db.refresh(program_db_obj)
        except Exception as e:
            await db.rollback();
            logger.error(f"DB err updating program {program_id} by admin {admin_fio_for_log}: {e}",
                         exc_info=True);
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR,
                                "Ошибка БД (обновление программы).")
    return ProgramResponse.model_validate(program_db_obj)


@admin_training_router.delete("/admin/training_program/{program_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_training_program(
        program_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    program_db_obj = await db.get(models.TrainingProgram, program_id)
    if not program_db_obj or program_db_obj.team_id != current_admin.team_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Программа не найдена/не в команде.")
    if program_db_obj.name.lower() == 'адаптация':
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Нельзя удалить программу 'Адаптация'.")
    try:
        # SQLAlchemy должен сам обработать каскадное удаление (tasks, user_statuses, user_program_assignment)
        # если ondelete='CASCADE' установлен в моделях.
        await db.delete(program_db_obj);
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback();
        logger.error(f"DB err deleting program {program_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (удаление программы).")


# --- Training Task CRUD ---
@admin_training_router.get("/admin/training_program/{program_id}/tasks",
                           response_model=List[TaskResponse])  # Изменил ответ на List[TaskResponse]
async def get_program_tasks_action(
        program_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency

    program_exists_stmt = select(models.TrainingProgram.id).filter_by(id=program_id, team_id=current_admin.team_id)
    if not (await db.execute(program_exists_stmt)).scalar_one_or_none():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Программа не найдена или не принадлежит вашей команде.")

    tasks_stmt = select(models.TrainingTask).filter_by(program_id=program_id).order_by(models.TrainingTask.order_number)
    tasks_db = (await db.execute(tasks_stmt)).scalars().all()
    return [TaskResponse.model_validate(task) for task in tasks_db]


@admin_training_router.post("/admin/training_task", response_model=TaskResponse, status_code=status.HTTP_201_CREATED)
async def add_training_task_action(
        task_data: TaskCreate, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    program_db_obj = await db.get(models.TrainingProgram, task_data.program_id)
    if not program_db_obj or program_db_obj.team_id != current_admin.team_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Программа не найдена/не в команде.")

    # Check if a task with the same program_id and order_number already exists
    existing_task_stmt = select(models.TrainingTask.id).filter_by(
        program_id=task_data.program_id,
        order_number=task_data.order_number
    )
    if (await db.execute(existing_task_stmt)).scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Задача с порядковым номером {task_data.order_number} уже существует в этой программе."
        )

    new_task_db = models.TrainingTask(
        program_id=program_db_obj.id,  # Corresponds to task_data.program_id after successful fetch
        name=task_data.name, description=task_data.description,
        order_number=task_data.order_number, creator_id=current_admin.id
    )
    db.add(new_task_db)
    try:
        await db.flush()  # Получаем ID для new_task_db

        assigned_users_stmt = select(models.user_program_assignment.c.user_id).filter_by(program_id=program_db_obj.id)
        assigned_user_ids = (await db.execute(assigned_users_stmt)).scalars().all()

        if assigned_user_ids:
            new_statuses_to_create = [
                models.UserTrainingTaskStatus(user_id=uid, task_id=new_task_db.id,
                                              status=models.TrainingTaskStatusEnum.PENDING)
                for uid in assigned_user_ids
            ]
            if new_statuses_to_create: db.add_all(new_statuses_to_create)

        await db.commit();
        await db.refresh(new_task_db)
        return TaskResponse.model_validate(new_task_db)
    except Exception as e:
        await db.rollback();
        # Use task_data.program_id for logging to avoid issues with program_db_obj state after rollback
        logger.error(f"DB err creating task for prog {task_data.program_id} by admin {admin_fio_for_log}: {e}",
                     exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (создание задачи).")


@admin_training_router.put("/admin/training_task/{task_id}", response_model=TaskResponse)
async def update_training_task_action(
        task_id: int, task_data: TaskUpdate, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    # Проверяем, что задача принадлежит программе команды админа
    task_stmt = select(models.TrainingTask).join(models.TrainingProgram).filter(
        models.TrainingTask.id == task_id, models.TrainingProgram.team_id == current_admin.team_id
    )
    task_db_obj = (await db.execute(task_stmt)).scalar_one_or_none()
    if not task_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена или не в вашей команде.")

    update_payload = task_data.model_dump(exclude_unset=True)
    if not update_payload: return TaskResponse.model_validate(task_db_obj)  # Нет изменений

    # If order_number is being updated, check for conflicts
    if 'order_number' in update_payload and update_payload['order_number'] != task_db_obj.order_number:
        existing_task_stmt = select(models.TrainingTask.id).filter_by(
            program_id=task_db_obj.program_id,  # Use program_id from the existing task
            order_number=update_payload['order_number']
        ).filter(models.TrainingTask.id != task_id)  # Exclude the current task
        if (await db.execute(existing_task_stmt)).scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Задача с порядковым номером {update_payload['order_number']} уже существует в этой программе."
            )

    changed = False
    for key, value in update_payload.items():
        if hasattr(task_db_obj, key) and getattr(task_db_obj, key) != value:
            setattr(task_db_obj, key, value);
            changed = True
    if not changed: return TaskResponse.model_validate(task_db_obj)
    try:
        await db.commit();
        await db.refresh(task_db_obj)
        return TaskResponse.model_validate(task_db_obj)
    except Exception as e:
        await db.rollback();
        logger.error(f"DB err updating task {task_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        # Check if it's an integrity error due to unique constraint (could happen if check above missed a race condition or complex scenario)
        # This would be a safeguard, though the explicit check should handle most cases.
        if "uq_program_task_order" in str(
                e).lower():  # Crude check, better to inspect specific DB error type if possible
            raise HTTPException(status.HTTP_409_CONFLICT, "Конфликт порядкового номера задачи.")
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (обновление задачи).")


@admin_training_router.post("/admin/training_task/{task_id}/description", response_model=HTMLContentResponse)
async def upload_task_description_action(
        task_id: int, file: UploadFile = File(...), db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    task_stmt = select(models.TrainingTask).join(models.TrainingProgram).filter(
        models.TrainingTask.id == task_id, models.TrainingProgram.team_id == current_admin.team_id
    )
    task_db_obj = (await db.execute(task_stmt)).scalar_one_or_none()
    if not task_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена/не в команде.")
    if not file.filename or not file.filename.lower().endswith('.docx'):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Требуется файл формата .docx")

    html_output = ""
    try:
        content_bytes = await file.read()
        if not content_bytes: raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Файл пустой.")

        from fastapi.concurrency import run_in_threadpool  # Импорт здесь
        def convert_sync(bytes_data):  # Внутренняя синхронная функция для run_in_threadpool
            converter = DocxToHtmlConverter(bytes_data, use_default_values=True)
            return converter.convert_to_html()

        html_output = await run_in_threadpool(convert_sync, content_bytes)

        if not html_output or not html_output.strip(): raise ValueError(
            "Содержимое файла пустое или не удалось конвертировать.")
        task_db_obj.description = html_output
        await db.commit();
        await db.refresh(task_db_obj)
        return HTMLContentResponse(html_content=html_output, message="Описание успешно загружено.")
    except ImportError:
        logger.error("docx-parser-converter not installed.", exc_info=True);
        await db.rollback()
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка сервера: DOCX библиотека не установлена.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Err processing DOCX for task {task_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        error_detail = f"Ошибка DOCX: {type(e).__name__}"
        if "zip file" in str(e).lower(): error_detail = "Файл DOCX поврежден/неверный формат."
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=error_detail)
    finally:
        await file.close()


@admin_training_router.delete("/admin/training_task/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_training_task_action(
        task_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    task_stmt = select(models.TrainingTask).join(models.TrainingProgram).filter(
        models.TrainingTask.id == task_id, models.TrainingProgram.team_id == current_admin.team_id
    )
    task_db_obj = (await db.execute(task_stmt)).scalar_one_or_none()
    if not task_db_obj: raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена/не в команде.")
    try:
        # Каскадное удаление UserTrainingTaskStatus должно сработать из-за ondelete='CASCADE'
        await db.delete(task_db_obj);
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback();
        logger.error(f"DB err deleting task {task_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (удаление задачи).")


# --- User Assignments and Progress ---
@admin_training_router.get("/admin/training_program/{program_id}/assignments", response_model=AssignmentDataResponse)
async def get_program_assignments_action(
        program_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id

    program_db_obj = await db.get(models.TrainingProgram, program_id)
    if not program_db_obj or program_db_obj.team_id != team_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Программа не найдена/не в команде.")

    assigned_ids_stmt = select(models.user_program_assignment.c.user_id).filter_by(program_id=program_id)
    assigned_user_ids = (await db.execute(assigned_ids_stmt)).scalars().all()

    team_users_stmt = select(models.User.id, models.User.fio, models.User.is_intern).filter_by(
        team_id=team_id).order_by(models.User.fio)
    team_users_db = (await db.execute(team_users_stmt)).mappings().all()
    team_users_list = [UserInfoForAssignment(id=u.id, fio=u.fio, is_intern=u.is_intern) for u in team_users_db]

    return AssignmentDataResponse(
        program_category=program_db_obj.category, assigned_user_ids=list(assigned_user_ids), team_users=team_users_list
    )


@admin_training_router.post("/admin/training_program/{program_id}/assignments", status_code=status.HTTP_204_NO_CONTENT)
async def update_program_assignments_action(
        program_id: int, payload: AssignmentUpdateRequest, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id

    program_db_obj = await db.get(models.TrainingProgram, program_id,
                                  options=[selectinload(models.TrainingProgram.tasks)])
    if not program_db_obj or program_db_obj.team_id != team_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Программа не найдена/не в команде.")

    program_category = program_db_obj.category
    target_user_ids_set = set(payload.user_ids)

    if target_user_ids_set:  # Валидация только если есть кого назначать
        users_to_validate_stmt = select(models.User.id, models.User.fio, models.User.is_intern).filter(
            models.User.id.in_(target_user_ids_set), models.User.team_id == team_id
        )
        users_to_validate_db = (await db.execute(users_to_validate_stmt)).all()  # .all() вернет список кортежей (Row)
        found_user_ids = {u_row[0] for u_row in users_to_validate_db}
        if found_user_ids != target_user_ids_set:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                f"Некоторые ID пользователей не найдены/не в команде: {target_user_ids_set - found_user_ids}")

        mismatched_users = [f"{u_fio} ({'стажер' if is_int else 'агент'})" for u_id, u_fio, is_int in
                            users_to_validate_db
                            if (program_category == models.ProgramCategoryEnum.INTERN and not is_int) or \
                            (program_category == models.ProgramCategoryEnum.AGENT and is_int)]
        if mismatched_users:
            cat_name = "стажеров" if program_category == models.ProgramCategoryEnum.INTERN else "агентов"
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                f"Программа для {cat_name}. Нельзя назначить: {', '.join(mismatched_users)}.")

    current_assigned_stmt = select(models.user_program_assignment.c.user_id).filter_by(program_id=program_id)
    current_assigned_ids_set = set((await db.execute(current_assigned_stmt)).scalars().all())

    ids_to_add_set = target_user_ids_set - current_assigned_ids_set
    ids_to_remove_set = current_assigned_ids_set - target_user_ids_set

    try:
        if ids_to_remove_set:
            task_ids_in_prog = [task.id for task in program_db_obj.tasks]
            if task_ids_in_prog:
                await db.execute(delete(models.UserTrainingTaskStatus).where(
                    models.UserTrainingTaskStatus.user_id.in_(ids_to_remove_set),
                    models.UserTrainingTaskStatus.task_id.in_(task_ids_in_prog)
                ))
            await db.execute(delete(models.user_program_assignment).where(
                models.user_program_assignment.c.program_id == program_id,
                models.user_program_assignment.c.user_id.in_(ids_to_remove_set)
            ))
        if ids_to_add_set:
            await db.execute(models.user_program_assignment.insert(),
                             [{'user_id': uid, 'program_id': program_id} for uid in ids_to_add_set])
            new_statuses = []
            for user_id_val in ids_to_add_set:
                for task_obj in program_db_obj.tasks:
                    # Проверка на существование статуса перед добавлением
                    exists_stmt = select(models.UserTrainingTaskStatus.id).filter_by(user_id=user_id_val,
                                                                                     task_id=task_obj.id).limit(1)
                    if not (await db.execute(exists_stmt)).scalar_one_or_none():
                        new_statuses.append({"user_id": user_id_val, "task_id": task_obj.id,
                                             "status": models.TrainingTaskStatusEnum.PENDING})
            if new_statuses: await db.execute(models.UserTrainingTaskStatus.__table__.insert(), new_statuses)

        if ids_to_add_set or ids_to_remove_set: await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback();
        logger.error(f"DB error updating assignments for program {program_id} by admin {admin_fio_for_log}: {e}",
                     exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (обновление назначений).")


@admin_training_router.get("/admin/training_task/{task_id}/user_statuses", response_model=UserStatusesResponse)
async def get_task_user_statuses_action(
        task_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio
    team_id = current_admin.team_id

    task_info_stmt = select(models.TrainingTask.id, models.TrainingTask.program_id).join(models.TrainingProgram).filter(
        models.TrainingTask.id == task_id, models.TrainingProgram.team_id == team_id
    )
    task_info_res = (await db.execute(task_info_stmt)).first()  # first() вернет Row или None
    if not task_info_res: raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена/не в команде.")
    program_id_val = task_info_res.program_id

    stmt_results = select(models.User.id, models.User.fio, models.UserTrainingTaskStatus.status) \
        .join(models.user_program_assignment, models.User.id == models.user_program_assignment.c.user_id) \
        .outerjoin(models.UserTrainingTaskStatus, and_(
        models.User.id == models.UserTrainingTaskStatus.user_id,
        models.UserTrainingTaskStatus.task_id == task_id
    )).filter(
        models.user_program_assignment.c.program_id == program_id_val,
        models.User.team_id == team_id  # Доп. проверка на команду пользователя
    ).order_by(models.User.fio)

    results_db = (await db.execute(stmt_results)).all()  # .all() вернет список Row
    status_data = [
        UserStatus(user_id=uid, user_fio=ufio or "N/A", status=status_enum or models.TrainingTaskStatusEnum.PENDING)
        for uid, ufio, status_enum in results_db
    ]
    return UserStatusesResponse(statuses=status_data)


@admin_training_router.post("/admin/confirm_task_completion", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_task_completion_action(
        payload: TaskConfirmRequest, db: AsyncSession = Depends(get_db),
        admin_dependency: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency, models.Admin): raise HTTPException(status.HTTP_403_FORBIDDEN,
                                                                           detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency
    admin_fio_for_log = current_admin.fio

    status_stmt = select(models.UserTrainingTaskStatus).join(models.User) \
        .filter(models.UserTrainingTaskStatus.user_id == payload.user_id,
                models.UserTrainingTaskStatus.task_id == payload.task_id,
                models.User.team_id == current_admin.team_id)
    status_record_db = (await db.execute(status_stmt)).scalar_one_or_none()

    if not status_record_db: raise HTTPException(status.HTTP_404_NOT_FOUND,
                                                 "Статус задачи для пользователя не найден/не в команде.")
    if status_record_db.status != models.TrainingTaskStatusEnum.COMPLETED:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Задача не находится в статусе 'На проверке'.")
    try:
        status_record_db.status = models.TrainingTaskStatusEnum.CONFIRMED
        status_record_db.confirmed_at = datetime.now(timezone.utc)
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback();
        logger.error(
            f"DB err confirming task status for user {payload.user_id}, task {payload.task_id} by admin {admin_fio_for_log}: {e}",
            exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка БД (подтверждение задачи).")