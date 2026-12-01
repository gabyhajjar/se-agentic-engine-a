# syntax=docker/dockerfile:1
# SE Agentic Engine: the whole platform in ONE container, for DeployOn (OpenShift).
# deploy/allinone.py starts PostgreSQL, Valkey, nginx and the app roles of deploy/roles.yaml.

# ── stage 1: the admin portal web app ───────────────────────────────────────
FROM node:22-alpine AS ui
WORKDIR /ui
COPY services/admin-portal/ui/package.json services/admin-portal/ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY services/admin-portal/ui/ ./
RUN npm run build

# ── stage 2: the runtime image ──────────────────────────────────────────────
FROM python:3.12-alpine
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    SPA_DIST_DIR=/app/dist
WORKDIR /app

# PostgreSQL stays on ONE major version: the data volume depends on it.
RUN apk upgrade --no-cache \
    && apk add --no-cache bash nginx valkey postgresql18 postgresql18-client postgresql18-contrib

# 1) The application package.
COPY se_engine/pyproject.toml ./se_engine/pyproject.toml
COPY se_engine/src ./se_engine/src
# ag-grid is not kept in the source: the locked npm package is used, and the hash
# proves it is the reviewed file.
COPY --from=ui /ui/node_modules/ag-grid-community/dist/ag-grid-community.min.js ./se_engine/src/se_engine/dashboards/static/
RUN echo "55cc7506b4df3ed5784a0e2c3d9681773590917672be5c8906e5bb3879d7942e  se_engine/src/se_engine/dashboards/static/ag-grid-community.min.js" | sha256sum -c -
RUN pip install ./se_engine "alembic>=1.13" "psycopg2-binary>=2.9" \
    && rm -rf se_engine

# 2) Migrations, portal, data dictionary, demo data.
COPY services/ai-engine/alembic.ini ./alembic.ini
COPY services/ai-engine/migrations ./migrations
COPY --from=ui /ui/dist ./dist
COPY dictionary ./dictionary
COPY pilots ./pilots

# 3) The launcher. The empty database is made here because initdb refuses the
#    random user ids OpenShift runs containers with.
COPY deploy ./deploy
COPY ops/db-init ./deploy/db-init
RUN addgroup -S -g 10001 appuser \
    && adduser -S -D -H -u 10001 -G appuser -s /sbin/nologin appuser \
    && mkdir /tmp/pgt && chown appuser /tmp/pgt \
    && su -s /bin/sh appuser -c "/usr/libexec/postgresql18/initdb -D /tmp/pgt -U seengine --auth=trust --encoding=UTF8 --locale=C.UTF-8 >/dev/null" \
    && tar -C /tmp/pgt -czf deploy/pgtemplate.tar.gz . && rm -rf /tmp/pgt \
    && mkdir -p /var/lib/deployon/data && chown 10001:0 /var/lib/deployon/data && chmod 0770 /var/lib/deployon/data

# 4) Nothing installs packages at run time.
RUN pip uninstall -y pip && rm -rf /usr/local/lib/python3.12/ensurepip

# 5) Non-root. Only /tmp and the volume are written to; group 0 because OpenShift
#    gives a random user id with group 0.
ENV HOME=/tmp \
    TMPDIR=/tmp \
    PUBLIC_URL=https://deployon.cisco.com/app/se-agentic-engine-a
USER 10001:0
# DeployOn calls port 8080 and it cannot be changed there. The same number is in
# deploy/allinone.py and deploy/roles.yaml.
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.getenv('PORT', '8080') + '/healthz').read()"]
CMD ["python", "/app/deploy/allinone.py"]
