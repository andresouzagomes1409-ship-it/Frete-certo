FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir -p /app/data
COPY app.py engine.py ./
COPY static ./static
ENV COOKIE_SECURE=1
EXPOSE 8000
CMD ["sh","-c","python -m uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}"]
