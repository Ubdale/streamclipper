FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fontconfig fonts-noto-core \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY fonts fonts
ENV DATA_DIR=/data MODEL_DIR=/data/models PYTHONUNBUFFERED=1
EXPOSE 8080
# Sites change often, so yt-dlp updates itself on every start. If that fails, the installed one is used.
CMD ["sh", "-c", "pip install -q --no-cache-dir -U 'yt-dlp[default]' || true; exec uvicorn app.main:app --host 0.0.0.0 --port 8080 --proxy-headers --no-access-log"]
