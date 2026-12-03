FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY stockSender.py cloud_dashboard.py ./
CMD ["sh", "-c", "exec gunicorn --bind :\"$PORT\" --timeout 590 --access-logfile - cloud_dashboard:app"]
