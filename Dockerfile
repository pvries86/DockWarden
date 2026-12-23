FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates tzdata && rm -rf /var/lib/apt/lists/* \
 && useradd -u 1000 -m dockwarden && mkdir /data && chown 1000:1000 /data
WORKDIR /app
COPY dockwarden ./dockwarden
COPY start.sh LICENSE ./
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 LANG=C.UTF-8 DATA_DIR=/data
ARG VERSION=development
ENV DOCKWARDEN_VERSION=$VERSION
USER 1000:1000
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=10s --start-period=180s CMD ["python", "-m", "dockwarden", "healthy"]
ENTRYPOINT ["/bin/bash", "/app/start.sh"]
