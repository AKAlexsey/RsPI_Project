VENV    := .venv/bin
PLAY    := $(VENV)/ansible-playbook
LIMIT   := $(if $(HOST),-l $(HOST),)
EXTRA   := $(if $(FORCE),-e esp32_force_flash=true,) $(if $(WIFI_GUARD),-e wifi_guard_mode=$(WIFI_GUARD),)

.DEFAULT_GOAL := help
.PHONY: help deps ping setup deploy flash services verify check lint

# $(call need,<playbook>,<milestone>) - fail with a clear message for playbooks not written yet
define need
@test -f $(1) || { echo "make $@: not implemented yet ($(2))"; exit 1; }
endef

help:
	@echo "Targets: deps ping setup deploy flash services verify check lint"
	@echo "Options: HOST=droneN  FORCE=1 (flash)  WIFI_GUARD=off|monitor|enforce (services)"

deps:
	@test -x $(VENV)/pip || python3 -m venv .venv
	$(VENV)/pip install -r requirements-dev.txt
	$(VENV)/ansible-galaxy collection install -r requirements.yml

ping:
	$(VENV)/ansible drones -m ansible.builtin.ping $(LIMIT)

setup:
	$(PLAY) site.yml $(LIMIT) $(EXTRA)

deploy:
	$(call need,playbooks/deploy.yml,M3)
	$(PLAY) playbooks/deploy.yml $(LIMIT) $(EXTRA)

flash:
	$(call need,playbooks/esp32_flash.yml,M4)
	$(PLAY) playbooks/esp32_flash.yml $(LIMIT) $(EXTRA)

services:
	$(call need,playbooks/services.yml,M6)
	$(PLAY) playbooks/services.yml $(LIMIT) $(EXTRA)

verify:
	$(PLAY) playbooks/verify.yml $(LIMIT) $(EXTRA)

check:
	$(PLAY) site.yml --check --diff $(LIMIT) $(EXTRA)

lint:
	$(VENV)/yamllint .
	$(VENV)/ansible-lint
