# Container image: the API and the built web app in one process.
# Locally: docker compose (see docs/DEPLOYMENT.md) publishes it on 127.0.0.1 only.
# On Render: render.yaml builds this file; Render sets PORT and serves it over HTTPS.

# ---- 1. build the web app -----------------------------------------------------
FROM node:24-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- 2. the backend -------------------------------------------------------------
FROM python:3.14-slim
# git: GitHub projects and change checkpoints. nodejs/npm: running and testing Node.js projects.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git nodejs npm \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./
COPY --from=web /web/dist /app/frontend/dist

# An unprivileged user; all state lives in the /data volume.
RUN useradd --create-home --uid 10001 aiab && mkdir -p /data && chown aiab /data
USER aiab

# No Docker socket is given to the container, so project code runs with the restricted
# runner inside this container (each run still asks for consent in the app).
ENV SERVE_FRONTEND=true \
    FRONTEND_DIST_DIR=/app/frontend/dist \
    DATA_DIR=/data \
    WORKSPACES_DIR=/data/workspaces \
    EXECUTION_BACKEND=host \
    PYTHONUNBUFFERED=1

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8000'),timeout=4).status==200 else 1)"
# 0.0.0.0 is the container's own network; the compose file publishes it on the host's 127.0.0.1 only.
# PORT: set by hosting platforms such as Render; 8000 otherwise.
CMD ["sh", "-c", "exec python -m uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
