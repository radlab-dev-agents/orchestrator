# Tags — independent verification report

Verdict: **FAILED**. The backend does not import at all, so no API criterion
can pass and `tests_passed=True` claimed by the implementer is false.

## Blocking defects (evidence)

1. **Duplicate models** — `backend/app/models.py:749` and `:814` both define
   `class Tag` (`__tablename__ = "tags"`), and `:760`/`:835` both define
   `class EntityTag`. Importing `app.models` raises
   `sqlalchemy.exc.InvalidRequestError: Table 'tags' is already defined`.
   The second definition also contradicts the frozen spec §2: it adds a
   `unique=True` column + `uq_tags_name_ci` index (spec says no DB unique
   index on name) and narrows `entity_type` to `String(16)`.
2. **Corrupt service module** — `backend/app/services/tags.py` contains two
   merged implementations: a first API (lines 1–~690, e.g. `create_tag`,
   `serialize_tag`) and a second spec-shaped API starting mid-file at
   line 681 (`from __future__ import annotations` inside the module).
   `python -m py_compile` fails: `IndentationError` at line 857 (orphaned
   `"created_at": ...` fragment after `list_tag_outs = serialize_tags`).
   The second `tag_out` (line 823) is immediately overwritten by
   `tag_out = serialize_tag` (line 839), binding the wrong signature.
3. **Test run** — `cd backend && python -m pytest tests/test_tags.py -q`
   aborts at collection (1 error, 0 tests run) on defect 1 above.
   `backend/tests/test_tags.py` itself imports the first implementation's
   API (`DuplicateTagError`, `serialize_tag`, `usage_by_type`, ...), not
   the spec §4 API used by `backend/app/api/routes/tags.py`
   (`clean_tag_name`, `tags_out`, `apply_tag_filter`) — the two halves of
   the implementation were never reconciled.

## What was checked positively (static only, not runtime-verifiable)

- `backend/app/api/routes/tags.py` implements GET/POST/PATCH/DELETE
  `/api/tags` and PUT `/api/tags/entities/...` with the frozen
  400→404→422→409 ordering; registered in `routes/__init__.py:37,55`.
- All five entity route modules contain tag wiring (`with_tags`,
  `tags_by_entity`, `apply_tag_filter`, `delete_entity_tags`):
  agents 22 hits, flows 20, chains 18, sessions 22, provider_chats 19.
- Frontend parses (`node --check` OK for `tags.js`, `definitions.js`,
  `agents.js`, `flows.js`, `planned.js`, `chat.js`); `definitions` route
  is registered in `main.js:71,140` and linked in `templates/index.html:61`;
  views call `mountTagPicker(...).getIds()` and send `tag_ids`.
  Note: the shared module exposes `mountTagPicker`/`fetchTags`/`tagChipHtml`,
  not the spec §10 names `createTagPicker`/`loadTags`/`tagChip` — internally
  consistent, but not the frozen API.
- These static wirings cannot be credited as passing criteria while the
  backend cannot be imported; every runtime behaviour below is unproven.

## Criterion-by-criterion (docs/tags-acceptance-criteria.md)

All 48 criteria are **FAILED** (blocked by defects 1–3; no HTTP request can
be served and no test executes):

- 1–12 (global CRUD, trim, case-insensitive uniqueness, color/palette,
  list sorting, PATCH semantics, DELETE cascade, global scope, live
  `usage_by_type`): FAILED — `POST/GET/PATCH/DELETE /api/tags` unreachable;
  app import error `backend/app/models.py:814`. Spec field is
  `usage_by_type` (spec §5), criteria shorthand `usage` noted.
- 13–18 (agent PATCH/POST/filter/delete): FAILED — `backend/app/api/routes/agents.py`
  wiring present statically, but app does not import; no request can run.
- 19–24 (flow): FAILED — same blocker; `backend/app/api/routes/flows.py`.
- 25–30 (plan/flow-chains): FAILED — same blocker; `backend/app/api/routes/chains.py`.
- 31–36 (session): FAILED — same blocker; `backend/app/api/routes/sessions.py`.
- 37–42 (chat/provider-chats): FAILED — same blocker;
  `backend/app/api/routes/provider_chats.py`.
- 43 (uniform embedded shape, cross-type assignment): FAILED — unproven;
  `tags_by_entity` exists in the second service half but module does not parse.
- 44 (backward compatibility): FAILED — app cannot start at all.
- 45 (no DefinitionVersion for tag-only PATCH): FAILED — unproven/unrunnable.
- 46 (picker: chips, on-the-fly create, case-insensitive match, deselect,
  save via `tag_ids`): FAILED — frontend parses and is wired, but depends on
  the dead `/api/tags` backend; spec §10 export names not implemented.
- 47 (Definitions view `#/definitions`, System nav, CRUD + usage counts):
  FAILED — registration present (`main.js:71,140`, `index.html:61`), but
  backend dead, so list/create/edit/delete cannot work.
- 48 (list views chips + OR `tag_ids` filter): FAILED — `tagFilterQuery`
  helpers present in views, but backend dead and untested end-to-end.

## Conclusion

`passed: false`. Fix order: (1) remove the duplicate `Tag`/`EntityTag`
definitions from `models.py` (keep the spec §2 one), (2) reduce
`services/tags.py` to a single implementation matching either the routes
or the tests — not both merged — and remove the orphaned fragment at
line 857, (3) re-run `cd backend && python -m pytest tests/test_tags.py -q`
and confirm it actually collects and passes.
