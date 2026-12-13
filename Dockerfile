# Stage 1: build the React dashboard. Only the static bundle is carried into the runtime image.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build -- --outDir /web/dist

# Stage 2: the agent and dashboard server.
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
# libatomic1: the Playwright driver's bundled Node needs it and the slim image lacks it.
# xvfb: "Open browser" sessions draw a real (headed) window on a virtual display, which the website streams.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 xvfb xauth sqlite3 \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir -r requirements.txt \
 && python -m playwright install --with-deps chromium

COPY . .
COPY --from=web /web/dist /app/internpilot/dashboard/static/dist
RUN useradd --create-home --uid 10001 internpilot && mkdir -p /app/data && chown -R internpilot /app/data
# Personal data (profile, resume, database, sessions) is mounted at runtime, never baked in: see .dockerignore.
# Inside the container the dashboard listens on all interfaces; publish it to the host's loopback only
# (docker run -p 127.0.0.1:8765:8765 ...) and add the host name to dashboard_allowed_hosts if you change it.
ENV INTERNPILOT_DASHBOARD_HOST=0.0.0.0 \
    PYTHONUNBUFFERED=1 \
    INTERNPILOT_MODEL_CACHE=/app/data/models
EXPOSE 8765
VOLUME ["/app/data"]
USER internpilot
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=4)"
# The virtual display starts first; `exec` makes the gateway the process that receives SIGTERM: it stops every
# person's agent and the listing catalog cleanly. Multi-user beta: accounts and invitations in front of one agent
# process per person (data/users/<id>/), plus one shared catalog crawler (data/catalog/). See docs/BETA.md.
ENV DISPLAY=:99 \
    INTERNPILOT_ROOT=/app/data
CMD ["sh", "-c", "env -i PATH=\"$PATH\" HOME=\"$HOME\" Xvfb :99 -screen 0 1440x1000x24 -nolisten tcp >/dev/null 2>&1 & exec python -m internpilot gateway --root /app/data"]
