#!/usr/bin/env bash
# Check identity and Bedrock access from the instance. Run: make smoke
set -uo pipefail

REGION="${AWS_REGION:-us-east-1}"
MODEL="${ANTHROPIC_MODEL:-us.anthropic.claude-sonnet-4-6}"
FAIL=0

echo "== 1. identity"
if ID=$(aws sts get-caller-identity --output text --query Arn 2>&1); then
  echo "   $ID"
  if [[ "$ID" == *rca-agent-role* ]]; then echo "   PASS: running as rca-agent-role"
  else echo "   WARN: not rca-agent-role. On EC2, check the instance profile is attached."; fi
else
  echo "   FAIL: $ID"
  echo "   Fix: attach instance profile rca-agent-profile (re-run deploy/aws_setup.sh)."
  exit 1
fi

echo "== 2. bedrock converse ($MODEL in $REGION)"
OUT=$(aws bedrock-runtime converse --region "$REGION" --model-id "$MODEL" \
  --messages '[{"role":"user","content":[{"text":"Reply OK"}]}]' \
  --inference-config '{"maxTokens":10}' \
  --query 'output.message.content[0].text' --output text 2>&1)
RC=$?
if [[ $RC -eq 0 ]]; then
  echo "   model replied: $OUT"
  echo "   PASS"
else
  FAIL=1
  echo "   FAIL: $OUT"
  case "$OUT" in
    *"on-demand throughput isn"*|*"on-demand throughput isn't supported"*)
      echo "   Fix: use the cross-region inference profile id (us.anthropic....), not the bare model id."
      echo "        e.g. export ANTHROPIC_MODEL=us.anthropic.claude-sonnet-4-6" ;;
    *AccessDenied*|*"not authorized"*)
      echo "   Fix: (a) role policy must allow bedrock:InvokeModel* on inference-profile/* and foundation-model/*"
      echo "        (re-run deploy/aws_setup.sh), or (b) the model is not enabled for this account:"
      echo "        Bedrock console -> Model access -> request access to Anthropic Claude in $REGION." ;;
    *"model identifier is invalid"*|*ValidationException*)
      echo "   Fix: check the model id. List profiles with:"
      echo "        aws bedrock list-inference-profiles --region $REGION --query 'inferenceProfileSummaries[].inferenceProfileId'" ;;
    *ResourceNotFound*|*"use case details"*)
      echo "   Fix: submit the Anthropic use-case form in Bedrock console -> Model access, then wait a few minutes." ;;
    *"Unable to locate credentials"*|*ExpiredToken*)
      echo "   Fix: no credentials. Run on the EC2 instance (role) or refresh your session." ;;
    *ThrottlingException*|*"Too many"*)
      echo "   Fix: throttled. Wait a minute and retry, or request a quota increase." ;;
  esac
fi

[[ $FAIL -eq 0 ]] && echo "SMOKE TEST PASSED" || echo "SMOKE TEST FAILED"
exit $FAIL
