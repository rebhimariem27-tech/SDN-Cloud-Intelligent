# Dashboard image: a small web server without any privilege.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir PyYAML==6.0.2
ENV PATH=/opt/venv/bin:$PATH

COPY dashboard /app/dashboard
WORKDIR /app
USER nobody
EXPOSE 8050
CMD ["python3", "dashboard/server.py", "--host", "0.0.0.0"]
