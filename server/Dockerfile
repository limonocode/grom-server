FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update \
 && apt-get install -y --no-install-recommends libopus0 ca-certificates ffmpeg \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 10001 grokboard \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin grokboard \
 && install -d -m 0700 -o 10001 -g 10001 /data /vault /snapshots

COPY pyproject.toml ./
COPY grokboard ./grokboard
RUN python -m pip install --no-cache-dir .
COPY tools/backup ./tools/backup
USER 10001:10001
RUN python -m grokboard --check
CMD ["python", "-m", "grokboard", "--host", "0.0.0.0", "--port", "8080"]
