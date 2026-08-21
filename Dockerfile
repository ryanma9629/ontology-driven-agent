# ontology-driven-agent service image (uv-based; pattern: https://docs.astral.sh/uv/guides/integration/docker/)
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

# Install dependencies in a cached layer (project source comes next).
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Install the project + ship the example T-Box and docs.
COPY src ./src
COPY examples ./examples
COPY CONTEXT.md README.md ./
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000 8001

ENTRYPOINT ["oda"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
