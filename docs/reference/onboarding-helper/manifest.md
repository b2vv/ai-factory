Use this field list to extend the [example manifest](../../../examples/onboarding/manifest.json) for a particular session. Apply the [review and merge rules](../../onboarding-helper.md#optional-manifest-extensions-backward-compatible) before accepting any result.

- `hosts`: objects with `host`, `session`, optional `discovered_skills` and `native_tools`
  string arrays, `discovery_evidence` reference, and `review: {source: "local"|"shared", path: "…/SKILL.md"}`.
- `models`: per-role objects with `host`, `session`, `role` (`helper`, `coder`, `reviewer`),
  optional `candidate`, `catalog` (string array), `catalog_evidence`, `entitlement` (`unknown`|`available`|`unavailable`), `budget` (`unknown`|`approved`|`denied`).
- `adapter_files`: planned destination `path` plus exact lowercase `sha256` of the proposed bytes.

## Isolated verification

```sh
cd /absolute/trusted/ai-factory
PYTHONPATH=runtime/onboarding python3 -B -m unittest discover -s tests/onboarding -p 'test_*.py' -v
```

Fixtures are generated in temporary directories: clean repo, existing partial rules, missing shared
skill, declared contract/code conflict, stale/unavailable CRG, small test helper, UI copy/layout and
completed handoff. Negative cases cover escape/symlink/secret paths, malformed input and false
runtime/safety claims. This verifies helper behavior only, not a real Claude or Codex runtime.

Fixtures additionally exercise independent discovery/native tools, both hosts' identical file fallback, unknown/missing
models and cross-session rejection, plus repeated additive planning with a concurrent edit preserved.
No fixture establishes real CLI discovery, invocation, entitlement, MCP or model-runtime PASS.
