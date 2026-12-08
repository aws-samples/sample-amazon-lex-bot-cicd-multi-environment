#!/usr/bin/env bash
# Delete sample resources after an explicit account-and-Region confirmation.

set -euo pipefail

REGION=""
ENVIRONMENTS="tst01,tst02,tst03,prod"
BUCKET_PREFIX="lex-gitops"

usage() {
  cat <<'EOF'
Usage: scripts/teardown.sh --region REGION [options]

Options:
  --environments LIST   Comma-separated Lex environments to remove.
                        Default: tst01,tst02,tst03,prod
  --bucket-prefix NAME  Prefix supplied to cfn/s3-buckets.yml.
                        Default: lex-gitops
  -h, --help            Show this help.

The script always prompts for an account-specific confirmation. It does not
remove a CloudTrail trail, Secrets Manager secret, or shared GitHub OIDC
provider stack.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --region)
      REGION="${2:-}"
      shift 2
      ;;
    --environments)
      ENVIRONMENTS="${2:-}"
      shift 2
      ;;
    --bucket-prefix)
      BUCKET_PREFIX="${2:-}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ -z "$REGION" ]]; then
  echo "--region is required" >&2
  exit 2
fi
if [[ ! "$REGION" =~ ^[a-z]{2}(-gov)?-[a-z]+-[0-9]+$ ]]; then
  echo "Invalid AWS Region: $REGION" >&2
  exit 2
fi
if [[ ! "$BUCKET_PREFIX" =~ ^[a-z0-9-]{3,24}$ ]]; then
  echo "Invalid bucket prefix: $BUCKET_PREFIX" >&2
  exit 2
fi
if [[ ! "$ENVIRONMENTS" =~ ^[a-z0-9]+(,[a-z0-9]+)*$ ]]; then
  echo "Invalid environment list: $ENVIRONMENTS" >&2
  exit 2
fi

ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
CALLER_ARN=$(aws sts get-caller-identity --query Arn --output text)
IMPORT_BUCKET="${BUCKET_PREFIX}-imports-${ACCOUNT_ID}-${REGION}"
EXPORT_BUCKET="${BUCKET_PREFIX}-exports-${ACCOUNT_ID}-${REGION}"
LOG_BUCKET="${BUCKET_PREFIX}-logs-${ACCOUNT_ID}-${REGION}"

IFS=',' read -r -a ENV_ARRAY <<< "$ENVIRONMENTS"

cat <<EOF
AWS caller: ${CALLER_ARN}
Account:    ${ACCOUNT_ID}
Region:     ${REGION}

This will delete, when present:
  - CloudFormation stack lex-gitops-capture
EOF
for environment in "${ENV_ARRAY[@]}"; do
  echo "  - CloudFormation stack lexbot-${environment}"
done
cat <<EOF
  - CloudFormation stack lex-gitops-github-role
  - Every object version and delete marker in:
      ${IMPORT_BUCKET}
      ${EXPORT_BUCKET}
      ${LOG_BUCKET}
  - CloudFormation stack lex-gitops-buckets

It will NOT delete CloudTrail, Secrets Manager secrets, GitHub resources, or
shared stack github-actions-oidc-provider.
EOF

CONFIRMATION="delete ${ACCOUNT_ID} ${REGION}"
printf "Type '%s' to continue: " "$CONFIRMATION"
read -r RESPONSE
if [[ "$RESPONSE" != "$CONFIRMATION" ]]; then
  echo "Confirmation did not match; nothing was deleted."
  exit 1
fi

stack_exists() {
  aws cloudformation describe-stacks \
    --stack-name "$1" \
    --region "$REGION" >/dev/null 2>&1
}

delete_stack() {
  local stack_name="$1"
  if ! stack_exists "$stack_name"; then
    echo "Stack ${stack_name} does not exist; skipping."
    return
  fi

  echo "Deleting stack ${stack_name}..."
  aws cloudformation delete-stack \
    --stack-name "$stack_name" \
    --region "$REGION"
  aws cloudformation wait stack-delete-complete \
    --stack-name "$stack_name" \
    --region "$REGION"
}

empty_versioned_bucket() {
  local bucket="$1"
  local response_file delete_file count

  if ! aws s3api head-bucket --bucket "$bucket" >/dev/null 2>&1; then
    echo "Bucket ${bucket} does not exist or is inaccessible; skipping."
    return
  fi

  response_file=$(mktemp)
  delete_file=$(mktemp)
  trap 'rm -f "$response_file" "$delete_file"' RETURN

  echo "Deleting every version from ${bucket}..."
  while true; do
    aws s3api list-object-versions \
      --bucket "$bucket" \
      --region "$REGION" \
      --max-items 1000 \
      --output json > "$response_file"

    jq '{Objects: ((.Versions // []) + (.DeleteMarkers // []) | map({Key, VersionId})), Quiet: true}' \
      "$response_file" > "$delete_file"
    count=$(jq '.Objects | length' "$delete_file")
    if [[ "$count" == "0" ]]; then
      break
    fi

    aws s3api delete-objects \
      --bucket "$bucket" \
      --region "$REGION" \
      --delete "file://${delete_file}" >/dev/null
  done

  rm -f "$response_file" "$delete_file"
  trap - RETURN
}

delete_bucket() {
  local bucket="$1"
  if ! aws s3api head-bucket --bucket "$bucket" --region "$REGION" >/dev/null 2>&1; then
    return
  fi
  echo "Deleting bucket ${bucket}..."
  aws s3api delete-bucket --bucket "$bucket" --region "$REGION"
}

delete_stack "lex-gitops-capture"
for environment in "${ENV_ARRAY[@]}"; do
  delete_stack "lexbot-${environment}"
done
delete_stack "lex-gitops-github-role"

empty_versioned_bucket "$IMPORT_BUCKET"
delete_bucket "$IMPORT_BUCKET"
empty_versioned_bucket "$EXPORT_BUCKET"
delete_bucket "$EXPORT_BUCKET"
empty_versioned_bucket "$LOG_BUCKET"
delete_bucket "$LOG_BUCKET"
delete_stack "lex-gitops-buckets"

echo "Cleanup completed for account ${ACCOUNT_ID} in ${REGION}."
