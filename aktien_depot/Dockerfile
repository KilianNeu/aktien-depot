FROM python:3.13-slim
LABEL io.hass.version="3.2.0" io.hass.type="app" io.hass.arch="aarch64|amd64"
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py engine.py ideen.py waechter.py messen.py melden.py data.py index.html aktien.csv ./
ENV DATA_DIR=/data INGRESS=1 PYTHONUNBUFFERED=1
CMD ["python", "app.py"]
