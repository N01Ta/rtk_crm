# --- START OF FILE admin_docs.py ---

from fastapi import (FastAPI, APIRouter, Body, Response, Request, Form, Depends,
                     HTTPException, status, UploadFile, File, Query)
import logging
import os
import sys
import io
import traceback  # Оставляем для отладки
# import pandas as pd # Раскомментируйте, если используется
from pydantic import BaseModel, Field, field_validator, root_validator, ValidationError, computed_field
from typing import List, Dict, Any, Optional, Union
from datetime import datetime, timezone  # Добавил timezone для created_at/updated_at

from sqlalchemy.ext.asyncio import AsyncSession  # Замена
from sqlalchemy.orm import selectinload  # Для асинхронной немедленной загрузки
from sqlalchemy import func as sql_func, delete, update, desc, asc, or_, and_, extract, cast, String, JSON, \
    select  # Добавлен select
from sqlalchemy.dialects.postgresql import JSONB  # Если используется

from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse

# --- Docx Conversion ---
from docx_parser_converter.docx_to_html.docx_to_html_converter import DocxToHtmlConverter

# read_binary_from_file_path не используется напрямую в этом коде

# --- Add path and Import dependencies ---
sys.path.append(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__))))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__)))))))

from secur import (templates, get_db, get_current_admin)  # SessionLocal убран
import models

admin_docs_router = APIRouter()
logger = logging.getLogger(__name__)  # Инициализируем логгер


class KnowledgeBaseArticleUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1)
    category: Optional[models.KnowledgeBaseCategory] = None
    team_id: Optional[int] = Field(None, ge=1)  # team_id должен быть > 0, если указан

    # @root_validator(pre=True) # Заменяем на model_validator в Pydantic V2
    # def check_update_team_id(cls, values): ...
    # Валидацию для team_id/category лучше делать в роуте, т.к. там есть доступ к текущему состоянию статьи и правам админа

    model_config = {"from_attributes": True, "use_enum_values": True}


class KnowledgeBaseArticleBase(BaseModel):
    title: str = Field(..., min_length=1)
    content: Optional[str] = None  # Контент будет из файла при создании
    category: models.KnowledgeBaseCategory
    team_id: Optional[int] = Field(None, ge=1)

    model_config = {"from_attributes": True, "use_enum_values": True}


# KnowledgeBaseArticleCreateForm не сильно нужен, т.к. title из имени файла, content из файла,
# category и team_id (если нужно) определяются в роуте.
# Оставим как пример, если бы форма была сложнее.
class KnowledgeBaseArticleCreateForm(BaseModel):
    category: models.KnowledgeBaseCategory = Form(...)
    # team_id: Optional[int] = Form(None) # team_id будет определен в роуте

    # Для Form(...) можно использовать Depends(KnowledgeBaseArticleCreateForm.as_form)
    # Но для простого случая с категорией и файлом, можно обойтись без этого класса.


class KnowledgeBaseArticleResponse(KnowledgeBaseArticleBase):
    id: int
    content: str  # Контент всегда возвращается
    creator_admin_id: Optional[int] = None  # Может быть NULL, если админ удален
    created_at: datetime
    updated_at: Optional[datetime] = None

    creator_admin_fio: Optional[str] = None
    team_name: Optional[str] = None

    model_config = {"from_attributes": True, "use_enum_values": True}


def check_kb_permission(admin: models.Admin, article: Optional[models.KnowledgeBaseArticle] = None,
                        action: str = "view", target_team_id: Optional[int] = None):
    """ Синхронная функция проверки прав, т.к. не делает IO. """
    if not admin:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Не авторизован (admin not found)")

    level = admin.permission_level
    admin_team_id_val = admin.team_id  # Это просто ID, не требует загрузки team

    required_level = 1

    if action == "view_management":
        required_level = 1
    elif action == "list_all":
        required_level = 3
    elif action == "list_own":
        required_level = 1  # L1/2 видят свои + общие
    elif action == "create_general":
        required_level = 3
    elif action == "create_team":
        required_level = 1
    elif action in ["delete_general", "edit_general"]:
        if not article or article.category != models.KnowledgeBaseCategory.GENERAL:
            raise HTTPException(status_code=400, detail="Некорректная операция для статьи (ожидалась общая)")
        required_level = 3
    elif action in ["delete_team", "edit_team"]:
        if not article or article.category != models.KnowledgeBaseCategory.TEAM:
            raise HTTPException(status_code=400, detail="Некорректная операция для статьи (ожидалась командная)")
        # L1/2 могут редактировать/удалять только статьи СВОЕЙ команды
        if level < 3 and article.team_id != admin_team_id_val:
            raise HTTPException(status_code=403, detail="Нет прав для управления статьями чужой команды")
        # Если L1/2 редактирует командную статью, он не может сменить ее команду
        if level < 3 and action == "edit_team" and target_team_id is not None and target_team_id != admin_team_id_val:
            raise HTTPException(status_code=403, detail="Нет прав для перемещения статьи в другую команду")
        required_level = 1  # Базовое право на действие, если команда своя
    elif action == "view_article":  # Просмотр конкретной статьи
        if not article: raise HTTPException(status_code=404, detail="Статья для проверки прав не найдена")
        if article.category == models.KnowledgeBaseCategory.TEAM:
            if level < 3 and article.team_id != admin_team_id_val:
                raise HTTPException(status_code=403, detail="Нет прав для просмотра статьи чужой команды")
        required_level = 1  # Общие статьи и статьи своей команды доступны L1+
    else:  # Неизвестное действие или действие без указания статьи
        if action in ["edit", "delete"]:  # Если общие "edit", "delete" без конкретизации general/team
            logger.warning(f"Generic action '{action}' passed to check_kb_permission without article context.")
            # По умолчанию требуем высокий уровень, если неясно
            required_level = 3

    if level < required_level:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail=f"Недостаточно прав (требуется уровень {required_level}, ваш {level})")


@admin_docs_router.get("/admin/kb_management", response_class=HTMLResponse)
async def get_admin_kb_management_page(
        request: Request,
        db: AsyncSession = Depends(get_db),
        current_admin: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(current_admin, models.Admin):
        return current_admin

    check_kb_permission(current_admin, action="view_management")
    # current_admin.team и current_admin.team_id доступны, если get_current_admin их загружает/они есть

    all_teams_data = []
    # Только админы высокого уровня видят список всех команд для фильтрации/назначения
    # Предполагаем, что get_current_admin загружает current_admin.team, если оно нужно для интерфейса
    if current_admin.permission_level >= 3:
        try:
            teams_stmt = select(models.Command.id, models.Command.name).order_by(models.Command.name)
            teams_result = await db.execute(teams_stmt)
            all_teams_data = [{"id": team.id, "name": team.name} for team in teams_result.mappings().all()]
        except Exception as e:
            logger.error(f"Error fetching teams for KB management page (admin: {current_admin.fio}): {e}",
                         exc_info=True)
            # Не критично для отображения страницы, можно продолжить с пустым списком

    return templates.TemplateResponse("admin_kb_management.html", {
        "request": request,
        "admin_name": current_admin.fio,
        "permission_level": current_admin.permission_level,
        "kb_categories": [cat.value for cat in models.KnowledgeBaseCategory],
        "all_teams": all_teams_data,  # Список команд (может быть пустым)
        "admin_team_id": current_admin.team_id,  # Передаем ID команды админа
        "current_admin": current_admin
    })


@admin_docs_router.get("/api/admin/kb_articles", response_model=List[KnowledgeBaseArticleResponse])
async def list_admin_kb_articles(
        category: Optional[models.KnowledgeBaseCategory] = Query(None),
        team_id_filter: Optional[int] = Query(None, alias="team_id"),
        # team_id уже используется как имя параметра в других местах
        db: AsyncSession = Depends(get_db),
        current_admin: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(current_admin, models.Admin):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен")

    # Базовая проверка права на просмотр списка
    check_kb_permission(current_admin, action="list_own")  # L1+ могут просматривать (свои + общие)

    stmt = select(models.KnowledgeBaseArticle).options(
        selectinload(models.KnowledgeBaseArticle.creator_admin),
        selectinload(models.KnowledgeBaseArticle.team)
    )

    admin_level = current_admin.permission_level
    admin_team_id_val = current_admin.team_id

    if admin_level < 3:  # L1 & L2
        # Могут видеть общие статьи И статьи своей команды
        if not admin_team_id_val:  # Если админ не привязан к команде
            stmt = stmt.filter(models.KnowledgeBaseArticle.category == models.KnowledgeBaseCategory.GENERAL)
        else:
            stmt = stmt.filter(or_(
                models.KnowledgeBaseArticle.category == models.KnowledgeBaseCategory.GENERAL,
                models.KnowledgeBaseArticle.team_id == admin_team_id_val
            ))
        # Если L1/L2 пытается отфильтровать по чужой команде, вернется пустой список (т.к. AND с основным фильтром)
        if team_id_filter is not None and team_id_filter != admin_team_id_val:
            stmt = stmt.filter(
                models.KnowledgeBaseArticle.id == -1)  # Несуществующее условие, чтобы вернуть 0 результатов
    else:  # L3+
        if team_id_filter is not None:
            stmt = stmt.filter(models.KnowledgeBaseArticle.team_id == team_id_filter)

    if category is not None:
        stmt = stmt.filter(models.KnowledgeBaseArticle.category == category)

    stmt = stmt.order_by(desc(models.KnowledgeBaseArticle.updated_at), desc(models.KnowledgeBaseArticle.created_at))

    result = await db.execute(stmt)
    articles_db = result.scalars().all()

    response_data = []
    for article_db in articles_db:
        response_item = KnowledgeBaseArticleResponse.model_validate(article_db)  # Pydantic V2
        response_item.creator_admin_fio = article_db.creator_admin.fio if article_db.creator_admin else "N/A"
        response_item.team_name = article_db.team.name if article_db.team else None
        response_data.append(response_item)

    return response_data


@admin_docs_router.post("/api/admin/kb_articles", response_model=KnowledgeBaseArticleResponse,
                        status_code=status.HTTP_201_CREATED)
async def create_kb_article(
        # Используем Form для явного указания, что это данные формы
        category: models.KnowledgeBaseCategory = Form(...),
        # team_id_form: Optional[int] = Form(None, alias="team_id"), # team_id не из формы, определяется логикой
        file: UploadFile = File(...),
        db: AsyncSession = Depends(get_db),
        current_admin: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(current_admin, models.Admin):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен")

    target_team_id_for_article: Optional[int] = None

    if category == models.KnowledgeBaseCategory.GENERAL:
        check_kb_permission(current_admin, action="create_general")
        # target_team_id_for_article остается None
    elif category == models.KnowledgeBaseCategory.TEAM:
        check_kb_permission(current_admin, action="create_team")
        if not current_admin.team_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail="Администратор не привязан к команде и не может создать статью 'Для команды'.")
        target_team_id_for_article = current_admin.team_id
    else:  # На случай, если появятся новые категории, а Enum не обновлен в Form
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Недопустимая категория.")

    if not file.filename or not file.filename.lower().endswith('.docx'):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Необходим файл в формате .docx")

    article_title = os.path.splitext(file.filename)[0]
    if not article_title:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Имя файла не должно быть пустым (используется как заголовок).")

    html_content = ""
    try:
        docx_bytes = await file.read()
        if not docx_bytes: raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Файл пустой.")

        # TODO: Рассмотреть запуск DocxToHtmlConverter в отдельном потоке/процессе, если он блокирующий
        # from fastapi.concurrency import run_in_threadpool
        # html_content = await run_in_threadpool(DocxToHtmlConverter(docx_bytes, use_default_values=True).convert_to_html)
        # Пока что оставляем прямым вызовом, но для больших файлов это может блокировать event loop
        converter = DocxToHtmlConverter(docx_bytes, use_default_values=True)
        html_content = converter.convert_to_html()

        if not html_content.strip(): raise ValueError("Не удалось извлечь контент из DOCX или контент пустой.")
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Ошибка конвертации DOCX '{file.filename}': {e}", exc_info=True)
        error_detail = f"Ошибка конвертации DOCX: {type(e).__name__}"
        if "zip file" in str(e).lower(): error_detail = "Файл DOCX поврежден или имеет неверный формат."
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=error_detail)
    finally:
        await file.close()

    new_article_db = models.KnowledgeBaseArticle(
        title=article_title,
        content=html_content,
        category=category,
        team_id=target_team_id_for_article,
        creator_admin_id=current_admin.id,
        created_at=datetime.now(timezone.utc),  # Явно устанавливаем время создания
        updated_at=datetime.now(timezone.utc)  # И обновления
    )
    try:
        db.add(new_article_db)
        await db.commit()
        await db.refresh(new_article_db)
        # Немедленно загружаем связи, нужные для ответа
        await db.refresh(new_article_db, attribute_names=['creator_admin', 'team'])

        response_item = KnowledgeBaseArticleResponse.model_validate(new_article_db)
        response_item.creator_admin_fio = new_article_db.creator_admin.fio if new_article_db.creator_admin else "N/A"
        response_item.team_name = new_article_db.team.name if new_article_db.team else None
        return response_item
    except Exception as e:
        await db.rollback()
        logger.error(f"DB Error creating KB article '{article_title}' by admin {current_admin.fio}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Ошибка сохранения статьи в базе данных.")


@admin_docs_router.put("/api/admin/kb_articles/{article_id}", response_model=KnowledgeBaseArticleResponse)
async def update_kb_article(
        article_id: int,
        payload: KnowledgeBaseArticleUpdate,  # Pydantic модель для тела запроса
        db: AsyncSession = Depends(get_db),
        current_admin: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(current_admin, models.Admin):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен")

    article_db = await db.get(models.KnowledgeBaseArticle, article_id, options=[
        selectinload(models.KnowledgeBaseArticle.creator_admin),  # Загружаем для ответа
        selectinload(models.KnowledgeBaseArticle.team)  # Загружаем для проверок и ответа
    ])

    if not article_db:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Статья не найдена")

    # Данные из payload, которые были переданы (не None)
    update_data = payload.model_dump(exclude_unset=True)
    if not update_data:  # Если payload пустой
        logger.info(f"Update request for article {article_id} by admin {current_admin.fio} had no fields to update.")
        # Возвращаем текущее состояние статьи
        response_item = KnowledgeBaseArticleResponse.model_validate(article_db)
        response_item.creator_admin_fio = article_db.creator_admin.fio if article_db.creator_admin else "N/A"
        response_item.team_name = article_db.team.name if article_db.team else None
        return response_item

    original_category = article_db.category
    original_team_id = article_db.team_id

    # --- Проверка прав на редактирование статьи в ее ТЕКУЩЕМ состоянии ---
    action_type = "edit_general" if original_category == models.KnowledgeBaseCategory.GENERAL else "edit_team"
    check_kb_permission(current_admin, article=article_db, action=action_type)

    # --- Логика изменения категории и team_id ---
    final_category = original_category
    final_team_id = original_team_id  # Изначально оставляем как есть

    if 'category' in update_data:
        final_category = update_data['category']
        if final_category == models.KnowledgeBaseCategory.GENERAL:
            # Перевод в General: только L3+, team_id обнуляется
            check_kb_permission(current_admin, action="edit_general")  # Проверка права делать статью общей
            final_team_id = None
        elif final_category == models.KnowledgeBaseCategory.TEAM:
            # Перевод в Team
            if 'team_id' in update_data and update_data['team_id'] is not None:  # Если явно указана новая команда
                target_team_id_from_payload = update_data['team_id']
                # L3+ может назначить любую существующую команду
                if current_admin.permission_level >= 3:
                    target_team_exists = await db.get(models.Command, target_team_id_from_payload)
                    if not target_team_exists:
                        raise HTTPException(status_code=400,
                                            detail=f"Команда с ID {target_team_id_from_payload} не найдена.")
                    final_team_id = target_team_id_from_payload
                else:  # L1/L2
                    # Могут перевести в Team только для СВОЕЙ команды
                    if not current_admin.team_id:
                        raise HTTPException(status_code=400, detail="Ваш аккаунт не привязан к команде.")
                    if target_team_id_from_payload != current_admin.team_id:
                        raise HTTPException(status_code=403, detail="Нет прав назначать статью другой команде.")
                    final_team_id = current_admin.team_id
            else:  # team_id не указан в payload при переводе в Team
                if current_admin.permission_level >= 3:
                    raise HTTPException(status_code=422,
                                        detail="При смене категории на 'Для команды' администратор уровня 3+ должен указать ID команды.")
                else:  # L1/L2 переводят в Team -> назначается их команда
                    if not current_admin.team_id:
                        raise HTTPException(status_code=400, detail="Ваш аккаунт не привязан к команде.")
                    final_team_id = current_admin.team_id
    elif 'team_id' in update_data and original_category == models.KnowledgeBaseCategory.TEAM:
        # Категория остается Team, меняется только team_id
        target_team_id_from_payload = update_data['team_id']
        if target_team_id_from_payload is None:  # Нельзя убрать team_id у командной статьи
            raise HTTPException(status_code=422,
                                detail="Нельзя удалить ID команды у статьи категории 'Для команды'. Укажите ID или смените категорию на 'Общая'.")

        # check_kb_permission для edit_team также проверяет права на смену команды для L1/L2
        check_kb_permission(current_admin, article=article_db, action="edit_team",
                            target_team_id=target_team_id_from_payload)

        target_team_exists = await db.get(models.Command, target_team_id_from_payload)
        if not target_team_exists:
            raise HTTPException(status_code=400, detail=f"Команда с ID {target_team_id_from_payload} не найдена.")
        final_team_id = target_team_id_from_payload

    # Применяем изменения
    fields_were_updated = False
    if 'title' in update_data and article_db.title != update_data['title']:
        article_db.title = update_data['title']
        fields_were_updated = True

    if article_db.category != final_category:
        article_db.category = final_category
        fields_were_updated = True

    if article_db.team_id != final_team_id:  # Сравниваем с финально определенным team_id
        article_db.team_id = final_team_id
        fields_were_updated = True

    if fields_were_updated:
        article_db.updated_at = datetime.now(timezone.utc)
        try:
            # db.add(article_db) # Не обязательно для отслеживаемого объекта
            await db.commit()
            await db.refresh(article_db)
            # Обновляем связи, если они изменились (например, article.team)
            await db.refresh(article_db, attribute_names=['creator_admin', 'team'])
        except Exception as e:
            await db.rollback()
            logger.error(f"DB Error updating KB article {article_id} by admin {current_admin.fio}: {e}", exc_info=True)
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                                detail="Ошибка обновления статьи в БД.")

    response_item = KnowledgeBaseArticleResponse.model_validate(article_db)
    response_item.creator_admin_fio = article_db.creator_admin.fio if article_db.creator_admin else "N/A"
    response_item.team_name = article_db.team.name if article_db.team else None
    return response_item


@admin_docs_router.delete("/api/admin/kb_articles/{article_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_kb_article(
        article_id: int,
        db: AsyncSession = Depends(get_db),
        current_admin: Union[models.Admin, HTMLResponse] = Depends(get_current_admin)
):
    if not isinstance(current_admin, models.Admin):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен")

    # Загружаем статью, чтобы проверить ее категорию и team_id для прав
    article_db = await db.get(models.KnowledgeBaseArticle, article_id)
    if not article_db:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Статья не найдена")

    action_type = "delete_general" if article_db.category == models.KnowledgeBaseCategory.GENERAL else "delete_team"
    check_kb_permission(current_admin, article=article_db, action=action_type)

    try:
        await db.delete(article_db)
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)  # Успешное удаление
    except Exception as e:
        await db.rollback()
        logger.error(f"DB Error deleting KB article {article_id} by admin {current_admin.fio}: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка удаления статьи из БД.")

# --- END OF FILE admin_docs.py ---