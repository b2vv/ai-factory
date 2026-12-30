.PHONY: help test scan update-db kit-check kit-status
export KIT PROJECT
ifneq ($(filter scan update-db kit-check kit-status,$(MAKECMDGOALS)),)
ifndef KIT
$(error set KIT)
endif
endif

help:
	@printf '%s\n' 'test' 'scan KIT=... PROJECT=...' 'update-db KIT=...' 'kit-check KIT=...' 'kit-status KIT=...'

test:
	@python3 -B tools/run_tests.py --changed main

scan:
	@python3 -I -B "$${KIT}-packages/scanners/factory-scan" scan --project "$${PROJECT:?set PROJECT}"

update-db:
	@python3 -I -B "$${KIT}-packages/scanners/factory-scan" update-db

kit-check:
	@python3 -I -B tools/bootstrap_host.py check --home "$$HOME" --kit "$${KIT}"

kit-status:
	@python3 -I -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$${KIT}/.ai-factory-state/installed.json"
