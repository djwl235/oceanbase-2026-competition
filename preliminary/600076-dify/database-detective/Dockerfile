FROM python:3.12-slim@sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements-runtime.lock.txt /app/requirements-runtime.lock.txt
RUN pip install --no-cache-dir -r requirements-runtime.lock.txt "powercontext[builtin]==1.2.0" && pip check
COPY game.py rules.py story.py story_rules.py server.py /app/
RUN mkdir -p /data && chown -R 10001:10001 /data /app
USER 10001:10001
ENV DETECTIVE_HOST=0.0.0.0 DETECTIVE_PORT=8768 DETECTIVE_DB=/data/detective.db
EXPOSE 8768
CMD ["python", "server.py"]
