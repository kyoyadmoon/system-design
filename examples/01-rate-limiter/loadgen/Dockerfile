FROM python:3.12-slim

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN chmod +x scenarios.sh

# No default CMD — invoked via `docker compose run --rm loadgen ...`.
ENTRYPOINT []
