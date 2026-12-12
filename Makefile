INCIDENT ?= inc-1
PY := .venv/bin/python
UV := $(shell command -v uv 2>/dev/null)

.PHONY: setup run eval test smoke data clean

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

clean:
	rm -rf output sandbox
