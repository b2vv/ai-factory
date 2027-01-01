Use these commands to build the project list, configure archive access or inspect and repair entries. Review the plan before adding `--apply`. Follow the [project list rules](../../managed-capture.md#adding-or-removing-a-project-the-kits-project-list) for grant changes and removal.

# Project list commands

## Migrate the list or configure archive access

- `kit.py project migrate --root <kit> [--include-root <root>]` builds the list once from the
  registered rows and any project-local capture hooks of the named roots. It writes only the
  list and stops unless the list regenerates the current mapping byte-for-byte.
- `kit.py project archive --root <kit> --operator-secret-file <file> --capture-dir <dir>
  --search-dir <dir> --search-routes <kit>/runtime/storage/deploy/search-client/search-routes.json
  [--worker launchd --agents-dir <dir> --log-dir <dir> --python <python3>]` records, once per
  host, where archive access for new projects comes from: paths only (0600), never a secret.
  Without it, install behaves as described in the [project list rules](../../managed-capture.md#adding-or-removing-a-project-the-kits-project-list) with `--capture-credential` or `--no-capture`.
  `--endpoint http://127.0.0.1:<port>` names an archive on another port than 8780; see
  [Archive endpoint](../../managed-capture.md#archive-endpoint).

## Inspect, group or move projects

- `kit.py project list --root <kit>` prints entries and capabilities (capture, search alias),
  never route or credential paths. `unfinished_installs` names each install that began to ask the archive
  and is not in the list yet. `--dashboard-config` prints the dashboard's project list
  generated from the kit list ([dashboard configuration](dashboard.md)).
- `kit.py project group --root <kit> --project <root> --group <name>` (or `--ungroup`) sets the
  entry's group. Membership is the field on each member, so it is mutual and transitive; only the
  list is written. Archive search does not apply groups yet.
- `kit.py project move-root --root <kit> --project <old root> --to <new root>` points an entry
  at its moved checkout (the kit never moves files). The entry, the generated mapping and
  dashboard rows and the new checkout's managed block change in one guarded write, or nothing
  changes and every blocker is named: the old root still exists, or the instruction registration
  or a hand-kept dashboard config names the old root.
- `kit.py update` (plan and execute) checks every listed project with the install dry-run and
  adds a `projects` report: OK, NEEDS_REPAIR with the changes and the `project install` command
  that repairs them, or PROBLEM with its reason. After `kit.py rollback --execute`, the kit
  also reports on listed projects. Both checks are read-only.
  If you see `NOT_CHECKED`, read the reason. For each project, run
  `<kit>/tools/kit.py project install --root <kit> --project <root>` without `--apply`.
  Use the installed kit's own script, including after a rollback. It compares the project
  with its own release. If the kit lacks the `project` command, checks must wait until
  you update the kit again.
