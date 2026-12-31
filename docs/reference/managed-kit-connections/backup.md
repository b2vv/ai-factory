# Archive backups

Read this when you need to back up the archive or check a failed copy.

## Back up the archive

Use the source checkout for SOURCE, your home for FACTORY_HOME and the installed
kit for KIT. You can back up an archive that setup created or that you restored.
Use a private directory (0700) outside Git, the kit and the archive for DEST.
Use the complete directory printed by backup for SET. Use absolute paths.
Close agents and pause workers for the whole operation. Run one preview at a time.
Read it, then repeat that command with its own preview ID.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" backup --home "$FACTORY_HOME" --kit "$KIT" --to "$DEST"
python3 -B "$SOURCE/tools/bootstrap_host.py" backup --home "$FACTORY_HOME" --kit "$KIT" --to "$DEST" --apply --preview-id "$PREVIEW" --exclusive-window
```

Backup stops the archive while copying. Turns wait in local queues. Each project
refuses new turns at 1,000 items or 32 MiB. Check the copy and restart results
separately. If restart failed, use setup to start the archive.
The set holds unencrypted conversations and secrets. It includes the six volumes,
private files and server image. Copy the credential folders listed in the
preview separately if they live outside the archive. Keep copies of the kit, projects,
queues and dashboard. Schedule and protect your own copies.

Backup checks each volume’s tar index and end blocks. It requires `control.meta` in
state, `PG_VERSION` in pgdata, `WiredTiger` in mongodata, `config.json` and
`operator.json` in server-config, and `app.pw` in each database setup volume.
These checks confirm file presence. They do not verify database integrity.

For a restarting or unhealthy container, run `docker --context NAME stop CONTAINER`
first. A stopped archive stays stopped. Check `clean_stop` in `set.json`.
Both databases must exit with code 0 for an observed clean stop.
If the stop was not observed, the databases may need crash recovery.
After a forced kill, check any `.partial` directory separately and use setup
to restart the archive. Each backup is a full copy. Retain and encrypt it yourself.
