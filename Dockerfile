FROM node:22-alpine AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 APP_MODE=demo
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 korpus \
    && mkdir -p /app/data /app/frontend \
    && chown -R korpus:korpus /app/data
COPY backend/ ./backend/
COPY --from=frontend /build/dist/ ./frontend/dist/
USER korpus
EXPOSE 8000
# One process: the in-process sync locks are intentionally single-node.
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
