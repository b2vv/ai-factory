# Provenance and licenses

The scanner runner, database updater, isolated Compose template, two direct-eval rules, tests and synthetic fixtures are
original first-party additions made for an owner-authorized task. `tools/checkout.py` is first-party code of the AI
Factory core, copied unchanged at export.

No product source, external ruleset, image or database is bundled. `runtime/scanners/manifest.json` records the exact
engine, helper and database pins, the selection of external rules by revision and hash, and the scoped private-use
decisions. Their own licenses and terms apply when an owner acquires them.

Independent Docker-only runtime evidence covers synthetic scan classifications, Yarn dependency coverage, isolation,
updater and synthetic publication NOOP on the tested macOS host with linux/amd64 containers. Native Linux host
portability is NOT_TESTED. Public CLI documentation and three Semgrep notice samples do not establish image-wide
source/rights closure. The owner accepted the recorded residual provenance risk for private offline use; this is not
redistribution clearance. The original rules are for private owner-directed use; no public redistribution license is
inferred.

Until version 1.0.0 these files were the `scanners` component of the AI Factory kit at the same inner paths. Recorded
evidence and hashes from that time keep their meaning.
