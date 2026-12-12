INCIDENT ?= inc-1
MODEL ?= gpt-oss-120b
# Through the gateway the CLI prices tokens as if they were Claude, so its cost cap is
# meaningless (real gpt-oss/Nova cost is ~100x lower). Turn caps still bound the run.
GW_BUDGET ?= 100
GW_URL := http://127.0.0.1:4000
PY := .venv/bin/python
UV := $(shell command -v uv 2>/dev/null)

.PHONY: setup run eval test smoke data clean gateway-setup gateway gateway-stop smoke-gw run-gw

setup: ## venv + deps + build the target git repo
ifdef UV
	uv venv --allow-existing --python 3.12 .venv
	uv pip install --python $(PY) -r requirements.txt
else
	python3.12 -m venv .venv || python3 -m venv .venv
	$(PY) -m pip install -q -r requirements.txt
endif
	$(PY) scripts/build_target_repo.py

data: ## regenerate incident data (deterministic, already committed)
	$(PY) scripts/generate_logs.py

run: ## investigate an incident: make run INCIDENT=inc-1
	$(PY) -m rca.main --incident $(INCIDENT)

eval: ## score output/<incident>/rca.md
	$(PY) eval/evaluate.py --incident $(INCIDENT)

test:
	$(PY) -m pytest

smoke: ## check AWS identity + Bedrock access (on EC2)
	bash deploy/smoke_test.sh

# ---- non-Claude models on Bedrock via a local LiteLLM gateway (no Marketplace needed)
gateway-setup: ## separate venv for LiteLLM
ifdef UV
	uv venv --allow-existing --python 3.12 .venv-gateway
	uv pip install --python .venv-gateway/bin/python -r deploy/gateway/requirements.txt
else
	python3 -m venv .venv-gateway && .venv-gateway/bin/pip install -q -r deploy/gateway/requirements.txt
endif

gateway: ## start the gateway on 127.0.0.1:4000
	bash deploy/gateway/gateway.sh start

gateway-stop:
	bash deploy/gateway/gateway.sh stop

smoke-gw: ## test each gateway model through Bedrock
	bash deploy/gateway/gateway.sh test

run-gw: ## make run-gw INCIDENT=inc-1 MODEL=gpt-oss-120b
	bash deploy/gateway/gateway.sh start
	env -u CLAUDE_CODE_USE_BEDROCK -u ANTHROPIC_API_KEY \
	  ANTHROPIC_BASE_URL=$(GW_URL) ANTHROPIC_AUTH_TOKEN=sk-rca-local \
	  ANTHROPIC_MODEL=$(MODEL) ANTHROPIC_DEFAULT_SONNET_MODEL=$(MODEL) \
	  ANTHROPIC_DEFAULT_OPUS_MODEL=$(MODEL) ANTHROPIC_DEFAULT_HAIKU_MODEL=$(MODEL) \
	  $(PY) -m rca.main --incident $(INCIDENT) --budget $(GW_BUDGET)

clean:
	rm -rf output sandbox
