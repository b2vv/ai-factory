# Local AI Factory dashboard

A read-only, local view for the projects you list in a projects config. The
dashboard reads explicitly published status records, not agent activity,
working-tree code, archives, raw task logs, or chat transcripts. It displays
Unknown for missing, invalid or mismatched records, and marks a stale record as
Stale while still showing what it recorded.

## Projects config

The kit ships no project list. Create a JSON file **outside the checkout**
(for example `$HOME/.config/factory-dashboard/projects.json`) from
[projects.example.json](projects.example.json) and pass it with
`-projects /absolute/path/projects.json` or `DASHBOARD_PROJECTS`. Without a
valid config the dashboard and the publisher refuse to start.

The file is a JSON array (1–32 entries, at most 64 KiB) of objects:

- `id` (required): `^[a-z0-9][a-z0-9-]{0,62}$`, unique. It names the feed
  files `<id>.json` / `<id>.transition.json` and the route `/api/details/<id>`.
- `name` (required): display name, plain text up to 80 characters.
- `root` (required): clean absolute path of an ordinary Git checkout, without
  commas, quotes or control characters. Only its `.git` metadata is read.
- `workflow` (optional): a short plain-text rule shown with the project.
- `updateLabel` (optional): the name of the Update stage on the project's card, plain
  text up to 40 bytes. Without it the card says «Розгортання» (deployment), which fits a
  product project; the kit's own project sets «Оновлення kit».
- `aliases` (optional, up to 8): `[{"id": "<route-id>", "task": "<task-id>"}]`.
  An alias serves `/api/details/<route-id>` only while the project's current
  record has exactly that task ID. Alias IDs share the namespace of project IDs.

Unknown members, duplicate members or IDs, relative or unclean roots, trailing
data, symlinked or oversized files are rejected as a whole.
`go run . -projects FILE -list-projects` validates the file and prints the
`id<TAB>root` lines that the container launcher mounts.

With a managed kit the file need not be kept by hand: the kit generates
`<kit>/.ai-factory-state/dashboard-projects.json` from its project list (see
`docs/managed-capture.md`, "The dashboard's project list"). Point
`DASHBOARD_PROJECTS` at it and recreate the containers after it changes.

## Run

For a managed kit, [setup](../../docs/reference/managed-kit-connections/dashboard.md#the-dashboard-that-setup-creates) builds the server and host publisher in Docker, serves the dashboard on loopback and refreshes mounts after list changes. The commands below are for a manual installation.

Go 1.27.4, Node.js and npm are needed. The lockfile pins React, react-markdown
and esbuild. Build the untracked browser bundle before compiling Go. If the
package cache is populated, dependencies can be installed offline:

```sh
npm ci --offline --ignore-scripts --no-audit --no-fund
npm run build
GOPROXY=off go run . -projects "$HOME/.config/factory-dashboard/projects.json" -feed /absolute/private/feed
```

Open <http://127.0.0.1:8732/> on that host. To run in Docker, build the
statically linked Linux/amd64 scratch image with `sh docker-local.sh build`
after building the browser bundle. The launcher uses the current Docker
context and buildx builder; set `DASHBOARD_DOCKER_CONTEXT` and
`DASHBOARD_BUILDER` to choose others (plain names only). The image runs
as a non-root user; the launcher passes your user and group IDs as the
`DASHBOARD_UID`/`DASHBOARD_GID` build arguments (default 65532). When a build
changes `factory-dashboard:local`, the launcher keeps the outgoing image as
`factory-dashboard:previous`; to roll back, remove the container and start it again
with `run` and that image's ID. Stopped copies are not kept. The launcher
requires `DASHBOARD_PROJECTS` and `DASHBOARD_FEED` (absolute host paths
without commas, quotes or newlines); the feed stays outside the checkout. It
validates the projects config with the dashboard itself, mounts the config
read-only and each project's `.git` at `/inputs/projects/<id>/.git`, and the
container reads them via `-roots-under /inputs/projects`. Run `sh docker-local.sh run` only after confirming that the engine
honors host-loopback publication. Verify actual listeners for IPv4 and IPv6;
a Host header check is not a network access restriction. The local listener
refuses all headers whose names begin with `X-Forwarded-` (case-insensitive),
plus `Forwarded`, `Via`, `X-Real-IP`, `CF-Connecting-IP`, and `True-Client-IP`.
It accepts these headers only on requests that match the configured tunnel
described below.

To open the dashboard through a local router that keeps the `Host` header and
adds no proxy headers, such as the Kiri router
(`https://factory-dashboard.kiri.local`), allow that name explicitly. The
default (no flag) accepts only the loopback authority and `localhost:<port>`
on the same port, as a DNS-rebinding guard. Requests to `localhost:<port>`
must omit `Origin` or send exactly `http://localhost:<port>`.
`-allow-host` is repeatable or comma-separated; each entry is a
lowercase hostname without a port under `.localhost`, `.test` or
`.kiri.local`, or `*.<name>` under one of those suffixes (for example
`*.kiri.local`), which matches its subdomains. A public domain is refused at
start-up, exact or by wildcard. A request for an allowed name must carry no
`Origin` or exactly `https://<that name>`; the proxy-header refusal and the
cross-site checks still apply. You can combine `-allow-host` with `-share-host`
on the main listener. Publishing, `-probe` and `-list-projects` refuse both host
options. With the launcher, set `DASHBOARD_ALLOW_HOSTS` (comma-separated)
before `sh docker-local.sh run`:

```sh
DASHBOARD_ALLOW_HOSTS=factory-dashboard.kiri.local sh docker-local.sh run
```

Never build or replace
the service for a record update. The container has a dedicated bridge,
loopback-only publishing, no Docker socket, non-root user, read-only root,
dropped capabilities, and restart policy `unless-stopped`. Its only evidence
content mount is `feed/` (read-only), plus the projects config and each
configured project's read-only `.git` metadata to verify HEAD. It mounts no project working tree.
The reader supports ordinary SHA-1 Git checkouts with loose/packed refs; Git
worktree indirection and reftable are unsupported and fail closed.

## Share through Kiri Share

The dashboard has no login of its own. **Never share it without a password.**
Everyone with the password can see the full dashboard, including reports.

When upgrading from the old share listener, delete `share.env` and
`share.accounts` or remove the `DASHBOARD_SHARE_*` exports from `share.env`.
Remove the old `factory-dashboard-share` container. Sourcing an old
`share.env` before `run` now configures the main listener to accept tunnel
requests. If you already sourced it, unset the old exports before running.

Start the container with `DASHBOARD_SHARE_HOST` set to the assigned public
hostname, one label under `DASHBOARD_SHARE_DOMAIN`. If the provider changes the
random suffix, use a pattern such as `factory-dashboard-*.share.example.test`
to match 1–32 lowercase letters or digits after the prefix. Use `*.<domain>`
to accept any one-label name under the domain.

```sh
DASHBOARD_SHARE_HOST='*.share.example.test' \
DASHBOARD_SHARE_DOMAIN=share.example.test sh docker-local.sh run
```

The main listener accepts the public name in `Host`, or the listener's loopback
authority (`localhost:8732` or `127.0.0.1:8732`) with exactly one matching
`X-Forwarded-Host` and exactly one `X-Forwarded-Proto: https`. If the request
sends an `Origin`, it must be the HTTPS origin for that same public name.

Use a fresh random passcode from a password manager. Run this in Bash or Zsh
and enter the passcode at the hidden prompt to keep it out of shell history.

```sh
(
  set +x
  printf 'Share password: '
  if IFS= read -rs pass && [ -n "$pass" ]; then
    printf '\n'
    kiri share factory-dashboard --auth "owner:$pass"
  fi
  unset pass
)
```

Other local users can see the passcode in the process list (argv) while the
share runs. Rotate it after sharing and never store it in files, the repository,
or logs. Open the real share link in a private browser window and verify that
a visitor without the password gets a login prompt before you distribute the link.

Press Ctrl+C to stop `kiri share` and end sharing. To make the dashboard itself
refuse tunnel requests again, restart it without the share flags.

## Publish without rebuilding

The publisher does not generate or infer evidence. Create or revise a private
JSON status using the current task record, its verified evidence, and the full
local `git rev-parse HEAD` of that project. Follow the record format below; do not carry another task's timestamp or
approval forward. Do not include secrets, private raw material, absolute paths or URLs.

```sh
GOPROXY=off go run . -publish < next-status.json        # dry run; no writes
GOPROXY=off go run . -publish -apply < next-status.json # atomic local replacement
```

See `go run . -help` for the `-projects` and `-feed` options.
Pass `-feed` to native runs when using an existing private feed. For a new
standalone feed, create a directory outside the checkout with mode 0700. Each
configured project has one fixed filename, `<id>.json`. Publishing also needs
`-projects`; a record for an unconfigured project is rejected.
The writer checks the record's project/revision, timestamps, source references
and state compatibility, then uses a lock and atomic rename with file mode
0600. A publish must have a strictly later observation timestamp than any
existing record for that project. A syntactically damaged existing record
requires inspection instead of blind replacement. No product agents or hooks
publish automatically yet. The browser picks up the replacement on its next
poll (~10s) without any image build, container restart, or repo edit.

## Status contract: `factory-dashboard/status/1`

- `schema`, `project`, full `revision`, `taskId` (lowercase slug), `title`,
  `state`, `updatedAt` (RFC 3339), and `next` are required.
- `sources` contains 1–12 references with `id`, `kind`, `role`, `label`, and
  `recordedAt` (RFC 3339). Reference labels describe evidence for operators;
  the dashboard does not open them. Roles: `operator-curated`, `author-recorded`,
  `review-recorded`. Use the actual time of the evidence; do not reset it to the
  publish time. Accepted-plan evidence must be a recorded review.
- `stages` contains exactly Plan, Implementation, Tests, Review, Push, Update
  in that order. Each entry has `name`, `state`, `detail`; any non-Unknown
  state must refer to an explicit `sourceId`. See `validStage` for the accepted stage/source pairs. Evidence families are
  `plan-review`, `work-record`, `test-record`, `push-receipt`, `update-receipt`.
  Push is not merge, Review does not stand in for human QA; this version cannot
  publish a final independent code-review pass.
- Optional `markdown` is a curated summary, not the original source.
  Reports are at most 4 KiB; status files are at most 16 KiB. The renderer
  suppresses raw HTML, images and clickable links. Configured project routes
  `/api/details/{project}` serve only fresh, matching summaries; configured
  aliases apply only when the original task ID matches. JSON omits Markdown.
- Records expire after 48 hours from the publisher's **observation** timestamp;
  clock skew over 30 seconds into the future is rejected. The service compares
  the record's full revision to current local HEAD while reading it. That is a
  freshness guard, not proof of uncommitted bytes or independent sign-off.
  Updating `updatedAt` without rechecking the evidence is not a new observation.
- A record that is otherwise valid but no longer current (HEAD moved, or older than 48 hours)
  is shown as **Stale** ("Застаріло"): its task, title, last next action with the reason, and the
  six stages, sources and details as recorded, under a line naming the commit they were recorded
  for and saying they do not confirm the current state. Projects commit often, so hiding them
  left almost every card empty. Its content is checked in full first (text, path/URL
  guard, 40-hex revision, sources, stages, state); a record failing that check shows the bare
  "not confirmed" card. A present transition file keeps its own behavior.

## Open-task list: `factory-dashboard/queue/1`

`-publish-queue [-apply]` reads one `<project>.queue.json` record from stdin (dry-run by default;
same private feed directory, lock and 0600 file as the status). Members: `schema`, `project`
(a configured id), `updatedAt` (not in the future, strictly later than the published one),
`items` (0–64) and `omitted` (≥ 0). Each item: `id` (task slug, unique), `title` (≤ 120 bytes),
`state` (`In progress`, `Ready`, `Proposed`, `Paused`, `Blocked`), `summary` (≤ 560 bytes),
optional `blockedBy` (≤ 120 bytes, only with `Blocked`) and `recommended` (at most one).
Text follows the status rules (no paths, URLs or control characters); the file is at most 32 KiB.
The list is not bound to a revision: it is shown under the stages with its publish time, marked
outdated after 7 days; an invalid file is ignored. `items: []` clears it. Agents publish it with `kit.py project queue`.

## Checks

```sh
npm run build
node --test ui/markdown.test.js ui/queue.test.js ui/status.test.js
GOPROXY=off go test ./...
GOPROXY=off go vet ./...
```

## Workflow transition feed

The optional shared Factory projection invokes the local executable's
`-publish-transition` mode. Like the curated writer it defaults to dry-run;
`-apply` replaces only `<project>.transition.json`. The strict
`factory-dashboard/transition/1` schema accepts project ID, full HEAD,
task ID, typed event (start, stage, handoff, closeout), stage only for stage
events, record and observation timestamps, and an optional exact scope pair.
It accepts no gates, raw file paths, source payload or Markdown. Publisher
and transition stream both stay local and use the existing private feed
directory and lock. The existing per-project gate records are not overwritten.

- A valid transition supplies a neutral event, not approval or delivery.
  An invalid, expired, or currently unrelated transition suppresses old
  evidence as applicable; it never falls back to presenting old active gates.
- A curated `factory-dashboard/status/1` record remains visible as a labeled legacy snapshot when
  there is no transition, but it has no scope proof. A status/2 record needs a
  matching current transition before any gates are presented as applicable. To make evidence
  applicable to a transition, a separately curated `factory-dashboard/status/2`
  record must supply both `scopeId` (canonical slice slug) and
  `scopeSnapshot` (the exact scoped checkpoint SHA-256). The task,
  project, full HEAD, slice and snapshot must all match, and both records
  must pass the same freshness bounds. This is exact declared evidence
  association, not an additional live read of uncommitted source or a
  guarantee of reviewer independence.
- Only the typed transition observation changes across same-scope moves.
  Curated evidence bytes, report detail, and their original timestamps
  are unchanged. A different task or slice at the same HEAD shows
  current gates Unknown and disables active details, including legacy aliases.
