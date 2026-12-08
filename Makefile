VENV    := .venv/bin
PLAY    := $(VENV)/ansible-playbook
LIMIT   := $(if $(HOST),-l $(HOST),)
EXTRA   := $(if $(FORCE),-e esp32_force_flash=true,) $(if $(WIFI_GUARD),-e wifi_guard_mode=$(WIFI_GUARD),)
# track B: METHOD=uart_ota|bootloader selects the ESP32 flash method for this run
EXTRA   += $(if $(METHOD),-e esp32_flash_method=$(METHOD),)
# track D: N3 - CONTROL=pilot|follower sets fc_control_mode for this run (like WIFI_GUARD=; the next plain run restores the inventory value)
EXTRA   += $(if $(CONTROL),-e fc_control_mode=$(CONTROL),)

# Ansible Vault (spec 3.4). The password file lives outside the repo; it is NOT set in ansible.cfg
# because ansible errors out when a configured vault_password_file is missing.
VAULT_PASS_FILE ?= $(HOME)/.config/swarm-pi/vault-pass
VAULT_YML       := inventory/group_vars/drones/vault.yml
VAULT_EXAMPLE   := $(VAULT_YML).example
VAULT_FILES      = $(wildcard inventory/group_vars/*/vault.yml inventory/host_vars/*/vault.yml)
VAULT           := $(if $(wildcard $(VAULT_PASS_FILE)),--vault-password-file $(VAULT_PASS_FILE),$(if $(VAULT_FILES),--ask-vault-pass,))

.DEFAULT_GOAL := help
.PHONY: help deps ping setup deploy flash services verify check lint test vault-check vault-init vault-edit

# $(call need,<playbook>,<milestone>) - fail with a clear message for playbooks not written yet
define need
@test -f $(1) || { echo "make $@: not implemented yet ($(2))"; exit 1; }
endef

help:
	@echo "Targets: deps ping setup deploy flash services verify check lint test vault-init vault-edit"
	@echo "Options: HOST=droneN  FORCE=1 (flash)  WIFI_GUARD=off|monitor|enforce (services)  CONTROL=pilot|follower (services)"
	@echo "         METHOD=uart_ota|bootloader (flash)"
	@echo "         VAULT_PASS_FILE=path (default ~/.config/swarm-pi/vault-pass)"

deps:
	@test -x $(VENV)/pip || python3 -m venv .venv
	$(VENV)/pip install -r requirements-dev.txt
	$(VENV)/ansible-galaxy collection install -r requirements.yml

ping:
	$(VENV)/ansible drones -m ansible.builtin.ping $(LIMIT) $(VAULT)

setup:
	$(PLAY) site.yml $(LIMIT) $(EXTRA) $(VAULT)

deploy:
	$(PLAY) playbooks/deploy.yml $(LIMIT) $(EXTRA) $(VAULT)

flash:
	$(call need,playbooks/esp32_flash.yml,M4)
	$(PLAY) playbooks/esp32_flash.yml $(LIMIT) $(EXTRA) $(VAULT)

services:
	$(call need,playbooks/services.yml,M6)
	$(PLAY) playbooks/services.yml $(LIMIT) $(EXTRA) $(VAULT)

verify:
	$(PLAY) playbooks/verify.yml $(LIMIT) $(EXTRA) $(VAULT)

check:
	$(PLAY) site.yml --check --diff $(LIMIT) $(EXTRA) $(VAULT)

lint: vault-check
	$(VENV)/yamllint .
	$(VENV)/ansible-lint

# Unit tests of the Pi app (app/swarm), run on the laptop. Needs pytest + pyzmq in .venv (make deps).
test:
	$(VENV)/python -m pytest

# Fail when any vault.yml is not encrypted (a plaintext secret must never be committed).
vault-check:
	@rc=0; for f in $(VAULT_FILES); do \
		if ! head -n 1 "$$f" | grep -q '^\$$ANSIBLE_VAULT;'; then \
			echo "ERROR: $$f is not encrypted (first line must start with \$$ANSIBLE_VAULT;)."; \
			echo "       Encrypt it with: $(VENV)/ansible-vault encrypt $$f"; rc=1; \
		fi; \
	done; exit $$rc

# Create the vault password file (if missing) and an encrypted vault.yml from the example.
# The plaintext copy lives only in a private temp dir that is always removed.
vault-init:
	@set -e; \
	pdir="$(patsubst %/,%,$(dir $(VAULT_PASS_FILE)))"; \
	[ -d "$$pdir" ] || mkdir -p -m 0700 "$$pdir"; \
	if [ ! -f "$(VAULT_PASS_FILE)" ]; then \
		( umask 077; openssl rand -base64 32 > "$(VAULT_PASS_FILE)" ); \
		chmod 0600 "$(VAULT_PASS_FILE)"; \
		echo "Created vault password file $(VAULT_PASS_FILE) - back it up (password manager); it is not in the repo."; \
	else \
		echo "Vault password file $(VAULT_PASS_FILE) already exists."; \
	fi; \
	if [ -e "$(VAULT_YML)" ]; then \
		echo "$(VAULT_YML) already exists - use 'make vault-edit'."; exit 0; \
	fi; \
	tmp=$$(umask 077; mktemp -d); \
	trap 'rm -rf "$$tmp"; if [ -e "$(VAULT_YML)" ] && ! head -n 1 "$(VAULT_YML)" | grep -q "^\$$ANSIBLE_VAULT;"; then rm -f "$(VAULT_YML)"; fi' EXIT; \
	cp "$(VAULT_EXAMPLE)" "$$tmp/vault.yml"; \
	$(VENV)/ansible-vault encrypt --vault-password-file "$(VAULT_PASS_FILE)" --output "$(VAULT_YML)" "$$tmp/vault.yml"; \
	echo "Created encrypted $(VAULT_YML); opening it to set the real values..."; \
	$(VENV)/ansible-vault edit --vault-password-file "$(VAULT_PASS_FILE)" "$(VAULT_YML)"

vault-edit:
	@test -f $(VAULT_YML) || { echo "make $@: $(VAULT_YML) does not exist - run 'make vault-init'"; exit 1; }
	$(VENV)/ansible-vault edit $(VAULT) $(VAULT_YML)
