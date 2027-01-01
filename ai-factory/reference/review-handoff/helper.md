Read before running the optional helper or interpreting its output.

> Runtime examples below use `$KIT` as an explicitly selected absolute root of this release; `$PREVIOUS_RELEASE` is the immutable prior release when testing upgrades. This path update does not activate or change helper behavior.

# Optional stdlib helper

[review_package.py](../../../runtime/legacy/review/review_package.py) works on a Git repo with HEAD and UTF-8 text files: at most 100 scope files, 1 MB/file, 8 MB of unique blobs. It runs no repo commands/tests/CLI/MCP; only read-only Git queries. No install, network, dispatch, hooks or permission changes. Symlink paths, secret-like names/content and configurations are rejected; this is defense in depth, not a universal secret scanner. Use canonical paths (on macOS `/private/...` instead of symlink `/tmp` for a fixture).

```sh
python3 "$KIT/runtime/legacy/review/review_package.py" route manifest.json
python3 "$KIT/runtime/legacy/review/review_package.py" capture manifest.json /absolute/existing-evidence/review
python3 "$KIT/runtime/legacy/review/review_package.py" assess /absolute/package-ID --response response.json
python3 "$KIT/runtime/legacy/review/review_package.py" delta /absolute/old-ID /absolute/new-ID
```

The [manifest example](../../../examples/review/manifest.json) and [response example](../../../examples/review/response.json) are forms, not ready approvals or PASS. Replace paths/IDs and declarations with actual values. The package contains `package.json` and `objects/<SHA256>`; open the diff blob and source/reference blobs through the manifest. Metadata/package ID and each blob are checked at load; repeating capture on unchanged scope yields the same ID/NOOP. Two collection passes reject observed concurrent edits; they do not lock the writer after capture, so freshness is rechecked before verdict/apply. The snapshot is an explicit file scope, not a full repository audit; ignored/out-of-scope files are not automatically covered. Irrelevant out-of-scope changes do not invalidate it.

`assess` exits with code 0 for PASS and 1 for every other status.

`assess` checks integrity, current scope/reference/evidence hashes, route, response identity/coverage and required check declarations. This is a **structural status**, not a review produced by the tool. Empty response, missing evidence, a different reviewer or a stale package are blocked. An unsupported format requires a manual equivalent with the same fields and honest NOT_TESTED, not installing new tools.

Tests: `python3 -B "$KIT/tests/legacy-review/test_review_package.py"`; all Git fixtures are disposable. Live third-party sessions/CLI/environments are not used for simulation.
