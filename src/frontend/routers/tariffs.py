# --- START OF FILE src/frontend/routers/tariffs.py ---

import os
import sys
import pandas as pd
from fastapi import APIRouter, Request, Depends, HTTPException, status
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

# Add path to access secur and models (adjust if your structure differs)
sys.path.append((os.path.dirname(os.path.realpath(__file__))))
# Go one level up to access secur/models from routers directory
sys.path.append(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from secur import templates, get_db, get_current_user, models # Import necessary secur components

tariffs_router = APIRouter()

# --- Configuration ---
# Directory containing the Excel tariff files
# Assumes 'excel_tables' is at the same level as the 'src' directory containing 'frontend'
parent_dir_name = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
TARIFFS_DIR = os.path.join(parent_dir_name, "excel_tables")

# Create the directory if it doesn't exist (optional, good practice)
os.makedirs(TARIFFS_DIR, exist_ok=True)

from xlsx2html import xlsx2html
# --- Helper Function to Read Excel and Convert to HTML ---
def get_excel_as_html(file_path: str) -> str:
    """Reads the first sheet of an Excel file and returns it as an HTML table."""

    try:

        out_stream = xlsx2html(f'{file_path}')
        out_stream.seek(0)

        return out_stream.read()
    except FileNotFoundError:
        print(f"Error: File not found at {file_path}")
        return "<p><i>Ошибка: Файл тарифа не найден.</i></p>"
    except Exception as e:
        print(f"Error reading Excel file {file_path}: {e}")
        # Provide a more generic error to the user
        return f"<p><i>Ошибка при чтении файла Excel: {e}. Возможно, файл поврежден или имеет неподдерживаемый формат.</i></p>"


# --- Route for the Tariffs Index Page ---
@tariffs_router.get("/tariffs", response_class=HTMLResponse)
async def tariffs_index(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user) # Require login
):
    """Displays the list of available tariff Excel files."""
    try:
        # List files in the TARIFFS_DIR
        files = [f for f in os.listdir(TARIFFS_DIR) if f.lower().endswith((".xlsx", ".xls"))]
        # Get filenames without extension for display/linking
        tariff_names = sorted([os.path.splitext(f)[0] for f in files])
    except FileNotFoundError:
        print(f"Tariffs directory not found: {TARIFFS_DIR}")
        tariff_names = [] # Handle case where directory doesn't exist yet
    except Exception as e:
        print(f"Error listing tariffs directory: {e}")
        tariff_names = []

    return templates.TemplateResponse("tariffs_index.html", {
        "request": request,
        "tariff_names": tariff_names
        # Pass current_user if your base template needs it
        # "current_user": current_user
    })


# --- Route for Displaying a Specific Tariff ---
@tariffs_router.get("/tariffs/{filename}", response_class=HTMLResponse)
async def tariff_content(
    request: Request,
    filename: str, # Filename without extension from the URL
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user) # Require login
):
    """Reads a specific Excel file and displays its content as HTML."""

    # Construct potential file paths (try .xlsx first, then .xls)
    file_path_xlsx = os.path.join(TARIFFS_DIR, f"{filename}.xlsx")
    file_path_xls = os.path.join(TARIFFS_DIR, f"{filename}.xls")
    file_path = None

    if os.path.exists(file_path_xlsx):
        file_path = file_path_xlsx
    elif os.path.exists(file_path_xls):
        file_path = file_path_xls
    else:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Файл тарифа не найден")

    # Get HTML content from the helper function
    html_content = get_excel_as_html(file_path)

    return templates.TemplateResponse("tariff_content.html", {
        "request": request,
        "tariff_name": filename, # Pass the original filename for display
        "content": html_content    # Pass the generated HTML table
         # Pass current_user if your base template needs it
        # "current_user": current_user
    })

# --- END OF FILE src/frontend/routers/tariffs.py ---