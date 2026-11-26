# --- START OF FILE user_docs.py ---
import logging
import sys
import os
from fastapi import (APIRouter, Depends, HTTPException, status, Query, Request)  # Убраны FastAPI, Body, Form, Response
from fastapi.responses import HTMLResponse, RedirectResponse  # JSONResponse, StreamingResponse не используются
from typing import Dict, List, Optional, Any, Union  # Добавлен Union
from datetime import date  # datetime, timedelta не используются напрямую здесь

from sqlalchemy.ext.asyncio import AsyncSession  # Замена Session
from sqlalchemy import func as sql_func, or_, and_, desc, \
    select  # Убраны delete, update, extract, cast, String, JSON, JSONB

# --- Add path and Import dependencies ---
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))
# sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__))))))) # Если нужно еще выше

from secur import (templates, get_db, get_current_user)  # SessionLocal, create_access_token и др. не нужны здесь
import models

logger = logging.getLogger(__name__)  # Инициализируем логгер

user_docs_router = APIRouter()


@user_docs_router.get("/docs", response_class=HTMLResponse)
async def knowledge_base_index(
        request: Request,
        db: AsyncSession = Depends(get_db),  # Используем AsyncSession
        # Используем другое имя для параметра зависимости, чтобы не конфликтовать с переменной current_user
        user_dependency_obj: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    """ Displays the Knowledge Base index page, showing available articles. """
    if not isinstance(user_dependency_obj, models.User):
        # Если get_current_user вернул HTMLResponse (например, редирект), просто возвращаем его.
        # Если это не User и не HTMLResponse (что маловероятно), то это ошибка.
        if isinstance(user_dependency_obj, HTMLResponse):
            return user_dependency_obj
        else:  # Неожиданный тип, редирект на главную как fallback
            logger.error(f"Unexpected type from get_current_user in /docs: {type(user_dependency_obj)}")
            return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    current_user: models.User = user_dependency_obj  # Теперь это точно models.User
    admin_fio_for_log = current_user.fio  # Для логов

    user_team_id = current_user.team_id
    if not user_team_id:
        logger.warning(
            f"User {admin_fio_for_log} (ID: {current_user.id}) has no team_id. KB articles for team will not be shown.")
        # Можно показать ошибку или просто не показывать командные статьи

    logger.debug(f"User '{admin_fio_for_log}' (Team ID: {user_team_id}) accessing KB index.")

    kb_data = {"general": [], "team": []}
    try:
        # Выбираем только нужные колонки
        stmt = select(
            models.KnowledgeBaseArticle.id,
            models.KnowledgeBaseArticle.title,
            models.KnowledgeBaseArticle.category
        ).filter(or_(
            models.KnowledgeBaseArticle.category == models.KnowledgeBaseCategory.GENERAL,
            and_(
                models.KnowledgeBaseArticle.category == models.KnowledgeBaseCategory.TEAM,
                models.KnowledgeBaseArticle.team_id == user_team_id  # Будет False, если user_team_id is None
            )
        )).order_by(models.KnowledgeBaseArticle.category, models.KnowledgeBaseArticle.title)

        result = await db.execute(stmt)
        # Используем mappings() для доступа по именам колонок
        articles_from_db = result.mappings().all()
        # logger.debug(f"Articles fetched from DB for user {admin_fio_for_log}: {articles_from_db}")

        for article_row in articles_from_db:
            article_info = {"id": article_row.id, "title": article_row.title}
            if article_row.category == models.KnowledgeBaseCategory.GENERAL:
                kb_data["general"].append(article_info)
            elif article_row.category == models.KnowledgeBaseCategory.TEAM:
                kb_data["team"].append(article_info)

        # logger.debug(f"KB data structured for template for user {admin_fio_for_log}: {kb_data}")

    except Exception as e:
        logger.error(f"ERROR fetching KB articles for user {admin_fio_for_log}: {e}", exc_info=True)
        # kb_data останется с пустыми списками

    return templates.TemplateResponse("docs_index.html", {
        "request": request,
        "kb_data": kb_data,
        "user_fio": admin_fio_for_log  # Передаем ФИО пользователя в шаблон, если нужно
    })


@user_docs_router.get("/docs/article/{article_id}", response_class=HTMLResponse)
async def knowledge_base_article_content(
        request: Request,
        article_id: int,
        db: AsyncSession = Depends(get_db),  # Используем AsyncSession
        user_dependency_obj: Union[models.User, HTMLResponse] = Depends(get_current_user)
):
    """ Displays the content of a specific Knowledge Base article. """
    if not isinstance(user_dependency_obj, models.User):
        if isinstance(user_dependency_obj, HTMLResponse):
            return user_dependency_obj
        else:
            return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)

    current_user: models.User = user_dependency_obj
    admin_fio_for_log = current_user.fio
    user_team_id = current_user.team_id

    # Загружаем статью
    article_db_obj = await db.get(models.KnowledgeBaseArticle, article_id)

    if not article_db_obj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Статья не найдена")

    # Проверка прав доступа
    is_general_article = article_db_obj.category == models.KnowledgeBaseCategory.GENERAL
    is_own_team_article = (article_db_obj.category == models.KnowledgeBaseCategory.TEAM and
                           article_db_obj.team_id == user_team_id)

    if not (is_general_article or is_own_team_article):
        logger.warning(
            f"User {admin_fio_for_log} (Team ID: {user_team_id}) attempted to access unauthorized article ID {article_id} (Category: {article_db_obj.category}, Article Team ID: {article_db_obj.team_id}).")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="Статья не найдена")  # Для безопасности как 404

    logger.debug(
        f"Displaying article ID {article_db_obj.id}, Title: {article_db_obj.title} for user {admin_fio_for_log}")

    return templates.TemplateResponse("doc_content.html", {
        "request": request,
        "article_id": article_db_obj.id,
        "title": article_db_obj.title,
        "content": article_db_obj.content,
        "user_fio": admin_fio_for_log
    })

# --- END OF FILE user_docs.py ---