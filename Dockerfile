FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* && ffmpeg -encoders 2>/dev/null | grep libxvid && ffmpeg -encoders 2>/dev/null | grep libmp3lame
RUN pip install --no-cache-dir Flask==3.1.3 gunicorn==27.0.1
WORKDIR /app
COPY app.py index.html admin.py admin.html horse.jpg ydin.html ./
USER 10001
CMD ["sh","-c","exec gunicorn --workers 1 --threads 5 --timeout 180 --bind 0.0.0.0:${PORT:-8080} app:app"]
