FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY algoscope ./algoscope

RUN mkdir -p /data && chmod 0777 /data

# Railway mounts its persistent volume over /data. Run as root so the
# process can write to the mounted filesystem regardless of its initial UID.

ENV DATABASE_PATH=/data/algoscope.db
CMD ["python", "-m", "algoscope"]
