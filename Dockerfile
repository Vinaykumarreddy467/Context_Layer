# Context Layer HTTP API (scripts/api_server.py). The MCP server itself is a
# stdio process started by your editor, so it is not run in a container.
FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY context_layer ./context_layer
COPY scripts ./scripts
COPY sql ./sql
COPY adapters ./adapters
COPY setup_mcp.py mcp_server.py start_mcp.py ./
RUN pip install --no-cache-dir . \
    && useradd --create-home app
USER app
# Download the embedding model at build time so the container starts offline.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')"

ENV CONTEXT_LAYER_LOG_FILE=-
EXPOSE 8123
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8123/health', timeout=3)"
CMD ["python", "scripts/api_server.py", "--host", "0.0.0.0", "--port", "8123"]
