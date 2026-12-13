FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 DB_PATH=/data/app.db
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
# COPY conserva i permessi dell'host: senza questo, un app/templates con 700 non e' leggibile dall'utente non root
RUN chmod -R a+rX app && useradd -r -u 10001 app && mkdir /data && chown app /data
USER app
RUN test -r app/templates/index.html  # come utente app: la build fallisce se il template non e' leggibile
VOLUME /data
EXPOSE 8080
CMD ["python", "-m", "app.web"]
