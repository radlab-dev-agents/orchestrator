# Acceptance criteria: colored tags

Status: **greenfield** — no tag code exists yet. `backend/app/api/routes/tags.py`,
`backend/app/services/tags.py`, `backend/app/static/js/tags.js` and
`backend/app/static/js/views/definitions.js` do not exist; the models in
`backend/app/models.py` (`Agent`, `Flow`, `FlowChain`, `ChatSession`,
`ProviderChat`) have no tag fields. These criteria define the behaviour to
build and to test against, grounded in the current routes/schemas:

- Agents: `GET/POST /api/agents`, `GET/PATCH /api/agents/{agent_id}` (`AgentIn`).
- Flows: `GET/POST /api/flows`, `GET/PATCH /api/flows/{flow_id}` (`FlowIn`).
- Plans: `GET/POST /api/flow-chains`, `GET/PATCH /api/flow-chains/{chain_id}`
  (`FlowChainPatchIn`).
- Sessions: `GET/POST /api/sessions`, `GET/PATCH /api/sessions/{session_id}`
  (`SessionPatchIn`).
- Chats: `GET/POST /api/provider-chats`, `GET/PATCH /api/provider-chats/{chat_id}`
  (`ProviderChatPatchIn`).
- Conventions followed: unknown ids → `404`; duplicate names → `409` (as in
  `envs.py`); validation failures → `422`; successful `POST`/`PATCH`/`DELETE`
  return `200` (no handler in this codebase sets a create status code).

Assignment is always through the entity's existing `PATCH` endpoint with a
`tag_ids` field (`list[str] | None`, default `None`). Where `PATCH` is a
full-body replace (agents, flows), `tag_ids` is an additive optional field
following the same rule. `tag_ids` is **not** a column on the entity models:
it is resolved into assignments server-side and must never be `setattr`-ed
onto the row (the sessions/provider-chats `PATCH` handlers in particular
must special-case it before their generic field loops).

Numbering is continuous. Criteria are grouped per entity type, then
cross-cutting rules. Every criterion is testable by an HTTP request (API
criteria) or a scripted/manual UI check (UI criteria).

## 1. Global tag CRUD

1. `POST /api/tags` with `{"name": "Urgent"}` creates a tag and returns `200`
   with `{"id", "name": "Urgent", "color", "usage"}`; the `id` is a new
   non-empty string. `GET /api/tags/{id}` returns the same shape.
2. Tag `name` is trimmed before storage; a missing, empty, or whitespace-only
   name is rejected with `422` and no tag is created.
3. Tag names are unique **case-insensitively** across all tags: creating
   `"urgent"` or `" URGENT "` when `"Urgent"` exists returns `409` and creates
   nothing; renaming a tag (criterion 8) to a name taken by a *different* tag
   in any casing returns `409`. Renaming a tag to its own name in a different
   casing succeeds and updates the stored casing.
4. `color` is stored as `#RRGGBB` (exactly `#` plus six hex digits, either
   case). An explicitly supplied valid color is stored and returned verbatim.
5. When `color` is omitted or `null` on create, the server picks a color
   **randomly from a fixed server-side palette** (a constant list of at least
   eight distinct valid `#RRGGBB` values) — the client never supplies the
   default. Every auto-assigned color is a member of that palette.
6. An explicitly supplied invalid `color` — `"#fff"`, `"#12345"`,
   `"#1234567"`, `"#GGGGGG"`, `"red"`, `"123456"`, or `""` — is rejected with
   `422` on both create and update, and no tag is created/changed.
7. `GET /api/tags` returns `200` with every tag as
   `{"id", "name", "color", "usage"}`, sorted by name case-insensitively.
   `GET /api/tags/{unknown_id}` returns `404`.
8. `PATCH /api/tags/{id}` renames and/or recolors a tag: fields omitted or
   `null` are left unchanged (in particular, omitting `color` does **not**
   re-randomize it). It returns `200` with the updated tag; unknown id →
   `404`; invalid color or blank name → `422`; name collision → `409`
   (criteria 3, 6). A rejected `PATCH` changes nothing.
9. `DELETE /api/tags/{id}` returns `200`, removes the tag, and removes **only
   its assignments**: every entity keeps its other tags, no entity is deleted
   or otherwise modified, and the tag's usage counts (criterion 12) drop to
   zero. A subsequent `GET /api/tags/{id}` returns `404`; deleting an unknown
   id returns `404`.
10. `POST /api/tags` accepts an optional explicit `color` together with
    `name`; the created tag carries that color (criterion 4) rather than a
    palette color.
11. Tags are global: they are not scoped by project. A tag created once is
    visible in `GET /api/tags` and assignable to any entity regardless of the
    entity's project (including global/project-less entities).
12. Every tag representation (`GET /api/tags`, `GET /api/tags/{id}`, create
    and update responses) includes `usage` — an object with **all five** keys
    `agent`, `flow`, `plan`, `session`, `chat`, each the number of distinct
    entities of that type currently assigned the tag, zero-filled when none.
    Counts are computed live: they change immediately after any assignment,
    clear, entity deletion, or tag deletion, with no stale caching.

## 2. Agent (`Agent`, `/api/agents`)

13. `PATCH /api/agents/{id}` with `tag_ids` set to a list replaces the agent's
    tags with exactly that set (duplicates in the list assigned once);
    `tag_ids: []` clears all tags; `tag_ids: null` or an omitted `tag_ids`
    leaves the current tags unchanged — including on a `PATCH` that changes
    other fields only. The response embeds the resulting `tags`.
14. `PATCH /api/agents/{unknown_id}` returns `404`. A `PATCH` whose `tag_ids`
    contains any unknown tag id returns `404` and applies **no** changes —
    neither tag assignments nor any other field in the same request.
15. `GET /api/agents` (list) and `GET /api/agents/{id}` (detail) embed
    `tags` on every item: a list of `{"id", "name", "color"}` objects sorted
    by name case-insensitively; an untagged agent has `tags: []` (never
    omitted or `null`).
16. `POST /api/agents` accepts optional `tag_ids` (`null`/omitted = no tags,
    a list = initial assignment); an unknown tag id returns `404` and creates
    no agent. The create response embeds `tags`.
17. `GET /api/agents` accepts a repeatable `tag_ids` query parameter
    (`?tag_ids=a&tag_ids=b`): an agent is returned if it has **any** of the
    listed tags (OR logic). An unknown tag id in the filter returns `404`.
    With no `tag_ids` parameter the list is unfiltered. Filtering composes
    with the existing `project_id`/`strict` parameters and preserves the
    existing ordering and shape.
18. Deleting an agent removes only its tag assignments: the tags themselves
    and their assignments on other entities (of any type) are unaffected.

## 3. Flow (`Flow`, `/api/flows`)

19. `PATCH /api/flows/{id}` with `tag_ids` set to a list replaces the flow's
    tags with exactly that set (duplicates in the list assigned once);
    `tag_ids: []` clears all tags; `tag_ids: null` or an omitted `tag_ids`
    leaves the current tags unchanged. The response embeds the resulting
    `tags`.
20. `PATCH /api/flows/{unknown_id}` returns `404`. A `PATCH` whose `tag_ids`
    contains any unknown tag id returns `404` and applies **no** changes —
    neither tag assignments nor any other field in the same request.
21. `GET /api/flows` (list) and `GET /api/flows/{id}` (detail) embed `tags`
    on every item: a list of `{"id", "name", "color"}` objects sorted by name
    case-insensitively; an untagged flow has `tags: []` (never omitted or
    `null`).
22. `POST /api/flows` accepts optional `tag_ids` (`null`/omitted = no tags,
    a list = initial assignment); an unknown tag id returns `404` and creates
    no flow. The create response embeds `tags`.
23. `GET /api/flows` accepts a repeatable `tag_ids` query parameter
    (`?tag_ids=a&tag_ids=b`): a flow is returned if it has **any** of the
    listed tags (OR logic). An unknown tag id in the filter returns `404`.
    With no `tag_ids` parameter the list is unfiltered. Filtering composes
    with the existing `project_id`/`strict` parameters and preserves the
    existing ordering and shape.
24. Deleting a flow removes only its tag assignments: the tags themselves and
    their assignments on other entities (of any type) are unaffected.

## 4. Plan (`FlowChain`, `/api/flow-chains`)

25. `PATCH /api/flow-chains/{id}` with `tag_ids` set to a list replaces the
    plan's tags with exactly that set (duplicates in the list assigned once);
    `tag_ids: []` clears all tags; `tag_ids: null` or an omitted `tag_ids`
    leaves the current tags unchanged. The response embeds the resulting
    `tags`.
26. `PATCH /api/flow-chains/{unknown_id}` returns `404`. A `PATCH` whose
    `tag_ids` contains any unknown tag id returns `404` and applies **no**
    changes — neither tag assignments nor any other field in the same request.
27. `GET /api/flow-chains` (list) and `GET /api/flow-chains/{id}` (detail)
    embed `tags` on every item: a list of `{"id", "name", "color"}` objects
    sorted by name case-insensitively; an untagged plan has `tags: []` (never
    omitted or `null`).
28. `POST /api/flow-chains` accepts optional `tag_ids` (`null`/omitted = no
    tags, a list = initial assignment); an unknown tag id returns `404` and
    creates no plan. The create response embeds `tags`.
29. `GET /api/flow-chains` accepts a repeatable `tag_ids` query parameter
    (`?tag_ids=a&tag_ids=b`): a plan is returned if it has **any** of the
    listed tags (OR logic). An unknown tag id in the filter returns `404`.
    With no `tag_ids` parameter the list is unfiltered. Filtering composes
    with the existing `project_id` parameter and preserves the existing
    ordering and shape.
30. Deleting a plan removes only its tag assignments: the tags themselves and
    their assignments on other entities (of any type) are unaffected.

## 5. Session (`ChatSession`, `/api/sessions`)

31. `PATCH /api/sessions/{id}` with `tag_ids` set to a list replaces the
    session's tags with exactly that set (duplicates in the list assigned
    once); `tag_ids: []` clears all tags; `tag_ids: null` or an omitted
    `tag_ids` leaves the current tags unchanged. The response embeds the
    resulting `tags`.
32. `PATCH /api/sessions/{unknown_id}` returns `404`. A `PATCH` whose
    `tag_ids` contains any unknown tag id returns `404` and applies **no**
    changes — neither tag assignments nor any other field in the same request.
33. `GET /api/sessions` (list) embeds `tags` on every item, and
    `GET /api/sessions/{id}` embeds them inside the nested `session` object:
    a list of `{"id", "name", "color"}` objects sorted by name
    case-insensitively; an untagged session has `tags: []` (never omitted or
    `null`).
34. `POST /api/sessions` accepts optional `tag_ids` (`null`/omitted = no
    tags, a list = initial assignment); an unknown tag id returns `404` and
    creates no session. The create response embeds `tags`.
35. `GET /api/sessions` accepts a repeatable `tag_ids` query parameter
    (`?tag_ids=a&tag_ids=b`): a session is returned if it has **any** of the
    listed tags (OR logic). An unknown tag id in the filter returns `404`.
    With no `tag_ids` parameter the list is unfiltered. Filtering composes
    with the existing `agent_id`, `origin`, `project_id`, and `limit`
    parameters and preserves the existing ordering, including the flow-session
    grouping.
36. Deleting a session removes only its tag assignments: the tags themselves
    and their assignments on other entities (of any type) are unaffected.

## 6. Chat (`ProviderChat`, `/api/provider-chats`)

37. `PATCH /api/provider-chats/{id}` with `tag_ids` set to a list replaces
    the chat's tags with exactly that set (duplicates in the list assigned
    once); `tag_ids: []` clears all tags; `tag_ids: null` or an omitted
    `tag_ids` leaves the current tags unchanged. The response embeds the
    resulting `tags`.
38. `PATCH /api/provider-chats/{unknown_id}` returns `404`. A `PATCH` whose
    `tag_ids` contains any unknown tag id returns `404` and applies **no**
    changes — neither tag assignments nor any other field in the same request.
39. `GET /api/provider-chats` (list) embeds `tags` on every item, and
    `GET /api/provider-chats/{id}` embeds them inside the nested `chat`
    object: a list of `{"id", "name", "color"}` objects sorted by name
    case-insensitively; an untagged chat has `tags: []` (never omitted or
    `null`).
40. `POST /api/provider-chats` accepts optional `tag_ids` (`null`/omitted =
    no tags, a list = initial assignment); an unknown tag id returns `404`
    and creates no chat. The create response embeds `tags`.
41. `GET /api/provider-chats` accepts a repeatable `tag_ids` query parameter
    (`?tag_ids=a&tag_ids=b`): a chat is returned if it has **any** of the
    listed tags (OR logic). An unknown tag id in the filter returns `404`.
    With no `tag_ids` parameter the list is unfiltered. Filtering composes
    with the existing `project_id` and `limit` parameters and preserves the
    existing ordering and shape.
42. Deleting a chat removes only its tag assignments: the tags themselves and
    their assignments on other entities (of any type) are unaffected.

## 7. Cross-cutting rules

43. The embedded `tags` shape is identical on all five entity types: an array
    of objects with exactly the keys `id`, `name`, and `color`, sorted by
    name case-insensitively. A single tag may be assigned to an agent, a flow,
    a plan, a session, and a chat at the same time; assigning, replacing, or
    clearing tags on one entity never affects the assignments of any other
    entity.
44. Existing behaviour is unchanged when no tags are used: every pre-existing
    request and response works as before except for the additive `tags: []`
    field; all other fields, status codes, orderings, and filters behave
    exactly as they did before tags existed, and entities created before this
    feature show `tags: []`.
45. Tagging does not leak into definition history: a `PATCH` that only
    changes `tag_ids` creates no new `DefinitionVersion` for agents/flows,
    and tag data never appears in version payloads.
46. **Tag picker** (`backend/app/static/js/tags.js`, shared by all five
    entity edit surfaces — agent form, flow editor, plan editor, session
    header/settings, chat header): the picker lists existing tags as
    **colored chips** rendered with each tag's `color`; typing a new name and
    confirming creates the tag on the fly via `POST /api/tags` and selects it
    immediately, without a reload; typing a name that already exists
    (case-insensitively) selects the existing tag instead of erroring;
    deselecting a chip removes it; saving persists the selection via the
    entity's `PATCH` `tag_ids` (criterion 13/19/25/31/37 semantics).
47. **Definitions view under System**
    (`backend/app/static/js/views/definitions.js`, route `#/definitions`,
    registered in `main.js` alongside the other system-level views
    `settings`, `stats`, `howto` and added to `NO_CTX_VIEWS`): reachable
    from the System section of the navigation. It lists all tags with their
    color chip, name, and per-entity-type usage counts (criterion 12), and
    supports creating a tag (name, optional color), editing a tag's name and
    color, and deleting a tag (deletion removes only assignments, criterion
    9).
48. **List views show and filter by tags**: each of the five list views
    renders the entities' tag chips (colored, from the embedded `tags`)
    next to each row, and offers a tag filter control that sends the
    selected tag ids as the repeatable `tag_ids` query parameter — i.e. OR
    logic (criteria 17/23/29/35/41). Clearing the filter restores the
    unfiltered list.

## Out of scope

- **FlowRun** — no `tag_ids`, no embedded `tags`, no tag filtering on
  `/api/flow-runs`.
- **PlanRun** — no `tag_ids`, no embedded `tags`, no tag filtering on
  `/api/plan-runs` (nor on `/api/planned-runs`).

No other entity type is covered by these criteria; tagging only the five
entity types above is the complete scope of this feature.
