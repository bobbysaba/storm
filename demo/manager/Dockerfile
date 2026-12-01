# The demo's front door (manager.py): standard library only.
FROM python:3.12-alpine
WORKDIR /app
COPY manager.py index.html ./
EXPOSE 8080
CMD ["python", "-u", "manager.py"]
