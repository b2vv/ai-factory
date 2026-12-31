# External archive takeover

Read this when you need to take over an EXTERNAL Compose archive.

## Take over an archive you built yourself

If setup reports EXTERNAL, you can use import and restore to manage your local
Compose archive with setup. Import stops the three original containers and copies their
data into a private restore set. It leaves the containers, mounts and files
in place. Restore builds a separate archive on the same port with six new
volumes. Both copies contain conversations and secrets.

Close all agent sessions. Hooks send turns even when workers are paused.
Stop workers and disable automatic starts, including at login. Keep them off
until you have checked the result. Start with all three original services
running and healthy. If any original container uses `restart: always`, change it
to `unless-stopped` before import so it stays stopped when Docker restarts.
The kit's `archive.json` must point to the original port.
The managed archive folder must be absent. Keep the old folder with the
operator secret and both credential folders (`capture_dir` and `search_dir` in `archive.json`).
Projects still use them.

Use the source checkout for SOURCE, your home for FACTORY_HOME, the installed
kit for KIT and the original Compose project name for PROJECT. Choose an absolute
path for DEST, a private directory (0700) outside Git, the kit and archive data.
Add `--context NAME` to both commands to select a local engine. Check the preview,
including free space, and set PREVIEW to its ID before applying.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" import --home "$FACTORY_HOME" --kit "$KIT" --compose-project "$PROJECT" --to "$DEST"
python3 -B "$SOURCE/tools/bootstrap_host.py" import --home "$FACTORY_HOME" --kit "$KIT" --compose-project "$PROJECT" --to "$DEST" --apply --preview-id "$PREVIEW" --exclusive-window
```

Leave the original containers stopped. Assign the printed directory to SET
and [restore it](restore.md#before-a-restore) with a fresh preview ID. An older kit refuses
a record with `server_flags`. Compare projects, grants and a few conversations
with your earlier records and check search before enabling workers and agents.

To go back, run `backup` first if you want to keep turns recorded since the
restore. Once you move the managed archive folder, you can no longer run
`backup` on the new archive. Run the printed Compose `down` command.
Move `~/.ai-factory-archive` aside and use the `.start.txt` file in DEST.
Start both databases, wait until they are ready, then start the original server.

For another attempt, use the record and Compose file from the folder you moved.
Follow step 2 in [Before a restore](restore.md#before-a-restore) to check and remove the six labelled
volumes. Run a fresh import once the originals are healthy.

We tried import, restore, going back, a second attempt and a backup and restore
on one arm64 engine on macOS with a small synthetic archive.
**NOT_TESTED** with production sizes, Linux, WSL2, amd64 or another engine.
