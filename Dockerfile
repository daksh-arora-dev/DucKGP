FROM python:3.11-slim
WORKDIR /app
COPY pyproject.toml requirements.txt README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir -r requirements.txt
RUN useradd --create-home appuser
USER appuser
EXPOSE 8000 8001
# Single worker keeps in-process conversation locks and background memory tasks consistent.
# The Gmail worker starts in the FastAPI lifespan, so Render's web start command
# can launch only MCP and the API while still processing Gmail jobs.
CMD ["/bin/sh", "-c", "python -m kgp_student_assistant.mcp.server & sleep 2; exec uvicorn kgp_student_assistant.api.app:app --host 0.0.0.0 --port 8000 --workers 1"]
