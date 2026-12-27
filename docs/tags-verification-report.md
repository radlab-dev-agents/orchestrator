# Tags verification report

Date: 2026-12-27. Independent verification (implementers' claims not trusted).

## Test run

`cd backend && python -m pytest tests/test_tags.py -q` → **40 passed** in 7.98s.

## Backend (criteria 1–45) — PASS

Evidence:
- CRUD, validation, case-insensitive uniqueness, palette, 422/404/409 precedence:
  `backend/app/api/routes/tags.py:100-168` (GET/POST/GET/PATCH/DELETE),
  `backend/app/services/tags.py:789-825` (`clean_tag_name`, `validate_tag_color`,
  `ensure_unique_name`, `require_tags_exist`), `backend/app/models.py:749-802`
  (`Tag`/`EntityTag`, composite PK, `ondelete="CASCADE"`, 12-value palette).
- Wire shape uses `usage_by_type` (not `usage`) with all five keys, live-computed:
  `backend/app/services/tags.py:708-779` (`serialize_tag`/`tags_out`, `_usage_out`).
- All five entity types embed `tags`, support POST/PATCH `tag_ids`, list OR
  `tag_ids` filter and purge assignments on delete: `agents.py`, `flows.py`,
  `chains.py`, `sessions.py`, `provider_chats.py` (grep-verified
  `embed_tags`/`embed_many`/`filter_by_tags`/`set_entity_tags`/`purge_entity_tags`
  in list, detail, create, PATCH and delete handlers; nested `session` in
  `sessions.py:301` and nested `chat` in `provider_chats.py:118`).
- `PUT /api/tags/entities/{entity_type}/{entity_id}`: 400 → entity 404 → tag 404,
  replace semantics: `backend/app/api/routes/tags.py:171-190`.
- Tag-only PATCH creates no `DefinitionVersion`: `record_version` dedupes by
  payload hash (`backend/app/services/versions.py:161-177`); payloads contain
  no tag data (`versions.py:38-59`); PATCH handlers rely on the hash check.
- Archiving an agent keeps assignments; permanent delete purges only its own:
  `backend/app/api/routes/agents.py:297-321`.

## Frontend picker / list views (criteria 46, 48) — PASS (with a chip-style note)

- Picker exports `loadTags`/`tagChip`/`createTagPicker` (aliases over
  `fetchTags`/`tagChipHtml`/`mountTagPicker`): `backend/app/static/js/tags.js:381-408`;
  Enter/comma/blur commit, case-insensitive match, on-the-fly `POST /api/tags`,
  409 → reload + select match, × deselect, `onChange` fires: `tags.js:232-251, 63-83`.
- Mounted in all five edit surfaces and `tag_ids` sent on save:
  `views/agents.js:603`, `views/flows.js:896`, `views/planned.js:829`,
  `views/chat.js:3370, 4081, 4413, 4851`.
- List views render `renderTags(item.tags)` and refetch with repeated
  `tag_ids` params (OR): `views/agents.js:13,145`, `views/flows.js:21,155`,
  `views/planned.js:18,537-544,641`, `views/chat.js:15,521,588,692`.
- Note (spec §10 deviation, not a criterion-46/48 failure): chips render the
  tag color as a dot (`tagDotHtml`, `tags.js:91-95`), not as chip background
  with white bold text.

## Definitions view (criterion 47) — FAIL

Registered correctly: `main.js:21,71,140`, nav link in `templates/index.html:61`;
lists tags with `usage_by_type` counts and edit/delete work via PATCH/DELETE
(`views/definitions.js:227-275, 180-225`).

**Create is broken**: `views/definitions.js:97` calls
`createTag({ name, color })`, but `backend/app/static/js/tags.js:63` defines
`createTag(name, color)` expecting a string. `String({...})` yields
`"[object Object]"`, so the POST succeeds creating a tag literally named
`"[object Object]"` with a palette color instead of the entered name/color —
and the view reports success. Fix: call `createTag(name, color)`.

## Verdict

**FAIL** — backend criteria 1–45 and picker/list criteria 46/48 pass; criterion
47 fails on Definitions create (signature mismatch above).
