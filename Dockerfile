FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY api ./api
COPY corpus ./corpus
COPY serve.py .

ENV PORT=8000
EXPOSE 8000

CMD ["python", "serve.py"]
