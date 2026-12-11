FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY for_docker/requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY procurement_collector/ ./procurement_collector/
COPY ["关键字.md", "./"]
COPY for_docker/docker_collector.py for_docker/mysql_store.py for_docker/procuring_party.py ./

USER 10001:10001
ENTRYPOINT ["python", "-m", "docker_collector"]
