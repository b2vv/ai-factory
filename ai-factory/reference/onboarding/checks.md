When choosing checks by impact, apply the [local gates and heavy command rules](../../onboarding.md#checks) first. Use the last column to identify gaps in the evidence.

| Impact | Appropriate checks | What must not be assumed |
|---|---|---|
| Docs/process/helper | Links, contract consistency, fixture/negative tests for the helper, independent docs/behavior forward-review | Docs are automatically risk-free; fixtures prove a real host |
| Test helper/callback | Targeted regression, type/lint/format under the contract, pattern applicability | Small cancels mandatory repo gates; RED/GREEN equals mutation |
| Product logic/API/dependency boundary | Affected tests/types, contract/schema/architecture checks; broader builds/generations by dependencies or required gates | A local unit test proves all backends/builds |
| UI-copy/layout/control | Affected locales, wrapping/overflow/zoom, keyboard/accessibility by scope, open/active/error states; actual render | Text-only automatically makes design N/A; an uninspected screenshot is sufficient |
| Entity flow/scoped filter | Acceptance scenarios for each claimed surface/type, matching/nonmatching, persistence/read/update by scope | URL/controls/API alone prove list contents |
| Mutation required by contract/risk | Separate mutant, killed/survived result, current diff and command; restoration of authorized scope | The first RED before a fix is mutation; a sandbox failure grants permission to bypass it |
| Resume without input changes | Check completion/revision/evidence and return the current result | A new handoff automatically invalidates everything |
