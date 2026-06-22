FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
ENV PAYMENT_PROCEED_ROOT=/app
ENV PAYMENT_PROCEED_LOG_DIR=/app/logs

RUN apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
  && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
  && apt-get install -y --no-install-recommends nodejs \
  && npm install -g @larksuite/cli@1.0.56 \
  && apt-get clean \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . /app

RUN chmod +x /app/scripts/start_payment_proceed_render.sh

CMD ["/app/scripts/start_payment_proceed_render.sh"]
