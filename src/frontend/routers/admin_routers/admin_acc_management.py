# --- START OF FILE admin_acc_management.py ---

# FastAPI and related imports
from fastapi import (
    FastAPI, APIRouter, Body, Response, Request, Form, Depends,
    HTTPException, status, Query
)
from fastapi.responses import HTMLResponse

# Standard Python library imports
import os
import sys
import traceback
from typing import List, Dict, Any, Optional, Union, Type
from datetime import datetime, timezone, date
import logging

# SQLAlchemy core and ORM imports
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import func as sql_func, update, delete, and_, select
# No need for sqlalchemy.orm as sqlalchemy_orm for no_autoflush anymore
import sqlalchemy.exc  # For specific SQLAlchemy exceptions like IntegrityError

# Pydantic imports
from pydantic import BaseModel, Field, field_validator, constr, ValidationError  # type: ignore

# --- Project-specific imports ---
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import models
from secur import get_db, get_current_admin, templates

# --- Logger setup ---
logger = logging.getLogger(__name__)

# --- Router Definition ---
admin_acc_management_router = APIRouter()


# --- Pydantic Модели ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True
    message: Optional[str] = None


class CreateIPRequest(BaseModel):
    ip_address: constr(strip_whitespace=True, min_length=7, max_length=45)  # type: ignore


class CreateAccountRequest(BaseModel):
    login: constr(strip_whitespace=True, min_length=1)  # type: ignore
    password: str = Field(..., min_length=1)


class UpdateIPRequest(BaseModel):
    ip_address: Optional[constr(strip_whitespace=True, min_length=7, max_length=45)] = None  # type: ignore


class UpdateAccountRequest(BaseModel):
    login: Optional[constr(strip_whitespace=True, min_length=1)] = None  # type: ignore
    password: Optional[str] = Field(None, min_length=1)


class SimpleUserResponse(BaseModel):
    id: int
    fio: str
    model_config = {"from_attributes": True}


class ResourceResponse(BaseModel):
    id: int
    type: str
    value: str
    password: Optional[str] = None
    is_occupied: bool
    assigned_user: Optional[SimpleUserResponse] = None
    team_id: int
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


class ReassignResourceRequest(BaseModel):
    user_id: int
    current_resource_type: constr(pattern=r"^(ip|checkpoint|justcall)$")  # type: ignore
    current_resource_id: int
    new_resource_id: int


class ReassignOperationResponse(BaseModel):
    message: str
    unassigned_resource_after_op: ResourceResponse
    reassigned_user_on_new_resource: ResourceResponse
    model_config = {"from_attributes": True}


# --- Helper Functions ---
async def map_to_resource_response_async(
        item: Union[models.IPAddress, models.CheckpointAccount, models.JustCallAccount]
) -> ResourceResponse:
    res_type = ""
    value = ""
    password_val = None

    if isinstance(item, models.IPAddress):
        res_type = "ip"
        value = item.ip_address
    elif isinstance(item, models.CheckpointAccount):
        res_type = "checkpoint"
        value = item.login
        password_val = item.password
    elif isinstance(item, models.JustCallAccount):
        res_type = "justcall"
        value = item.login
        password_val = item.password
    else:
        raise ValueError(f"Unknown item type for mapping: {type(item)}")

    assigned_user_resp = None
    if hasattr(item, 'assigned_user') and item.assigned_user:
        try:
            assigned_user_resp = SimpleUserResponse.model_validate(item.assigned_user)
        except Exception as e:
            logger.error(f"Error validating assigned_user for item id {getattr(item, 'id', 'N/A')}: {e}", exc_info=True)
            assigned_user_resp = None

    is_occupied_val = getattr(item, 'is_occupied', False)
    # Ensure created_at and updated_at are timezone-aware if they come from DB as naive
    created_at_val = item.created_at
    if created_at_val and created_at_val.tzinfo is None:
        created_at_val = created_at_val.replace(tzinfo=timezone.utc)

    updated_at_val = item.updated_at
    if updated_at_val and updated_at_val.tzinfo is None:
        updated_at_val = updated_at_val.replace(tzinfo=timezone.utc)

    return ResourceResponse(
        id=item.id,
        type=res_type,
        value=value,
        password=password_val,
        is_occupied=is_occupied_val,
        assigned_user=assigned_user_resp,
        team_id=item.team_id,
        created_at=created_at_val,
        updated_at=updated_at_val
    )


def _get_model_class_from_type(resource_type: str) -> Type[
    Union[models.IPAddress, models.CheckpointAccount, models.JustCallAccount]]:
    if resource_type == "ip":
        return models.IPAddress
    elif resource_type == "checkpoint":
        return models.CheckpointAccount
    elif resource_type == "justcall":
        return models.JustCallAccount
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Неверный тип ресурса: {resource_type}")


# --- Основной Роут для Страницы ---
@admin_acc_management_router.get(
    "/admin/acc_multi_management",
    response_class=HTMLResponse,
    summary="Страница управления IP/УЗ"
)
async def get_acc_management_page(
        request: Request,
        current_admin: models.Admin = Depends(get_current_admin)
):
    context = {
        "request": request,
        "admin_name": current_admin.fio,
        "team_id": current_admin.team_id
    }
    return templates.TemplateResponse("admin_acc_multi_management.html", context)


# --- API Endpoints ---
@admin_acc_management_router.get(
    "/api/admin/acc_management/resources",
    response_model=List[ResourceResponse],
    summary="Получить список IP или УЗ (включая пароли для УЗ)"
)
async def get_resources(
        type: str = Query(..., description="Тип ресурса: 'ip', 'checkpoint' или 'justcall'"),
        db: AsyncSession = Depends(get_db),
        current_admin: models.Admin = Depends(get_current_admin)
):
    team_id = current_admin.team_id
    model_class = _get_model_class_from_type(type)

    options = []
    if hasattr(model_class, 'assigned_user'):
        options.append(selectinload(getattr(model_class, 'assigned_user')))

    order_by_attr_name = 'ip_address' if type == 'ip' else 'login'
    order_by_attr = getattr(model_class, order_by_attr_name)

    stmt = select(model_class)
    if options:
        stmt = stmt.options(*options)
    stmt = stmt.filter(getattr(model_class, 'team_id') == team_id).order_by(order_by_attr)

    try:
        result = await db.execute(stmt)
        items = result.scalars().all()
        return [await map_to_resource_response_async(item) for item in items]
    except Exception as e:
        logger.error(f"Error fetching resources (type: {type}, team: {team_id}, admin: {current_admin.fio}): {e}",
                     exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка получения списка ресурсов")


@admin_acc_management_router.post(
    "/api/admin/acc_management/resources",
    response_model=ResourceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Создать новый IP или УЗ (включая пароль в ответе для УЗ)"
)
async def create_resource(
        payload_data: Dict[str, Any],
        type: str = Query(..., description="Тип создаваемого ресурса: 'ip', 'checkpoint' или 'justcall'"),
        db: AsyncSession = Depends(get_db),
        current_admin: models.Admin = Depends(get_current_admin)
):
    team_id = current_admin.team_id
    new_item_db: Union[models.IPAddress, models.CheckpointAccount, models.JustCallAccount]
    payload: Union[CreateIPRequest, CreateAccountRequest]

    try:
        model_class = _get_model_class_from_type(type)
        if type == "ip":
            payload = CreateIPRequest(**payload_data)
            existing_stmt = select(model_class.id).filter_by(ip_address=payload.ip_address,
                                                             team_id=team_id)  # type: ignore
            if (await db.execute(existing_stmt)).scalar_one_or_none():
                raise HTTPException(status.HTTP_409_CONFLICT,
                                    detail=f"IP адрес '{payload.ip_address}' уже существует в команде.")
            new_item_db = models.IPAddress(ip_address=payload.ip_address, team_id=team_id,
                                           creator_admin_id=current_admin.id)
        else:
            payload = CreateAccountRequest(**payload_data)
            existing_stmt = select(model_class.id).filter_by(login=payload.login, team_id=team_id)  # type: ignore
            if (await db.execute(existing_stmt)).scalar_one_or_none():
                raise HTTPException(status.HTTP_409_CONFLICT,
                                    detail=f"Логин {type.capitalize()} '{payload.login}' уже существует в команде.")
            constructor_args = {"login": payload.login, "password": payload.password, "team_id": team_id,
                                "creator_admin_id": current_admin.id}
            new_item_db = model_class(**constructor_args)  # type: ignore
    except ValidationError as validation_error:
        logger.warning(f"Payload validation error for type {type}: {validation_error.errors()}")
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=validation_error.errors())

    try:
        db.add(new_item_db)
        await db.commit()
        await db.refresh(new_item_db)
        if hasattr(new_item_db, 'assigned_user'):  # Ensure relationship is loaded for response
            await db.refresh(new_item_db, attribute_names=['assigned_user'])
        return await map_to_resource_response_async(new_item_db)
    except HTTPException as http_exc:
        await db.rollback()
        raise http_exc
    except Exception as e:
        await db.rollback()
        logger.error(f"Error creating resource (type: {type}, team: {team_id}, admin: {current_admin.fio}): {e}",
                     exc_info=True)
        if "unique constraint" in str(e).lower() or "duplicate key value" in str(e).lower():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail=f"Ресурс с таким значением уже существует.")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Ошибка базы данных при создании ресурса.")


@admin_acc_management_router.put(
    "/api/admin/acc_management/resources/{resource_id}",
    response_model=ResourceResponse,
    summary="Обновить IP или УЗ (включая пароль в ответе для УЗ)"
)
async def update_resource(
        resource_id: int,
        payload_data: Dict[str, Any],
        type: str = Query(..., description="Тип обновляемого ресурса: 'ip', 'checkpoint' или 'justcall'"),
        db: AsyncSession = Depends(get_db),
        current_admin: models.Admin = Depends(get_current_admin)
):
    team_id = current_admin.team_id
    model_class = _get_model_class_from_type(type)
    options_for_load = []
    if hasattr(model_class, 'assigned_user'):
        options_for_load.append(selectinload(getattr(model_class, 'assigned_user')))

    payload: Union[UpdateIPRequest, UpdateAccountRequest]
    try:
        if type == "ip":
            payload = UpdateIPRequest(**payload_data)
        else:
            payload = UpdateAccountRequest(**payload_data)
    except ValidationError as validation_error:
        logger.warning(f"Payload validation error for update type {type}: {validation_error.errors()}")
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=validation_error.errors())

    item_db: Any = await db.get(model_class, resource_id, options=options_for_load if options_for_load else None)

    if not item_db: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ресурс не найден.")
    if item_db.team_id != team_id: raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                       detail="Нет прав на редактирование этого ресурса.")

    update_data = payload.model_dump(exclude_unset=True)
    changed_fields = False

    try:
        if type == "ip":
            if 'ip_address' in update_data and update_data['ip_address'] != item_db.ip_address:
                existing_stmt = select(models.IPAddress.id).filter(
                    models.IPAddress.ip_address == update_data['ip_address'],
                    models.IPAddress.team_id == team_id,
                    models.IPAddress.id != resource_id)
                if (await db.execute(existing_stmt)).scalar_one_or_none():
                    raise HTTPException(status.HTTP_409_CONFLICT,
                                        detail=f"IP адрес '{update_data['ip_address']}' уже используется.")
                item_db.ip_address = update_data['ip_address']
                changed_fields = True
        else:
            if 'login' in update_data and update_data['login'] != item_db.login:
                existing_stmt = select(model_class.id).filter(
                    getattr(model_class, 'login') == update_data['login'],
                    getattr(model_class, 'team_id') == team_id,
                    getattr(model_class, 'id') != resource_id)
                if (await db.execute(existing_stmt)).scalar_one_or_none():
                    raise HTTPException(status.HTTP_409_CONFLICT,
                                        detail=f"Логин '{update_data['login']}' уже используется.")
                item_db.login = update_data['login']
                changed_fields = True
            if 'password' in update_data and update_data['password'] is not None:  # Only update if password is provided
                if item_db.password != update_data['password'] and update_data[
                    'password'] != "":  # Don't update if empty string unless intended
                    item_db.password = update_data['password']
                    changed_fields = True
                elif update_data['password'] == "" and item_db.password is not None:  # Clearing password
                    item_db.password = ""
                    changed_fields = True

        if changed_fields:
            item_db.updated_at = datetime.now(timezone.utc)
            await db.commit()
            await db.refresh(item_db)
            if hasattr(item_db, 'assigned_user') and item_db.assigned_user:
                await db.refresh(item_db.assigned_user)
        else:
            logger.info(f"No actual changes for resource {resource_id} (type: {type}). Skipping commit.")
        return await map_to_resource_response_async(item_db)
    except HTTPException as http_exc:
        await db.rollback();
        raise http_exc
    except Exception as e:
        await db.rollback()
        logger.error(f"Error updating resource {resource_id} (type: {type}, admin: {current_admin.fio}): {e}",
                     exc_info=True)
        if "unique constraint" in str(e).lower() or "duplicate key value" in str(e).lower():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail=f"Конфликт данных: значение уже существует.")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Ошибка базы данных при обновлении ресурса.")


@admin_acc_management_router.delete(
    "/api/admin/acc_management/resources/{resource_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Удалить IP или УЗ"
)
async def delete_resource(
        resource_id: int,
        type: str = Query(..., description="Тип удаляемого ресурса: 'ip', 'checkpoint' или 'justcall'"),
        db: AsyncSession = Depends(get_db),
        current_admin: models.Admin = Depends(get_current_admin)
):
    team_id = current_admin.team_id
    model_class = _get_model_class_from_type(type)
    options_for_load = []
    if hasattr(model_class, 'assigned_user'):
        options_for_load.append(selectinload(getattr(model_class, 'assigned_user')))

    item_db: Any = await db.get(model_class, resource_id, options=options_for_load if options_for_load else None)

    if not item_db: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ресурс не найден.")
    if item_db.team_id != team_id: raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                       detail="Нет прав на удаление этого ресурса.")

    if getattr(item_db, 'is_occupied', False):
        user_fio = item_db.assigned_user.fio if hasattr(item_db,
                                                        'assigned_user') and item_db.assigned_user else "неизвестным пользователем"
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"Ресурс занят ({user_fio}). Сначала освободите его.")

    try:
        await db.delete(item_db)
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback()
        logger.error(f"Error deleting resource {resource_id} (type: {type}, admin: {current_admin.fio}): {e}",
                     exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Ошибка базы данных при удалении ресурса.")


@admin_acc_management_router.get(
    "/api/admin/acc_management/unoccupied_resources",
    response_model=List[ResourceResponse],
    summary="Получить список незанятых IP или УЗ для команды, фильтруя по типу"
)
async def get_unoccupied_resources(
        type: str = Query(..., description="Тип ресурса для фильтрации: 'ip', 'checkpoint' или 'justcall'"),
        db: AsyncSession = Depends(get_db),
        current_admin: models.Admin = Depends(get_current_admin)
):
    team_id = current_admin.team_id
    try:
        model_class = _get_model_class_from_type(type)
        stmt = select(model_class).filter(
            getattr(model_class, 'team_id') == team_id,
            getattr(model_class, 'is_occupied') == False
        )
        order_by_attr_name = 'ip_address' if type == 'ip' else 'login'
        if hasattr(model_class, order_by_attr_name):
            stmt = stmt.order_by(getattr(model_class, order_by_attr_name))

        items_of_type = (await db.execute(stmt)).scalars().all()
        return [await map_to_resource_response_async(item) for item in items_of_type]
    except Exception as e:
        logger.error(
            f"Error fetching unoccupied resources (type: {type}, team: {team_id}, admin: {current_admin.fio}): {e}",
            exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка получения списка незанятых ресурсов")


@admin_acc_management_router.post(
    "/api/admin/acc_management/reassign_resource",
    response_model=ReassignOperationResponse,
    summary="Переназначить пользователя с одного ресурса на другой того же типа"
)
async def reassign_resource(
        payload: ReassignResourceRequest,
        db: AsyncSession = Depends(get_db),
        current_admin: models.Admin = Depends(get_current_admin)
):
    team_id = current_admin.team_id
    resource_type = payload.current_resource_type

    if payload.current_resource_id == payload.new_resource_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Нельзя переназначить ресурс на самого себя.")

    user = await db.get(models.User, payload.user_id, options=[selectinload(models.User.team)])
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Пользователь с ID {payload.user_id} не найден.")
    if user.team_id != team_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Пользователь не из вашей команды.")

    model_class = _get_model_class_from_type(resource_type)

    # Fetch resources. We need assigned_user to verify current assignment.
    # No need for no_autoflush wrapper here, operations are carefully ordered.
    current_resource_obj = await db.get(model_class, payload.current_resource_id,
                                        options=[selectinload(getattr(model_class, 'assigned_user'))])
    new_resource_obj = await db.get(model_class,
                                    payload.new_resource_id)  # assigned_user not strictly needed for new_resource_obj yet

    # Validations
    if not current_resource_obj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Текущий ресурс не найден.")
    if current_resource_obj.team_id != team_id:  # type: ignore
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Текущий ресурс не принадлежит вашей команде.")
    if not current_resource_obj.is_occupied or current_resource_obj.assigned_user_id != user.id:  # type: ignore
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Текущий ресурс не занят указанным пользователем или уже свободен.")

    if not new_resource_obj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Новый ресурс не найден.")
    if new_resource_obj.team_id != team_id:  # type: ignore
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Новый ресурс не принадлежит вашей команде.")
    if new_resource_obj.is_occupied:  # type: ignore
        await db.refresh(new_resource_obj, attribute_names=['assigned_user'])  # type: ignore
        occupied_by_user_fio = new_resource_obj.assigned_user.fio if new_resource_obj.assigned_user else "другим пользователем"  # type: ignore
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"Новый ресурс уже занят {occupied_by_user_fio}.")

    try:
        # 1. Unassign user from any *other* account of the same type (if applicable)
        if resource_type in ["checkpoint", "justcall"]:
            stmt_other_accounts = select(model_class).filter(
                getattr(model_class, "assigned_user_id") == user.id,
                getattr(model_class, "id") != current_resource_obj.id,  # type: ignore
                getattr(model_class, "is_occupied") == True
            )
            other_accounts_results = await db.execute(stmt_other_accounts)
            other_accounts = other_accounts_results.scalars().all()

            if other_accounts:
                for acc in other_accounts:
                    logger.warning(
                        f"Proactively unassigning User ID {user.id} from {resource_type} ID {acc.id} due to reassignment.")
                    acc.assigned_user_id = None
                    acc.is_occupied = False
                    acc.assigned_at = None
                    acc.updated_at = datetime.now(timezone.utc)
                    db.add(acc)
                await db.flush()  # Flush these immediate unassignments

        # 2. Unassign from the current resource
        current_resource_obj.assigned_user_id = None  # type: ignore
        current_resource_obj.is_occupied = False  # type: ignore
        current_resource_obj.assigned_at = None  # type: ignore
        current_resource_obj.updated_at = datetime.now(timezone.utc)  # type: ignore
        db.add(current_resource_obj)
        await db.flush()  # Flush this specific unassignment

        # 3. Assign to the new resource
        new_resource_obj.assigned_user_id = user.id  # type: ignore
        new_resource_obj.is_occupied = True  # type: ignore
        new_resource_obj.assigned_at = datetime.now(timezone.utc)  # type: ignore
        new_resource_obj.updated_at = datetime.now(timezone.utc)  # type: ignore
        db.add(new_resource_obj)
        # The flush for this will happen implicitly before the next query or at commit.
        # Since conflicts are resolved, this should be safe.

        # 4. Update UserDailyStatus
        today = datetime.now(timezone.utc).date()
        stmt_uds = select(models.UserDailyStatus).filter_by(user_id=user.id, status_date=today)
        daily_status_results = await db.execute(stmt_uds)
        daily_status_obj = daily_status_results.scalar_one_or_none()

        if daily_status_obj:
            is_new_assignment_cp = isinstance(new_resource_obj, models.CheckpointAccount)
            is_new_assignment_jc = isinstance(new_resource_obj, models.JustCallAccount)

            if is_new_assignment_cp:
                daily_status_obj.assigned_checkpoint_account_id = new_resource_obj.id  # type: ignore
                daily_status_obj.assigned_justcall_account_id = None
                daily_status_obj.assigned_account_type = models.AutodistributionPriorityEnum.NAUMEN
            elif is_new_assignment_jc:
                daily_status_obj.assigned_justcall_account_id = new_resource_obj.id  # type: ignore
                daily_status_obj.assigned_checkpoint_account_id = None
                daily_status_obj.assigned_account_type = models.AutodistributionPriorityEnum.JUSTCALL
            else:
                if isinstance(current_resource_obj, models.CheckpointAccount):
                    daily_status_obj.assigned_checkpoint_account_id = None
                    if daily_status_obj.assigned_account_type == models.AutodistributionPriorityEnum.NAUMEN:
                        daily_status_obj.assigned_account_type = None
                if isinstance(current_resource_obj, models.JustCallAccount):
                    daily_status_obj.assigned_justcall_account_id = None
                    if daily_status_obj.assigned_account_type == models.AutodistributionPriorityEnum.JUSTCALL:
                        daily_status_obj.assigned_account_type = None
            daily_status_obj.status_updated_at = datetime.now(timezone.utc)
            db.add(daily_status_obj)

        await db.commit()

        await db.refresh(current_resource_obj, attribute_names=['assigned_user'])  # type: ignore
        await db.refresh(new_resource_obj, attribute_names=['assigned_user'])  # type: ignore

        old_res_resp = await map_to_resource_response_async(current_resource_obj)  # type: ignore
        new_res_resp = await map_to_resource_response_async(new_resource_obj)  # type: ignore

        return ReassignOperationResponse(
            message="Ресурс успешно переназначен.",
            unassigned_resource_after_op=old_res_resp,
            reassigned_user_on_new_resource=new_res_resp
        )
    except sqlalchemy.exc.IntegrityError as e:
        await db.rollback()
        logger.error(f"IntegrityError during commit for user {user.id} reassignment: {e}", exc_info=True)
        detail = str(getattr(e.orig, 'detail', str(e)))
        constraint_msg = "ограничение уникальности"
        if "assigned_user_id" in detail.lower():
            if "justcall_accounts" in detail.lower():
                constraint_msg = "Пользователь уже имеет другой назначенный JustCall аккаунт."
            elif "checkpoint_accounts" in detail.lower():
                constraint_msg = "Пользователь уже имеет другой назначенный Checkpoint аккаунт."
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail=f"Ошибка БД: {constraint_msg} (ID: {user.id}). Проверьте данные.")
        else:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                                detail=f"Ошибка базы данных при подтверждении переназначения: {str(e)}")
    except HTTPException as http_exc:
        await db.rollback()
        raise http_exc
    except Exception as e:
        await db.rollback()
        admin_identifier = current_admin.fio if hasattr(current_admin,
                                                        'fio') and current_admin.fio else f"ID {current_admin.id}"
        logger.error(
            f"General error reassigning resource for user {user.id} (admin: {admin_identifier}, resource type: {resource_type}): {e}",
            exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Непредвиденная ошибка при переназначении ресурса: {str(e)}")

# --- END OF FILE admin_acc_management.py ---