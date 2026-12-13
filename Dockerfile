FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 DB_PATH=/data/app.db
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
RUN useradd -r -u 10001 app && mkdir /data && chown app /data
USER app
VOLUME /data
EXPOSE 8080
CMD ["python", "-m", "app.web"]
