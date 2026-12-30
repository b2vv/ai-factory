-include .env
export KIT PROJECT SCANNER_HOME ID
.PHONY: help test setup update apply check status scan scanner-install update-db
require = $(if $(strip $(value $1)),,$(error $2))
# Remove the trailing run of spaces and slashes in the shell.
normalize = $(call require,KIT,Run cp .env.example .env and set KIT in .env.)KIT="$${KIT%"$${KIT\#\#*[! /]}"}"; KIT="$${KIT:-/}"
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
	@$(normalize); $(host) setup $(paths)
apply:
	@$(call require,ID,Set ID to the preview identifier for apply.)$(normalize); $(host) setup $(paths) --apply --preview-id "$$ID" --exclusive-window
check:
	@$(normalize); $(host) check $(paths)
status:
	@$(normalize); python3 -I -B -c 'import json,sys,pathlib; p=pathlib.Path(sys.argv[1]); p.is_file() or sys.exit(f"No kit is installed at {p.parent.parent}."); print(json.loads(p.read_bytes())["version"])' "$$KIT/.ai-factory-state/installed.json"
scan:
	@$(call require,PROJECT,Set PROJECT to the Git checkout to scan.)$(normalize); $(scanner) scan --project "$$PROJECT"
scanner-install:
	@$(normalize); $(scanner) install
update-db:
	@$(normalize); $(scanner) update-db
