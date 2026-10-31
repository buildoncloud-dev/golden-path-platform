# golden-path-platform
#
#   make demo        scaffold a service, deploy it to kind through ArgoCD, print the scorecard
#   make demo-local  same but without docker/kind (fast, CI-safe)
#
# Every target is a thin wrapper around a stdlib-only Python tool in tools/, so
# the same command works on a laptop, in CI, and inside a container. Echo lines
# avoid quotes and blank-line tricks because GNU make on Windows runs them
# through cmd.exe, where `echo "x"` prints the quotes and `echo` prints
# "ECHO is on.".

PY ?= python
SERVICE ?= demo-api
KEEP ?=
SCAFFOLD = $(PY) tools/scaffold.py
SCORECARD = $(PY) tools/scorecard.py

.DEFAULT_GOAL := help

.PHONY: help demo demo-local scaffold scorecard runbooks check describe down clean

help:
	@echo golden-path-platform
	@$(PY) -c "print()"
	@echo   make demo         scaffold -> kind -> ArgoCD -> scorecard (~2-3 min once images are cached)
	@echo   make demo-local   scaffold -> scorecard -> runbook lint, no cluster (~1s)
	@$(PY) -c "print()"
	@echo   make scaffold     scaffold services/$(SERVICE) from template.yaml
	@echo   make describe     print the template parameters and steps
	@echo   make scorecard    pass/fail table for every service
	@echo   make runbooks     lint every runbook (fails CI on drift)
	@echo   make check        runbooks + scorecard, the gate CI runs
	@$(PY) -c "print()"
	@echo   make down         delete the kind cluster
	@echo   make clean        remove .demo and the scaffolded demo service
	@$(PY) -c "print()"
	@echo   KEEP=1 make demo  keep the cluster for inspection

demo:
	$(PY) scripts/demo.py $(if $(KEEP),--keep,)

demo-local:
	$(PY) scripts/demo.py --skip-cluster

scaffold:
	$(SCAFFOLD) new --name $(SERVICE) --force

describe:
	$(SCAFFOLD) describe

scorecard:
	$(SCORECARD)

runbooks:
	$(PY) tools/runbook_lint.py

check: runbooks scorecard
	@echo golden path checks passed: required scorecard checks + runbook lint

down:
	-kind delete cluster --name golden-path

clean:
	$(PY) -c "import shutil; shutil.rmtree('.demo', ignore_errors=True); shutil.rmtree('services/$(SERVICE)', ignore_errors=True)"
