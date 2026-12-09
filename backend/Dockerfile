FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app
RUN pip install --no-cache-dir uv==0.12.18 \
    && groupadd --system --gid 10001 easyquery \
    && useradd --system --uid 10001 --gid easyquery --create-home easyquery \
    && mkdir -p /var/lib/easyquery/results \
    && chown easyquery:easyquery /var/lib/easyquery/results

COPY backend/pyproject.toml backend/uv.lock ./
COPY backend/src ./src
RUN uv sync --locked --no-dev

ENV PATH="/app/.venv/bin:${PATH}"
USER 10001:10001

CMD ["uvicorn", "easyquery.api:app", "--host", "0.0.0.0", "--port", "8000"]
