#!/bin/sh
set -eu

cd "${PAYMENT_PROCEED_ROOT:-/app}"

if [ -n "${LARK_APP_ID:-}" ] && [ -n "${LARK_APP_SECRET:-}" ]; then
  printf '%s' "$LARK_APP_SECRET" | lark-cli config init \
    --app-id "$LARK_APP_ID" \
    --app-secret-stdin \
    --brand "${LARK_BRAND:-lark}"
fi

exec python3 scripts/payment_proceed_webhook_server.py
