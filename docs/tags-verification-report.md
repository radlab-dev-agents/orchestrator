# Tags verification report (independent re-verification)

Re-ran from `backend/`: `python -m pytest tests/test_tags.py -q` → **40 passed**
in 8.25s. Traced endpoints and embedded `tags` fields in code (not implementer
claims) and checked picker, Definitions view, chips and OR filters. JS syntax
checked with `node --check` on tags.js, definitions.js, agents.js, flows.js,
planned.js, chat.js, main.js → clean.

Note on naming: criteria shorthand `usage` is the wire field `usage_by_type`
per frozen spec §5 (no separate `usage` key); verified against the spec.

## Verdict: all 48 criteria passed

### 1. Global tag CRUD — 1–12: PASSED
- `backend/app/api/routes/tags.py:100-168` — GET/POST/GET/PATCH/DELETE `/api/tags`;
  create validates 422 before 409 (`:113-116`), PATCH 404→422→409 and
  null/omitted fields unchanged, no re-randomize (`:140-149`).
- `backend/app/services/tags.py` — `clean_tag_name`/`validate_tag_color` (422),
  `ensure_unique_name` case-insensitive 409, `require_tags_exist` 404.
- `backend/app/models.py:749-802` — `Tag`/`EntityTag` composite PK + FK
  `ON DELETE CASCADE`; `TAG_COLOR_PALETTE` 12 distinct `#RRGGBB` values,
  picked via `random.choice` in `tags.py:114` / service `random_color()`.
- Usage live, five keys in order: `backend/app/services/tags.py:673-779`
  (`usage_by_type`, `tag_out`/`tags_out`, `_usage_out`); tests
  `test_tags.py:110,268-271,648-671`.

### 2. Agents 13–18, 3. Flows 19–24, 4. Plans 25–30, 5. Sessions 31–36, 6. Chats 37–42: PASSED
- Every list/detail/create/PATCH embeds `tags` (`{id,name,color}`, sorted,
  `[]` when untagged) via `tag_svc.with_tags`/`tags_by_entity`/`embed_many`:
  `agents.py:41-68`, `flows.py:218-272,788`, `chains.py:156,174-201`,
  `planned.py:228` (`_planned_payload`), `sessions.py:82-109,300` (nested
  `session`), `provider_chats.py:52-67,115-127` (nested `chat`).
- `tag_ids` validated (`require_tags_exist`, 404) before any mutation in all
  POST/PATCH handlers (e.g. `agents.py:112-113,194-195`, `flows.py:254-255,
  798-799`, `sessions.py:209-210,250-251`, `provider_chats.py:87-88,134-135`);
  replace/clear/unchanged via `set_entity_tags` (`services/tags.py:513-530`).
  Sessions PATCH pops `tag_ids` before the `setattr` loop (`sessions.py:249-264`).
- List `tag_ids` Query → `apply_tag_filter` OR-EXISTS (`services/tags.py:589-603`)
  ANDed with existing filters before grouping/limiting, unknown id → 404.
- Entity deletes call `delete_entity_tags`/`purge_entity_tags` in-transaction
  (`agents.py:314` permanent only — archive at `:298-302` keeps assignments;
  `flows.py:847`, `chains.py:349`, `sessions.py:359`, `provider_chats.py:170,190`).
- Generic PUT `tags.py:171-190`: 400 → entity 404 → tag 404, replace semantics.

### 7. Cross-cutting 43–48: PASSED
- 43: identical embedded shape/sort on all five types (`services/tags.py:305-312`).
- 44: additive `tags: []` only; existing behaviour otherwise unchanged.
- 45: `services/versions.py:38-64` `agent_payload`/`flow_payload` exclude tags;
  `record_version` hash-dedupe (`:161-177`) prevents tag-only versions.
- 46 Picker: `app/static/js/tags.js:147-424` — `mountTagPicker`/`createTagPicker`,
  `loadTags`, `tagChip`; Enter/comma/blur commit, case-insensitive existing-match,
  on-the-fly `POST /api/tags`, × deselect, `onChange`; mounted with `tag_ids`
  payload in `views/agents.js:586-603`, `views/flows.js:891-919`,
  `views/planned.js:829,962-963`, `views/chat.js:3341-3370,4071,4383-4413,4851-4886`.
- 47 Definitions: `views/definitions.js:228` `definitionsView` (chip, name,
  five `usage_by_type` counts, create/edit/delete with confirmation);
  registered `main.js:21,71,140` (`definitions`, `NO_CTX_VIEWS`), nav link
  `templates/index.html:61`.
- 48 List views: colored chips from embedded `tags` via `renderTags` and
  repeatable `tag_ids` filter refetch in `views/agents.js:13,121,145`,
  `views/flows.js:21,129,155`, `views/planned.js:18,598,638`,
  `views/chat.js:20,521,588,692`; clearing sends no `tag_ids`.

Out of scope confirmed: no `tag_ids`/`tags` on flow-runs/plan-runs paths.
