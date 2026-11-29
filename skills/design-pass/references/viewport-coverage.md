
# Viewport coverage — shared UI contract

Read this contract before collecting evidence in design-pass, ux-review or interface-review. For each applicable changed/audited surface (screen, dialog, panel or component in context), check all four classes at **100% browser zoom and normal text size**:

| Class | Default viewport, CSS px |
| --- | --- |
| Phone | 390 × 844 |
| Tablet portrait | 768 × 1024 |
| Tablet landscape | 1024 × 768 |
| Desktop | 1440 × 900 |

These are reproducible defaults, not a list of physical devices. A project may specify other supported sizes: record the source, exact CSS width × height and mapping to each class before checking. A different size does not permit silently skipping a class or orientation. If the project explicitly does not support a class, cite the current contract/owner decision and impact; only then use N/A with a reason. Lack of time, tooling or evidence is not N/A. Do not expand a small change to the entire product.

For each applicable surface × class, retain in the existing plan/report: route/surface, role and state/fixture, revision and relevant dirty scope, actual CSS width × height, browser zoom and text-scaling method, expected/actual result, path/ID of the current screenshot and confirmation that it was actually inspected. Also inspect content below the first screen. A screenshot file without inspection is not evidence. A screenshot proves appearance; record performed actions and scenario results separately.

Retain checks at an intermediate width near a changed breakpoint and for applicable states/interactions: open/active, loading/empty/error/recovery, keyboard/focus, overflow and long text. Check them where the change can have an effect; one default screenshot does not cover these states. After a fix, repeat the affected viewports/states at the final revision.

## On-screen keyboard and low height — phone and tablet

Every Phone and Tablet surface with text fields adds a **keyboard-open** state: focus a field with the on-screen keyboard shown, in portrait and landscape (landscape with the keyboard is the low-height case). Cover every field on one environment; on a second environment, the first field, the last field and the field with the smallest `font-size`. Foldable postures follow the same rule where the project supports foldables; otherwise N/A as above.

- **Environment.** A real device, Android Emulator or iOS Simulator with the on-screen keyboard visible. Desktop width emulation shows no keyboard: those rows are NOT_TESTED. A simulator with a hardware keyboard attached shows only a shortcut bar, yet the visual viewport still shrinks: the screenshot must show the on-screen keyboard.
- **Evidence.** Visual viewport height before and after focusing (the drop is the evidence that the keyboard took space), and the focused element and primary action positions from [ui-measurements](../../ui-measurements/SKILL.md) (`inVisualViewport`), captured right after focusing; plus an inspected screenshot with the keyboard shown. A floating or split keyboard, a picker popover (`select`, date), an autofill bar or a system sheet can cover the page without changing the numbers: there the screenshot decides.
- **Expected.** The focused field is inside the visible part. With the last field focused, the primary action is inside or reachable by scrolling without closing the keyboard. Fixed headers, footers and toasts may not cover either. Rotate with the keyboard open and check again: Safari can leave the focused field outside the visible part, and Chrome on Android can close the keyboard while the field keeps focus. CSS viewport units and `interactive-widget` do not guarantee this; measure.
- **iOS focus zoom.** On iOS Simulator (and a device when available), focusing the smallest-font field must not change `visual.scale`. A change is a functional FAIL, not a style preference. Android Emulator is the second environment for the other checks.


## Scaling and accessibility — separate checks

- **200% text enlargement:** check readability and absence of lost text/actions; record the actual method. CSS `font-size: 200%` simulates text enlargement; it is not actual browser zoom or full evidence of scaling all text (including px-sized descendants).
- **Reflow:** separately check a narrow 320 CSS px viewport or actual 400% browser zoom with equivalent CSS width, stating initial/final dimensions and applicable exceptions for two-dimensional content. Do not call viewport resizing or CSS font-size actual browser zoom.
- If acceptance specifically requires browser zoom, evidence of real zoom is required; CSS simulation does not cover it. No zoom/text/reflow check replaces the four baseline viewports, and baseline viewports do not replace accessibility checks. Axe/build/unit PASS does not establish visual coverage.

Each row's status: **PASS / FAIL / NOT_TESTED / N/A**. Without current inspected evidence — **NOT_TESTED** with a reason and next step. An unavailable required check also blocks the gate (**BLOCKED**); it cannot count as PASS. A documented limitation is not accepted without an explicit owner decision. Applicable required rows with FAIL or NOT_TESTED rule out an unconditional “done and verified”.
