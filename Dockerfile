FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# stdio MCP server; live editor tools need a browser at runtime,
# tool listing and workspace/DSL tools work without one.
CMD ["python", "server.py"]
