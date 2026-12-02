FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --create-home --uid 10001 freehop \
    && install -d -o freehop -g freehop /var/lib/freehop

WORKDIR /app
COPY src/ /app/src/
COPY docker/entrypoint.py /app/entrypoint.py

ENV FREEHOP_CONFIG=/etc/freehop/config \
    FREEHOP_CONTAINER=1 \
    STATE_DIR=/var/lib/freehop \
    PYTHONDONTWRITEBYTECODE=1

USER freehop
EXPOSE 18080
ENTRYPOINT ["python3", "/app/entrypoint.py"]
