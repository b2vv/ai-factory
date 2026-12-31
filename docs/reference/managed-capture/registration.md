Read this before preparing the private specification and planning the first registration. Check the [first registration conditions](../../managed-capture.md#first-registration-after-the-instructions-are-registered) if instructions are already registered.

# Registration specification

The private specification has `schema: 1`, `home`, `managed_root`,
`registration_root`, `mapping_path`, `python`, and `projects`. When the kit holds an
approved interpreter pin, `python` may be omitted and the pinned path is used; an
explicit value must equal it (see Interpreter approval in
[managed kit connections](../managed-kit-connections/python.md#interpreter-approval)). Each project row names
`root`, `project` (UUID), `source_instance`, `credential_file`, `queue_dir`, and
`status_file`. The optional `retire` list names exact `path`, `command`, and
`hook_sha256` values. Obtain these from an authorized local inventory, not from a
portable example containing invented identities. The mapping and registration store
must be private; credentials remain in their original approved files.

Initial read-only plan (append every previously selected `--component`):

```sh
python3 -B "$PACKAGE/tools/kit.py" update --package "$PACKAGE" --root "$KIT" \
  --capture-spec "$PRIVATE_SPEC" --component core --component capture-bridge
```

The two components shown are a minimal example, **not** permission to remove the
other components in an existing kit. Execute the exact reviewed plan with
`--execute --exclusive-window --plan-id '<combined-plan-id>'` and the same inputs.
On subsequent updates omit `--capture-spec`: the existing pinned registration is
reconciled automatically. Retain the returned integrated transaction ID and exact
package for guarded rollback. No rollback or retry should be inferred from a generic
error; inspect the reported phase and its linked receipts first.
