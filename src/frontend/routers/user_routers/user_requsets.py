import os
import sys
from datetime import datetime, date, timezone
from typing import List, Optional, Any, Union, Dict

from fastapi import (status, Depends, HTTPException, Query, APIRouter, Request)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, ValidationError, model_validator, ConfigDict

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import desc, asc, select

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))

from secur import (templates, get_db, get_current_user)
import models
import logging

user_requsts_router = APIRouter()
logger = logging.getLogger(__name__)


# --- Pydantic Models ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True;
    message: Optional[str] = None


class ConnectionRequestBase(BaseModel):
    request_type: models.ConnectionRequestTypeEnum;
    city: models.ConnectionCityEnum
    connection_type: models.ConnectionTechnologyEnum;
    request_source: models.ConnectionSourceEnum
    fio: str = Field(..., min_length=1);
    phone_number: str = Field(..., min_length=5)
    phone_number2: Optional[str] = Field(None, min_length=5);
    connection_address: str = Field(..., min_length=5)
    connection_date1: date;
    connection_interval1: str = Field(..., pattern=r"^\d{1,2}-\d{1,2}$")
    connection_date2: Optional[date] = None;
    connection_interval2: Optional[str] = Field(None, pattern=r"^\d{1,2}-\d{1,2}$")
    tariff_name: str = Field(..., min_length=1);
    speed: Optional[int] = Field(None, ge=0)
    router_option: models.RouterOptionEnum = models.RouterOptionEnum.NO
    settopbox_option: models.SetTopBoxOptionEnum = models.SetTopBoxOptionEnum.NO
    settopbox_count: int = Field(default=0, ge=0, le=5);
    sim_option: models.SimOptionEnum = models.SimOptionEnum.NO
    sim_count: int = Field(default=0, ge=0, le=5);
    video_external_count: int = Field(default=0, ge=0, le=6)
    video_internal_count: int = Field(default=0, ge=0, le=6);
    video_external_type: Optional[models.VideoExternalTypeEnum] = None
    video_internal_type: Optional[models.VideoInternalTypeEnum] = None
    speaker_neo_count: int = Field(default=0, ge=0, le=6)
    speaker_mini_count: int = Field(default=0, ge=0, le=6);
    speaker_bolshaya_count: int = Field(default=0, ge=0, le=6)
    speaker_pro_count: int = Field(default=0, ge=0, le=6);
    supervisor_id: Optional[int] = Field(None, ge=1)
    user_notes: Optional[str] = Field(None)
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)

    @model_validator(mode='after')
    def check_video_types(self) -> 'ConnectionRequestBase':
        if self.video_external_count and self.video_external_count > 0:
            if not self.video_external_type:
                pass
        else:
            self.video_external_type = None

        if self.video_internal_count and self.video_internal_count > 0:
            if not self.video_internal_type:
                pass
        else:
            self.video_internal_type = None
        return self


class ConnectionRequestCreate(ConnectionRequestBase): pass


class ConnectionRequestUpdate(BaseModel):
    request_type: Optional[models.ConnectionRequestTypeEnum] = None;
    city: Optional[models.ConnectionCityEnum] = None
    connection_type: Optional[models.ConnectionTechnologyEnum] = None;
    request_source: Optional[models.ConnectionSourceEnum] = None
    fio: Optional[str] = Field(None, min_length=1);
    phone_number: Optional[str] = Field(None, min_length=5)
    phone_number2: Optional[str] = Field(None, min_length=5);
    connection_address: Optional[str] = Field(None, min_length=5)
    connection_date1: Optional[date] = None;
    connection_interval1: Optional[str] = Field(None, pattern=r"^\d{1,2}-\d{1,2}$")
    connection_date2: Optional[date] = None;
    connection_interval2: Optional[str] = Field(None, pattern=r"^\d{1,2}-\d{1,2}$")
    tariff_name: Optional[str] = Field(None, min_length=1);
    speed: Optional[int] = Field(None, ge=0)
    router_option: Optional[models.RouterOptionEnum] = None;
    settopbox_option: Optional[models.SetTopBoxOptionEnum] = None
    settopbox_count: Optional[int] = Field(None, ge=0, le=5);
    sim_option: Optional[models.SimOptionEnum] = None
    sim_count: Optional[int] = Field(None, ge=0, le=5);
    video_external_count: Optional[int] = Field(None, ge=0, le=6)
    video_internal_count: Optional[int] = Field(None, ge=0, le=6);
    video_external_type: Optional[models.VideoExternalTypeEnum] = None
    video_internal_type: Optional[models.VideoInternalTypeEnum] = None
    speaker_neo_count: Optional[int] = Field(None, ge=0, le=6)
    speaker_mini_count: Optional[int] = Field(None, ge=0, le=6);
    speaker_bolshaya_count: Optional[int] = Field(None, ge=0, le=6)
    speaker_pro_count: Optional[int] = Field(None, ge=0, le=6);
    supervisor_id: Optional[int] = Field(None, ge=1)
    user_notes: Optional[str] = Field(None)
    model_config = ConfigDict(use_enum_values=True)

    @model_validator(mode='after')
    def check_video_types_update(self) -> 'ConnectionRequestUpdate':
        if self.video_external_count == 0:
            self.video_external_type = None
        if self.video_internal_count == 0:
            self.video_internal_type = None
        return self


class SupervisorInfo(BaseModel):
    id: int;
    fio: str;
    phone_number: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class ConnectionRequestResponse(ConnectionRequestBase):
    id: int;
    status: models.ConnectionRequestStatusEnum;
    created_at: datetime
    operator_id: int;  # ID оператора
    processed_at: Optional[datetime] = None
    admin_notes: Optional[str] = None;
    cancel_reason: Optional[str] = None

    supervisor_fio: Optional[str] = None
    supervisor_phone_number: Optional[str] = None
    operator_fio: Optional[str] = None  # ФИО оператора
    operator_team_name: Optional[str] = None  # Название команды оператора
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


# --- Helper to build response with full details ---
async def _build_full_connection_request_response(db: AsyncSession,
                                                  request_db: models.ConnectionRequest) -> ConnectionRequestResponse:
    # Убедимся, что связанные данные загружены или будут загружены при необходимости
    # Для этого, если объект request_db был получен без eager loading, сделаем refresh с нужными relationships
    if not hasattr(request_db, '_sa_instance_state') or request_db._sa_instance_state.expired:
        await db.refresh(request_db, attribute_names=['supervisor', 'operator'])

    if request_db.operator and (
            not hasattr(request_db.operator, '_sa_instance_state') or request_db.operator._sa_instance_state.expired):
        await db.refresh(request_db.operator, attribute_names=['team'])

    resp_item = ConnectionRequestResponse.model_validate(request_db)
    if request_db.supervisor:
        resp_item.supervisor_fio = request_db.supervisor.fio
        resp_item.supervisor_phone_number = request_db.supervisor.phone_number
    if request_db.operator:
        resp_item.operator_fio = request_db.operator.fio
        if request_db.operator.team:
            resp_item.operator_team_name = request_db.operator.team.name
    return resp_item


# --- Connection Request Routes ---
@user_requsts_router.get("/requests_panel", response_class=HTMLResponse)
async def get_user_requests_panel(
        request: Request, db: AsyncSession = Depends(get_db),
        user_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency, models.User): return user_dependency
    current_user: models.User = user_dependency

    team_id_for_supervisors = current_user.team_id
    if not team_id_for_supervisors:
        logger.warning(f"User {current_user.fio} has no team_id. Supervisor list might be incorrect or empty.")

    supervisors_stmt = select(models.Supervisor).order_by(models.Supervisor.fio)
    if team_id_for_supervisors:
        supervisors_stmt = supervisors_stmt.filter(models.Supervisor.team_id == team_id_for_supervisors)

    supervisors_db = (await db.execute(supervisors_stmt)).scalars().all()
    supervisors_resp = [SupervisorInfo.model_validate(s) for s in supervisors_db]

    return templates.TemplateResponse("user_connection_requests.html", {
        "request": request,
        "supervisors": jsonable_encoder(supervisors_resp),
        "user_fio": current_user.fio
    })


@user_requsts_router.get("/api/user/connection_requests", response_model=List[ConnectionRequestResponse])
async def list_my_connection_requests(
        status_filter: Optional[models.ConnectionRequestStatusEnum] = Query(None, alias="status"),
        sort_by: str = Query("created_at_desc"), db: AsyncSession = Depends(get_db),
        user_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency, models.User): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                         "Требуется авторизация пользователя")
    current_user: models.User = user_dependency
    admin_fio_for_log = current_user.fio

    try:
        stmt = select(models.ConnectionRequest).filter_by(operator_id=current_user.id) \
            .options(
            selectinload(models.ConnectionRequest.supervisor),
            selectinload(models.ConnectionRequest.operator).selectinload(models.User.team)
            # Eager load operator and their team
        )
        if status_filter: stmt = stmt.filter(models.ConnectionRequest.status == status_filter)

        sort_column = models.ConnectionRequest.created_at
        if sort_by == "created_at_asc":
            stmt = stmt.order_by(asc(sort_column))
        else:
            stmt = stmt.order_by(desc(sort_column))

        requests_db = (await db.execute(stmt)).scalars().all()

        response_list = []
        for req_db in requests_db:
            resp_item = ConnectionRequestResponse.model_validate(req_db)
            if req_db.supervisor:
                resp_item.supervisor_fio = req_db.supervisor.fio
                resp_item.supervisor_phone_number = req_db.supervisor.phone_number
            if req_db.operator:
                resp_item.operator_fio = req_db.operator.fio
                if req_db.operator.team:  # Check if team is loaded
                    resp_item.operator_team_name = req_db.operator.team.name
            response_list.append(resp_item)
        return response_list
    except Exception as e:
        logger.error(f"Error listing connection requests for user {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка получения списка заявок")


@user_requsts_router.post("/api/user/connection_requests", response_model=ConnectionRequestResponse,
                          status_code=status.HTTP_201_CREATED)
async def create_connection_request(
        payload: ConnectionRequestCreate, db: AsyncSession = Depends(get_db),
        user_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency, models.User): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                         "Требуется авторизация пользователя")
    current_user: models.User = user_dependency
    admin_fio_for_log = current_user.fio

    try:
        request_data = payload.model_dump()

        if request_data.get('supervisor_id'):
            supervisor_db = await db.get(models.Supervisor, request_data['supervisor_id'])
            if not supervisor_db: raise HTTPException(status.HTTP_404_NOT_FOUND,
                                                      f"Супервайзер ID {request_data['supervisor_id']} не найден.")
            if hasattr(supervisor_db,
                       'team_id') and current_user.team_id and supervisor_db.team_id != current_user.team_id:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Выбранный супервайзер не из вашей команды.")

        new_request_db = models.ConnectionRequest(
            **request_data,
            operator_id=current_user.id,
            status=models.ConnectionRequestStatusEnum.NEW,
            created_at=datetime.now(timezone.utc)
        )
        db.add(new_request_db)
        await db.commit()
        # We need to refresh to get the ID and potentially relationships for the response
        # The helper function _build_full_connection_request_response will handle refreshing if necessary

        # Re-fetch with relationships for the response
        # It's often cleaner to fetch the full object again if relationships are complex
        # or rely on a helper that ensures all data is present.
        stmt_new = select(models.ConnectionRequest).options(
            selectinload(models.ConnectionRequest.supervisor),
            selectinload(models.ConnectionRequest.operator).selectinload(models.User.team)
        ).filter_by(id=new_request_db.id)

        full_new_request_db = (await db.execute(stmt_new)).scalar_one()

        return await _build_full_connection_request_response(db, full_new_request_db)

    except ValidationError as e_val:
        logger.warning(f"Validation error creating connection request by user {admin_fio_for_log}: {e_val.errors()}")
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=jsonable_encoder(e_val.errors()))
    except HTTPException as he:
        await db.rollback();
        raise he
    except Exception as e:
        await db.rollback();
        logger.error(f"Error creating conn request for user {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Внутренняя ошибка сервера при создании заявки")


@user_requsts_router.get("/api/user/connection_requests/{request_id}", response_model=ConnectionRequestResponse)
async def get_my_connection_request(
        request_id: int, db: AsyncSession = Depends(get_db),
        user_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency, models.User): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                         "Требуется авторизация пользователя")
    current_user: models.User = user_dependency

    stmt = select(models.ConnectionRequest).options(
        selectinload(models.ConnectionRequest.supervisor),
        selectinload(models.ConnectionRequest.operator).selectinload(models.User.team)
    ).filter_by(id=request_id, operator_id=current_user.id)
    request_db_obj = (await db.execute(stmt)).scalar_one_or_none()

    if not request_db_obj:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена или у вас нет доступа")

    return await _build_full_connection_request_response(db, request_db_obj)


@user_requsts_router.put("/api/user/connection_requests/{request_id}", response_model=ConnectionRequestResponse)
async def update_my_connection_request(
        request_id: int, payload: ConnectionRequestUpdate, db: AsyncSession = Depends(get_db),
        user_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency, models.User): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                         "Требуется авторизация пользователя")
    current_user: models.User = user_dependency
    admin_fio_for_log = current_user.fio

    # Get the existing request object first, without deep loading initially for performance.
    # Deep loading will happen in _build_full_connection_request_response or if refresh is needed.
    req_db_obj = await db.get(models.ConnectionRequest, request_id)

    if not req_db_obj or req_db_obj.operator_id != current_user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена или у вас нет доступа")
    if req_db_obj.status != models.ConnectionRequestStatusEnum.NEEDS_REWORK:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"Заявку в статусе '{req_db_obj.status.value}' нельзя редактировать.")

    update_payload_dict = payload.model_dump(exclude_unset=True)
    if not update_payload_dict:
        # Fetch with full details for response if no changes
        stmt_current = select(models.ConnectionRequest).options(
            selectinload(models.ConnectionRequest.supervisor),
            selectinload(models.ConnectionRequest.operator).selectinload(models.User.team)
        ).filter_by(id=request_id)
        current_req_db_obj_for_response = (await db.execute(stmt_current)).scalar_one()
        return await _build_full_connection_request_response(db, current_req_db_obj_for_response)

    changed_fields = False
    if 'supervisor_id' in update_payload_dict and update_payload_dict['supervisor_id'] is not None:
        supervisor_db = await db.get(models.Supervisor, update_payload_dict['supervisor_id'])
        if not supervisor_db: raise HTTPException(status.HTTP_404_NOT_FOUND,
                                                  f"Супервайзер ID {update_payload_dict['supervisor_id']} не найден.")
        if hasattr(supervisor_db, 'team_id') and current_user.team_id and supervisor_db.team_id != current_user.team_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Выбранный супервайзер не из вашей команды.")

    try:
        validated_update_data = ConnectionRequestUpdate.model_validate(update_payload_dict)
        final_payload_for_db = validated_update_data.model_dump(exclude_unset=True)

    except ValidationError as e_val:
        logger.warning(
            f"Validation error updating connection request {request_id} by user {admin_fio_for_log}: {e_val.errors()}")
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=jsonable_encoder(e_val.errors()))

    for key, value in final_payload_for_db.items():
        if hasattr(req_db_obj, key) and getattr(req_db_obj, key) != value:
            setattr(req_db_obj, key, value);
            changed_fields = True

    if changed_fields:
        req_db_obj.status = models.ConnectionRequestStatusEnum.NEW
        req_db_obj.admin_notes = None;
        req_db_obj.cancel_reason = None;
        req_db_obj.processed_at = None
        try:
            await db.commit();
            # After commit, the req_db_obj might be "stale" or relationships not loaded for the response.
            # Re-fetch the object with all necessary relationships for the response.
            stmt_updated = select(models.ConnectionRequest).options(
                selectinload(models.ConnectionRequest.supervisor),
                selectinload(models.ConnectionRequest.operator).selectinload(models.User.team)
            ).filter_by(id=req_db_obj.id)
            updated_req_db_obj_for_response = (await db.execute(stmt_updated)).scalar_one()

        except Exception as e:
            await db.rollback();
            logger.error(f"Error updating conn request {request_id} by user {admin_fio_for_log}: {e}", exc_info=True)
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR,
                                "Внутренняя ошибка сервера при обновлении заявки")
    else:  # If no fields were changed, use the already fetched object for response
        updated_req_db_obj_for_response = req_db_obj

    return await _build_full_connection_request_response(db, updated_req_db_obj_for_response)


@user_requsts_router.post("/api/user/connection_requests/{request_id}/cancel", response_model=SimpleSuccessResponse)
async def cancel_my_connection_request(
        request_id: int, db: AsyncSession = Depends(get_db),
        user_dependency: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    if not isinstance(user_dependency, models.User): raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                                                         "Требуется авторизация пользователя")
    current_user: models.User = user_dependency
    admin_fio_for_log = current_user.fio

    req_db_obj = await db.get(models.ConnectionRequest, request_id)
    if not req_db_obj or req_db_obj.operator_id != current_user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена или у вас нет доступа")

    allowed_to_cancel = [models.ConnectionRequestStatusEnum.NEW, models.ConnectionRequestStatusEnum.PROCESSING,
                         models.ConnectionRequestStatusEnum.NEEDS_REWORK]
    if req_db_obj.status not in allowed_to_cancel:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"Заявку в статусе '{req_db_obj.status.value}' нельзя отменить.")
    try:
        req_db_obj.status = models.ConnectionRequestStatusEnum.CANCELLED
        req_db_obj.processed_at = datetime.now(timezone.utc)
        req_db_obj.cancel_reason = "Отменено пользователем"
        await db.commit()
        return SimpleSuccessResponse(message="Заявка успешно отменена.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Error cancelling conn request {request_id} by user {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка при отмене заявки")