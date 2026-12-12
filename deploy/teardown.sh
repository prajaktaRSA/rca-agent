#!/usr/bin/env bash
# Remove everything aws_setup.sh created. Run in CloudShell: bash deploy/teardown.sh
set -euo pipefail

REGION="${AWS_REGION:-us-east-1}"
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"
NAME=rca-agent
ROLE=rca-agent-role
PROFILE=rca-agent-profile
SG_NAME=rca-agent-sg

IDS=$(aws ec2 describe-instances \
  --filters Name=tag:Name,Values="$NAME" Name=instance-state-name,Values=pending,running,stopping,stopped \
  --query 'Reservations[].Instances[].InstanceId' --output text)
if [[ -n "$IDS" ]]; then
  echo "==> terminating $IDS"
  # shellcheck disable=SC2086
  aws ec2 terminate-instances --instance-ids $IDS >/dev/null
  # shellcheck disable=SC2086
  aws ec2 wait instance-terminated --instance-ids $IDS
else
  echo "==> no $NAME instances"
fi

SG_IDS=$(aws ec2 describe-security-groups --filters Name=group-name,Values="$SG_NAME" \
  --query 'SecurityGroups[].GroupId' --output text)
for sg in $SG_IDS; do
  echo "==> deleting security group $sg"
  for i in 1 2 3 4 5 6; do
    aws ec2 delete-security-group --group-id "$sg" && break
    echo "   still in use (network interface detaching), retry in 10s"; sleep 10
  done
done

if aws iam get-instance-profile --instance-profile-name "$PROFILE" >/dev/null 2>&1; then
  echo "==> deleting instance profile $PROFILE"
  aws iam remove-role-from-instance-profile --instance-profile-name "$PROFILE" --role-name "$ROLE" 2>/dev/null || true
  aws iam delete-instance-profile --instance-profile-name "$PROFILE"
fi

if aws iam get-role --role-name "$ROLE" >/dev/null 2>&1; then
  echo "==> deleting role $ROLE"
  for arn in $(aws iam list-attached-role-policies --role-name "$ROLE" --query 'AttachedPolicies[].PolicyArn' --output text); do
    aws iam detach-role-policy --role-name "$ROLE" --policy-arn "$arn"
  done
  for p in $(aws iam list-role-policies --role-name "$ROLE" --query 'PolicyNames[]' --output text); do
    aws iam delete-role-policy --role-name "$ROLE" --policy-name "$p"
  done
  aws iam delete-role --role-name "$ROLE"
fi
echo "==> teardown complete"
