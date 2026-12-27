# Conversation archive server

The storage package holds the Go server, offline operators and image build context.
Read the [beta contract](runtime/storage/TAKEOVER-CONTRACT.md) before operating it.
The [restart policy](runtime/storage/deploy/archive/README.md) covers existing deployments.
Capture adapters and the search client ship with the core.

From the repository checkout, run `bootstrap_host.py setup` as described in docs/managed-kit-connections.md.
Setup exports this package temporarily to create or finish an archive. It identifies
the server image by the SHA-256 digest of this package's release manifest.

For a separate copy of the source and operators, export and install from the checkout:

```sh
python3 -B tools/export_release.py --root "$PWD" --package storage --destination "$EXPORT"
python3 -I -B tools/kit.py plan --root "$KIT-packages/storage" --package "$EXPORT"
python3 -I -B tools/kit.py install --root "$KIT-packages/storage" --package "$EXPORT" \
  --execute --exclusive-window --plan-id "$PLAN_ID"
```

If the kit includes the old storage component, install this package first, then update
the kit without that component. Installation alone starts no services.
