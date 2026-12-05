FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

COPY requirements.txt .
RUN pip install --only-binary=:all: -r requirements.txt

RUN useradd --system --uid 10001 --no-create-home gatehouse

COPY migrations ./migrations
COPY app ./app
COPY entrypoint.sh ./entrypoint.sh
RUN chmod 0555 ./entrypoint.sh

USER gatehouse
EXPOSE 8080
ENTRYPOINT ["./entrypoint.sh"]
