#!/usr/bin/env bash
# Provision one EC2 instance that runs rca-agent against Bedrock.
# Run in AWS CloudShell (us-east-1):  bash deploy/aws_setup.sh <REPO_URL>
# Idempotent: re-running reuses the role, profile, security group and a running instance.
set -euo pipefail

REPO_URL="${1:?usage: aws_setup.sh <REPO_URL>}"
REGION="${AWS_REGION:-us-east-1}"
NAME=rca-agent
ROLE=rca-agent-role
PROFILE=rca-agent-profile
SG_NAME=rca-agent-sg
INSTANCE_TYPE="${INSTANCE_TYPE:-t3.small}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"

log() { printf '\n==> %s\n' "$*"; }

ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
log "account $ACCOUNT, region $REGION"

# ---------------------------------------------------------------- IAM role
TRUST='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
POLICY=$(cat <<'JSON'
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "BedrockInvoke",
      "Effect": "Allow",
      "Action": [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream",
        "bedrock:ListInferenceProfiles",
        "bedrock:GetInferenceProfile"
      ],
      "Resource": [
        "arn:aws:bedrock:*:*:inference-profile/*",
        "arn:aws:bedrock:*:*:application-inference-profile/*",
        "arn:aws:bedrock:*::foundation-model/*"
      ]
    },
    {
      "Sid": "BedrockMarketplaceSubscribe",
      "Effect": "Allow",
      "Action": ["aws-marketplace:ViewSubscriptions", "aws-marketplace:Subscribe"],
      "Resource": "*",
      "Condition": {"StringEquals": {"aws:CalledViaLast": "bedrock.amazonaws.com"}}
    }
  ]
}
JSON
)

if aws iam get-role --role-name "$ROLE" >/dev/null 2>&1; then
  log "role $ROLE exists"
else
  log "creating role $ROLE"
  aws iam create-role --role-name "$ROLE" --assume-role-policy-document "$TRUST" \
    --tags Key=Name,Value="$NAME" >/dev/null
fi
aws iam put-role-policy --role-name "$ROLE" --policy-name rca-agent-bedrock --policy-document "$POLICY"
aws iam attach-role-policy --role-name "$ROLE" \
  --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore

if aws iam get-instance-profile --instance-profile-name "$PROFILE" >/dev/null 2>&1; then
  log "instance profile $PROFILE exists"
else
  log "creating instance profile $PROFILE"
  aws iam create-instance-profile --instance-profile-name "$PROFILE" >/dev/null
  aws iam add-role-to-instance-profile --instance-profile-name "$PROFILE" --role-name "$ROLE"
  log "waiting for IAM propagation"
  aws iam wait instance-profile-exists --instance-profile-name "$PROFILE"
  sleep 15
fi

# ---------------------------------------------------------------- network
VPC_ID=$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
if [[ "$VPC_ID" == "None" || -z "$VPC_ID" ]]; then
  echo "No default VPC in $REGION. Create one with: aws ec2 create-default-vpc" >&2; exit 1
fi
SG_ID=$(aws ec2 describe-security-groups --filters Name=group-name,Values="$SG_NAME" Name=vpc-id,Values="$VPC_ID" \
  --query 'SecurityGroups[0].GroupId' --output text)
if [[ "$SG_ID" == "None" || -z "$SG_ID" ]]; then
  log "creating security group $SG_NAME (no inbound rules)"
  SG_ID=$(aws ec2 create-security-group --group-name "$SG_NAME" --vpc-id "$VPC_ID" \
    --description "rca-agent: no inbound, egress only (Session Manager + Bedrock)" \
    --tag-specifications "ResourceType=security-group,Tags=[{Key=Name,Value=$NAME}]" \
    --query GroupId --output text)
else
  log "security group $SG_ID exists"
fi

# ---------------------------------------------------------------- instance
EXISTING=$(aws ec2 describe-instances \
  --filters Name=tag:Name,Values="$NAME" Name=instance-state-name,Values=pending,running,stopping,stopped \
  --query 'Reservations[].Instances[].InstanceId' --output text)
if [[ -n "$EXISTING" ]]; then
  INSTANCE_ID=$(echo "$EXISTING" | awk '{print $1}')
  log "instance $INSTANCE_ID already exists (tag Name=$NAME); not launching another"
else
  AMI=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
    --query Parameter.Value --output text)
  log "launching $INSTANCE_TYPE from $AMI"
  USER_DATA=$(mktemp)
  # REPO_URL may contain a read-only token; escape for sed.
  ESCAPED=$(printf '%s' "$REPO_URL" | sed -e 's/[&|\\]/\\&/g')
  sed "s|__REPO_URL__|$ESCAPED|" "$HERE/user_data.sh" > "$USER_DATA"
  for attempt in 1 2 3 4 5; do
    if INSTANCE_ID=$(aws ec2 run-instances \
        --image-id "$AMI" --instance-type "$INSTANCE_TYPE" \
        --iam-instance-profile Name="$PROFILE" \
        --security-group-ids "$SG_ID" \
        --metadata-options HttpTokens=required,HttpEndpoint=enabled \
        --block-device-mappings 'DeviceName=/dev/xvda,Ebs={VolumeSize=20,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}' \
        --user-data "file://$USER_DATA" \
        --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME}]" \
        --query 'Instances[0].InstanceId' --output text 2>/tmp/rca-run.err); then
      break
    fi
    if grep -q "Invalid IAM Instance Profile" /tmp/rca-run.err; then
      echo "instance profile not visible yet, retrying in 10s ($attempt/5)"; sleep 10
    else
      cat /tmp/rca-run.err >&2; exit 1
    fi
  done
  rm -f "$USER_DATA"
  [[ -n "${INSTANCE_ID:-}" ]] || { echo "run-instances failed" >&2; exit 1; }
  log "waiting for $INSTANCE_ID to be running"
  aws ec2 wait instance-running --instance-ids "$INSTANCE_ID"
fi

cat <<EOF

============================================================
rca-agent instance: $INSTANCE_ID   (region $REGION)
============================================================
Setup takes about 3-5 minutes after boot (log: /var/log/rca-setup.log).

Next steps:
  1. EC2 console -> Instances -> $INSTANCE_ID -> Connect -> Session Manager -> Connect
     (or: aws ssm start-session --target $INSTANCE_ID)
  2. sudo su - ec2-user
  3. ls ~/READY            # exists when setup is done; else: sudo tail -f /var/log/rca-setup.log
  4. cd ~/rca-agent && make smoke
  5. make run INCIDENT=inc-1
  6. make eval INCIDENT=inc-1
  7. When done (from CloudShell): bash deploy/teardown.sh
EOF
