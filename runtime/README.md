# Runtime helpers

Factory's runtime contains optional helpers, not one automatically running agent
service. Use the selected component's contract before executing it. Installing
files does not enroll a project, register hooks, start databases or change grants.

| Area | Purpose and entry point |
|---|---|
| Onboarding | `onboarding/preflight.py`: read-only project inventory; [contract](../docs/onboarding-helper.md) |
| Review | `review/review_package.py`: snapshot-bound review packages with hardened Git reads |
| Archive | `packages/storage/runtime/storage/cmd/factory` in the repository: local archive/capture/search service; MongoDB holds archive records, PostgreSQL holds the derived search index; storage contract (`TAKEOVER-CONTRACT.md` in the server module) |
| Dashboard | [Local status viewer](dashboard/README.md): displays explicitly published project evidence, without reading raw task logs or the archive |
| Web to Markdown | [Bounded CLI](web-to-md/README.md): explicit URL-to-Markdown extraction for public pages; no automatic fetches |
| Archive search | [Read-only client](storage/deploy/search-client/README.md): configured project search-only access and bounded pagination |
| Capture | [Claude bridge](storage/deploy/capture-bridge/README.md) and [Codex catcher](storage/deploy/codex-capture/README.md): delivery adapters, with separate consent, credentials and host activation |
| Session excerpts | Summary worker (`SESSION-SUMMARIES.md` in the server module): opt-in asynchronous local extractive records, provenance and source-policy checks |
| Security scanners | A separate package with its own root, `packages/scanners/` in the repository: explicitly selected inputs and isolated checks, not automatic product scanning |

## Compatibility components

`legacy/review/review_package.py` retains the original Git invocation policy.
It is an explicit compatibility variant, not an alias for the current review helper.
Select exact paths; never resolve a helper by basename alone.

Package fixtures prove helper behavior within their tested scope. Installed
configuration, live host delivery, archive completeness and model invocation need
separate evidence. See [managed kit connections](../docs/managed-kit-connections.md)
for component preservation and consumer verification during updates.
