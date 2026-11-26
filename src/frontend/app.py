import os
import asyncio
import threading # Подумайте, действительно ли нужен threading здесь
from datetime import datetime, timedelta
import logging
import sys




parent_parent_dir_name = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.append(parent_parent_dir_name + "/database")

from database import SessionLocal, engine as async_engine # Импортируем engine как async_engine
from models import init_db # Импортируем асинхронную функцию init_db
from secur import ensure_creator_exists

from fastapi import FastAPI
import uvicorn
from fastapi.responses import FileResponse

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Импорт роутеров
from routers import creator, tariffs, chat_router
from routers.user_routers import user, user_auth, user_docs, user_requsets, user_resource, user_training, user_txv_checker, user_chat_router
from routers.admin_routers import admin, admin_auth, admin_docs, admin_resource, admin_requsets, admin_panel, admin_training, admin_interview, admin_today, admin_schedule_requests, admin_acc_management, admin_meetings, admin_chat_router
from routers.zavodchik_routers import zavodchik, zavodchik_auth

app = FastAPI(
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    title="RTK CRM",
    description="Приложуха для удобного взаимодействия с работой.",
    version="1.4.8.8",
)

# --- Startup Event ---
@app.on_event("startup")
async def on_startup_event(): # Переименовал, чтобы не конфликтовать с переменной on_startup
    logger.info("Application startup: Initializing database and ensuring creator exists...")
    try:
        # Убеждаемся, что создатель существует


        # Инициализация таблиц БД
        # !! Убедитесь, что init_db АСИНХРОННАЯ и принимает AsyncEngine !!
        await init_db(async_engine)
        logger.info("Database initialization complete.")

        async with SessionLocal() as session:
            # !! Убедитесь, что ensure_creator_exists АСИНХРОННАЯ и принимает AsyncSession !!
            creator_username = os.getenv("CREATOR_USERNAME", "creator")
        creator_password = os.getenv("CREATOR_PASSWORD")
        if creator_password:
            await ensure_creator_exists(session, creator_username, creator_password)
        else:
            logger.warning("CREATOR_PASSWORD is not set; skipping creator bootstrap")
            await session.commit() # Коммитим изменения, сделанные в ensure_creator_exists
        logger.info("Creator check/creation complete.")

    except Exception as e:
        logger.error(f"Error during application startup: {e}", exc_info=True)
        # В зависимости от критичности ошибки, можно решить, стоит ли продолжать запуск
        # raise # Раскомментируйте, если хотите остановить приложение при ошибке на старте

# --- Подключение роутеров ---
app.include_router(creator.creator_router, prefix="", tags=["Creator router"])

app.include_router(admin.admin_router, prefix="", tags=["Admin router"])
app.include_router(admin_auth.admin_auth_router, prefix="", tags=["Admin auth router"])
app.include_router(admin_docs.admin_docs_router, prefix="", tags=["Admin docs router"])
app.include_router(admin_requsets.admin_requests_router, prefix="", tags=["Admin requsets router"])
app.include_router(admin_training.admin_training_router, prefix="", tags=["Admin training router"])
app.include_router(admin_resource.admin_resource_router, prefix="", tags=["Admin resource router"])
app.include_router(admin_panel.admin_panel_router, prefix="", tags=["Admin panel router"])
app.include_router(admin_interview.admin_interviews_router, prefix="", tags=["Admin Interviews router"])
app.include_router(admin_today.admin_today_router, prefix="", tags=["Admin Today router"])
app.include_router(admin_schedule_requests.admin_schedule_requests_router, prefix="", tags=["Admin Schedule router"])
app.include_router(admin_acc_management.admin_acc_management_router, prefix="", tags=["Admin justcall, checkpoint and ip management router"])
app.include_router(admin_meetings.admin_meetings_router, prefix="", tags=["Admin meetings router"])
app.include_router(admin_chat_router.admin_chat_router, prefix="", tags=["Admin chat router"])

app.include_router(user.user_router, prefix="", tags=["User router"])
app.include_router(user_auth.user_auth_router, prefix="", tags=["User auth router"])
app.include_router(user_docs.user_docs_router, prefix="", tags=["User docs router"])
app.include_router(user_requsets.user_requsts_router, prefix="", tags=["User requsets router"])
app.include_router(user_resource.user_resource_router, prefix="", tags=["User resource router"])
app.include_router(user_training.user_training_router, prefix="", tags=["User training router"])
app.include_router(user_txv_checker.txv_router, prefix="", tags=["User THV router"])
app.include_router(user_chat_router.user_chat_router, prefix="", tags=["User chat router"])

app.include_router(tariffs.tariffs_router, prefix="", tags=["Tarrifs router"])

app.include_router(zavodchik_auth.zavodchik_auth_router, prefix="", tags=["Zavodchik auth router"])
app.include_router(zavodchik.zavodchik_router, prefix="", tags=["Zavodchik panel router"])

app.include_router(chat_router.chat_router, prefix="", tags=["chat router"])


# --- Запуск сервера ---
# Функция run_server больше не нужна, uvicorn.run() проще для стандартного запуска.
# Функция run() с threading.Thread также не является стандартным способом запуска uvicorn
# и может создавать проблемы с event loop, особенно при reload=True.

if __name__ == "__main__":
    host_ip = "127.0.0.1" if os.name == "nt" else "0.0.0.0"
    logger.info(f"Starting Uvicorn server on {host_ip}:8000")
    uvicorn.run(
        "app:app",          # Путь к вашему FastAPI app объекту
        host=host_ip,
        port=8000,
        reload=True,        # Включает автоперезагрузку при изменениях кода (для разработки)
        log_level="info"
    )
