# Tags API — frozen contract

Status: **frozen**. Backend and frontend agents implement from this document alone.
Acceptance criteria: `docs/tags-acceptance-criteria.md` (48 criteria). Where the
criteria use the shorthand `usage`, the wire field is `usage_by_type` (§5) — there is
no separate `usage` key. Where the criteria require 422 for a bad name/color, 422 is
what is emitted (§9); 400 is reserved for the cases listed there.

Conventions (existing codebase, do not reinvent): every handler opens its own
`async with session_scope() as db` (commit on exit, rollback on exception);
responses are plain dicts built with `_rows()` from `routes/common.py`
(datetimes serialized with `.isoformat()`); unknown resources raise
`HTTPException(status, message)`; FastAPI/pydantic validation failures are 422
automatically; all `POST` endpoints return **200** (no `status_code=201` anywhere
in this codebase — tags follow suit). New code lives in
`backend/app/models.py`, `backend/app/api/routes/schemas.py`,
`backend/app/services/tags.py`, `backend/app/api/routes/tags.py`,
`backend/app/static/js/tags.js`, `backend/app/static/js/views/definitions.js`.

## 1. Entity types

Tags are **global** — no `project_id`, visible from every project context and
assignable to any entity regardless of its project. The five public
`entity_type` strings are the only valid values, mapped as follows:

| `entity_type` | Model | Table | Routes prefix |
|---|---|---|---|
| `agent` | `Agent` | `agents` | `/api/agents` |
| `flow` | `Flow` | `flows` | `/api/flows` |
| `plan` | `FlowChain` | `flow_chains` | `/api/flow-chains` |
| `session` | `ChatSession` | `sessions` | `/api/sessions` |
| `chat` | `ProviderChat` | `provider_chats` | `/api/provider-chats` |

`entity_tags` stores the public string (`plan`, `session`, `chat`), never the
table name. Any other `entity_type` value is an error (§9).

## 2. Storage

Two new tables, created by the existing `Base.metadata.create_all` in
`db.init_db()` — **no Alembic, no migration script**. Existing databases gain
the tables on next startup.

```python
class Tag(Base, TimestampMixin):            # TimestampMixin: created_at, updated_at
    __tablename__ = "tags"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(120))
    color: Mapped[str] = mapped_column(sa.String(7))   # always "#RRGGBB"

class EntityTag(Base):                      # no timestamps, no surrogate id
    __tablename__ = "entity_tags"
    entity_type: Mapped[str] = mapped_column(sa.String(20), primary_key=True)
    entity_id:   Mapped[str] = mapped_column(sa.String(36), primary_key=True)
    tag_id:      Mapped[str] = mapped_column(
        sa.ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
```

Composite PK `(entity_type, entity_id, tag_id)` — one assignment per pair,
duplicates are impossible at the DB level. `ON DELETE CASCADE` on `tag_id`
removes a tag's assignments when the tag is deleted (SQLite runs with
`PRAGMA foreign_keys=ON`, see `db.py`). `entity_id` deliberately has **no**
foreign key: it is polymorphic across five tables, so entity deletion cleans
up assignments in code via `delete_entity_tags()` (§4) inside the same
transaction. There is intentionally **no unique index on `tags.name`**:
uniqueness is case-insensitive and enforced in the service (§3, §4) with a
`func.lower()` comparison; a plain DB unique index would be case-sensitive.

## 3. Validation rules

Name (create and PATCH, when a name is supplied):
1. Must be a JSON string; missing/`null` on create, or a non-string, is a
   422 (pydantic).
2. The value is **trimmed**; the trimmed value is what is stored.
3. After trimming, empty (missing, `""`, whitespace-only) is a **422**.
4. Trimmed length must be 1–120; over 120 is a 422.

Color (create and PATCH, when a color is supplied):
1. Must be a string matching exactly `^#[0-9a-fA-F]{6}$` — `#` plus six hex
   digits, either case. No trimming, no normalization: an explicitly supplied
   valid color is stored and returned **verbatim**.
2. Anything else is a **422** and changes nothing: `#fff`, `#12345`,
   `#1234567`, `#GGGGGG`, `red`, `123456`, `""`, non-strings.
3. `null` or omitted on **create** is *not* a color — the server picks one
   from the palette (§6). `null` or omitted on **PATCH** means *unchanged*
   (never re-randomized, never cleared).

Uniqueness: names are unique **case-insensitively** on the trimmed value.
Creating a name that differs only in case/whitespace from an existing tag is
a **409**; renaming to another tag's name in any casing is a **409**;
renaming a tag to its own name in different casing succeeds.

## 4. Service — `backend/app/services/tags.py`

All tag logic lives here; routes stay thin. Every function takes the caller's
`db` (an `AsyncSession`) and **never commits** — the caller's `session_scope`
owns the transaction. All raise `HTTPException` directly with the codes in §9.

```python
PALETTE: list[str]                       # frozen list, §6
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

async def clean_tag_name(value) -> str   # trim; 422 if blank/non-string/over 120
async def validate_tag_color(value) -> str  # verbatim; 422 unless COLOR_RE
async def ensure_unique_name(db, name: str, *, exclude_id: str | None = None) -> None
                                        # 409 if another tag has func.lower(name)
async def require_tags_exist(db, tag_ids: list[str]) -> None
                                        # 404 on the first unknown id; checks ALL
                                        # ids before any mutation is allowed
async def set_entity_tags(db, entity_type: str, entity_id: str,
                          tag_ids: list[str]) -> list[dict]
                                        # replace semantics, §7. Validates
                                        # entity_type (400) and all tag ids
                                        # (404) BEFORE deleting anything;
                                        # dedupes, deletes existing rows,
                                        # inserts new rows, flushes, and
                                        # returns the embedded tags (§5).
                                        # Does NOT verify the entity itself:
                                        # routes load the entity first (404).
async def delete_entity_tags(db, entity_type: str, entity_id: str) -> None
                                        # delete this entity's rows only
async def tags_by_entity(db, entity_type: str, entity_ids: list[str]) -> dict[str, list[dict]]
                                        # batch: {entity_id: [embedded tags]},
                                        # missing ids map to []; sorted §5
async def with_tags(db, row: dict, entity_type: str, entity_id: str) -> dict
                                        # sets row["tags"] = embedded tags
async def tag_out(db, tag: Tag) -> dict  # TagOut, §5, usage computed live
async def tags_out(db, tags: list[Tag]) -> list[dict]  # batch usage, one query
def apply_tag_filter(db, stmt, entity_type: str, tag_ids: list[str])
                                        # validates ids (404), then ANDs an
                                        # EXISTS subquery on entity_tags
                                        # (OR across the given ids). Routes
                                        # call it only when tag_ids is not None.
```

`usage_by_type` is **computed live on every serialization** from
`entity_tags` (distinct `entity_id` counts per type), never stored.

## 5. Wire shapes

### TagOut — `GET /api/tags`, `POST /api/tags`, `GET /api/tags/{id}`, `PATCH /api/tags/{id}`

```json
{
  "id": "<uuid>", "name": "Urgent", "color": "#ef4444",
  "created_at": "<iso8601>", "updated_at": "<iso8601>",
  "usage_by_type": {"agent": 0, "flow": 0, "plan": 0, "session": 0, "chat": 0}
}
```

Fields exactly: `id`, `name`, `color`, `created_at`, `updated_at`,
`usage_by_type`. `usage_by_type` has **exactly the five keys in the order**
`agent, flow, plan, session, chat`, zero-filled, counting distinct entities
of each type carrying the tag right now.

### Embedded tags — on all five entity types

Every entity representation (list items, single GET, create and PATCH
responses) gains one additive key, always present, never `null`:

```json
"tags": [{"id": "<uuid>", "name": "Urgent", "color": "#ef4444"}]
```

Exactly `id`, `name`, `color` — no timestamps, no usage. Sorted by
`name.casefold()`, tie-broken by `id`, so output is deterministic. Untagged
entities get `"tags": []`. Placement: flat on agent/flow/plan rows; on
session rows and inside the nested `"session"` object of
`GET /api/sessions/{id}`; inside the nested `"chat"` object of
`GET /api/provider-chats/{id}` (the sibling `"agent"`/`"provider"` objects
are unchanged).

## 6. Palette

When `color` is omitted or `null` on create, the server picks with
`random.choice(PALETTE)`. Frozen, 12 distinct valid values:

```python
PALETTE = ["#6366f1", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444",
           "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#84cc16",
           "#06b6d4", "#eab308"]
```

Every auto-assigned color is a member of this list.

## 7. Schemas — `backend/app/api/routes/schemas.py`

```python
class TagIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)   # trimmed + validated in route/service
    color: str | None = None                          # omitted/null = palette; else §3

class TagPatch(BaseModel):
    name: str | None = None
    color: str | None = None
    # null or omitted = unchanged for both fields

class EntityTagsIn(BaseModel):
    tag_ids: list[str]                                # required; null/missing = 422
```

Add `tag_ids: list[str] | None = None` to `AgentIn`, `FlowIn`, `FlowChainIn`,
`FlowChainPatchIn`, `SessionIn`, `SessionPatchIn`, `ProviderChatIn`,
`ProviderChatPatchIn`. Semantics, identical on all five types:

| Context | `tag_ids` omitted or `null` | `tag_ids` is a list |
|---|---|---|
| POST (create) | no tags | initial assignment |
| PATCH (update) | **unchanged** | **replace exactly**; `[]` clears |

Duplicates in a list are assigned once. A non-list or non-string entry is a
422 (pydantic). `tag_ids` is not a model column: routes pop it from the
payload before constructing/assigning the entity, validate it via
`require_tags_exist`/`set_entity_tags`, and never store it on the row.

**Order of operations in every create/PATCH** (atomicity): (1) load the
entity — 404 if unknown; (2) validate `tag_ids` existence if a list — 404,
before any mutation; (3) validate all other inputs as today; (4) mutate
fields; (5) `set_entity_tags` if applicable; (6) flush, version, serialize
with embedded tags. Any exception rolls the whole `session_scope` back, so a
rejected PATCH or POST changes nothing and creates nothing.

**DefinitionVersions**: `agent_payload`/`flow_payload` in
`services/versions.py` never include tag data. A PATCH whose only effective
change is `tag_ids` creates **no** `DefinitionVersion` — agents/flows record
a version only when at least one non-tag field value actually changed
(snapshot the relevant fields before mutation and compare; flow PATCH takes
a full `FlowIn`, so "sent" ≠ "changed").

## 8. Endpoints

New module `backend/app/api/routes/tags.py`, registered in
`routes/__init__.py` (import + include in the router loop).

### `GET /api/tags` → 200
Every tag as TagOut, sorted by `name.casefold()`, tie-broken by `id`.

### `POST /api/tags` — body `TagIn` → 200 TagOut
Validate name (§3) and color (§3; omitted/`null` → `random.choice(PALETTE)`),
then uniqueness → 409. No tag is created on any error.

### `GET /api/tags/{tag_id}` → 200 TagOut; unknown id → 404.

### `PATCH /api/tags/{id}` — body `TagPatch` → 200 TagOut
Load first (404), validate supplied non-`null` fields (422), then
uniqueness excluding self (409), then apply. `null`/omitted fields stay
unchanged; omitting `color` does **not** re-randomize it. Rejected PATCH
changes nothing. `PATCH {}` is a no-op returning the current TagOut.

### `DELETE /api/tags/{id}` → 200 `{"ok": true}`; unknown id → 404
Deletes the tag; its `entity_tags` rows follow via `ON DELETE CASCADE`.
Entities and their other tags are untouched; a later `GET` is 404.

### `PUT /api/tags/entities/{entity_type}/{entity_id}` — body `EntityTagsIn` → 200
Replace the entity's tag set (same semantics as PATCH `tag_ids`, §7).
Checks in order: `entity_type` not one of the five → **400**; entity unknown
→ 404; any tag id unknown → 404 with no change. Response:

```json
{"entity_type": "agent", "entity_id": "<uuid>",
 "tags": [{"id": "...", "name": "...", "color": "#..."}]}
```

This is the generic write path; the per-entity PATCH endpoints in §8 do the
same thing as part of a normal save. Frontend uses PATCH `tag_ids` on edit
surfaces and may use this endpoint anywhere else.

### Entity endpoints (all five types)
For each type, add `tag_ids: list[str] | None = Query(default=None)` to the
**list** endpoint only. Absent → unfiltered. Present → validate every id
(unknown → 404), then `apply_tag_filter` (OR across ids) ANDed with the
existing filters (`project_id`/`strict`, `agent_id`, `origin`, `limit`, …);
ordering — including the flow-session grouping in `GET /api/sessions` — is
preserved by filtering the base statement before grouping/limiting. Single
GETs, POSTs and PATCHes follow §7: POST accepts initial `tag_ids` (unknown
id → 404, no entity created), PATCH replaces on a list / leaves unchanged
on `null`/omitted, and every response embeds `tags` (§5).

Deleting an entity (agent permanent delete, flow, chain, session,
provider chat, including the bulk-delete paths) calls `delete_entity_tags`
for that entity in the same transaction — only its own assignments go; tags
and other entities' assignments are untouched. Archiving an agent
(`DELETE /api/agents/{id}` without `permanent`) is **not** deletion and keeps
its assignments.

## 9. Error codes

| Code | Trigger |
|---|---|
| 400 | `PUT /api/tags/entities/...` with an `entity_type` outside the five. (Semantic error, not a schema failure. Bad name/color are **not** 400 — see 422.) |
| 404 | Unknown tag id (GET/PATCH/DELETE `/api/tags/{id}`, any `tag_ids` entry, filter id), unknown entity id (PATCH/POST/PUT on any of the five types), unknown `entity_type` target entity. |
| 409 | Tag name collides case-insensitively with a different tag (create or rename). |
| 422 | Invalid payload: missing/empty/whitespace-only/over-long name, invalid color (§3), `tag_ids` not a list of strings, missing `tag_ids` on PUT, malformed JSON — via pydantic or explicit service validation. |

Precedence, frozen: tag create — 422 before 409. Tag PATCH — 404, then 422,
then 409. Entity PUT — 400, then entity 404, then tag 404. Entity
create/PATCH — entity 404 (PATCH) or the endpoint's existing FK checks
(create), then tag 404, before any mutation.

## 10. Frontend

### `backend/app/static/js/tags.js` (new, shared)
```js
export async function loadTags(force = false)   // GET /api/tags, cached
export function tagChip(tag)                    // HTML string: colored chip
export function createTagPicker(root, { initial = [], onChange } = {})
    // -> { getSelectedIds(), setSelected(ids), destroy() }
```
Chips render with the tag's `color` as background (white bold text). The
picker shows selected chips plus a text input; Enter/comma/blur commits the
input: if a loaded tag matches the trimmed input case-insensitively, select
it; otherwise `POST /api/tags` with `{name}` and select the returned tag
immediately, without reload (on 409, reload the list and select the
case-insensitive match). The × on a chip deselects. `onChange(ids)` fires on
every change; the picker itself never saves — parents send `tag_ids` on save.
`api.put` already exists in `api.js` for the PUT endpoint.

### Edit surfaces
Agents (`views/agents.js` `openAgentForm`), flow editor (`views/flows.js`),
plans (`views/planned.js`), sessions and provider chats (`views/chat.js`):
mount the picker initialized from the entity's `tags`, and include
`tag_ids` (the picker's current id array, `[]` allowed) in the existing
PATCH/POST payload.

### `backend/app/static/js/views/definitions.js` (new) — route `#/definitions`
`export async function definitionsView(_args, ctx)`. Lists all tags from
`GET /api/tags` with color chip, name and the five `usage_by_type` counts;
supports create (name + optional color), edit (name/color via PATCH), and
delete (DELETE, with confirmation). Register in `main.js`: import, add
`definitions: definitionsView` to `routes`, add `'definitions'` to
`NO_CTX_VIEWS`; add a "Definitions" nav link in `templates/index.html`
(System group).

### List views
Agents, flows, planned, and the sessions/chats tabs of `chat.js`: render
colored chips next to each row from `item.tags`, and a tag filter control
built from `GET /api/tags` that refetches the list with one repeated
`tag_ids` query parameter per selected id (OR logic). Clearing the selection
sends no `tag_ids` parameter and restores the unfiltered list.

## 11. Compatibility

With no tags used, existing behaviour is unchanged except the additive
`"tags": []` key on entity responses: all other fields, status codes,
orderings and filters behave as before, and pre-existing entities show
`tags: []`. Tag data never appears in `DefinitionVersion` payloads (§7).
