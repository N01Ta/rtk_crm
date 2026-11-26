import os
import sys
from dotenv import load_dotenv

load_dotenv()
from datetime import datetime, timedelta, timezone
from typing import Optional, Union, Any, Dict
from fastapi.responses import HTMLResponse
from fastapi import Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer
from fastapi.templating import Jinja2Templates
from jose import JWTError, jwt
#from passlib.context import CryptContext
from sqlalchemy.orm import selectinload # selectinload используется с AsyncSession

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
# --- Добавляем путь к корневой папке проекта ---
parent_parent_dir_name = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.append(parent_parent_dir_name + "/database")

# --- Импорты моделей и базы данных ---
from database import SessionLocal, engine # SessionLocal - это async_sessionmaker
import models

# --- Настройка логирования ---
import logging

logger = logging.getLogger(__name__)

# --- Конфигурация ---
SECRET_KEY = os.environ["SECRET_KEY"]  # ВАШ КЛЮЧ
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7  # 7 дней

# --- Имена Cookie ---
ADMIN_ACCESS_TOKEN_COOKIE_NAME = "access_token_admin"
USER_ACCESS_TOKEN_COOKIE_NAME = "access_token_user"  # Для User и Zavodchik
CREATOR_ACCESS_TOKEN_COOKIE_NAME = "access_token_creator"

# --- Настройка шаблонов ---
parent_dir_name = os.path.dirname(os.path.realpath(__file__))
templates = Jinja2Templates(directory=f"{parent_dir_name}/routers/templates")


# --- Контекст хеширования (опционально) ---
# pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# --- Зависимость для получения сессии БД ---
async def get_db():
    async with SessionLocal() as session: # SessionLocal() теперь создает AsyncSession
        try:
            yield session
        except Exception as e:
            logger.error(f"Database session error: {e}", exc_info=True) # Log the error
            await session.rollback()
            raise # Re-raise after rollback to ensure FastAPI handles it


# --- Функция создания JWT токена (без изменений) ---
def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire, "iat": datetime.now(timezone.utc)})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


# --- Функция для получения данных пользователя из токена (без изменений) ---
def get_token_payload(token: str) -> Optional[Dict[str, Any]]:
    """Декодирует токен и возвращает payload или None при ошибке."""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if "sub" not in payload or "id" not in payload or "role" not in payload:
            logger.warning(f"Token payload missing required fields: {payload}")
            return None
        expiration = payload.get("exp")
        if expiration and datetime.now(timezone.utc) > datetime.fromtimestamp(expiration, tz=timezone.utc):
            logger.info("Token has expired.")
            return None
        return payload
    except JWTError as e:
        logger.warning(f"JWT Error decoding token: {e}")
        return None
    except Exception as e:
        logger.error(f"Unexpected error decoding token: {e}", exc_info=True)
        return None


# --- Зависимость для получения ТЕКУЩЕГО АДМИНИСТРАТОРА ---
async def get_current_admin(
        request: Request,
        db: AsyncSession = Depends(get_db) # Используем AsyncSession
) -> Union[models.Admin, HTMLResponse]:
    """
    Проверяет админский токен из cookie.
    Возвращает объект Admin или рендерит страницу логина админа при ошибке.
    Для защиты HTML страниц админки.
    """
    token = request.cookies.get(ADMIN_ACCESS_TOKEN_COOKIE_NAME)
    # login.html - это шаблон для обычных юзеров, нужен login_admin.html
    login_response = templates.TemplateResponse("login_admin.html", {"request": request})


    if not token:
        logger.debug(f"Admin token cookie '{ADMIN_ACCESS_TOKEN_COOKIE_NAME}' not found.")
        login_response.context["msg"] = "Требуется авторизация администратора."
        return login_response

    payload = get_token_payload(token)
    if not payload:
        logger.warning("Invalid admin token payload.")
        login_response.context["msg"] = "Сессия истекла или недействительна. Войдите снова."
        login_response.delete_cookie(ADMIN_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response

    role = payload.get("role")
    admin_id = payload.get("id")
    admin_fio = payload.get("sub")

    if role != "admin" or not admin_id:
        logger.warning(f"Token does not belong to an admin or ID missing. Role: {role}, ID: {admin_id}.")
        login_response.context["msg"] = "Неверный тип токена."
        login_response.delete_cookie(ADMIN_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response

    try:
        admin = await db.get(
            models.Admin,
            admin_id,
            options=[
                selectinload(models.Admin.team)
            ]
        )
        if admin is None or admin.fio != admin_fio:
            logger.warning(f"Admin not found or FIO mismatch. ID: {admin_id}, FIO in token: {admin_fio}.")
            login_response.context["msg"] = "Администратор не найден или данные не совпадают."
            login_response.delete_cookie(ADMIN_ACCESS_TOKEN_COOKIE_NAME, path="/")
            return login_response

        logger.debug(f"Admin authenticated successfully via cookie: {admin.fio} (ID: {admin.id})")
        return admin
    except Exception as e:
        logger.error(f"Database error fetching admin {admin_id}: {e}", exc_info=True)
        login_response.context["msg"] = "Ошибка базы данных при проверке администратора."
        login_response.delete_cookie(ADMIN_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response


# --- Зависимость для получения ТЕКУЩЕГО ПОЛЬЗОВАТЕЛЯ (только роль User) ---
async def get_current_user(
        request: Request,
        db: AsyncSession  = Depends(get_db) # Используем AsyncSession
) -> Union[models.User, HTMLResponse]:
    """
    Проверяет пользовательский токен из cookie (USER_ACCESS_TOKEN_COOKIE_NAME).
    Возвращает объект User, если роль в токене 'user'.
    Рендерит страницу логина пользователя (`login.html`) при ошибке или неверной роли.
    """
    token = request.cookies.get(USER_ACCESS_TOKEN_COOKIE_NAME)
    login_response = templates.TemplateResponse("login.html", {"request": request})

    if not token:
        logger.debug(f"User token cookie '{USER_ACCESS_TOKEN_COOKIE_NAME}' not found.")
        login_response.context["msg"] = "Требуется авторизация."
        return login_response

    payload = get_token_payload(token)
    if not payload:
        logger.warning("Invalid user token payload.")
        login_response.context["msg"] = "Сессия истекла или недействительна. Войдите снова."
        login_response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response

    role_str = payload.get("role")
    user_id = payload.get("id")
    subject = payload.get("sub")  # FIO

    if not role_str or not user_id or not subject:
        logger.warning(f"Token payload missing fields. Role: {role_str}, ID: {user_id}, Sub: {subject}.")
        login_response.context["msg"] = "Неполные данные в токене."
        login_response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response

    if role_str != "user":
        logger.warning(f"Invalid role '{role_str}' found in user token. Expected 'user'.")
        # Вместо общей login.html, можно редиректить на соответствующую страницу логина или показывать ошибку доступа
        login_response.context["msg"] = "Доступ запрещен для вашей роли."
        # Не удаляем куку, если это токен другой роли (например, заводчика), чтобы не разлогинивать его везде
        return login_response

    user_object = None
    try:
        user_object = await db.get(
            models.User,
            user_id,
            options=[ # Eager load frequently accessed relationships
                selectinload(models.User.team),
                selectinload(models.User.mentor_admin)
            ]
        )
        if user_object and user_object.fio != subject:
            logger.warning(f"User found but FIO mismatch. ID: {user_id}, Role: {role_str}, Sub: {subject}.")
            user_object = None # Неверный субъект для данного ID

        if user_object is None:
            logger.warning(f"User not found or subject mismatch. ID: {user_id}, Role: {role_str}, Sub: {subject}.")
            login_response.context["msg"] = "Пользователь не найден или данные не совпадают."
            login_response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
            return login_response

        logger.debug(f"User authenticated via cookie: {subject} (ID: {user_id}, Role: {role_str})")
        return user_object

    except Exception as e:
        logger.error(f"Database error fetching user {user_id}: {e}", exc_info=True)
        login_response.context["msg"] = "Ошибка базы данных при проверке пользователя."
        login_response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response


# --- Зависимость для получения ТЕКУЩЕГО ЗАВОДЧИКА (асинхронная версия) ---
async def get_current_zavodchik(
        request: Request,
        db: AsyncSession = Depends(get_db) # *** ИЗМЕНЕНО: AsyncSession ***
) -> Union[models.Zavodchik, HTMLResponse]:
    """
    Проверяет пользовательский токен из cookie (USER_ACCESS_TOKEN_COOKIE_NAME).
    Возвращает объект Zavodchik, если роль в токене 'zavodchik'.
    Рендерит страницу логина заводчика (`login_zavodchik.html`) при ошибке или неверной роли.
    """
    token = request.cookies.get(USER_ACCESS_TOKEN_COOKIE_NAME)
    # *** ИЗМЕНЕНО: login_zavodchik.html для заводчика ***
    login_response = templates.TemplateResponse("login_zavodchik.html", {"request": request})

    if not token:
        logger.debug(f"Zavodchik token cookie '{USER_ACCESS_TOKEN_COOKIE_NAME}' not found.")
        login_response.context["msg"] = "Требуется авторизация заводчика."
        return login_response

    payload = get_token_payload(token)
    if not payload:
        logger.warning("Invalid zavodchik token payload.")
        login_response.context["msg"] = "Сессия истекла или недействительна. Войдите снова."
        login_response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response

    role_str = payload.get("role")
    user_id = payload.get("id") # Это ID заводчика
    subject = payload.get("sub")  # FIO Заводчика

    if not role_str or not user_id or not subject:
        logger.warning(f"Token payload missing fields for zavodchik. Role: {role_str}, ID: {user_id}, Sub: {subject}.")
        login_response.context["msg"] = "Неполные данные в токене."
        login_response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response

    if role_str != "zavodchik":
        logger.warning(f"Invalid role '{role_str}' found in token. Expected 'zavodchik'.")
        login_response.context["msg"] = "Доступ запрещен для вашей роли."
        # Не удаляем куку, если это токен другой роли (например, пользователя)
        return login_response

    zavodchik_object = None
    try:
        # *** ИЗМЕНЕНО: await db.get для AsyncSession ***
        zavodchik_object = await db.get(
            models.Zavodchik,
            user_id,
            options=[ # Eager load frequently accessed relationships if any
                selectinload(models.Zavodchik.assigned_teams) # Пример
            ]
        )
        if zavodchik_object and zavodchik_object.fio != subject:
            logger.warning(f"Zavodchik found but FIO mismatch. ID: {user_id}, Role: {role_str}, Sub: {subject}.")
            zavodchik_object = None # Неверный субъект

        if zavodchik_object is None:
            logger.warning(f"Zavodchik not found or subject mismatch. ID: {user_id}, Role: {role_str}, Sub: {subject}.")
            login_response.context["msg"] = "Заводчик не найден или данные не совпадают."
            login_response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
            return login_response

        logger.debug(f"Zavodchik authenticated via cookie: {subject} (ID: {user_id}, Role: {role_str})")
        return zavodchik_object

    except Exception as e:
        logger.error(f"Database error fetching zavodchik {user_id}: {e}", exc_info=True)
        login_response.context["msg"] = "Ошибка базы данных при проверке заводчика."
        login_response.delete_cookie(USER_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response


# --- Зависимость для получения ТЕКУЩЕГО СОЗДАТЕЛЯ (асинхронная версия) ---
async def get_current_creator(
        request: Request,
        db: AsyncSession = Depends(get_db) # *** ИЗМЕНЕНО: AsyncSession ***
) -> Union[models.Creator, HTMLResponse]:
    """
    Проверяет токен Создателя из cookie (CREATOR_ACCESS_TOKEN_COOKIE_NAME).
    Возвращает объект Creator, если роль в токене 'creator'.
    Рендерит страницу логина АДМИНА (`login_admin.html`) при ошибке или неверной роли.
    """
    token = request.cookies.get(CREATOR_ACCESS_TOKEN_COOKIE_NAME)
    login_response = templates.TemplateResponse("login_admin.html", {"request": request})

    if not token:
        logger.debug(f"Creator token cookie '{CREATOR_ACCESS_TOKEN_COOKIE_NAME}' not found.")
        login_response.context["msg"] = "Требуется авторизация создателя."
        return login_response

    payload = get_token_payload(token)
    if not payload:
        logger.warning("Invalid creator token payload.")
        login_response.context["msg"] = "Сессия создателя истекла или недействительна."
        login_response.delete_cookie(CREATOR_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response

    role_str = payload.get("role")
    creator_id = payload.get("id")
    subject = payload.get("sub")  # username Создателя

    if not role_str or not creator_id or not subject:
        logger.warning(f"Token payload missing fields for creator. Role: {role_str}, ID: {creator_id}, Sub: {subject}.")
        login_response.context["msg"] = "Неполные данные в токене создателя."
        login_response.delete_cookie(CREATOR_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response

    if role_str != "creator":
        logger.warning(f"Invalid role '{role_str}' found in token. Expected 'creator'.")
        login_response.context["msg"] = "Неверный тип токена."
        return login_response

    creator_object = None
    try:
        # *** ИЗМЕНЕНО: await db.get для AsyncSession ***
        creator_object = await db.get(models.Creator, creator_id)
        if creator_object and creator_object.username != subject: # Сверяем с username
            logger.warning(f"Creator found but username mismatch. ID: {creator_id}, Role: {role_str}, Sub: {subject}.")
            creator_object = None

        if creator_object is None:
            logger.warning(
                f"Creator not found or username mismatch. ID: {creator_id}, Role: {role_str}, Sub: {subject}.")
            login_response.context["msg"] = "Создатель не найден или данные не совпадают."
            login_response.delete_cookie(CREATOR_ACCESS_TOKEN_COOKIE_NAME, path="/")
            return login_response

        logger.debug(f"Creator authenticated via cookie: {subject} (ID: {creator_id}, Role: {role_str})")
        return creator_object

    except Exception as e:
        logger.error(f"Database error fetching creator {creator_id}: {e}", exc_info=True)
        login_response.context["msg"] = "Ошибка базы данных при проверке создателя."
        login_response.delete_cookie(CREATOR_ACCESS_TOKEN_COOKIE_NAME, path="/")
        return login_response


async def ensure_creator_exists(db: AsyncSession, username: str, password: str):
    query = select(models.Creator).filter(models.Creator.username == username)
    result = await db.execute(query)
    existing_creator = result.scalar_one_or_none()

    if not existing_creator:
        creator = models.Creator(username=username, password=password) # Пока без хеширования
        db.add(creator)
        # Коммит здесь не делаем, предполагается, что он будет сделан вызывающей стороной (например, в startup)
        logger.info(f"Новый создатель '{username}' добавлен в сессию для коммита.")
    else:
        logger.info(f"Создатель '{username}' уже существует.")
        # Можно добавить проверку и обновление пароля, если это необходимо
        # if not pwd_context.verify(password, existing_creator.password): # Если используется хеширование
        # existing_creator.password = pwd_context.hash(password)
        # logger.info(f"Пароль для создателя '{username}' обновлен.")