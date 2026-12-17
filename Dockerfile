FROM python:3.13-slim

# Fuente para dibujar las patentes del demo.
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

EXPOSE 8000
# Genera el turno simulado, lee las patentes y levanta el panel.
CMD ["python", "-m", "app.cli", "demo", "--puerto", "8000"]
