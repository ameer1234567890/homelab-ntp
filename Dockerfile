FROM alpine:3.25
# Unpinned on purpose: Alpine drops old package versions, so a pin would break later builds.
# hadolint ignore=DL3018
RUN apk add --no-cache python3 chrony gpsd tzdata
WORKDIR /app
COPY app.py supervisor.py alerts.py chrony.py demodata.py durable.py events.py gpsd.py httpapi.py notices.py served.py sourcehistory.py sourcenames.py watchdog.py ./
COPY static ./static
COPY config/chrony.conf /etc/chrony/chrony.conf
# Set by the release workflow (see README, "Version"); plain local builds show "dev".
ARG APP_VERSION=dev
ARG GIT_SHA=
ARG GIT_REPO=
ENV APP_VERSION=$APP_VERSION GIT_SHA=$GIT_SHA GIT_REPO=$GIT_REPO
ENV PORT=8080 GPS_DEVICE=/dev/ttyACM0
EXPOSE 8080/tcp 123/udp
# Shell form on purpose, for "|| exit 1".
# hadolint ignore=DL3025
HEALTHCHECK --interval=30s --timeout=4s --start-period=15s \
  CMD python3 -c "import urllib.request as u;u.urlopen('http://127.0.0.1:'+__import__('os').environ.get('PORT','8080')+'/healthz',timeout=3)" || exit 1
ENTRYPOINT ["python3", "-u", "/app/supervisor.py"]
