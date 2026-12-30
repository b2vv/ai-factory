-include .env
export KIT PROJECT SCANNER_HOME ID
.PHONY: help test setup update apply check status scan scanner-install update-db
ifneq ($(filter setup update apply check status scan scanner-install update-db,$(MAKECMDGOALS)),)
ifndef KIT
$(error Run cp .env.example .env and set KIT in .env)
endif
endif
host = python3 -I -B tools/bootstrap_host.py
paths = --home "$$HOME" --kit "$$KIT"
scanner = python3 -I -B "$${KIT}-packages/scanners/factory-scan"

help:
	@printf '%s\n' 'help  List commands' 'test  Test changed modules' 'setup  Preview installation' \
	  'update  Preview an update from this checkout' 'apply ID=...  Apply a preview' 'check  Check the host' \
	  'status  Show installed version' 'scan PROJECT=...  Scan a commit' 'scanner-install  Prepare the scanner' 'update-db  Refresh the vulnerability database'
test:
	@python3 -B tools/run_tests.py --changed main
setup update:
	$(if $(filter update,$@),@echo "Using this checkout as it is. This command does not pull.")
	@$(host) setup $(paths)
apply:
	@$(host) setup $(paths) --apply --preview-id "$${ID:?set ID}" --exclusive-window
check:
	@$(host) check $(paths)
status:
	@python3 -I -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$$KIT/.ai-factory-state/installed.json"
scan:
	@$(scanner) scan --project "$${PROJECT:?set PROJECT}"
scanner-install:
	@$(scanner) install
update-db:
	@$(scanner) update-db
