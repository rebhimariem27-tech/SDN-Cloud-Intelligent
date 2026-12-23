
FROM python:3.12-slim

WORKDIR /app

# Tools required by Containernet
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    iproute2 \
    iputils-ping \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY app.py /app/app.py

ENV PYTHONUNBUFFERED=1

EXPOSE 8080

# Containernet will start the application using dcmd.
# Keep the image CMD as bash to avoid starting the app twice.
CMD ["/bin/bash"]

