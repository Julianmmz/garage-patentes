FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

EXPOSE 8000
# Por defecto: genera el turno simulado, lee las patentes y levanta el panel.
# Con cámaras reales: docker run ... garage-patentes python -m app.cli vivo --panel
CMD ["python", "-m", "app.cli", "demo", "--puerto", "8000"]
