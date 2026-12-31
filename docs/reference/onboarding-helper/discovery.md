Use these formats for an offline comparison of selected skills. Check [input restrictions and result limits](../../onboarding-helper.md#optional-cross-host-discovery-evidence-check) before running the example.

| Client | Portable declaration format | Native-format input parser | Live discovery / invocation |
|---|---|---|---|
| Codex | Supported by synthetic fixtures | `skills/list` result shape below; capture unverified | NOT_TESTED; no probe |
| Claude | Supported by synthetic fixtures | UNSUPPORTED; declaration is not native CLI output | NOT_TESTED; no probe |
| Cursor | UNSUPPORTED | UNSUPPORTED | UNKNOWN current installation; inherited host pointer only |

The [onboarding guide](../../guides/ai-assisted-onboarding.md) documents Codex/Claude routes.
The inherited [agent entry](../../../rules/agent-entry.md) mentions Cursor; this does not certify
its current loader. Other clients are unsupported by this checker. There is no host parity claim.

### Inputs

```sh
python3 -B /path/to/discovery_check.py \
  --expected /absolute/task/expected.json --response /absolute/task/response.json
```

Expected JSON has **exactly** these fields (the digest placeholder must be replaced with the
SHA256 of the exact response bytes, including its newline):

```json
{
  "schema_version": 1,
  "profile": "declared-skill-inventory-v1",
  "provider": "claude",
  "method": "declared-inventory",
  "response_sha256": "<64 lowercase hexadecimal characters>",
  "cwd": "/fixture/project",
  "skills": [{"name":"review","path":"/fixture/skills/review/SKILL.md","enabled":true}]
}
```

Portable declaration response, authored by an operator, **not** a native Claude API:

```json
{"schema_version":1,"provider":"claude","cwd":"/fixture/project","skills":[{"name":"review","path":"/fixture/skills/review/SKILL.md","enabled":true}]}
```

For Codex declarations use `provider: "codex"` in both documents. Portable response keys are
exact; entries allow only `name`, `path`, `enabled` and optional string `description`.
The evidence class is `DECLARED_INVENTORY` for either client.

For an independently captured Codex `skills/list` **result object**, choose provider `codex`,
profile `codex-skills-list-result-v1`, method `skills/list`:

```json
{"data":[{"cwd":"/fixture/project","errors":[],"skills":[{"name":"review","path":"/fixture/skills/review/SKILL.md","enabled":true}]}]}
```

This is not the surrounding JSON-RPC envelope or a transcript. Exactly one row must match
the expected cwd and have an empty `errors` list. Extra descriptive fields are ignored and
never printed. `pluginId`, if present, must be null or a string up to 512 characters; a selected
item's nonempty pluginId is unsupported. Unrelated plugin items may be counted as extras.
Evidence class is `NATIVE_FORMAT_UNVERIFIED_CAPTURE`, not authenticated native evidence.
No CLI version support is inferred from this synthetic parser contract.

Both profiles share selected-subset comparison. Expected selection has 1–100 unique names
and unique paths; response has 0–1000 entries. Names are exact, case-sensitive Unicode,
1–512 characters; expected names containing `:` are unsupported. Skill paths are absolute
normalized POSIX paths ending `/SKILL.md`, at most 4096 characters; cwd is similarly normalized
and not `/`. No control characters, empty/dot/dot-dot path components or trailing separators.
`enabled` is a boolean, not 0/1; expected enabled must be true. Paths are compared, never opened.
Selection is not isolation: unrelated names are counted, not rejected as unwanted activation.
