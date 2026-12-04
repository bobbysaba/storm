# The public replay viewer: no Qt, no network use of its own. The day's data
# (web.replay.build) is mounted at /replay. Build from the repository root:
#   git archive HEAD | docker build -f web/deploy/Dockerfile -t storm-web -
FROM python:3.14-slim

COPY web/deploy/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY . /app
WORKDIR /app
RUN python -m compileall -q /app >/dev/null

ENV STORM_CONFIG=/app/web/demo/storm.replay.toml HOME=/tmp MPLCONFIGDIR=/tmp/mpl MPLBACKEND=Agg PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)"]
ENTRYPOINT ["python", "-m", "web", "--replay", "/replay", "--about", "web/demo/about-20260517.json", "--host", "0.0.0.0", "--port", "8765"]
CMD ["--public-url", "http://127.0.0.1:8765"]
