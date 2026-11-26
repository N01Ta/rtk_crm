FROM python:3.11

COPY ./frontend/ /src/frontend/
COPY ./excel_tables/ /src/excel_tables/
COPY ./database/ /src/database/
RUN apt-get update && apt-get install -y --no-install-recommends build-essential


RUN pip install --upgrade pip
RUN pip install --no-cache-dir -r /src/frontend/requirements_front.txt

# Открываем порт
EXPOSE 8000
CMD ["uvicorn", "--app-dir", "./src/frontend", "app:app", "--host", "0.0.0.0", "--port", "8000", "--http", "httptools", "--loop", "uvloop"]
