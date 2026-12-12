# rca-agent

A small multi-agent system, built on the Claude Agent SDK (Python), that investigates a recorded incident the way a senior engineer would and writes a root cause analysis.

```
make run INCIDENT=inc-1
```
writes
- `output/inc-1/notes.md`: running investigation log + hypotheses table
- `output/inc-1/rca.md`: the final RCA (from `rca/rca_template.md`)
- `output/inc-1/trace.jsonl`: every agent message, tool call, tool result and guard decision

and prints live progress (agent → tool → short args) and a final verdict, root cause, confidence, cost, turns and duration.

## How it works

```
lead investigator (rca/prompts/lead.md)
 │  tools: Agent, Read, Write(output/<id>/ only), get_alert, get_metrics, list_deploys, get_flag_history
 ├── log-analyst        search_logs, get_metrics        → earliest error, counts by cohort, 1 stack trace
 ├── code-investigator  Read, Grep, Glob, Bash(read-only git) on workspace/mini-billing
 ├── repro-tester       Read, Write(sandbox/), Bash      → minimal pytest vs bad + last-good release
 └── rca-reviewer       Read                             → proven / unproven / wrong claims
```

The lead follows a fixed method: what's broken → when it started → what changed in the 30 min before → what the errors say (earliest, not loudest) → where in the code → prove it (prediction, then a cheap log check, then a sandbox repro). It keeps a hypotheses table with rejected rows, drafts the RCA, has it reviewed, does one revision round and saves the result.

| file | what |
|---|---|
| `rca/main.py` | CLI, `ClaudeAgentOptions`, live progress, trace, summary |
| `rca/agents.py` | four `AgentDefinition`s (`model="inherit"`, `maxTurns=12`) |
| `rca/tools.py` | in-process MCP server `rca` (5 tools, bound to one incident, ≤2 KB per result) |
| `rca/guard.py` | `PreToolUse` hook: per-agent tool allowlist, Bash allowlist, path rules |
| `scripts/build_target_repo.py` | builds `workspace/mini-billing` (git, tags v1.3.0 good / v1.4.0 bad) |
| `scripts/generate_logs.py` | generates `incidents/inc-1/*` and `eval/inc-1.expected.json` (seed 42) |
| `eval/evaluate.py` | scores `rca.md` out of 5 |

### Safety guard
A `PreToolUse` hook runs on every tool call from the lead and from every subagent. Inside a subagent, the hook input carries `agent_type`. The hook returns an explicit allow or deny:
- **Per-agent tool allowlist.** The lead can't run Bash, read code or search logs. It can delegate only to the 4 subagents, not to built-ins like `general-purpose`.
- **Bash.** Only `git log|show|diff|blame|archive|tag|rev-parse|ls-files`, `ls cat grep head tail wc cd`; repro-tester also gets `python pytest mkdir tar`. Denied: `curl wget ssh aws pip sudo rm`, `git push/commit/checkout/reset`, `$(…)`, backticks, output redirection, and paths outside the project root. `tar -x`/`mkdir` may only target `sandbox/` or `output/`.
- **Write/Edit.** The lead may write only under `output/<incident>/` and repro-tester only under `sandbox/`.
- **Read/Grep/Glob.** Only inside the project root, and never `eval/`.
- **Isolation.** `setting_sources=[]` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`: no CLAUDE.md, no user or project settings. All instructions come from `rca/prompts/`.
- **Limits.** Lead `max_turns=40`, `max_budget_usd=3.0` (a client-side estimate, so it can overshoot slightly), subagent `maxTurns=12`.
- **Known gap.** repro-tester can run `python`, which can do anything the OS user can. That's acceptable on a throwaway EC2 instance with a Bedrock-only role. See backlog: container sandbox.

### The test incident (inc-1, synthetic)
Alert at 14:10: "Webhook delivery failures and growing backlog". billing-service v1.4.0 was deployed at 14:01. It adds `customer["billing_address"]["country"]` to the webhook payload with no null check, at `billing/webhook.py:25`. Merchants without a billing address hit `KeyError`.
- **Decoy.** The `new_tax_engine` flag went to 10% at 13:59, but errors appear in both flag cohorts.
- **Victim.** `webhook-consumer` timeouts start at 14:05.
- **Noise in the release diff.** A requests patch bump and a tax helper rename.
- **Process gap.** The existing tests pass on both tags; nothing tests the missing-address case.

## Local development
```
make setup        # venv, deps, build workspace/mini-billing
make test         # tools, guard, eval scorer, target-repo checks (no Bedrock needed)
make run INCIDENT=inc-1   # needs Bedrock (or ANTHROPIC_API_KEY) credentials
make eval INCIDENT=inc-1
```
Config is env vars only, listed in `deploy/env.example`. No keys in code.

## Deploy in 15 minutes (AWS, us-east-1)

**Prerequisites**
1. Bedrock in **us-east-1**: an **active** (not Legacy) Claude model your account can use. Default: `us.anthropic.claude-sonnet-5-5`; override with `ANTHROPIC_MODEL`. The first time, submit the Anthropic use-case form if asked.
2. This repo pushed to GitHub. Make it public (all data is synthetic), or keep it private and use `https://<read-only-token>@github.com/<you>/rca-agent.git` as REPO_URL. The token is stripped from the remote after the clone, but it stays visible in the instance's user data.
3. Recommended: AWS Budgets → create a monthly cost budget (e.g. $20) with an email alert.

**In AWS CloudShell (us-east-1)**
```
git clone https://github.com/prajaktaRSA/rca-agent.git rca-agent && cd rca-agent
bash deploy/aws_setup.sh https://github.com/prajaktaRSA/rca-agent.git
```
This creates the role `rca-agent-role` (Bedrock invoke, the Marketplace subscribe actions Bedrock needs on first model use, SSM core), an instance profile, a security group with no inbound rules, and a t3.small AL2023 instance with 20 GB gp3, tagged `Name=rca-agent`. It prints the instance id.

**On the instance** (EC2 → Instances → rca-agent → Connect → Session Manager → Connect)
```
sudo su - ec2-user
ls ~/READY                 # missing? sudo tail -f /var/log/rca-setup.log  (3-5 min)
cd ~/rca-agent
make smoke                 # expects rca-agent-role + "OK" from the model
make run INCIDENT=inc-1
make eval INCIDENT=inc-1
```

**Teardown (CloudShell)**
```
bash deploy/teardown.sh
```

## Running without Claude: Amazon Nova or OpenAI gpt-oss on Bedrock
If you can't use Claude on Bedrock (for example, the Marketplace subscription fails with `INVALID_PAYMENT_INSTRUMENT`), run the same agents on Bedrock's first-party models through a local **LiteLLM gateway**. The gateway accepts Anthropic-format requests on `127.0.0.1:4000` and forwards them to Bedrock with the instance role. AWS bills these models per token, directly, with no Marketplace subscription. They are not free, but they are cheap.

```
make gateway-setup          # once (user_data.sh already does it on new instances)
make smoke-gw               # tests gpt-oss-120b, gpt-oss-20b, nova-premier, nova-pro, nova-lite
make run-gw INCIDENT=inc-1 MODEL=gpt-oss-120b
make eval INCIDENT=inc-1
make gateway-stop
```
Models are defined in `deploy/gateway/litellm_config.yaml`. gpt-oss runs in us-west-2 and Nova in us-east-1, and the IAM policy already allows both.

Caveats:
- The agent prompts and tools were tuned for Claude. Expect weaker delegation and lower eval scores, especially with the smaller models.
- The CLI's cost line and the $3 cap use Claude pricing estimates, so they are inaccurate for these models. `--max-turns` still limits the run.

## Backlog (not in v1)
- Real Splunk REST tool
- Real metrics (CloudWatch / Grafana)
- Real deploy history from CI/CD
- GitHub App read-only code access at the deployed commit
- Topology lookup (site → shard)
- Service catalog (service → repo, owner, log index, dashboard, symptoms)
- Skills per incident type
- More incidents: version mismatch between services, env override, old library, concurrency race (2 replicas, no idempotency)
- PagerDuty trigger + Slack output with human approval
- ECS Fargate or Bedrock AgentCore + SessionStore on S3/DynamoDB
- OpenTelemetry tracing
- Eval harness over past incidents
- Cheaper model for subagents (pin `AgentDefinition.model` to a Bedrock-enabled Haiku id)
- Multi-tenant isolation
- Container/microVM sandbox for repro-tester (today: guard + throwaway instance)
- Trim the base tool set with `ClaudeAgentOptions.tools` once the Agent/Task naming on the target CLI version is confirmed (today the guard denies tools outside each agent's allowlist)
