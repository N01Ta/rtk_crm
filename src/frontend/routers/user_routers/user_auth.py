# --- START OF FILE user_auth.py ---

import os
import sys
from datetime import timedelta, datetime
from typing import Union

from fastapi import (status, Depends, Request, APIRouter, Form, HTTPException)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func as sql_func, select # Добавлен select
from sqlalchemy.ext.asyncio import AsyncSession # Используем AsyncSession

import logging
from sqlalchemy import text
# Adjust paths based on your actual project structure if needed
sys.path.append(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__))))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__)))))))

# Assuming secur.py is in the same directory or accessible via sys.path
from secur import (
    templates,
    get_db,  # Эта функция теперь должна быть async def и возвращать AsyncSession
    create_access_token,
    ACCESS_TOKEN_EXPIRE_MINUTES,
    USER_ACCESS_TOKEN_COOKIE_NAME
)
# Import models directly
import models  # Ensure all new models and enums are imported

logger = logging.getLogger(__name__)

user_auth_router = APIRouter()

@user_auth_router.get("/", response_class=HTMLResponse, name="user_login_page")
async def login_page(request: Request):
    response = templates.TemplateResponse("login.html", {"request": request, "msg": "Удачной смены!"})
    response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
    return response


@user_auth_router.post("/login", name="user_login_action")
async def process_login(
    request: Request,
    fullname: str = Form(...),
    password: str = Form(...),
    db: AsyncSession = Depends(get_db)  # Используем AsyncSession
):
    logger.info(f"User login attempt for FIO: {fullname}")

    # Асинхронный запрос к БД
    query = select(models.User).filter(models.User.fio == fullname)
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    role = "user"

    if not user or not (user.password == password): # !! ЗАМЕНИТЕ НА ПРОВЕРКУ ХЕША ПАРОЛЯ !!
        logger.warning(f"Failed login for user FIO: {fullname}. Invalid credentials.")
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "msg": "Неверное ФИО или пароль."},
            status_code=status.HTTP_401_UNAUTHORIZED
        )

    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    token = create_access_token(
        data={
            "sub": user.fio,
            "id": user.id,
            "role": role
            },
        expires_delta=access_token_expires
    )

    dashboard_url = "/dashboard"
    final_response = RedirectResponse(url=dashboard_url, status_code=status.HTTP_303_SEE_OTHER)

    final_response.set_cookie(
        key=USER_ACCESS_TOKEN_COOKIE_NAME,
        value=token,
        httponly=True,
        max_age=int(access_token_expires.total_seconds()),
        path="/",
        samesite="Lax",
        # secure=True, # Раскомментируйте для HTTPS в продакшене
    )

    logger.info(f"User {user.fio} (ID: {user.id}) logged in successfully. Redirecting to dashboard...")
    return final_response


@user_auth_router.get("/register", response_class=HTMLResponse, name="user_register_page")
async def register_page(request: Request, db: AsyncSession = Depends(get_db)):
    # Асинхронный запрос к БД
    query = select(models.Command).order_by(models.Command.name)
    result = await db.execute(query)
    commands = result.scalars().all()
    return templates.TemplateResponse("register.html", {"request": request, "teams": jsonable_encoder(commands)})


@user_auth_router.post("/reg", name="user_register_action")
async def process_register(
    request: Request,
    fio: str = Form(...),
    birth: str = Form(...),
    phone: str = Form(...),
    email: str = Form(...),
    tg: str = Form(...),
    passw: str = Form(...),
    code: str = Form(...),
    db: AsyncSession = Depends(get_db) # Используем AsyncSession
):
    # Асинхронные запросы к БД
    admin_query = select(models.Admin).filter(
        models.Admin.one_time_code == code, models.Admin.used_code == False
    )
    admin_result = await db.execute(admin_query)
    admin = admin_result.scalar_one_or_none()

    commands_query = select(models.Command)
    commands_result = await db.execute(commands_query)
    commands = commands_result.scalars().all()

    error_context = {"request": request, "teams": jsonable_encoder(commands)}
    if not admin:
        error_context["msg"] = "Неверный или уже использованный код регистрации"
        return templates.TemplateResponse("register.html", error_context, status_code=status.HTTP_400_BAD_REQUEST)

    user_exists_query = select(models.User.id).filter(models.User.fio == fio)
    user_exists_result = await db.execute(user_exists_query)
    user_exists = user_exists_result.scalar_one_or_none()

    if user_exists:
        error_context["msg"] = "Пользователь с таким ФИО уже зарегистрирован"
        return templates.TemplateResponse("register.html", error_context, status_code=status.HTTP_409_CONFLICT)
    try:
        hashed_password = passw # !! ЗАМЕНИТЕ ЭТО НА ХЕШИРОВАНИЕ ПАРОЛЯ !!

        user = models.User(
            fio=fio,
            team_id=admin.team_id,
            password=hashed_password,
            mentor_admin_id=admin.id,
            admin_fio=admin.fio, # Поле admin_fio можно убрать, если оно больше не нужно
            date_of_birth=birth,
            phone_number=phone,
            mail=email,
            tg_account=tg,
            is_intern=True
        )
        admin.used_code = True
        db.add(user)
        db.add(admin) # Добавляем измененного админа в сессию

        sequence_name = "users_id_seq"
        table_name = "users"

        get_max_id_stmt = text(f"SELECT COALESCE(MAX(id), 0) FROM {table_name}")
        max_id_result = await db.execute(get_max_id_stmt)  # Выполняем через сессию
        max_id = max_id_result.scalar_one()

        next_val_for_sequence = max_id + 1

        # Проверка, нужно ли вообще обновлять последовательность (опционально, для оптимизации)
        # current_seq_val_stmt = text(f"SELECT last_value FROM {sequence_name}") # Зависит от СУБД, как получить текущее значение
        # current_seq_val_res = await db.execute(current_seq_val_stmt)
        # current_seq_val = current_seq_val_res.scalar_one()
        # if current_seq_val < next_val_for_sequence:

        set_sequence_stmt = text(f"SELECT setval(:seq_name, :next_val, false)")
        await db.execute(set_sequence_stmt, {"seq_name": sequence_name, "next_val": next_val_for_sequence})
        logger.info(
            f"Sequence '{sequence_name}' for table '{table_name}' was re-checked and set to start from {next_val_for_sequence} before user registration.")

        await db.flush() # Получаем user.id и фиксируем изменения admin перед коммитом

        # --- Назначаем программу адаптации ---
        # Убедитесь, что models.assign_user_to_adaptation также асинхронна
        try:
            # Предполагаем, что assign_user_to_adaptation теперь async def
            await models.assign_user_to_adaptation(db, user.id, admin.team_id)
            logger.info(f"Attempted to assign user {user.id} to adaptation program for team {admin.team_id}.")
        except Exception as assign_err:
            logger.error(f"Warning: Could not auto-assign user {fio} to Adaptation program: {assign_err}", exc_info=True)

        await db.commit() # Коммитим пользователя, админа и статусы задач (если были)
        logger.info(f"User {fio} (ID: {user.id}) registered successfully by admin {admin.fio} (ID: {admin.id}).")
        return templates.TemplateResponse("login.html",
                                          {"request": request, "msg": "Регистрация прошла успешно. Войдите."})
    except Exception as e:
        await db.rollback() # Откатываем транзакцию при ошибке
        logger.error(f"Error during registration for FIO {fio}: {e}", exc_info=True)
        error_context["msg"] = f"Произошла ошибка при регистрации: {e}"
        return templates.TemplateResponse("register.html",
                                          error_context,
                                          status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)


@user_auth_router.get("/logout", name="user_logout")
async def user_logout(request: Request):
    logger.info(f"User logout initiated by request from: {request.client.host}")
    redirect_url = request.url_for('user_login_page')
    response = RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
    logger.info("User access token cookie deleted.")
    return response

# --- END OF FILE user_auth.py ---