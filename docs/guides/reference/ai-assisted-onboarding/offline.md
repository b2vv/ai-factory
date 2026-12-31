Use these examples for a trusted offline package after checking [access and paths](../../ai-assisted-onboarding.md#2-prerequisites-and-private-access). Use canonical absolute paths without symlinks. Keep the managed kit separate from home, skill stores and product files. Set `FACTORY_CHECKOUT` to the trusted clone and choose a destination that does not exist yet.

## Export and plan

```sh
FACTORY_SOURCE='/absolute/trusted/ai-factory'
FACTORY_TARGET='/absolute/dedicated/ai-factory-kit'
FACTORY_PROJECT='/absolute/project'
FACTORY_MANIFEST='/absolute/evidence/onboarding-manifest.json'
```

```sh
python3 -B "$FACTORY_CHECKOUT/tools/export_release.py" --root "$FACTORY_CHECKOUT" --destination "$FACTORY_SOURCE"
```

```sh
python3 -B "$FACTORY_SOURCE/tools/verify_release.py" --root "$FACTORY_SOURCE"
python3 -B "$FACTORY_SOURCE/tools/kit.py" plan --package "$FACTORY_SOURCE" --root "$FACTORY_TARGET" --component collection --component planning --component review
```

## Install

Review the component set, conflicts and plan ID. Wait for authorization of that plan and an exclusive writer window before installing.

```sh
python3 -B "$FACTORY_SOURCE/tools/kit.py" install --package "$FACTORY_SOURCE" --root "$FACTORY_TARGET" --component collection --component planning --component review --execute --exclusive-window --plan-id '<reviewed-plan-id>'
python3 -B "$FACTORY_SOURCE/tools/kit.py" plan --package "$FACTORY_SOURCE" --root "$FACTORY_TARGET" --component collection --component planning --component review
```

Preserve pending state and the receipt after a partial write. The second plan must say `NOOP`. Record the transaction ID, plan, exit status and source revision or hash.

## Inventory

Adapt the [example](../../../../examples/onboarding/manifest.json) in the agreed evidence folder outside the product tree. Preflight inventories paths. Review blocked and unknown entries before claiming readiness.

```sh
python3 -B "$FACTORY_SOURCE/runtime/onboarding/preflight.py" --root "$FACTORY_PROJECT" --manifest "$FACTORY_MANIFEST" --shared-skill-root "$FACTORY_TARGET/skills"
```

## Update or roll back

For updates, include every component you want to keep. Use a new trusted source for an update. Keep the previous source and state. Stop on unmanaged collisions or another writer’s edits. Choose either update or rollback. Run the corresponding preview first and execute only its authorized plan under exclusive access. Follow the [ownership and recovery limits](../../ai-assisted-onboarding.md#7-update-backups-rollback-and-uninstall-boundaries).

```sh
python3 -B "$FACTORY_SOURCE/tools/kit.py" update --package "$FACTORY_SOURCE" --root "$FACTORY_TARGET" --component collection --component planning --component review
python3 -B "$FACTORY_SOURCE/tools/kit.py" update --package "$FACTORY_SOURCE" --root "$FACTORY_TARGET" --component collection --component planning --component review --execute --exclusive-window --plan-id '<new-reviewed-plan-id>'
python3 -B "$FACTORY_SOURCE/tools/kit.py" rollback --root "$FACTORY_TARGET" --transaction '<transaction-id>'
python3 -B "$FACTORY_SOURCE/tools/kit.py" rollback --root "$FACTORY_TARGET" --transaction '<transaction-id>' --execute --exclusive-window --plan-id '<rollback-plan-id>'
```

## Verify the package

Safe verification of the trusted package itself (disposable fixtures only, not user projects):

```sh
python3 -B "$FACTORY_SOURCE/tools/verify_release.py" --root "$FACTORY_SOURCE"
python3 -B "$FACTORY_SOURCE/tools/run_tests.py" --module installer --module projects --module onboarding --previous-release '/absolute/trusted/previous-release'
```

Keep the output and exit status. A skipped migration fixture leaves the upgrade unverified.
