# Security scanner package

An optional scanner that checks a clean Git HEAD with Semgrep CE and Trivy in isolated containers. It has its own
version, manifest and root, separate from the kit. [The scanner contract](runtime/scanners/README.md) describes the
commands, settings, results and limits; [provenance and licenses](PROVENANCE.md) describe its origin.

Installing the package starts nothing: no container, hook, project check or download.

## Install, update, roll back

Run these from a checkout of the AI Factory repository. `KIT` is the root of the installed kit.

```sh
python3 -B tools/export_release.py --root "$PWD" --package scanners --destination "$EXPORT"
python3 -I -B tools/kit.py plan --root "$KIT-packages/scanners" --package "$EXPORT"
python3 -I -B tools/kit.py install --root "$KIT-packages/scanners" --package "$EXPORT" \
  --execute --exclusive-window --plan-id "$PLAN_ID"
```

Update with `update` in the same way, and roll back with `rollback --transaction`. A rollback of the first install
leaves no scanner. Install the package at `<kit>-packages/scanners`: from that place it finds the kit and refuses to
write into it. `SCANNER_HOME` lies outside both roots; install, update and rollback never touch it.

A kit from before this package had a `scanners` component. Install the package first, then update the kit without that
component. Until the kit update both copies can exist together; point project checks at the package path.

## Contents

- `runtime/scanners/`: the scanner, its database updater, container templates and original rules
- `tests/scanners/`: offline tests, run with `python3 -B -m unittest discover -s tests/scanners`
- `examples/security/fixtures/`: a positive and a clean synthetic sample
- `tools/checkout.py`: a copy of the kit's checkout snapshot code, added at export. In the repository its only source
  is the core file, and the package manifest records its hash
