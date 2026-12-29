# The PlotArmor service. docs/service.md shows how to start it with compose.yaml.
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.16 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
# uv.lock names every package with its hashes, and --locked fails if it does not fit pyproject.toml.
RUN uv sync --locked --no-dev --extra service --no-editable --compile-bytecode

FROM python:3.13-slim
RUN useradd --system --uid 10001 --no-create-home plotarmor
COPY --from=build /app/.venv /app/.venv
USER plotarmor
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8080
ENTRYPOINT ["python", "-m", "plotarmor.service"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8080"]
