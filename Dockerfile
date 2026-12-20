FROM python:3.11-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 O2C_DB_PATH=/data/finpilot-collect.sqlite3
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl libgssapi-krb5-2 \
    && curl -fsSL https://packages.microsoft.com/config/debian/12/packages-microsoft-prod.deb -o /tmp/microsoft-prod.deb \
    && dpkg -i /tmp/microsoft-prod.deb \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 \
    && rm -f /tmp/microsoft-prod.deb \
    && rm -rf /var/lib/apt/lists/*
COPY src/backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -q -r requirements.txt
COPY src/backend/app /app/src/backend/app
COPY prototype/index.html prototype/collect.html /app/prototype/
COPY prototype/assets /app/prototype/assets
COPY prototype/sample_data /app/prototype/sample_data
COPY startup.sh /app/startup.sh
RUN useradd --system --uid 10001 --home /app hubuser && mkdir -p /data && chown 10001:10001 /data
USER 10001:10001
EXPOSE 8000
CMD ["sh","/app/startup.sh"]
