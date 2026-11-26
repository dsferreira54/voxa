FROM docker.io/library/node:22-alpine AS web
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html ./
COPY web ./web
RUN npm run build

FROM docker.io/library/python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY --from=web /src/dist ./dist
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 VOXA_DATA_DIR=/var/lib/voxa
EXPOSE 8000
CMD ["uvicorn","backend.main:create_app","--factory","--host","127.0.0.1","--port","8000","--workers","1","--proxy-headers","--forwarded-allow-ips=127.0.0.1"]
