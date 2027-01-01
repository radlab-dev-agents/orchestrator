## 1. Manual checks in the UI

- [ ] **Draft with a decision and a repair loop**
  - Prompt: *“Fix until tests pass for a change: fix failures, re-run tests, then a decision — green goes to ship, red loops back to fix. Bound the loop.”*
  - Expected: draft card with a `decision` node with cases, a `default` edge, a loop edge back to the fix step, and `max_iterations` on the cycle members; **Save as flow** disabled while blocking problems are listed; **Ask model to fix (0/3)** visible when blocking.
  - Click **Ask model to fix** and confirm a new turn returns a *complete* corrected `flow-draft` block (not a diff), the counter advances to `1/3`, and after 3 rounds the button is disabled with “Repair rounds exhausted”.
  - Save a draft referencing a non-existent agent/command id (or force one via a definition the server rejects): save must fail with a `Server validation: …` toast and create nothing — the pre-save server check, not a half-written flow.

- [ ] **Two-phase draft over 7 nodes**
  - Prompt for 8+ nodes, e.g. fetch → 4 parallel scans → merge → report → notify.
  - Expected if wired: first reply is shape-only (nodes/edges/inputs/groups, **no prompts, no `definitions`**), then a fill turn adds prompts/definitions while keeping every key/edge identical.
  - ⚠️ **Record what you actually see:** no frontend code in this diff sends `draft_phase`/`draft_skeleton` (verified by grep), so the UI likely still returns a single-phase draft. Treat a one-phase result as *not wired up*, not as a pass — the phase prompts themselves are only covered by API tests (section 2).

- [ ] **Repair without catalog resend**
  - After any flawed first draft, click **Ask model to fix**.
  - Expected: the repair turn fixes the listed problems without re-asking for the catalog. This is server-side prompt construction, so verify in the stored turn prompt / server log: it must contain `<flow-draft-repair>` and the problems, and must **not** contain `Available agents` or `<flow-draft target=…>`.
  - Edge case to note: a repair turn with *no* prior turn in the session falls back to the full catalog (by design).

- [ ] **Fix obvious issues (Tidy)**
  - On a draft using `{{ inputs.<name> }}` without declaring it, or a cycle without `max_iterations`, or nodes listed consumer-before-producer: click **Tidy → Fix obvious issues**.
  - Expected: the missing input is declared, cycle members get `max_iterations: 10`, and the step list is reordered producers-before-consumers. No model turn is involved.
  - On an already-clean draft: expect the toast **“Nothing obvious to fix”** and no change. A fix that would introduce a validation error must be refused with “That change would break the draft — kept the previous version”.
  - Note: inducing a flawed draft via the model is unreliable — the positive path may only be observable as the no-op toast (see §3).

- [ ] **Decision highlight and dashed default edge**
  - In the draft preview, confirm the decision card has a heavier decision-coloured frame/tint (distinct from other step cards), and the edge with condition `default` is **dashed**, while case edges are solid and labelled.

- [ ] **Drag preview**
  - Drag a card in the draft preview with the mouse (left button): arrows and group frames follow live, other cards stay put, no re-layout runs.
  - On release, **Save as flow** → **Open in editor**: the saved node sits at the dragged position.
  - Confirm a plain click still picks the node (a sub-3px drag is a click, not a move), and that run-view diagrams are **not** draggable.

- [ ] **Layout feedback**
  - Ask for a wide branching flow (one fetch → many parallel branches → merge, no groups).
  - Expected: a non-blocking `⚠ layout: …` line on the card when crossings > 2 or fit zoom < 55%, suggesting groups or a subflow; **Save stays enabled**; **Ask model to fix** appears even with no blocking errors, and the repair payload carries the crossings/fit-zoom/overlap metrics.
  - Multi-line labels: cards should grow taller to fit the label instead of being squeezed into a fixed box.

## 2. Test commands to rerun

- [ ] Targeted (verified in this session: **47 passed**):
  ```bash
  python3 -m pytest backend/tests/test_flow_draft.py backend/tests/test_draft_validate_parity.py -q
  ```
- [ ] Related draft validation coverage (not run in this session):
  ```bash
  python3 -m pytest backend/tests/test_draft_corpus.py backend/tests/test_draft_validate_js.py -q
  ```
- [ ] Full backend suite before merging (not run in this session):
  ```bash
  python3 -m pytest backend/tests/ -q
  ```

## 3. Known limits / not verified automatically

- [ ] **Two-phase is backend-only in this diff.** `needs_two_phase()` (> 7 nodes), `draft_phase`/`draft_skeleton` validation, and the skeleton/fill prompts exist and are unit-tested, but nothing in `chat.js` ever sends them. End-to-end two-phase behaviour in the UI is unverified.
- [ ] **Repair-without-catalog is invisible in the UI.** It depends on server-side history detection; proof requires inspecting the stored turn prompt or server logs. A first-turn repair correctly falls back to the full catalog.
- [ ] **Live-model behaviour is untested.** Tests use stubbed turns; whether a real model follows the JSON Schema, few-shots (`decision-gate`, `repair-loop`, `parallel-4`, `fan-out`), or produces a decision + bounded repair loop is model-dependent.
- [ ] **“Fix obvious issues” positive path** needs a flawed draft; there is no manual draft editor to inject one, so the UI check may only exercise the no-op toast.
- [ ] **Drag is mouse-only** (left button, non-touch) and only in the draft preview; positions are clamped to `x, y ≥ 0`.
- [ ] **Layout feedback is heuristic and non-blocking** (crossings > 2, fit zoom < 55%). Server-side `layout_problems` on apply still uses a fixed 210×78 card for overlap checks, while the client now measures cards by label lines — a dragged position can therefore pass the preview metrics yet be refused at apply (or vice versa).
- [ ] **Parity test compares blocking errors only** (warnings deliberately excluded), and **skips entirely if `node` is not installed**.
- [ ] **Repair forwarding is narrow:** only `default`-edge and `output_schema` warnings are sent to the model; other warnings stay card decoration. Repair is capped at 3 rounds, after which manual editing is the only path.


