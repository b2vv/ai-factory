Read this to configure project cards or import a dashboard list. Review the [shared write safeguards](../../managed-capture.md#checks-before-a-write) before applying changes.

# Dashboard project configuration

For the dashboard managed by [setup](../managed-kit-connections/dashboard.md#the-dashboard-that-setup-creates), run setup again after install, remove or move-root so Docker sees the new inputs. New setup installs normally get an id automatically.
Projects added during `setup --no-dashboard` stay off an existing dashboard.
When setup first configures the dashboard, it adds a card for each eligible listed project.
Later, setup adds cards for new projects it installs. For a direct install with `kit.py project install`,
omit `--dashboard-id` and the project stays off the configured dashboard, even if the list was empty.
To add a card, choose a unique ID, run
`kit.py project install --root KIT --project PATH --dashboard-id ID --apply` and apply setup again.
Use `project install --no-dashboard` to turn a card off. Recreating the dashboard restores disabled cards.

An entry may carry a `dashboard` capability `{id, name, workflow?, updateLabel?, aliases?}`. Every list
write also writes `<kit>/.ai-factory-state/dashboard-projects.json` (0600): the dashboard's
projects config for the entries that have it, in list order, with `root` = the entry root;
the file is absent when no entry has it. The kit checks the dashboard's own rules before
writing (id and alias shape and uniqueness, name ≤ 80, workflow ≤ 560 and updateLabel ≤ 40 UTF-8 bytes
without paths or URLs, ≤ 8 aliases, a clean absolute root, ≤ 32 projects); with Go present
the bytes are also checked by the dashboard validator. A generated file edited outside the
kit stops the write.

- `kit.py project install ... --dashboard-id <id> [--dashboard-name <name>] [--dashboard-workflow <note>] [--dashboard-update-label <label>]`
  sets the capability (the name defaults to the current one, then the entry name; the workflow
  note, shown on the project's card, and the Update stage label (default on the card:
  «Розгортання»; the kit's own project uses «Оновлення kit») are kept unless given, and an
  empty value removes them);
  `--no-dashboard` removes the capability; without either flag it is kept.
- `kit.py project dashboard-import --root <kit> --from <projects.json>` imports a hand-kept
  dashboard config once: each row is matched to a list entry by root; an unknown root or an
  entry that already has a different id stops with nothing written.
- To switch, run `kit.py project dashboard --projects <kit>/.ai-factory-state/dashboard-projects.json`
  and start the manual dashboard containers with `DASHBOARD_PROJECTS` set to that file. For the binary configuration,
  the `restart` field asks you to run setup again.
