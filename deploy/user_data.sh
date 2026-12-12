#!/bin/bash
# EC2 user data (Amazon Linux 2023). aws_setup.sh replaces __REPO_URL__.
set -euxo pipefail
exec > >(tee -a /var/log/rca-setup.log) 2>&1

REPO_URL='__REPO_URL__'
APP=/home/ec2-user/rca-agent

dnf install -y git make tar

# Runtime config (no secrets: the instance role supplies AWS credentials)
cat > /etc/profile.d/rca-agent.sh <<'EOF'
export CLAUDE_CODE_USE_BEDROCK=1
export AWS_REGION=us-east-1
export ANTHROPIC_MODEL=us.anthropic.claude-sonnet-5-5
export ANTHROPIC_DEFAULT_SONNET_MODEL=us.anthropic.claude-sonnet-5-5
export ANTHROPIC_DEFAULT_HAIKU_MODEL=us.anthropic.claude-haiku-4-5-20251001-v1:0
export CLAUDE_CODE_DISABLE_AUTO_MEMORY=1
export PATH="$HOME/.local/bin:$PATH"
EOF
chmod 644 /etc/profile.d/rca-agent.sh

sudo -u ec2-user -i bash <<EOF
set -euxo pipefail
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="\$HOME/.local/bin:\$PATH"
if [ ! -d "$APP/.git" ]; then git clone "$REPO_URL" "$APP"; fi
cd "$APP"
# strip any token from the stored remote URL
git remote set-url origin "\$(git remote get-url origin | sed -E 's#https://[^@]+@#https://#')"
uv python install 3.12
make setup
make gateway-setup || echo 'gateway setup failed (optional)'
touch /home/ec2-user/READY
EOF
echo "rca-agent setup complete"
