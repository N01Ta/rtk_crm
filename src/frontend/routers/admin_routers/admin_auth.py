# --- START OF FILE admin_auth.py ---

import os
import sys
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status, Request, Form
# Response убран, т.к. не используется напрямую в параметрах
from fastapi.responses import HTMLResponse, RedirectResponse  # RedirectResponse уже импортирован
from sqlalchemy.ext.asyncio import AsyncSession  # Заменяем Session
from sqlalchemy import select  # Для создания запросов

# --- Add path and Import dependencies ---
# Оставляем пути как есть, если они корректны для вашего проекта
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.append(project_root)

# database.py должен предоставлять SessionLocal, который создает AsyncSession
# и engine, который является AsyncEngine
# SessionLocal импортировать не нужно, если get_db его использует
import models
from secur import (
    get_db,  # get_db теперь должен возвращать AsyncSession
    templates,
    create_access_token,
    ADMIN_ACCESS_TOKEN_COOKIE_NAME,
    ACCESS_TOKEN_EXPIRE_MINUTES,
)

import logging

logger = logging.getLogger(__name__)

admin_auth_router = APIRouter(
    prefix="/admin",  # Префикс уже есть, можно оставить или убрать, если он дублируется в app.include_router
    tags=["Admin Authentication"]
)


@admin_auth_router.get("", response_class=HTMLResponse, name="admin_login_page")
async def admin_login_page(request: Request, msg: str = "Удачной смены!"):
    # Этот роут не взаимодействует с БД, поэтому изменения минимальны
    return templates.TemplateResponse("login_admin.html", {"request": request, "msg": msg})


@admin_auth_router.post("/login", name="admin_login_action")
async def login_admin_for_access_token(
        request: Request,
        username: str = Form(..., alias="username"),  # Используем FIO как username
        password: str = Form(..., alias="password"),
        db: AsyncSession = Depends(get_db)  # Используем AsyncSession
):
    admin_fio = username  # Переименовываем для ясности, что это ФИО
    logger.info(f"Admin login attempt for FIO: {admin_fio}")

    # Асинхронный запрос к базе данных
    stmt = select(models.Admin).filter(models.Admin.fio == admin_fio)
    result = await db.execute(stmt)
    admin = result.scalar_one_or_none()  # Получаем одного админа или None

    if not admin or not (
            admin.password == password):  # Проверка пароля (в реальном приложении используйте хеширование!)
        logger.warning(f"Failed login for admin FIO: {admin_fio}. Invalid credentials.")
        # Возвращаем шаблон с сообщением об ошибке
        return templates.TemplateResponse(
            "login_admin.html",
            {"request": request, "msg": "Неверное ФИО или пароль."},
            status_code=status.HTTP_401_UNAUTHORIZED  # Статус для неверных учетных данных
        )

    # Создание токена доступа (логика остается прежней)
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={
            "sub": admin.fio,  # "subject" токена
            "id": admin.id,  # ID админа
            "role": "admin"  # Роль
        },
        expires_delta=access_token_expires
    )

    # Редирект после успешного входа
    # Убедитесь, что URL "/admin/dashboard" существует и обрабатывается
    redirect_url = request.url_for('admin_dashboard_page')  # Используем имя роута из admin.py
    final_response = RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)

    # Установка cookie в ответ
    final_response.set_cookie(
        key=ADMIN_ACCESS_TOKEN_COOKIE_NAME,
        value=access_token,
        httponly=True,  # Защита от доступа через JavaScript
        max_age=int(access_token_expires.total_seconds()),  # Время жизни cookie в секундах
        path="/",  # Cookie доступен для всего домена
        # secure=True, # Используйте True для HTTPS в продакшене
        # samesite="Lax", # Или "Strict" для лучшей защиты от CSRF
    )

    logger.info(f"Admin {admin.fio} (ID: {admin.id}) logged in successfully. Redirecting to dashboard...")
    return final_response


@admin_auth_router.get("/logout", name="admin_logout")
async def admin_logout(request: Request):
    logger.info(
        f"Admin logout initiated by request from: {request.client.host if request.client else 'Unknown client'}")

    # Редирект на страницу входа админа
    try:
        # Пытаемся получить URL по имени роута
        redirect_url = request.url_for('admin_login_page')
    except Exception as e:
        # Если имя роута не найдено (например, опечатка или он не определен),
        # используем жестко заданный URL как запасной вариант.
        logger.error(f"Could not find URL for 'admin_login_page', falling back to '/admin'. Error: {e}")
        redirect_url = "/admin"

    response = RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)

    # Удаление cookie
    response.delete_cookie(ADMIN_ACCESS_TOKEN_COOKIE_NAME, path="/")
    logger.info("Admin session cookie deleted.")

    return response

# --- END OF FILE admin_auth.py ---