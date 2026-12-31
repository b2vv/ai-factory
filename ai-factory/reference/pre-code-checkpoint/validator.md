Use this page before checking a JSON checkpoint, batch, change or numbered task index.

# Optional declaration validator

[precode.py](../../../runtime/checkpoint/precode.py) checks explicitly supplied JSON and a separately supplied current snapshot. [Example](../../../examples/checkpoint/record.json) and [snapshot](../../../examples/checkpoint/snapshot.json) are generic fixtures, not live proof.

[Synthetic sprint example](../../../examples/checkpoint/sprint-batch.md) shows independent, blocked and dependent tasks without retrospective PASS. Its [batch JSON](../../../examples/checkpoint/batch.json) and [current snapshots](../../../examples/checkpoint/batch-snapshots.json) are fixture inputs, not real task state.

```sh
python3 -B runtime/checkpoint/precode.py record /explicit/record.json /explicit/current-snapshot.json
python3 -B runtime/checkpoint/precode.py batch /explicit/batch.json /explicit/current-snapshots.json
python3 -B runtime/checkpoint/precode.py change /explicit/before.json /explicit/after.json
python3 -B runtime/checkpoint/precode.py index --root /explicit/repository --index work/tasks/README.md --task-root work/tasks
```

The index advisory check recognizes the English label `Next available number` followed by an em dash, colon or hyphen and a bold numeric value. Previously localized labels are outside this check's supported vocabulary; existing external indexes require their own migration.

The validator checks declaration consistency: missing impact, unresolved required questions/dependencies, stale snapshot declarations and missing independent evidence block READY. Batch validation returns each task's status. `index` is an opt-in directory-index check for numbered task-folder indexes, not a universal phase/queue migration. It checks links/directory coverage, not semantic status truth.

The validator never reads Git state, runs graphs, starts agents or changes configuration. No CI/hook enforcement is installed by this release; fixtures validate the helper's behavior only.

The 0.6 optional JSON contract adds plan identity, a declared decision surface, explicit findings and measurement lists. `change` compares the seven declared material fields; it cannot infer semantics or detect a dishonest "wording-only" declaration. No format migration is automatic.
