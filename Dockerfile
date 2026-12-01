FROM python:3.12-slim

# git is needed to clone and update the partner metadata repositories
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# run unprivileged; the metadata repositories are cloned into /data (data_dir ../data relative to /app)
RUN useradd --system --uid 1000 --home-dir /app divas \
 && mkdir -p /data \
 && chown divas /data
USER divas

# set by the build pipeline and reported by /version
ARG BUILD_TAG=unknown
ENV BUILD_TAG=${BUILD_TAG} PYTHONUNBUFFERED=1
EXPOSE 8080

CMD ["./docker-entrypoint.sh"]
