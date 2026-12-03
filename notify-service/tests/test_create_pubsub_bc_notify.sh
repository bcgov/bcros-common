#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$SCRIPT_DIR/../create_pubsub_bc_notify.sh"
TEST_DIR="$(mktemp -d)"
trap 'rm -f "$TEST_DIR/gcloud"; rmdir "$TEST_DIR"' EXIT

export SANDBOX_URL="https://notify-delivery-sandbox-332291120344.northamerica-northeast1.run.app"
DEV_URL="https://notify-delivery-dev-366678529892.northamerica-northeast1.run.app"
TEST_URL="https://notify-delivery-test-1111111111111.northamerica-northeast1.run.app"
PROD_URL="https://notify-delivery-prod-222222222222.northamerica-northeast1.run.app"

cat > "$TEST_DIR/gcloud" <<'MOCK'
#!/bin/bash
case "$1 $2 $3" in
  "run services describe")
    if [[ "${MOCK_DESCRIBE_FAILURE:-}" == 1 ]]; then
      echo "Unable to describe service" >&2
      exit 1
    fi
    case "$4" in
      notify-delivery-sandbox) project_number="${MOCK_SANDBOX_PROJECT_NUMBER:-332291120344}" ;;
      notify-delivery-dev) project_number="366678529892" ;;
      notify-delivery-test) project_number="1111111111111" ;;
      notify-delivery-prod) project_number="222222222222" ;;
      *) exit 1 ;;
    esac
    if [[ "${MOCK_INVALID_NAMESPACE:-}" == 1 ]]; then
      project_number="invalid"
    fi
    if [[ "${MOCK_MISSING_REGIONAL:-}" == 1 ]]; then
      printf '%s\t["https://legacy.run.app"]\n' "$project_number"
    elif [[ "${MOCK_REVERSE_URLS:-}" == 1 ]]; then
      printf '%s\t["https://%s-discovered.run.app","https://%s-%s.northamerica-northeast1.run.app"]\n' \
        "$project_number" "$4" "$4" "$project_number"
    else
      printf '%s\t["https://%s-%s.northamerica-northeast1.run.app","https://%s-discovered.run.app"]\n' \
        "$project_number" "$4" "$project_number" "$4"
    fi
    ;;
  "pubsub topics describe")
    [[ "$4" == notify-delivery-gcnotify-* || "${MOCK_EXISTING:-}" == 1 ]]
    ;;
  "pubsub topics list-subscriptions")
    if [[ "$4" == notify-delivery-gcnotify-* ]]; then
      echo "projects/test/subscriptions/reference-sub"
    elif [[ "${MOCK_EXISTING:-}" == 1 ]]; then
      echo "projects/test/subscriptions/$4-sub"
    fi
    ;;
  "pubsub subscriptions describe")
    case "$4" in
      reference-sub) echo "sa@example.invalid||10|120s|600s|259200s||" ;;
      notify-delivery-bc-notify-sandbox-sub) echo "$SANDBOX_URL/bcnotify" ;;
      notify-delivery-bc-notify-housing-sandbox-sub) echo "$SANDBOX_URL/bcnotify-housing" ;;
      notify-delivery-bc-notify-sms-sandbox-sub) echo "$SANDBOX_URL/bcnotify-sms" ;;
      notify-delivery-bc-notify-housing-sms-sandbox-sub) echo "$SANDBOX_URL/bcnotify-housing-sms" ;;
      *) exit 1 ;;
    esac
    ;;
  "pubsub topics get-iam-policy"|"pubsub subscriptions get-iam-policy") ;;
  *) echo "Unexpected mock gcloud command: $*" >&2; exit 1 ;;
esac
MOCK
chmod +x "$TEST_DIR/gcloud"

topics=("bc-notify" "bc-notify-housing" "bc-notify-sms" "bc-notify-housing-sms")
paths=("/bcnotify" "/bcnotify-housing" "/bcnotify-sms" "/bcnotify-housing-sms")

check_new_subscriptions() {
  local env="$1" url="$2" output expected topic count i
  output="$(DRY_RUN=1 GCLOUD="$TEST_DIR/gcloud" bash "$SCRIPT" "$env")"
  count="$(grep -c 'pubsub subscriptions create' <<< "$output" || true)"
  if [[ "$count" != "${#topics[@]}" ]]; then
    printf 'Expected %s subscription commands, got %s:\n%s\n' "${#topics[@]}" "$count" "$output" >&2
    exit 1
  fi
  for i in "${!topics[@]}"; do
    topic="notify-delivery-${topics[$i]}-${env}"
    expected="pubsub subscriptions create ${topic}-sub --topic=${topic} --project=c4hnrd-${env} --push-endpoint=${url}${paths[$i]} "
    if [[ "$output" != *"$expected"* ]]; then
      printf 'Missing expected subscription command: %s\n%s\n' "$expected" "$output" >&2
      exit 1
    fi
  done
}

check_new_subscriptions sandbox "$SANDBOX_URL"
check_new_subscriptions dev "$DEV_URL"
check_new_subscriptions test "$TEST_URL"
check_new_subscriptions prod "$PROD_URL"

export MOCK_SANDBOX_PROJECT_NUMBER="999999999999"
check_new_subscriptions sandbox "https://notify-delivery-sandbox-999999999999.northamerica-northeast1.run.app"
unset MOCK_SANDBOX_PROJECT_NUMBER

export MOCK_REVERSE_URLS=1
check_new_subscriptions sandbox "$SANDBOX_URL"
unset MOCK_REVERSE_URLS

output="$(MOCK_EXISTING=1 DRY_RUN=1 GCLOUD="$TEST_DIR/gcloud" bash "$SCRIPT" sandbox)"
for i in "${!topics[@]}"; do
  expected="Subscription notify-delivery-${topics[$i]}-sandbox-sub already exists -> ${SANDBOX_URL}${paths[$i]}"
  if [[ "$output" != *"$expected"* ]]; then
    printf 'Missing expected existing subscription: %s\n%s\n' "$expected" "$output" >&2
    exit 1
  fi
done
if [[ "$output" == *"[Warning]"* || "$output" == *"pubsub subscriptions create"* ]]; then
  printf 'Existing subscriptions should not be changed or warn about their endpoints:\n%s\n' "$output" >&2
  exit 1
fi

output="$(MOCK_MISSING_REGIONAL=1 DRY_RUN=1 GCLOUD="$TEST_DIR/gcloud" bash "$SCRIPT" sandbox 2>&1)"
if [[ "$output" != *"[Error] Regional URL"* || "$output" == *"pubsub topics create"* ||
  "$output" == *"pubsub subscriptions create"* ]]; then
  printf 'Missing regional URL should be reported without creating resources:\n%s\n' "$output" >&2
  exit 1
fi

output="$(MOCK_INVALID_NAMESPACE=1 DRY_RUN=1 GCLOUD="$TEST_DIR/gcloud" bash "$SCRIPT" sandbox 2>&1)"
if [[ "$output" != *"[Error] Project number unavailable"* || "$output" == *"pubsub topics create"* ||
  "$output" == *"pubsub subscriptions create"* ]]; then
  printf 'Invalid project number should be reported without creating resources:\n%s\n' "$output" >&2
  exit 1
fi

output="$(MOCK_DESCRIBE_FAILURE=1 DRY_RUN=1 GCLOUD="$TEST_DIR/gcloud" bash "$SCRIPT" sandbox 2>&1)"
if [[ "$output" != *"[Error] Could not describe Cloud Run service"* || "$output" == *"pubsub topics create"* ||
  "$output" == *"pubsub subscriptions create"* ]]; then
  printf 'Describe failures should be reported without creating resources:\n%s\n' "$output" >&2
  exit 1
fi

echo "Pub/Sub endpoint tests passed."
