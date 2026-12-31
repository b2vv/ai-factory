# Global skill discovery

Read this when you need to connect global skills and verify discovery in each project.

## Global discovery, not project-local shared skill links

Use the kit named by the [home owner file](../../managed-kit-connections.md#one-update-writer-complete-component-selection) for KIT and the shared discovery directory for GLOBAL_SKILLS.

Run the connector from the **installed kit**, never the development checkout:

```sh
sh "$KIT/tools/connect-skills.sh" --dry-run "$GLOBAL_SKILLS"
```

Review the exact results before applying the same explicit target. The target may
be the existing shared global directory used by multiple agents; do not replace
that mixed root. Preserve local/custom skill directories and unrelated aliases.
The connector is additive. A dangling link, missing SKILL.md or link to another
location is a CONFLICT, not ALREADY. It is preserved for explicit owner review;
matching text at a different source does not prove the right dependency target.
Do not use identical-adoption or retarget other aliases implicitly.

One-time repair of a known erroneous alias needs its own exact old/new target,
backup, ownership check and guarded atomic replacement. Confirm each actual target
and installed content; printing ALREADY is not itself acceptance. Dependent skill
references should resolve inside the same reviewed installed kit.

## Verify each consumer and keep the limits honest

Verify the complete install receipt and actual managed signatures, retained local
files and repeat update NOOP. Check native discovery separately in each real project
context: installed canonical paths, enabled state, no dangling/older shared aliases,
and unchanged unrelated skill entries. Files/fixtures prove neither model access
nor invocation. Preserve existing live capture and verify authorized search routes
without emitting secrets or archive text.

Already-loaded session instructions may remain cached. Arrange rereading or a new
session at a safe boundary; do not terminate active work or claim a kit update changes
model memory. The supported guarantee is the current reviewed installed kit, not
continuously latest remote main or automatically refreshed running sessions.
