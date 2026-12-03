FROM python:3.12-slim
WORKDIR /app/backend
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt "psycopg[binary]"
COPY kqt ./kqt
ENV PYTHONUNBUFFERED=1
CMD ["uvicorn", "kqt.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
