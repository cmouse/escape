FROM python:3.13-slim
RUN pip install --no-cache-dir gunicorn==27.0.1 && useradd --uid 10001 --no-create-home escape
WORKDIR /app
COPY LICENSE ./
COPY escape ./escape
ENV PYTHONDONTWRITEBYTECODE=1 ESCAPE_DATABASE=/data/playthroughs.sqlite3
USER 10001
EXPOSE 8000
# One process with threads: the game state is a single SQLite file.
CMD ["gunicorn", "--bind=0.0.0.0:8000", "--workers=1", "--threads=8", "--worker-tmp-dir=/dev/shm", "--no-control-socket", "--access-logfile=-", "escape.wsgi"]
