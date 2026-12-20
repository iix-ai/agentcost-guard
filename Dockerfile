FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY agentcost_guard ./agentcost_guard

RUN pip install --no-cache-dir .

ENTRYPOINT ["agentcost-guard-mcp"]
