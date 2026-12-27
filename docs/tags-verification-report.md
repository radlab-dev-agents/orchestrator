# Verification report: colored tags

Independent verification (evidence-based, not trusting implementer claims).
Re-ran: `cd backend && python -m pytest tests/test_tags.py -q` → **40 passed**
(7.89s). Traced every endpoint and embedded `tags` field in code.

## Verdict: FAILED (1 criterion partially unmet: 48; 1 minor spec deviation: picker commit triggers)

## Passed

- 1–12 Global CRUD: `backend/app/api/routes/tags.py` POST/GET/PATCH/DELETE;
  trim+422 in `services/tags.py:clean_tag_name`, case-insensitive 409 in
  `ensure_unique_name`, `#RRGGBB` regex, palette random choice
  (`models.py:798` 12 values), sorted list, live `usage_by_type` (all five
  keys) via `tags_out`/`tag_out`. Covered by tests
  `test_http_create_explicit_and_random_color`, `*_duplicate_name*`,
  `*_invalid_color*`, `*_blank_name*`, `test_http_patch_rename_and_recolor`,
  `test_http_delete_cascades_assignments_only`, `test_http_usage_by_type_counts`.
- 13–18 Agents: `agents.py` POST/PATCH pop `tag_ids`, `require_tags_exist`
  before insert/mutation, `set_entity_tags` replace semantics, embedded
  `tags` in list/detail, OR filter via `filter_by_tags`, permanent delete
  purges only agent/session assignments (archive keeps tags).
- 19–24 Flows: `flows.py` same pattern; list/detail embed; OR filter.
- 25–30 Plans: `chains.py` `_chains_out`/`_chain_out` embed, POST/PATCH
  validate before mutation, delete purges plan assignments.
- 31–36 Sessions: `sessions.py` POST/PATCH pop `tag_ids` before generic
  `setattr` loop, nested `session.tags` in detail, OR filter before grouping.
- 37–42 Chats: `provider_chats.py` list/detail (`chat.tags`), POST/PATCH,
  OR filter, single+bulk delete purge.
- 43–45 Cross-cutting: identical `{id,name,color}` embedded shape, sorted;
  `agent_payload`/`flow_payload` contain no tag data and
  `record_version` hash-dedup (`services/versions.py:161`) prevents a
  tag-only PATCH from creating a `DefinitionVersion`.
- 46 Picker (mostly): `app/static/js/tags.js` `createTagPicker`/`mountTagPicker`
  renders colored chips, Enter creates via `POST /api/tags` and selects
  immediately, case-insensitive existing-name select, 409 fallback, `×`
  deselect; all five edit surfaces mount it and send `tag_ids` on save.
- 47 Definitions view: `views/definitions.js` registered in `main.js:71`
  (`definitions` route, `NO_CTX_VIEWS:140`), nav link in
  `templates/index.html:61`; lists color chip + name + five
  `usage_by_type` counts, create/edit/delete via API.
- 48 (partial): agents (`views/agents.js:78`) and flows
  (`views/flows.js:85`) refetch with repeated `tag_ids` query params and
  render chips; all five list views render chips.

## Failed

- **48 (planned & chat)**: `views/planned.js:636-646` (`applyPlannedTagFilter`)
  and `views/chat.js:691-740` (`applyTagFilter`/`wireChatTagFilter`) filter
  purely client-side with `row.style.display`, never refetching with the
  repeatable `tag_ids` query parameter. The criterion requires the filter
  control to send selected ids as `tag_ids` (OR) — user-visible OR filtering
  works, but the wire behaviour is missing for plans, sessions and chats
  (backend OR filters exist and are tested, but the UI does not use them).
  Consequence: with server-side `limit` (sessions/chats default 100) a
  matching entity beyond the limit is never shown.
- **Minor (spec §10, not a numbered criterion)**: picker commits only on
  Enter; spec also requires comma/blur commit — `tags.js:272` blur only hides
  the dropdown, no `','` handling. Criterion 46 as worded ("confirming")
  is met via Enter.

## Non-blocking observations

- Duplicate/dead tag-handling code after `return` in several handlers
  (e.g. `agents.py:120-130`, `flows.py:810-823`, `sessions.py:223-230`)
  and double `set_entity_tags` calls in some POST/PATCH paths — idempotent
  replace semantics, no behavioural effect, but confusing.
- `services/tags.py:sort_tags` uses `.lower()` where the spec says
  `casefold()` (list endpoint itself uses `casefold()`); only differs for
  exotic Unicode names.
