FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
ARG PIP_INDEX_URL=
RUN if [ -z "$PIP_INDEX_URL" ]; then unset PIP_INDEX_URL; fi && \
    pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
