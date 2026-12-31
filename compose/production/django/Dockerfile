ARG PYTHON_VERSION=3.11-alpine3.25@sha256:66efe2080936ef8bc36355278e0df15159d1287a020af34176d0079e9b8d4586
FROM python:${PYTHON_VERSION} AS python-base

# Reserve the legacy volume owner before apk assigns system IDs to services.
RUN addgroup -S -g 102 django \
    && adduser -S -u 100 -G django django \
    && apk upgrade --no-cache

FROM python-base AS python-build-stage
ARG BUILD_ENVIRONMENT=production

RUN apk add --no-cache build-base git linux-headers libpq-dev libffi-dev \
    libxml2-dev libxslt-dev zlib-dev jpeg-dev libheif-dev

WORKDIR /build
COPY ./requirements .
RUN python -m pip install --no-cache-dir --upgrade pip==26.3.1 wheel \
    && python -m pip wheel --no-cache-dir --wheel-dir /wheels pip==26.3.1 -r ${BUILD_ENVIRONMENT}.txt

FROM python-base AS python-run-stage
ARG BUILD_ENVIRONMENT=production
ARG APP_HOME=/app

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV BUILD_ENV=${BUILD_ENVIRONMENT}

RUN mkdir -p ${APP_HOME} && chown django:django ${APP_HOME}
WORKDIR ${APP_HOME}

# Startup scripts require Bash. Keep native runtime libraries for musl builds.
RUN apk add --no-cache bash gettext libpq libmagic tzdata libstdc++ \
    libxslt libheif libjpeg-turbo

# Temporary mitigation for Pillow 13.0.0. See CVE-2026-137940.md.
RUN --mount=type=bind,from=python-build-stage,source=/wheels,target=/wheels \
    python -m pip install --no-compile --no-cache-dir --no-index /wheels/*.whl \
    && python -m pip check \
    && pil_dir="$(python -c 'import PIL, os; print(os.path.dirname(PIL.__file__))')" \
    && rm "$pil_dir/ImageMath.py" "$pil_dir"/_imagingmath*.so \
    && python -c "from importlib.util import find_spec; assert not find_spec('PIL.ImageMath') and not find_spec('PIL._imagingmath')" \
    && python -m pip uninstall --yes pip \
    && rm -rf "$(python -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')/ensurepip" \
    && python -c "from importlib.util import find_spec; assert not find_spec('pip') and not find_spec('ensurepip')"

COPY --chown=django:django ./compose/production/django/entrypoint /entrypoint
RUN sed -i 's/\r$//g' /entrypoint
RUN chmod +x /entrypoint


COPY --chown=django:django ./compose/production/django/start /start
RUN sed -i 's/\r$//g' /start
RUN chmod +x /start
COPY --chown=django:django ./compose/production/django/celery/worker/start /start-celeryworker
RUN sed -i 's/\r$//g' /start-celeryworker
RUN chmod +x /start-celeryworker


COPY --chown=django:django ./compose/production/django/celery/beat/start /start-celerybeat
RUN sed -i 's/\r$//g' /start-celerybeat
RUN chmod +x /start-celerybeat


COPY ./compose/production/django/celery/flower/start /start-flower
RUN sed -i 's/\r$//g' /start-flower
RUN chmod +x /start-flower

# copy application code to WORKDIR
COPY --chown=django:django . ${APP_HOME}

USER django
RUN django-admin compilemessages && mkdir -p core/media && chmod 775 core/media

ENTRYPOINT ["/entrypoint"]
