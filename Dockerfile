# Sandbox image: serves the harness front door (MCP streamable HTTP) on $PORT.
# Build:  docker build --platform linux/amd64 -t delivery-harness .
FROM --platform=linux/amd64 python:3.12-slim
ENV PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY src ./src
# Sim Hours sets PORT, SIMHOURS_WORKDIR, SIMHOURS_GIT_REMOTE and the SIMHOURS_MODEL_* variables at run time.
CMD ["python", "src/server.py"]
