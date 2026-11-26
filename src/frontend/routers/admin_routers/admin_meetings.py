# --- START OF FILE admin_meetings.py ---

from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, Query)
from fastapi.responses import HTMLResponse, JSONResponse
import os
import sys
import traceback
from typing import List, Dict, Any, Optional, Union, Set
from datetime import datetime, timezone, date, timedelta
import asyncio

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import func as sql_func, desc, asc, or_, and_, update, delete, case, select

from pydantic import BaseModel, Field, field_validator, ConfigDict, ValidationError

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from secur import (get_db, get_current_admin, templates)
import models

import logging

logger = logging.getLogger(__name__)

admin_meetings_router = APIRouter()


# --- Pydantic Модели (как были) ---
class SimpleSuccessResponse(BaseModel):
    success: bool = True;
    message: Optional[str] = None


class MeetingBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=255);
    description: Optional[str] = None
    status: models.MeetingStatusEnum;
    start_time: datetime;
    meeting_link: Optional[str] = None

    @field_validator('start_time', mode='before')
    @classmethod
    def ensure_timezone_aware_start(cls, v: Any) -> datetime:
        if isinstance(v, datetime): return v.astimezone(timezone.utc) if v.tzinfo else v.replace(tzinfo=timezone.utc)
        if isinstance(v, str):
            try:
                dt = datetime.fromisoformat(v.replace('Z', '+00:00'))
                return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                raise ValueError("Invalid datetime format for start_time")
        raise ValueError("start_time must be a datetime object or an ISO 8601 string")

    model_config = ConfigDict(from_attributes=True)


class MeetingCreate(MeetingBase):
    target_user_ids: Optional[List[int]] = Field(None)


class MeetingUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255);
    description: Optional[str] = None
    status: Optional[models.MeetingStatusEnum] = None;
    start_time: Optional[datetime] = None
    meeting_link: Optional[str] = None

    @field_validator('start_time', mode='before')
    @classmethod
    def ensure_timezone_aware_start_update(cls, v: Any) -> Optional[datetime]:
        if v is None: return v
        return MeetingBase.ensure_timezone_aware_start(v)


class SimpleAdminResponse(BaseModel):
    id: int;
    fio: str;
    model_config = ConfigDict(from_attributes=True)


class MeetingResponse(BaseModel):
    id: int;
    team_id: int;
    creator_admin_id: Optional[int] = None
    created_at: datetime;
    updated_at: datetime;
    name: str
    description: Optional[str] = None;
    status: models.MeetingStatusEnum
    start_time: datetime;
    end_time: Optional[datetime] = None
    meeting_link: Optional[str] = None
    creator_admin: Optional[SimpleAdminResponse] = None
    attendees_count: int = 0;
    attended_count: int = 0;
    left_on_time_count: int = 0
    model_config = ConfigDict(from_attributes=True)


class MeetingParticipant(BaseModel):
    user_id: int;
    user_fio: str;
    attended: bool;
    left_on_time: bool
    model_config = ConfigDict(from_attributes=True)


class MeetingDetailsResponse(MeetingResponse):
    participants: List[MeetingParticipant] = []


class AttendanceUpdateItem(BaseModel):
    user_id: int = Field(..., ge=1);
    attended: bool;
    left_on_time: bool


class UpdateAttendancePayload(BaseModel):
    updates: List[AttendanceUpdateItem]


class SimpleUserTeamResponse(BaseModel):
    id: int;
    fio: str;
    is_intern: bool
    model_config = ConfigDict(from_attributes=True)


# --- Основной Роут для Страницы ---
@admin_meetings_router.get("/admin/meetings", response_class=HTMLResponse, summary="Страница управления Планёрками")
async def get_meetings_page(
        request: Request, db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): return admin_dependency_obj
    current_admin: models.Admin = admin_dependency_obj

    team_id = current_admin.team_id
    admin_fio_for_log = current_admin.fio  # Сохраняем FIO для логгирования

    if not team_id:
        logger.warning(f"Admin {admin_fio_for_log} has no team for meetings page.")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Администратор не привязан к команде.")
    try:
        team_users_stmt = select(models.User.id, models.User.fio, models.User.is_intern) \
            .filter(models.User.team_id == team_id).order_by(models.User.fio)
        team_users_result = await db.execute(team_users_stmt)
        team_users_list = [{"id": u.id, "fio": u.fio, "is_intern": u.is_intern} for u in
                           team_users_result.mappings().all()]

        context = {
            "request": request, "admin_name": admin_fio_for_log,
            "meeting_statuses": [{"value": e.value, "text": e.name.replace("_", " ").capitalize()} for e in
                                 models.MeetingStatusEnum],
            "team_users": team_users_list
        }
        return templates.TemplateResponse("admin_meetings.html", context)
    except Exception as e:  # Общий обработчик ошибок для этого роута
        logger.error(f"Error on meetings page for admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Внутренняя ошибка сервера при загрузке страницы.")


# --- API Endpoints ---
@admin_meetings_router.get("/api/admin/meetings/", response_model=List[MeetingResponse],
                           summary="Получить список планёрок")
async def get_meetings_list(
        start_date: Optional[date] = Query(None), end_date: Optional[date] = Query(None),
        status_filter: Optional[models.MeetingStatusEnum] = Query(None, alias="status"),
        db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    team_id = current_admin.team_id
    admin_fio_for_log = current_admin.fio

    if not team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                        detail="Администратор не привязан к команде.")

    try:
        stmt = select(models.Meeting).options(selectinload(models.Meeting.creator_admin)) \
            .filter(models.Meeting.team_id == team_id)
        if start_date: stmt = stmt.filter(
            models.Meeting.start_time >= datetime.combine(start_date, datetime.min.time()).replace(tzinfo=timezone.utc))
        if end_date: stmt = stmt.filter(
            models.Meeting.start_time <= datetime.combine(end_date, datetime.max.time().replace(microsecond=0)).replace(
                tzinfo=timezone.utc))
        if status_filter: stmt = stmt.filter(models.Meeting.status == status_filter)
        now_utc = datetime.now(timezone.utc)
        stmt = stmt.order_by(desc(models.Meeting.start_time >= now_utc), desc(models.Meeting.start_time))

        meetings_db = (await db.execute(stmt)).scalars().all()
        response_list = []
        for meeting_db_obj in meetings_db:
            counts_stmt = select(
                sql_func.count(models.meeting_attendance.c.user_id).label("total"),
                sql_func.sum(case((models.meeting_attendance.c.attended == True, 1), else_=0)).label("attended"),
                sql_func.sum(case((models.meeting_attendance.c.left_on_time == True, 1), else_=0)).label("left_on_time")
            ).filter(models.meeting_attendance.c.meeting_id == meeting_db_obj.id)
            counts_result = (await db.execute(counts_stmt)).first()
            meeting_resp = MeetingResponse.model_validate(meeting_db_obj)
            meeting_resp.attendees_count = counts_result.total if counts_result else 0
            meeting_resp.attended_count = counts_result.attended if counts_result else 0
            meeting_resp.left_on_time_count = counts_result.left_on_time if counts_result else 0
            response_list.append(meeting_resp)
        return response_list
    except Exception as e:
        logger.error(f"Error fetching meetings list for team {team_id} (admin: {admin_fio_for_log}): {e}",
                     exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка получения списка планёрок")


@admin_meetings_router.post("/api/admin/meetings/", response_model=MeetingResponse, status_code=status.HTTP_201_CREATED,
                            summary="Создать новую планёрку")
async def create_meeting(
        meeting_data: MeetingCreate, db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    team_id = current_admin.team_id
    admin_fio_for_log = current_admin.fio  # Сохраняем FIO для безопасного логгирования

    if not team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                        detail="Администратор не привязан к команде.")

    target_user_ids_payload = meeting_data.target_user_ids

    new_meeting_db: Optional[models.Meeting] = None  # Для доступа в finally, если нужно

    try:
        start_time_utc = meeting_data.start_time  # Уже UTC из Pydantic
        new_meeting_db = models.Meeting(
            name=meeting_data.name, description=meeting_data.description,
            status=meeting_data.status, start_time=start_time_utc,
            meeting_link=meeting_data.meeting_link, team_id=team_id,
            creator_admin_id=current_admin.id, end_time=None,
            created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)
        )
        db.add(new_meeting_db)
        await db.flush()

        user_ids_to_assign: Set[int] = set()
        if target_user_ids_payload:
            valid_users_stmt = select(models.User.id).filter(
                models.User.id.in_(target_user_ids_payload),
                models.User.team_id == team_id, models.User.is_intern == False
            )
            valid_users_list_from_db = (await db.execute(valid_users_stmt)).scalars().all()  # Это список
            valid_user_ids_in_request = set(valid_users_list_from_db)  # Теперь это множество

            invalid_ids = set(target_user_ids_payload) - valid_user_ids_in_request
            if invalid_ids: logger.warning(
                f"Invalid/cross-team user IDs for meeting (to be {new_meeting_db.id if new_meeting_db else 'N/A'}): {invalid_ids}. Ignored.")
            user_ids_to_assign = valid_user_ids_in_request
        else:
            team_users_stmt = select(models.User.id).filter_by(team_id=team_id, is_intern=False)
            user_ids_to_assign = set((await db.execute(team_users_stmt)).scalars().all())

        if user_ids_to_assign:
            attendance_records = [
                {"meeting_id": new_meeting_db.id, "user_id": user_id, "attended": False, "left_on_time": False} for
                user_id in user_ids_to_assign]
            if attendance_records:
                await db.execute(models.meeting_attendance.insert(), attendance_records)

        await db.commit()
        await db.refresh(new_meeting_db)
        if new_meeting_db.creator_admin_id:
            await db.refresh(new_meeting_db, attribute_names=['creator_admin'])

        counts_stmt = select(
            sql_func.count(models.meeting_attendance.c.user_id).label("total"),
            sql_func.sum(case((models.meeting_attendance.c.attended == True, 1), else_=0)).label("attended"),
            sql_func.sum(case((models.meeting_attendance.c.left_on_time == True, 1), else_=0)).label("left_on_time")
        ).filter(models.meeting_attendance.c.meeting_id == new_meeting_db.id)
        counts_res = (await db.execute(counts_stmt)).first()

        meeting_resp = MeetingResponse.model_validate(new_meeting_db)
        meeting_resp.attendees_count = counts_res.total if counts_res else 0
        meeting_resp.attended_count = counts_res.attended if counts_res else 0
        meeting_resp.left_on_time_count = counts_res.left_on_time if counts_res else 0
        return meeting_resp
    except HTTPException as he:
        await db.rollback(); raise he
    except Exception as e:
        await db.rollback()
        logger.error(f"Error creating meeting by admin {admin_fio_for_log}: {e}",
                     exc_info=True)  # Используем сохраненное FIO
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Ошибка БД (создание планёрки).")


@admin_meetings_router.get("/api/admin/meetings/{meeting_id}", response_model=MeetingDetailsResponse,
                           summary="Детали планёрки и участники")
async def get_meeting_details(
        meeting_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    team_id = current_admin.team_id
    admin_fio_for_log = current_admin.fio

    meeting_db_obj = await db.get(models.Meeting, meeting_id, options=[selectinload(models.Meeting.creator_admin)])
    if not meeting_db_obj or meeting_db_obj.team_id != team_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="Планёрка не найдена или не принадлежит вашей команде.")

    attendance_stmt = select(models.User.id, models.User.fio, models.meeting_attendance.c.attended,
                             models.meeting_attendance.c.left_on_time) \
        .join(models.meeting_attendance, models.User.id == models.meeting_attendance.c.user_id) \
        .filter(models.meeting_attendance.c.meeting_id == meeting_id).order_by(models.User.fio)
    attendance_res = await db.execute(attendance_stmt)

    participants_list = [
        MeetingParticipant(user_id=att.id, user_fio=att.fio, attended=att.attended, left_on_time=att.left_on_time)
        for att in attendance_res.mappings().all()]

    base_meeting_resp = MeetingResponse.model_validate(meeting_db_obj)
    details_response = MeetingDetailsResponse(
        **base_meeting_resp.model_dump(exclude={'attendees_count', 'attended_count', 'left_on_time_count'}),
        participants=participants_list
    )
    details_response.attendees_count = len(participants_list)
    details_response.attended_count = sum(1 for p in participants_list if p.attended)
    details_response.left_on_time_count = sum(1 for p in participants_list if p.left_on_time)
    return details_response


@admin_meetings_router.put("/api/admin/meetings/{meeting_id}", response_model=MeetingResponse,
                           summary="Обновить данные планёрки")
async def update_meeting(
        meeting_id: int, meeting_data: MeetingUpdate, db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    team_id = current_admin.team_id
    admin_fio_for_log = current_admin.fio

    meeting_db_obj = await db.get(models.Meeting, meeting_id, options=[selectinload(models.Meeting.creator_admin)])
    if not meeting_db_obj or meeting_db_obj.team_id != team_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Планёрка не найдена/не в команде.")
    if meeting_db_obj.end_time is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Нельзя редактировать завершенную планёрку.")

    update_payload = meeting_data.model_dump(exclude_unset=True)
    if not update_payload: return MeetingResponse.model_validate(meeting_db_obj)

    if 'start_time' in update_payload and meeting_db_obj.end_time and \
            update_payload['start_time'].astimezone(timezone.utc) >= meeting_db_obj.end_time.astimezone(timezone.utc):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Время начала не может быть позже или равно времени окончания.")

    changed = False
    for key, value in update_payload.items():
        if hasattr(meeting_db_obj, key) and getattr(meeting_db_obj, key) != value:
            if isinstance(value, datetime): value = value.astimezone(timezone.utc)
            setattr(meeting_db_obj, key, value);
            changed = True

    if changed:
        meeting_db_obj.updated_at = datetime.now(timezone.utc)
    else:
        return MeetingResponse.model_validate(meeting_db_obj)

    try:
        await db.commit();
        await db.refresh(meeting_db_obj)
        if meeting_db_obj.creator_admin: await db.refresh(meeting_db_obj.creator_admin)

        counts_stmt = select(sql_func.count().label("total"),
                             sql_func.sum(case((models.meeting_attendance.c.attended, 1), else_=0)).label("attended"),
                             sql_func.sum(case((models.meeting_attendance.c.left_on_time, 1), else_=0)).label(
                                 "left_on_time")).filter(models.meeting_attendance.c.meeting_id == meeting_db_obj.id)
        counts = (await db.execute(counts_stmt)).first()
        resp = MeetingResponse.model_validate(meeting_db_obj)
        resp.attendees_count = counts.total if counts else 0;
        resp.attended_count = counts.attended if counts else 0;
        resp.left_on_time_count = counts.left_on_time if counts else 0
        return resp
    except Exception as e:
        await db.rollback();
        logger.error(f"Err updating meeting {meeting_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка БД (обновление планёрки).")


@admin_meetings_router.post("/api/admin/meetings/{meeting_id}/finish", response_model=MeetingResponse,
                            summary="Завершить планёрку")
async def finish_meeting(
        meeting_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    team_id = current_admin.team_id
    admin_fio_for_log = current_admin.fio

    meeting_db_obj = await db.get(models.Meeting, meeting_id, options=[selectinload(models.Meeting.creator_admin)])
    if not meeting_db_obj or meeting_db_obj.team_id != team_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Планёрка не найдена/не в команде.")
    if meeting_db_obj.end_time is not None: raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                                                detail="Планёрка уже завершена.")

    now_utc = datetime.now(timezone.utc)
    if now_utc <= meeting_db_obj.start_time.astimezone(timezone.utc):  # Приводим start_time к aware UTC для сравнения
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Нельзя завершить планёрку до её начала.")

    meeting_db_obj.end_time = now_utc;
    meeting_db_obj.updated_at = now_utc
    try:
        await db.commit();
        await db.refresh(meeting_db_obj)
        if meeting_db_obj.creator_admin: await db.refresh(meeting_db_obj.creator_admin)

        counts_stmt = select(sql_func.count().label("total"),
                             sql_func.sum(case((models.meeting_attendance.c.attended, 1), else_=0)).label("attended"),
                             sql_func.sum(case((models.meeting_attendance.c.left_on_time, 1), else_=0)).label(
                                 "left_on_time")).filter(models.meeting_attendance.c.meeting_id == meeting_db_obj.id)
        counts = (await db.execute(counts_stmt)).first()
        resp = MeetingResponse.model_validate(meeting_db_obj)
        resp.attendees_count = counts.total if counts else 0;
        resp.attended_count = counts.attended if counts else 0;
        resp.left_on_time_count = counts.left_on_time if counts else 0
        return resp
    except Exception as e:
        await db.rollback();
        logger.error(f"Err finishing meeting {meeting_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка БД (завершение планёрки).")


@admin_meetings_router.delete("/api/admin/meetings/{meeting_id}", status_code=status.HTTP_204_NO_CONTENT,
                              summary="Удалить планёрку")
async def delete_meeting(
        meeting_id: int, db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    team_id = current_admin.team_id
    admin_fio_for_log = current_admin.fio

    meeting_db_obj = await db.get(models.Meeting, meeting_id)
    if not meeting_db_obj or meeting_db_obj.team_id != team_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Планёрка не найдена/не в команде.")
    try:
        del_att_stmt = delete(models.meeting_attendance).where(models.meeting_attendance.c.meeting_id == meeting_id)
        await db.execute(del_att_stmt)
        await db.delete(meeting_db_obj)
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        await db.rollback();
        logger.error(f"Err deleting meeting {meeting_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка БД (удаление планёрки).")


@admin_meetings_router.delete("/api/admin/meetings/all", response_model=SimpleSuccessResponse,
                              summary="Удалить ВСЕ планёрки команды")
async def delete_all_meetings(
        db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    admin_fio_for_log = current_admin.fio  # Сохраняем FIO для логгирования
    if current_admin.permission_level < 2:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Недостаточно прав для массового удаления.")
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                        detail="Администратор не привязан к команде.")

    try:
        meeting_ids_stmt = select(models.Meeting.id).filter(models.Meeting.team_id == team_id)
        meeting_ids_list = (await db.execute(meeting_ids_stmt)).scalars().all()
        if not meeting_ids_list: return SimpleSuccessResponse(success=True,
                                                              message="В команде нет планёрок для удаления.")

        del_att_stmt = delete(models.meeting_attendance).where(
            models.meeting_attendance.c.meeting_id.in_(meeting_ids_list))
        att_res = await db.execute(del_att_stmt)
        del_meet_stmt = delete(models.Meeting).where(models.Meeting.id.in_(meeting_ids_list))
        meet_res = await db.execute(del_meet_stmt)
        await db.commit()
        logger.info(
            f"Admin {admin_fio_for_log} deleted {meet_res.rowcount} meetings and {att_res.rowcount} attendance for team {team_id}.")
        return SimpleSuccessResponse(success=True, message=f"Все ({meet_res.rowcount}) планёрки команды удалены.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Err deleting all meetings for team {team_id} by admin {admin_fio_for_log}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка БД (массовое удаление).")


@admin_meetings_router.put("/api/admin/meetings/{meeting_id}/attendance", response_model=SimpleSuccessResponse,
                           summary="Обновить статус присутствия")
async def update_meeting_attendance(
        meeting_id: int, payload: UpdateAttendancePayload, db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    team_id = current_admin.team_id
    admin_fio_for_log = current_admin.fio  # Сохраняем FIO

    meeting_exists = (
        await db.execute(select(models.Meeting.id).filter_by(id=meeting_id, team_id=team_id))).scalar_one_or_none()
    if not meeting_exists: raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                               detail="Планёрка не найдена/не в команде.")
    if not payload.updates: return SimpleSuccessResponse(success=True, message="Нет данных для обновления.")

    user_ids_in_payload = {item.user_id for item in payload.updates}
    valid_users_stmt = select(models.User.id).filter(models.User.id.in_(user_ids_in_payload),
                                                     models.User.team_id == team_id)
    valid_user_ids = set((await db.execute(valid_users_stmt)).scalars().all())

    updated_count = 0
    try:
        for update_item in payload.updates:
            if update_item.user_id not in valid_user_ids:
                logger.warning(
                    f"Skipping attendance update for invalid/cross-team user {update_item.user_id} in meeting {meeting_id}.")
                continue
            stmt = update(models.meeting_attendance).where(
                models.meeting_attendance.c.meeting_id == meeting_id,
                models.meeting_attendance.c.user_id == update_item.user_id
            ).values(attended=update_item.attended,
                     left_on_time=update_item.left_on_time if update_item.attended else False)
            result = await db.execute(stmt)  # SQLAlchemy 2.0 execute returns a CursorResult
            if result.rowcount > 0: updated_count += 1  # rowcount is an attribute of CursorResult
        await db.commit()
        return SimpleSuccessResponse(success=True,
                                     message=f"Статус присутствия обновлен для {updated_count} участников.")
    except Exception as e:
        await db.rollback();
        logger.error(f"Err updating attendance for meeting {meeting_id} by admin {admin_fio_for_log}: {e}",
                     exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка БД (обновление присутствия).")


@admin_meetings_router.get("/api/admin/team_users", response_model=List[SimpleUserTeamResponse],
                           summary="Получить список пользователей команды")
async def get_team_users_for_select(
        db: AsyncSession = Depends(get_db),
        admin_dependency_obj: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(admin_dependency_obj, models.Admin): raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                                                               detail="Доступ запрещен")
    current_admin: models.Admin = admin_dependency_obj
    team_id = current_admin.team_id
    if not team_id: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                        detail="Администратор не привязан к команде.")

    stmt = select(models.User).filter(models.User.team_id == team_id).order_by(models.User.fio)
    users_db = (await db.execute(stmt)).scalars().all()
    return [SimpleUserTeamResponse.model_validate(u) for u in users_db]

# --- END OF FILE admin_meetings.py ---