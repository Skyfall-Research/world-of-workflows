# Multi-stage build for World of Workflows benchmark
FROM python:3.12-slim as builder

# Install uv for fast package management
RUN pip install --no-cache-dir uv

WORKDIR /app

# Copy dependency files first (for layer caching)
COPY requirements.txt ./
COPY README.md ./
COPY pyproject.toml ./
COPY src/ ./src

# Copy submodule dependencies
COPY submodules/servicenow-mcp/ ./submodules/servicenow-mcp/

# Create virtual environment and install dependencies
RUN uv venv .venv
RUN . .venv/bin/activate && \
    uv pip install -e . && \
    uv pip install -e submodules/servicenow-mcp/

# Copy entire source code
COPY benchmark.py ./

# Final stage - smaller runtime image
FROM python:3.12-slim

WORKDIR /app

# Copy installed venv and source from builder
COPY --from=builder /app /app

# Set environment to use venv
ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/src:$PYTHONPATH"

# Runtime environment variables (override at runtime via --env-file or -e)
ENV SNOW_INSTANCE_URL=""
ENV SNOW_INSTANCE_UNAME=""
ENV SNOW_INSTANCE_PWD=""
ENV OPENROUTER_API_KEY=""
ENV OPENAI_API_KEY=""
ENV LANGFUSE_PUBLIC_KEY=""
ENV LANGFUSE_SECRET_KEY=""
ENV LANGFUSE_HOST=""

# Default entrypoint
ENTRYPOINT ["python", "benchmark.py"]
CMD ["--help"]
