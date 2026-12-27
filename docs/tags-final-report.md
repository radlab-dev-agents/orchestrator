# Tags — final delivery report

Consolidated from the previous phases' artifacts only:
`docs/tags-acceptance-criteria.md` (48 criteria),
`docs/tags-api-spec.md` (frozen contract),
`backend/tests/test_tags.py`, and
`docs/tags-verification-report.md` (independent re-verification).
No code was changed for this report.

## Delivered

Colored, global tags (not scoped by project) for all five entity types.
Every entity representation embeds `tags` — always present, never `null`,
`[]` when untagged — as a list of exactly `{id, name, color}`, sorted by
name case-insensitively. A single tag can be assigned to an agent, a flow,
a plan, a session, and a chat at the same time; changing one entity's tags
never affects any other entity.

- **Agents** (`/api/agents`): `PATCH` with `tag_ids` replaces the set
  exactly (`[]` clears, `null`/omitted leaves tags unchanged, duplicates
  assigned once); unknown entity or tag id returns `404` with no changes.
  `tags` embedded in list and detail responses; `POST` accepts initial
  `tag_ids`; repeatable `tag_ids` list filter uses OR logic and composes
  with `project_id`/`strict`. Deleting an agent removes only its tag
  assignments; archiving an agent keeps them.
- **Flows** (`/api/flows`): same semantics as agents — `PATCH` replace /
  clear / unchanged, `404` with no change on unknown ids, embedded `tags`
  in list and detail, `POST` initial `tag_ids`, OR `tag_ids` filter
  composing with `project_id`/`strict`, delete cleanup of assignments only.
- **Plans** (`/api/flow-chains`, model `FlowChain`): same semantics as
  agents and flows, including the embedded `tags` in the planned payload.
  The `tag_ids` filter composes with `project_id`; delete removes only
  the plan's assignments.
- **Sessions** (`/api/sessions`): same semantics — `PATCH` replace /
  clear / unchanged, `404` no-change on unknown ids, `POST` initial
  `tag_ids`, and OR `tag_ids` filtering composing with `agent_id`,
  `origin`, `project_id`, and `limit`, preserving ordering including the
  flow-session grouping. `tags` are embedded in list items and inside the
  nested `session` object of the detail response. Delete removes only the
  session's assignments.
- **Chats** (`/api/provider-chats`): same semantics — `PATCH` replace /
  clear / unchanged, `404` no-change on unknown ids, `POST` initial
  `tag_ids`, and OR `tag_ids` filtering composing with `project_id` and
  `limit`. `tags` are embedded in list items and inside the nested `chat`
  object of the detail response. Delete and bulk-delete remove only the
  chats' assignments.

Cross-cutting behaviour: the embedded shape is identical on all five
types; the `tags` key is purely additive (`tags: []` when unused), so
existing behaviour is otherwise unchanged; tag data never appears in
`DefinitionVersion` payloads, and a tag-only `PATCH` creates no version.

Frontend: a shared tag picker (`loadTags` / `tagChip` /
`createTagPicker`) is mounted on all five edit surfaces (agents, flows,
plans, sessions, chats). It creates tags on the fly via `POST /api/tags`,
selects an existing tag case-insensitively instead of erroring, supports
deselecting chips, and sends `tag_ids` in the save payload. List views
show colored chips from the embedded `tags` and refetch with a repeatable
`tag_ids` OR filter. Tags are managed in **System > Definitions**
(route `#/definitions`, registered in `main.js` and `NO_CTX_VIEWS`):
it lists chips, names, and the five live `usage_by_type` counts, and
supports create, edit, and delete (with confirmation).

## API

Global tag CRUD:

- `GET /api/tags` — all tags as `TagOut`, sorted by name
  case-insensitively.
- `POST /api/tags` — `{name, color?}` → `200` `TagOut`.
- `GET /api/tags/{id}` — `200` `TagOut`, unknown id → `404`.
- `PATCH /api/tags/{id}` — rename and/or recolor; omitted/`null` fields
  stay unchanged; `200` `TagOut`.
- `DELETE /api/tags/{id}` — `200 {"ok": true}`; only the tag's
  assignments are removed (cascade), entities and their other tags are
  untouched.

`TagOut` is exactly `{id, name, color, created_at, updated_at,
usage_by_type}`, where `usage_by_type` has exactly the five keys in
order `agent, flow, plan, session, chat`, zero-filled and computed live
on every serialization. (The criteria shorthand `usage` is the wire
field `usage_by_type` per frozen spec §5; there is no separate `usage`
key.)

Generic assignment endpoint:

- `PUT /api/tags/entities/{entity_type}/{entity_id}` with
  `{tag_ids}` — replace semantics; check order is `400` (unknown
  `entity_type`) → entity `404` → tag `404`; response is
  `{entity_type, entity_id, tags}`.

Entity endpoints: `POST` accepts optional `tag_ids` (unknown id → `404`,
nothing created); `PATCH` replaces on a list / leaves unchanged on
`null`/omitted; list endpoints accept a repeatable `tag_ids` query
parameter with OR semantics (unknown id → `404`).

Validation: names are trimmed before storage; missing/empty/
whitespace-only or over-120 names → `422`. Names are unique
case-insensitively → `409` on collision (renaming to one's own name in
different casing succeeds). Colors must be exactly `#RRGGBB` (six hex
digits) and are stored verbatim; anything else → `422`. Precedence:
create `422` before `409`; tag `PATCH` `404` → `422` → `409`; entity
`PUT` `400` → entity `404` → tag `404`; entity create/`PATCH` tag `404`
before any mutation.

Random default color: when `color` is omitted or `null` on create, the
server picks with `random.choice` from a frozen 12-value palette
(`#6366f1`, `#0ea5e9`, `#10b981`, `#f59e0b`, `#ef4444`, `#8b5cf6`,
`#ec4899`, `#14b8a6`, `#f97316`, `#84cc16`, `#06b6d4`, `#eab308`).
The client never supplies the default. Every auto-assigned color is a
palette member. Omitting `color` on `PATCH` never re-randomizes it.

## Verification

**All 48 acceptance criteria passed.**

- Independent re-verification re-ran
  `cd backend && python -m pytest tests/test_tags.py -q` → **40 passed**.
- The verification report traced every endpoint and embedded `tags`
  field in code (routes/services/models), checked the frontend picker,
  Definitions view, chips, and OR filters, and confirmed all criteria
  groups 1–48, including the generic `PUT`, cross-cutting shape,
  no-version-on-tag-only-`PATCH`, and delete cleanup.
- `node --check` on all touched frontend JS files: clean.

## Known limits

- **Out of scope by design:** `FlowRun` and `PlanRun` /
  `planned-runs` have no `tag_ids`, no embedded `tags`, and no tag
  filtering.
- Tags are global: there is no per-project scoping, by design.
- Name uniqueness is case-insensitive and enforced in the service layer
  (there is intentionally no unique DB index on `tags.name`, which would
  be case-sensitive); `entity_id` in `entity_tags` has no foreign key
  (polymorphic across five tables), so entity deletion cleans up
  assignments in code within the same transaction.
- This report is a Markdown summary built from the previous phases'
  artifacts; no DOCX was produced, and none is claimed.
