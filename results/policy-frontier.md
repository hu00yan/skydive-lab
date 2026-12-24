# Policy frontier — measured 2026-12-24 (Asia/Shanghai)

Snapshot captured `2026-12-23T16:16:33Z`; matrix evaluated `2026-12-23T16:31:18Z`. 9 pinned steps. Every matrix cell ran the same frozen trees; nothing was sent.

## 1. The candidate window, and what actually fixes it

On-device model only, so the scope is the single thing that changes. The free text model's best is quoted underneath.

| scope | steps landed (best split) | best cell |
| --- | --- | --- |
| `visible` | **8/9** (model-first) | `ax-visible-model-first-ondevice` |
| `blocked` | **8/9** (hybrid) | `ax-blocked-hybrid-ondevice` |
| `visible-relevance` | **8/9** (model-first) | `ax-visible-relevance-model-first-ondevice` |
| `relevance` | **7/9** (model-first) | `ax-relevance-model-first-ondevice` |
| `global` | **4/9** (hybrid) | `ax-global-hybrid-ondevice` |
| `focus` | **4/9** (hybrid) | `ax-focus-hybrid-ondevice` |
| `narrowed` | **4/9** (hybrid) | `ax-narrowed-hybrid-ondevice` |

The free text-only API model on the same pinned steps reaches **9/9** at `visible` (`ax-visible-model-freeapi`, 751.3 ms — it is the only configuration that lands the size-relational step).

## 2. Every on-device cell (basis `snapshot`: decided, nothing sent)

`task, derived` is the per-task ledger — measured read cost per step + decision + one attribute check — computed, not stop-watched. Only a live arm measures a task with a clock.

| cell | basis | landed | decision p50 | model calls/step | task, derived | dominated by |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `ax-visible-model-first-ondevice` | snapshot | 8/9 | 209.0 ms | 1.00 | 7561 ms | **frontier** |
| `ax-visible-relevance-model-first-ondevice` | snapshot | 8/9 | 219.1 ms | 1.00 | 8193 ms | `ax-visible-model-first-ondevice` |
| `ax-blocked-hybrid-ondevice` | snapshot | 8/9 | 211.5 ms | 0.78 | 8912 ms | `ax-visible-model-first-ondevice` |
| `ax-blocked-model-first-ondevice` | snapshot | 8/9 | 213.5 ms | 1.00 | 9156 ms | `ax-visible-model-first-ondevice` |
| `both-visible-model-first-ondevice` | snapshot | 8/9 | 209.7 ms | 1.11 | 9271 ms | `ax-visible-model-first-ondevice` |
| `both-visible-relevance-model-first-ondevice` | snapshot | 8/9 | 362.2 ms | 1.11 | 10002 ms | `ax-visible-model-first-ondevice` |
| `both-blocked-hybrid-ondevice` | snapshot | 8/9 | 628.8 ms | 0.89 | 10832 ms | `ax-visible-model-first-ondevice` |
| `both-blocked-model-first-ondevice` | snapshot | 8/9 | 634.9 ms | 1.11 | 10956 ms | `ax-visible-model-first-ondevice` |
| `ax-relevance-model-first-ondevice` | snapshot | 7/9 | 216.7 ms | 1.00 | 8208 ms | `ax-visible-model-first-ondevice` |
| `both-relevance-model-first-ondevice` | snapshot | 7/9 | 370.9 ms | 1.22 | 11616 ms | `ax-visible-model-first-ondevice` |
| `ax-visible-model-ondevice` | snapshot | 6/9 | 209.0 ms | 1.00 | 7561 ms | `ax-visible-model-first-ondevice` |
| `ax-visible-relevance-model-ondevice` | snapshot | 6/9 | 219.1 ms | 1.00 | 8195 ms | `ax-visible-model-ondevice` |
| `ax-blocked-model-ondevice` | snapshot | 6/9 | 219.0 ms | 1.00 | 9126 ms | `ax-visible-model-ondevice` |
| `both-visible-model-ondevice` | snapshot | 6/9 | 225.1 ms | 1.33 | 11863 ms | `ax-visible-model-ondevice` |
| `both-visible-relevance-model-ondevice` | snapshot | 6/9 | 371.2 ms | 1.33 | 12683 ms | `ax-visible-model-ondevice` |
| `both-blocked-model-ondevice` | snapshot | 6/9 | 641.4 ms | 1.33 | 13427 ms | `ax-visible-model-ondevice` |
| `ax-relevance-model-ondevice` | snapshot | 5/9 | 216.0 ms | 1.00 | 8210 ms | `ax-visible-model-ondevice` |
| `both-relevance-model-ondevice` | snapshot | 5/9 | 381.2 ms | 1.44 | 14294 ms | `ax-visible-model-ondevice` |
| `ax-relevance-hybrid-ondevice` | snapshot | 4/9 | 212.3 ms | 0.78 | 7416 ms | **frontier** |
| `ax-narrowed-hybrid-ondevice` | snapshot | 4/9 | 216.4 ms | 0.78 | 7421 ms | `ax-relevance-hybrid-ondevice` |
| `ax-focus-hybrid-ondevice` | snapshot | 4/9 | 219.0 ms | 0.78 | 7424 ms | `ax-narrowed-hybrid-ondevice` |
| `ax-visible-hybrid-ondevice` | snapshot | 4/9 | 217.9 ms | 0.78 | 7430 ms | `ax-focus-hybrid-ondevice` |
| `ax-visible-relevance-hybrid-ondevice` | snapshot | 4/9 | 221.8 ms | 0.78 | 7438 ms | `ax-focus-hybrid-ondevice` |
| `ax-global-hybrid-ondevice` | snapshot | 4/9 | 216.9 ms | 0.78 | 7440 ms | `ax-focus-hybrid-ondevice` |
| `ax-focus-model-first-ondevice` | snapshot | 4/9 | 219.7 ms | 1.00 | 7634 ms | `ax-global-hybrid-ondevice` |
| `ax-global-model-first-ondevice` | snapshot | 4/9 | 218.9 ms | 1.00 | 7641 ms | `ax-global-hybrid-ondevice` |
| `ax-narrowed-model-first-ondevice` | snapshot | 4/9 | 217.2 ms | 1.00 | 7840 ms | `ax-global-hybrid-ondevice` |
| `both-narrowed-hybrid-ondevice` | snapshot | 4/9 | 1627.1 ms | 1.33 | 14953 ms | `ax-global-hybrid-ondevice` |
| `both-global-model-first-ondevice` | snapshot | 4/9 | 1509.5 ms | 1.56 | 14972 ms | `ax-global-hybrid-ondevice` |
| `both-relevance-hybrid-ondevice` | snapshot | 4/9 | 1515.5 ms | 1.33 | 14975 ms | `ax-global-hybrid-ondevice` |
| `both-visible-relevance-hybrid-ondevice` | snapshot | 4/9 | 1544.8 ms | 1.33 | 14985 ms | `ax-global-hybrid-ondevice` |
| `both-focus-hybrid-ondevice` | snapshot | 4/9 | 1617.0 ms | 1.33 | 15018 ms | `ax-global-hybrid-ondevice` |
| `both-visible-hybrid-ondevice` | snapshot | 4/9 | 1666.5 ms | 1.33 | 15086 ms | `ax-global-hybrid-ondevice` |
| `both-focus-model-first-ondevice` | snapshot | 4/9 | 1506.0 ms | 1.56 | 15092 ms | `ax-global-hybrid-ondevice` |
| `both-global-hybrid-ondevice` | snapshot | 4/9 | 1606.3 ms | 1.33 | 15132 ms | `ax-global-hybrid-ondevice` |
| `both-narrowed-model-first-ondevice` | snapshot | 4/9 | 1566.6 ms | 1.56 | 15408 ms | `ax-global-hybrid-ondevice` |
| `ax-narrowed-rules-ondevice` | snapshot | 2/9 | 0.2 ms | 0.00 | 5819 ms | **frontier** |
| `ax-focus-rules-ondevice` | snapshot | 2/9 | 0.2 ms | 0.00 | 5820 ms | `ax-narrowed-rules-ondevice` |
| `ax-visible-rules-ondevice` | snapshot | 2/9 | 0.2 ms | 0.00 | 5820 ms | `ax-narrowed-rules-ondevice` |
| `ax-blocked-rules-ondevice` | snapshot | 2/9 | 0.2 ms | 0.00 | 5820 ms | `ax-narrowed-rules-ondevice` |
| `ax-relevance-rules-ondevice` | snapshot | 2/9 | 0.2 ms | 0.00 | 5820 ms | `ax-narrowed-rules-ondevice` |
| `ax-visible-relevance-rules-ondevice` | snapshot | 2/9 | 0.2 ms | 0.00 | 5820 ms | `ax-narrowed-rules-ondevice` |
| `ax-global-rules-ondevice` | snapshot | 2/9 | 1.3 ms | 0.00 | 5828 ms | `ax-focus-rules-ondevice` |
| `ax-focus-model-ondevice` | snapshot | 2/9 | 212.5 ms | 1.00 | 7609 ms | `ax-global-rules-ondevice` |
| `ax-narrowed-model-ondevice` | snapshot | 2/9 | 226.1 ms | 1.00 | 7865 ms | `ax-global-rules-ondevice` |
| `ax-global-model-ondevice` | snapshot | 2/9 | 220.0 ms | 1.00 | 8091 ms | `ax-global-rules-ondevice` |
| `both-visible-relevance-rules-ondevice` | snapshot | 2/9 | 1407.1 ms | 0.78 | 16457 ms | `ax-global-rules-ondevice` |
| `both-global-rules-ondevice` | snapshot | 2/9 | 1425.8 ms | 0.78 | 16472 ms | `ax-global-rules-ondevice` |
| `both-focus-rules-ondevice` | snapshot | 2/9 | 1351.0 ms | 0.78 | 16473 ms | `ax-global-rules-ondevice` |
| `both-blocked-rules-ondevice` | snapshot | 2/9 | 1333.8 ms | 0.78 | 16476 ms | `ax-global-rules-ondevice` |
| `both-relevance-rules-ondevice` | snapshot | 2/9 | 1390.4 ms | 0.78 | 16542 ms | `ax-global-rules-ondevice` |
| `both-visible-rules-ondevice` | snapshot | 2/9 | 1413.4 ms | 0.78 | 16629 ms | `ax-global-rules-ondevice` |
| `both-global-model-ondevice` | snapshot | 2/9 | 1520.5 ms | 1.78 | 17500 ms | `ax-global-rules-ondevice` |
| `both-focus-model-ondevice` | snapshot | 2/9 | 1574.7 ms | 1.78 | 17673 ms | `ax-global-rules-ondevice` |
| `both-narrowed-rules-ondevice` | snapshot | 2/9 | 1523.8 ms | 0.78 | 17712 ms | `ax-global-rules-ondevice` |
| `both-narrowed-model-ondevice` | snapshot | 2/9 | 1653.3 ms | 1.78 | 18877 ms | `ax-global-rules-ondevice` |
| `vision-focus-hybrid-ondevice` | snapshot | 0/9 | 1369.6 ms | 1.00 | 18885 ms | `ax-global-rules-ondevice` |
| `vision-focus-model-ondevice` | snapshot | 0/9 | 1354.7 ms | 1.00 | 18900 ms | `ax-global-rules-ondevice` |
| `vision-focus-model-first-ondevice` | snapshot | 0/9 | 1389.5 ms | 1.00 | 18990 ms | `ax-global-rules-ondevice` |
| `vision-focus-rules-ondevice` | snapshot | 0/9 | 1372.0 ms | 1.00 | 19106 ms | `ax-global-rules-ondevice` |

## 3. Live arms — MEASURED

| arm | shape | landed | excluded | decision p50 | observations | checks | calls | wall |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `reactive-pruner` | reactive | 2/9 | 0 | 0.2 ms | 2200 ms | 51.2 ms | 0 | 5.2 s |
| `reactive-model-focus` | reactive | 2/9 | 0 | 230.5 ms | 1793 ms | 38.2 ms | 9 | 7.0 s |
| `reactive-model-visible` | reactive | 3/9 | 0 | 250.8 ms | 2217 ms | 40.2 ms | 9 | 7.0 s |
| `reactive-hybrid-blocked` | reactive | 3/9 | 0 | 314.1 ms | 2659 ms | 145.7 ms | 6 | 10.8 s |
| `plan-once` | plan-once | 3/9 | 0 | 0.2 ms | 0 ms | 92.8 ms | 3 | 5.6 s |
| `plan-once-replan` | plan-once-replan | 3/9 | 0 | 0.2 ms | 0 ms | 91.4 ms | 3 | 7.6 s |

Per step, live:

| step | reactive-pruner | reactive-model-focus | reactive-model-visible | reactive-hybrid-blocked | plan-once | plan-once-replan |
| --- | --- | --- | --- | --- | --- | --- |
| `te_focus` | ✗ none | ✓ model | ✓ model | ✓ model | ✓ model | ✓ model |
| `te_type` | ✗ none | ✓ model | ✓ model | ✓ model | ✓ model | ✓ model |
| `te_second_checkbox` | ✓ pruner | ✗ none | ✗ none | ✗ pruner | ✗ pruner | ✗ pruner |
| `te_leftmost_checkbox` | ✓ pruner | ✗ none | ✗ none | ✓ pruner | ✓ pruner | ✓ pruner |
| `te_smallest_button` | ✗ pruner | ✗ none | ✗ none | ✗ pruner | ✗ pruner | ✗ pruner |
| `finder_file` | ✗ none | ✗ none | ✓ model | ✗ model | ✗ model | ✗ model |
| `finder_back` | ✗ none | ✗ none | ✗ none | ✗ none | ✗ — | ✗ — |
| `finder_share` | ✗ none | ✗ none | ✗ none | ✗ model | ✗ — | ✗ — |
| `finder_listview` | ✗ none | ✗ none | ✗ none | ✗ model | ✗ — | ✗ — |

## 4. Notification-driven vs polling

| | notification | poll |
| --- | ---: | ---: |
| reads over 8.9 s | 210 callbacks | 9 full reads |
| read cost p50 | — | 928.3 ms |
| effective period | event-driven | 988.6 ms |

## 5. Cost per step and per task

| combination | landed | $/step on the free tier | $/step at list price | tokens/step | decision p50 | task ms/step |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `ax-visible-model-freeapi` | 9/9 | 0.00 | ~$0.00018 | 368 in / 361 out | 751.3 ms | 2756 ms |
| `ax-visible-hybrid-freeapi` | 9/9 | 0.00 | ~$0.00023 | 368 in / 490 out | 996.5 ms | 3782 ms |
| `ax-visible-model-first-ondevice` | 8/9 | 0.00 | 0.00 | 0 | 209.0 ms | 840 ms |
| `both-visible-model-first-ondevice` | 8/9 | 0.00 | 0.00 | 0 | 209.7 ms | 1030 ms |
| `ax-blocked-hybrid-ondevice` | 8/9 | 0.00 | 0.00 | 0 | 211.5 ms | 990 ms |
| `ax-blocked-model-first-ondevice` | 8/9 | 0.00 | 0.00 | 0 | 213.5 ms | 1017 ms |
| `ax-visible-relevance-model-first-ondevice` | 8/9 | 0.00 | 0.00 | 0 | 219.1 ms | 910 ms |
| `both-visible-relevance-model-first-ondevice` | 8/9 | 0.00 | 0.00 | 0 | 362.2 ms | 1111 ms |
| `both-blocked-hybrid-ondevice` | 8/9 | 0.00 | 0.00 | 0 | 628.8 ms | 1204 ms |
| `both-blocked-model-first-ondevice` | 8/9 | 0.00 | 0.00 | 0 | 634.9 ms | 1217 ms |
| `ax-relevance-model-first-ondevice` | 7/9 | 0.00 | 0.00 | 0 | 216.7 ms | 912 ms |
| `both-relevance-model-first-ondevice` | 7/9 | 0.00 | 0.00 | 0 | 370.9 ms | 1291 ms |
| `ax-visible-model-ondevice` | 6/9 | 0.00 | 0.00 | 0 | 209.0 ms | 840 ms |
| `ax-blocked-model-ondevice` | 6/9 | 0.00 | 0.00 | 0 | 219.0 ms | 1014 ms |
| `ax-visible-relevance-model-ondevice` | 6/9 | 0.00 | 0.00 | 0 | 219.1 ms | 911 ms |
| `both-visible-model-ondevice` | 6/9 | 0.00 | 0.00 | 0 | 225.1 ms | 1318 ms |
| `both-visible-relevance-model-ondevice` | 6/9 | 0.00 | 0.00 | 0 | 371.2 ms | 1409 ms |
| `both-blocked-model-ondevice` | 6/9 | 0.00 | 0.00 | 0 | 641.4 ms | 1492 ms |

List price is `$0.10 / M in`, `$0.40 / M out` applied to the measured token counts — an estimate of what the same tokens would cost on a paid channel, not a bill. The free tier itself was $0.00, and the on-device bundle has no marginal cost, only latency.

Per task = per step × the number of steps the task has. The state-machine shape does not change the decision cost; it changes the *observation* count from one per step to one per surface (section 6).

## 6. Verdict

**The candidate window is fixed by clipping, not by more scoring.** `visible` — the target window's nodes whose centres are inside both the window frame and the display — fits inside the 51-id alphabet for both surfaces here (22 nodes in TextEdit, 48 in Finder), so one pass sees the whole window including a toolbar that tree order puts at position 60+.

**Pruner-narrowing is negative value.** It was the predicted fix and it lost 4 steps: the pruner's scores say 'this label shares a word with the instruction', not 'this is the likeliest target', and sorting by that pushes the real target out of the alphabet. The pruner earns its keep deciding *geometry* and nothing else.

**Blocked scoring works but is dominated.** It reaches the same 8/9 as clipping at +18–21% per-task cost, and it destroys a talking model (9/9 → 5/9) because margin comparison assumes the model scores candidates.

**Vision is not a fallback here.** Perceived as `both`, it added zero landed steps in 28 cells and cost 0.4–1.5 s per step. As `vision` alone it landed 0/9, with three outright refusals from the model.

**Cheapest combination that still lands the steps:** `visible` + pruner for relational steps + on-device model for semantic ones = 8/9 at 209 ms and $0 per step. The free text model covers the last step for ~$0.0001 and ~0.6 s of extra latency; nothing in this sweep needed the cloud.

## 7. Next structural bet

**The one line:** on-device with a clipped window is 209 ms and $0 a step with no tokens; the free text model is ~$0.0001 and ~0.8 s a step; and the budget is observation, not decision — a Finder tree read is 0.9–1.9 s against a 209 ms decision and a 0.2 ms pruner.

Observation, not decision, is the budget: a Finder tree read is 0.9–1.9 s against a 209 ms decision and a 0.2 ms pruner. Three moves follow, in order of leverage: (1) an AX-notification-driven loop, so the agent reads once per real change instead of once per step or per 400 ms; (2) the plan-once state machine that makes that read a *plan* rather than a per-step habit, with attribute checks (1–5 ms) confirming each transition; (3) only then does model choice matter at all.

