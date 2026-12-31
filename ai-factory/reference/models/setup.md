Read this when adding a vendor, changing role assignments or checking a profile.

Before using `--apply`, check the [write and backup rules](../../models.md#global-setup).

### Global setup

Use the absolute path of the managed kit as `<kit>`.

```text
kit.py vendor add --root <kit> --name claude --host claude-code --from-example claude --apply
kit.py vendor add --root <kit> --name codex --host codex-cli --from-example codex --apply
kit.py vendor add --root <kit> --name antigravity --host antigravity --from-example antigravity --apply
kit.py vendor add --root <kit> --name custom --host other --tier fast=custom-model --apply
kit.py vendor update --root <kit> --name claude --tier balanced=sonnet --apply
kit.py vendor assign --root <kit> --role coder=codex:balanced,claude:deep:medium --fallback ask --apply
kit.py vendor assign --root <kit> --role reviewer=antigravity:frontier:xhigh --apply
kit.py vendor show --root <kit> --role coder
```

### Profile format

Each [example profile](../../vendors/) is a JSON object. The private file has
`schema_version: 1` and two objects, `vendors` and `roles`. The CLI uses
`--name` as the key for the vendor profile. A role entry contains `fallback`
and a `candidates` array in preference order, each with `vendor`, `tier`
and optional `effort`.

| Profile field | Meaning |
|---|---|
| `host` | `claude-code`, `codex-cli`, `antigravity` or `other`. |
| `tiers` | Map any of `fast`, `balanced`, `deep` and `frontier` to model names. Supply at least one. Use stable family aliases where supported and dated model IDs or names elsewhere. |
| `efforts` | List of effort values accepted by the vendor. An explicit `other` profile starts with the neutral values. |
| `effort_map` | Map supported neutral values (`low`, `medium`, `high`, `xhigh`, `max`) to vendor values. For example, the Antigravity profile maps `xhigh` and `max` to `Extra`. |
| `launch_template` | Optional argument array containing `<model>` and `<effort>` placeholders. |
| `application`, `verified_date`, `sources`, `recommended_efforts` | Optional descriptive metadata. The dated examples describe the setup surfaces and cite vendor sources. Recommendations are advisory. |
