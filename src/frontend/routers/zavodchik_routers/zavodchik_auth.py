import os
import sys
from datetime import timedelta # date не используется здесь напрямую
from typing import Union # Добавлен Union для типизации

from fastapi import (status, Depends, Request, APIRouter, Form)
from fastapi.encoders import jsonable_encoder # Не используется в этом файле напрямую
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select # Добавлен select для SQLAlchemy 2.0+
from sqlalchemy.ext.asyncio import AsyncSession # *** ИЗМЕНЕНО: AsyncSession ***

# Adjust paths based on your actual project structure if needed
sys.path.append(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__))))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__)))))))

# Assuming secur.py is in the same directory or accessible via sys.path
from secur import (
    templates,
    get_db,  # Эта функция теперь должна быть async def и возвращать AsyncSession
    create_access_token,
    ACCESS_TOKEN_EXPIRE_MINUTES,
    USER_ACCESS_TOKEN_COOKIE_NAME # Используем общую куку для юзера и заводчика
)
# Import models directly
import models

import logging # Добавлено логирование
logger = logging.getLogger(__name__) # Добавлено логирование

zavodchik_auth_router = APIRouter()


@zavodchik_auth_router.get("/login_zavodchik", response_class=HTMLResponse)
async def login_page_zavodchik(request: Request): # Переименовал для ясности, что это страница заводчика
    response = templates.TemplateResponse("login_zavodchik.html", {"request": request})
    # Удаляем общую куку пользователя, если она была
    response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
    # На всякий случай, если были старые специфичные куки (хотя сейчас не используются)
    response.delete_cookie("access_token_zavodchik", path="/") # Пример старой куки
    return response


@zavodchik_auth_router.post("/login_zavodchik")
async def process_login_zavodchik( # Переименовал для ясности
    request: Request,
    fullname: str = Form(...),
    password: str = Form(...),
    db: AsyncSession = Depends(get_db) # *** ИЗМЕНЕНО: AsyncSession ***
):
    logger.info(f"Zavodchik login attempt for FIO: {fullname}")

    # *** ИЗМЕНЕНО: Асинхронный запрос к БД ***
    query = select(models.Zavodchik).filter(models.Zavodchik.fio == fullname)
    result = await db.execute(query)
    zavodchik = result.scalar_one_or_none()

    # Проверка пароля (!! ЗАМЕНИТЕ НА ПРОВЕРКУ ХЕША ПАРОЛЯ В ПРОДАКШЕНЕ !!)
    if not zavodchik or not (zavodchik.password == password):
        logger.warning(f"Failed login for zavodchik FIO: {fullname}. Invalid credentials.")
        return templates.TemplateResponse(
            "login_zavodchik.html",
            {"request": request, "msg": "Неверный логин или пароль."},
            status_code=status.HTTP_401_UNAUTHORIZED # Возвращаем корректный статус при ошибке
        )

    # Если аутентификация успешна
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    token = create_access_token(
        data={
            "sub": zavodchik.fio, # sub - это ФИО, как и для пользователя
            "id": zavodchik.id,   # id - это ID заводчика
            "role": "zavodchik"   # Явно указываем роль
        },
        expires_delta=access_token_expires
    )

    dashboard_url = "/zavodchik/panel" # URL панели заводчика
    final_response = RedirectResponse(url=dashboard_url, status_code=status.HTTP_303_SEE_OTHER)

    # Используем USER_ACCESS_TOKEN_COOKIE_NAME, т.к. get_current_zavodchik читает именно эту куку
    final_response.set_cookie(
        key=USER_ACCESS_TOKEN_COOKIE_NAME,
        value=token,
        httponly=True,
        max_age=int(access_token_expires.total_seconds()),
        path="/", # Кука доступна для всего сайта
        samesite="Lax",
        # secure=True, # Раскомментируйте для HTTPS в продакшене
    )

    logger.info(f"Zavodchik {zavodchik.fio} (ID: {zavodchik.id}) logged in successfully. Redirecting to panel.")
    return final_response