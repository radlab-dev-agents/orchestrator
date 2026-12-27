# Tags verification report (independent re-verification)

Re-ran from the backend directory: `python -m pytest tests/test_tags.py -q`
→ **40 passed**. Traced every endpoint and embedded `tags` field in code
(backend routes/services/models, not implementer claims) and checked the
frontend picker, Definitions view, chips and OR filters. All 48 criteria
in `docs/tags-acceptance-criteria.md` are **passed** (wire field is
`usage_by_type` per frozen spec §5, not the criteria shorthand `usage`).

## Evidence by group

- 1–12 Global CRUD: `backend/app/api/routes/tags.py:100-168` (GET/POST/GET/PATCH/DELETE,
  422 before 409, PATCH 404→422→409, no re-randomize on omitted color);
  `backend/app/services/tags.py:789-825` (`clean_tag_name`, `validate_tag_color`,
  `ensure_unique_name`, `require_tags_exist`); `backend/app/models.py:749-802`
  (`Tag`, `EntityTag` composite PK + ON DELETE CASCADE, 12-value `TAG_COLOR_PALETTE`);
  usage computed live: `backend/app/services/tags.py:708-779` (`serialize_tag`/`tags_out`,
  `_usage_out` five keys in order).
- 13–42 Five entity types: each list/detail/create/PATCH embeds `tags`
  (`agents.py`, `flows.py`, `chains.py` incl. `planned.py:_planned_payload`,
  `sessions.py` list + nested `session`, `provider_chats.py` list + nested `chat`),
  `tag_ids` validated (404) before mutation and replaced via
  `set_entity_tags` (`backend/app/services/tags.py:513-530`, `562-586`);
  list `tag_ids` Query → `apply_tag_filter` OR-EXISTS (`backend/app/services/tags.py:589-603`)
  ANDed with existing filters before grouping/limiting; entity deletes call
  `delete_entity_tags`/`purge_entity_tags` in the same transaction, agent
  archive (`agents.py:298-302`) keeps assignments.
- Generic PUT: `backend/app/api/routes/tags.py:171-190` — 400 → entity 404 → tag 404,
  replace semantics, response `{entity_type, entity_id, tags}`.
- 43–45 Cross-cutting: identical embedded `{id,name,color}` sorted by name
  (`backend/app/services/tags.py:305-312, 562-586`); additive `tags: []` when
  untagged; `agent_payload`/`flow_payload` in `backend/app/services/versions.py:38-64`
  exclude tags and `record_version` hash-dedupe prevents tag-only versions.
- 46 Picker: `backend/app/static/js/tags.js` — `loadTags`/`tagChip`/`createTagPicker`
  (`:397-424`), `mountTagPicker` Enter/comma/blur commit, case-insensitive
  existing-match select, on-the-fly `POST /api/tags`, × deselect, `onChange`;
  mounted with `tag_ids` payload in `views/agents.js`, `views/flows.js`,
  `views/planned.js`, `views/chat.js` (sessions + provider chats).
- 47 Definitions: `backend/app/static/js/views/definitions.js:228` `definitionsView`
  (chip, name, five `usage_by_type` counts, create/edit/delete with confirmation),
  registered in `app/static/js/main.js:21,71,140` (`definitions`, `NO_CTX_VIEWS`)
  and nav link in `app/templates/index.html:61`.
- 48 List views: colored chips from embedded `tags` via `renderTags` and
  repeatable `tag_ids` filter refetch (OR) in `views/agents.js:78`,
  `views/flows.js:85`, `views/planned.js:537-544`, `views/chat.js:492-494,613-614`;
  clearing sends no `tag_ids`.

JS syntax checked with `node --check` on all touched frontend files: clean.
