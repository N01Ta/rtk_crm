# --- START OF FILE src/frontend/routers/txv_checker.py ---

import logging
from typing import List, Optional, Dict, Any
from fastapi import APIRouter, Request, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession # Using AsyncSession
from sqlalchemy import select, func, text

# --- Add path and Import dependencies ---
import os, sys
# Adjust path as per your structure
sys.path.append(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__))))))
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname((os.path.dirname(os.path.realpath(__file__)))))))

# Assuming secur.py is in the same directory or accessible via sys.path
from secur import (templates, get_db, # SessionLocal removed, get_db provides AsyncSession
                   get_current_user) # Token related imports not directly used here but kept if secur.py has them
# Import models directly
import models
logger = logging.getLogger(__name__)
txv_router = APIRouter()

# --- Pydantic Models for API Response ---
class TXVMatch(BaseModel):
    address: str
    ports: Optional[int] = None
    switch_1gb: Optional[bool] = None
    city: Optional[str] = None

class TXVCheckResponse(BaseModel):
    possible: bool
    message: str
    matches: List[TXVMatch] = []

# --- HTML Page Route ---
@txv_router.get("/txv_check", response_class=HTMLResponse)
async def get_txv_checker_page(
    request: Request,
    current_user: models.User = Depends(get_current_user) # Access only for users
):
    if not isinstance(current_user, models.User):
         raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен. Требуется авторизация пользователя.")
    return templates.TemplateResponse("txv_checker.html", {"request": request})

# --- API Route for Checking TXV ---
@txv_router.get("/api/txv/check", response_model=TXVCheckResponse)
async def check_txv(
    request: Request,
    type: str = Query(..., description="Тип проверки: moscow, mo, qwerty"),
    q: str = Query(..., min_length=3, description="Строка поиска по адресу (минимум 3 символа)"),
    city: Optional[str] = Query(None, min_length=2, description="Город (для МО и Qwerty)"),
    db: AsyncSession = Depends(get_db), # Changed to AsyncSession
    current_user: models.User = Depends(get_current_user) # Access only for users
):
    if not isinstance(current_user, models.User):
         raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен.")

    limit = 15
    search_query = q.strip().lower()
    search_city_lower = city.strip().lower() if city else None

    target_model = None
    results_orm = []
    possible = False
    message = "ТХВ по данному адресу не найдена."

    try:
        # --- Select model and build query ---
        if type == 'moscow':
            target_model = models.TechPossibilityMoscow
            search_tsquery = func.plainto_tsquery('russian', search_query)
            stmt = select(target_model).where(
                target_model.address_tsv.op('@@')(search_tsquery)
            ).order_by(
                func.ts_rank_cd(target_model.address_tsv, search_tsquery).desc(),
                target_model.address
            ).limit(limit)

        elif type == 'mo':
            if not search_city_lower:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail="Для проверки по МО необходимо указать город.")
            target_model = models.TechPossibilityMO
            search_tsquery = func.plainto_tsquery('russian', search_query)
            stmt = select(target_model).where(
                target_model.city.ilike(f"%{search_city_lower}%"), # Using ilike for city
                target_model.address_tsv.op('@@')(search_tsquery)
            ).order_by(
                func.ts_rank_cd(target_model.address_tsv, search_tsquery).desc(),
                target_model.address
            ).limit(limit)

        elif type == 'qwerty':
            if not search_city_lower:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail="Для проверки по Qwerty необходимо указать город.")
            target_model = models.TechPossibilityQwerty
            search_tsquery = func.plainto_tsquery('russian', search_query) # Qwerty might also search the full address including city part in address_tsv
            stmt = select(target_model).where(
                target_model.city.ilike(f"%{search_city_lower}%"), # Filter by city as well
                target_model.address_tsv.op('@@')(search_tsquery)
            ).order_by(
                func.ts_rank_cd(target_model.address_tsv, search_tsquery).desc(),
                target_model.address
            ).limit(limit)
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неверный тип проверки ТХВ.")

        # --- Execute query ---
        logger.debug(f"Executing TXV query (async): {stmt}")
        result = await db.execute(stmt) # Use await for async execution
        results_orm = result.scalars().all()
        logger.debug(f"Found {len(results_orm)} results from DB (async).")

        # --- Process results ---
        match_data = []
        has_positive_match = False

        for res in results_orm:
            match_item_dict = {"address": res.address}
            if type == 'moscow':
                match_item_dict["ports"] = res.ports
                if res.ports > 0: has_positive_match = True
            elif type == 'mo':
                match_item_dict["city"] = res.city # MO model has city directly
                match_item_dict["ports"] = res.ports
                match_item_dict["switch_1gb"] = res.switch_1gb
                if res.ports > 0: has_positive_match = True
            elif type == 'qwerty':
                match_item_dict["city"] = res.city # Qwerty model has city directly
                has_positive_match = True # For Qwerty, any match is considered positive for TXV

            match_data.append(TXVMatch(**match_item_dict))

        if match_data:
            possible = has_positive_match
            count = len(results_orm)

            # To check if limit was exceeded, you'd ideally run a separate count query without limit
            # For simplicity, just indicating if count reached the limit
            limit_exceeded_indicator = "+" if count >= limit else ""

            message = f"Найдено совпадений: {count}{limit_exceeded_indicator}. "
            if possible:
                message += "Вероятно, ТХВ есть. - проверьте на офф. ресурсах"
                if type == 'mo' and match_data[0].ports is not None and match_data[0].ports > 0 and match_data[0].switch_1gb is not None:
                     message += f" Коммутатор 1ГБ: {'да' if match_data[0].switch_1gb else 'нет'}."
            else:
                if type == 'moscow' or type == 'mo':
                     message += "Но нет свободных портов или совпадений с портами."
                # For Qwerty, if match_data exists, `possible` should be true, so this branch might not be hit often for Qwerty

        return TXVCheckResponse(possible=possible, message=message, matches=match_data)

    except HTTPException as http_exc:
        raise http_exc
    except Exception as e:
        logger.error(f"Error checking TXV (async): type={type}, q='{q}', city='{city}'. Error: {e}", exc_info=True)
        if "function plainto_tsquery" in str(e) or "text search configuration" in str(e) or "dictionary \"russian\" does not exist" in str(e).lower():
            logger.error("FTS Configuration Error (async): Ensure 'russian' dictionary exists and FTS is enabled.")
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка конфигурации полнотекстового поиска на сервере.")
        if "operator ~~*" in str(e) or "operator ~~" in str(e) or "pg_trgm" in str(e):
             logger.error("Trigram/LIKE Error (async): Ensure 'pg_trgm' extension is enabled.")
             raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Ошибка конфигурации поиска по тексту (TRGM).")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Внутренняя ошибка сервера при проверке ТХВ.")

# --- END OF FILE src/frontend/routers/txv_checker.py ---