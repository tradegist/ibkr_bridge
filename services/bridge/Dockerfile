FROM python:3.11.18-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d

WORKDIR /app

COPY services/bridge/requirements.txt .
RUN pip install --no-cache-dir --root-user-action=ignore --upgrade pip==26.1.2
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt

COPY services/bridge/main.py ./
COPY services/bridge/bridge_models.py ./
COPY services/bridge/client/ client/
COPY services/bridge/bridge_routes/ bridge_routes/

CMD ["python", "-u", "main.py"]
