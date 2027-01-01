"""Ready-made flows: the ones of the app, a file, or a link — looked at before added.

A shared flow is one JSON object that carries nothing of its author's app: agents become
`roles` the receiver fills with their own, commands of the library travel as text,
sub-flows are nested under `flows`, and files, [[KEY]] values and shared maps stay home.

    {"format": "syqenza.flow", "version": 1, "name", "description",
     "roles":     [{"key", "name", "about"}],            node: "role", "rival_roles"
     "questions": [{"key", "label", "value"}],           text: "<<key>>"
     "commands":  [{"key", "name", "command", "timeout_s"}],   node: "command_key"
     "flows":     [{"key", "name", "description", "nodes", "edges", "groups"}],  "flow_key"
     "nodes", "edges", "groups"}
"""
from __future__ import annotations

import asyncio
import copy
import ipaddress
import json
import re
import socket
import urllib.request
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit

import sqlalchemy as sa

from ..config import settings
from ..flows.order import step_agents
from ..flows.validate import validate_graph_structure
from ..gallery import FORMAT, VERSION
from ..models import Agent, CommandDef, Flow

MAX_BYTES = 1_000_000
MAX_NODES = 200
MAX_NESTED = 20
TIMEOUT_S = 15
# Where a step may differ between installations; nothing else of a node is carried over.
NODE_FIELDS = ("key", "kind", "label", "prompt", "command", "message", "note", "join",
               "output_schema", "timeout_s", "position", "inputs", "items", "max_parallel", "max_items",
               "cases", "max_iterations", "isolate", "draft", "until", "until_tries", "effort",
               "role", "rival_roles", "command_key", "flow_key")
# Commands worth a second look. A hint for the reader, never a promise that the rest is safe.
RISKY = (
    (r"\b(curl|wget)\b.*\|\s*(sudo\s+)?\w*sh\b", "downloads a script and runs it"),
    (r"\bsudo\b", "asks for administrator rights"),
    (r"\brm\s+(-\w*\s+)*-\w*[rf]", "deletes files"),
    (r"\b(git\s+push|npm\s+publish|twine\s+upload|docker\s+push|gh\s+(pr|release)\s+create)\b",
     "sends something out"),
    (r"\b(curl|wget|nc|ssh|scp|rsync)\b", "talks to another computer"),
    (r"(~|\$HOME)/\.|\.env\b|id_rsa|\.ssh", "reads settings or keys of your account"),
    (r"\b(base64\s+(-d|--decode)|eval)\b", "runs text it puts together"),
    (r"\b(mkfs|dd\s+if=|shutdown|reboot|crontab|systemctl)\b", "changes the system"),
)


class GalleryError(ValueError):
    """What is wrong with the file or the link, for the user."""


# --------------------------------------------------------------------------- #
#  Reading
# --------------------------------------------------------------------------- #
def _records(document: dict, name: str, limit: int) -> list[dict]:
    items = document.get(name) or []
    if not isinstance(items, list) or len(items) > limit \
            or not all(isinstance(i, dict) and isinstance(i.get("key"), str) and i["key"]
                       for i in items):
        raise GalleryError(f"the file has a broken list of {name}")
    if len({i["key"] for i in items}) != len(items):
        raise GalleryError(f"the file names the same thing twice in {name}")
    return items


def _text(value, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _graph(raw: dict) -> dict:
    nodes = raw.get("nodes")
    if not isinstance(nodes, list) or not nodes or not all(isinstance(n, dict) for n in nodes):
        raise GalleryError("the file has no steps")
    edges = [e for e in raw.get("edges") or [] if isinstance(e, dict)]
    groups = [g for g in raw.get("groups") or [] if isinstance(g, dict)]
    clean = [{k: copy.deepcopy(n[k]) for k in NODE_FIELDS if n.get(k) is not None} for n in nodes]
    for node in clean:
        node.setdefault("kind", "agent")
        for field in ("prompt", "command", "until", "message", "note", "label"):
            if field in node and not isinstance(node[field], str):
                raise GalleryError(f"step '{node.get('key')}': {field} is not a text")
        if not isinstance(node.get("rival_roles", []), list):
            raise GalleryError(f"step '{node.get('key')}': rival_roles is not a list")
    return {"nodes": clean, "edges": edges, "groups": groups}


def read(document) -> dict:
    """A document as it will be shown and added; GalleryError when it is not a flow."""
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        if isinstance(document, dict) and str(document.get("format", "")).endswith(".transfer"):
            raise GalleryError("this is a backup of a whole app — use Settings → Backup")
        raise GalleryError("this is not a flow shared from Syqenza")
    if document.get("version") != VERSION:
        raise GalleryError("this flow was made with a newer version of the app")
    roles = [{"key": r["key"], "name": _text(r.get("name"), 120) or r["key"],
              "about": _text(r.get("about"), 500)} for r in _records(document, "roles", 50)]
    questions = [{"key": q["key"], "label": _text(q.get("label"), 200) or q["key"],
                  "value": _text(q.get("value"), 2000)}
                 for q in _records(document, "questions", 20)]
    commands = [{"key": c["key"], "name": _text(c.get("name"), 120) or c["key"],
                 "command": _text(c.get("command"), 100_000),
                 "timeout_s": c["timeout_s"] if isinstance(c.get("timeout_s"), int)
                 and 1 <= c["timeout_s"] <= 86400 else 900}
                for c in _records(document, "commands", 100)]
    flows = [{"key": f["key"], "name": _text(f.get("name"), 200) or f["key"],
              "description": _text(f.get("description"), 5000), **_graph(f)}
             for f in _records(document, "flows", MAX_NESTED)]
    out = {"format": FORMAT, "version": VERSION,
           "name": _text(document.get("name"), 200) or "Flow",
           "description": _text(document.get("description"), 5000),
           "needs": _text(document.get("needs"), 500), "roles": roles, "questions": questions,
           "commands": commands, "flows": flows, **_graph(document)}
    _check(out)
    return out


def _check(doc: dict) -> None:
    known = {name: {i["key"] for i in doc[name]} for name in ("roles", "commands", "flows")}
    graphs = [doc, *doc["flows"]]
    if sum(len(g["nodes"]) for g in graphs) > MAX_NODES:
        raise GalleryError(f"the flow has more than {MAX_NODES} steps")
    for index, graph in enumerate(graphs):
        for node in graph["nodes"]:
            wanted = [("roles", node.get("role")), ("commands", node.get("command_key")),
                      ("flows", node.get("flow_key")),
                      *(("roles", r) for r in node.get("rival_roles") or [])]
            for group, key in wanted:
                if key is not None and (not isinstance(key, str) or key not in known[group]):
                    raise GalleryError(f"step '{node.get('key')}' points at something the file "
                                       f"does not have ({key})")
        # The rules of the editor, with something in place of what is chosen on adding.
        sample = [_filled(n, dict.fromkeys(known["roles"], "x"), dict.fromkeys(known["commands"], "x"),
                          dict.fromkeys(known["flows"], "x"), {}) for n in graph["nodes"]]
        problems = validate_graph_structure({"nodes": sample, "edges": graph["edges"]})
        if problems:
            raise GalleryError(f"{'' if not index else graph['name'] + ': '}{problems[0]}")
    _order(doc["flows"])


def _order(flows: list[dict]) -> list[dict]:
    """Nested flows, those that others run first; a circle is an error."""
    by_key, done, path = {f["key"]: f for f in flows}, [], []

    def visit(key: str) -> None:
        if key in path:
            raise GalleryError("the flows in the file run each other in a circle")
        if any(f["key"] == key for f in done):
            return
        path.append(key)
        for node in by_key[key]["nodes"]:
            if node.get("flow_key"):
                visit(node["flow_key"])
        path.pop()
        done.append(by_key[key])

    for flow in flows:
        visit(flow["key"])
    return done


def inspect(doc: dict) -> dict:
    """What a reader should see before adding: every command, who works, what goes out."""
    commands, effects = [], []
    library = {c["key"]: c for c in doc["commands"]}
    for graph in (doc, *doc["flows"]):
        where = "" if graph is doc else graph["name"]
        for node in graph["nodes"]:
            label = node.get("label") or node.get("key")
            for kind, text in (("runs", library[node["command_key"]]["command"]
                                if node.get("command_key") else
                                node.get("command") if node["kind"] == "script" else ""),
                               ("repeats until this passes",
                                node.get("until") if node["kind"] == "agent" else "")):
                if text:
                    commands.append({"step": label, "flow": where, "kind": kind, "command": text,
                                     "warnings": [why for pattern, why in RISKY
                                                  if re.search(pattern, text, re.I | re.S)]})
            if node["kind"] == "pull_request":
                effects.append(f"“{label}” pushes your code to the remote repository")
    return {"commands": commands, "effects": effects,
            "steps": [{"kind": n["kind"], "label": n.get("label") or n["key"]}
                      for n in doc["nodes"] if n["kind"] != "note"]}


# --------------------------------------------------------------------------- #
#  A link
# --------------------------------------------------------------------------- #
class NearLink(GalleryError):
    """The link leads to another computer of the own network: the user has to agree."""

    def __init__(self, near: str) -> None:
        super().__init__(f"the link leads to a computer in your private network ({near})")
        self.near = near


def _place(address: str) -> str:
    """host:port of a link, as it is shown and agreed to."""
    parts = urlsplit(address)
    return f"{(parts.hostname or '').lower()}:{parts.port or (443 if parts.scheme == 'https' else 80)}"


def _resolve(address: str) -> list:
    parts = urlsplit(address)
    found = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
                               type=socket.SOCK_STREAM)
    return [ipaddress.ip_address(info[4][0].split("%")[0]) for info in found]


def _is_near(address: str) -> bool:
    """An address in the own network. `localhost`, and the addresses a cloud keeps its
    secrets at, are never it: a link there is not somebody sharing a flow."""
    try:
        parts = urlsplit(address)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            return False
        return all(not ip.is_global and not (ip.is_loopback or ip.is_link_local or ip.is_multicast
                                             or ip.is_unspecified or ip.is_reserved)
                   for ip in _resolve(address))
    except (OSError, ValueError):
        return False


def _allowed_schemes() -> tuple[str, ...]:
    """https only, unless the app itself sits on the network (SYQENZA_LAN=1),
    when a plain http link to a machine of that network is wanted too."""
    return ("https", "http") if settings.lan else ("https",)


def raw_address(address: str) -> str:
    """The file behind the page of a file on GitHub, a gist or GitLab."""
    parts = urlsplit(address.strip())
    if parts.scheme not in _allowed_schemes() or not parts.hostname \
            or parts.username or parts.password:
        raise GalleryError("give a link that starts with "
                           + ("https://" if not settings.lan else "http:// or https://"))
    host, path = parts.hostname.lower(), parts.path
    if host == "github.com" and (m := re.match(r"^/([^/]+/[^/]+)/(?:blob|raw)/(.+)$", path)):
        return f"https://raw.githubusercontent.com/{m[1]}/{m[2]}"
    if host == "gist.github.com" and "/raw" not in path:
        return f"https://gist.github.com{path.rstrip('/')}/raw"
    if host == "gitlab.com" and "/-/blob/" in path:
        return f"https://gitlab.com{path.replace('/-/blob/', '/-/raw/', 1)}"
    return parts._replace(fragment="").geturl()


def _public(address: str, near: str = "") -> None:
    """Refuse a link into this computer or its network: a page of a router or of another
    local service must not be read because somebody shared a link to it. In LAN mode
    (SYQENZA_LAN=1) the app itself is exposed on that network, so http links and
    addresses inside it are allowed — the user asked for this machine to be reachable.
    `near` is the one computer there the user agreed to."""
    if near and _place(address) == near and _is_near(address):
        return
    parts = urlsplit(address)
    if parts.scheme not in _allowed_schemes() or not parts.hostname:
        raise GalleryError("the link leads to an address without "
                           + ("https" if not settings.lan else "http or https"))
    try:
        found = _resolve(address)
    except OSError as exc:
        raise GalleryError(f"there is no such address: {parts.hostname}") from exc
    if not settings.lan and not all(ip.is_global for ip in found):
        raise GalleryError("the link leads to a private network, not to the internet")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    near = ""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _public(urljoin(req.full_url, newurl), self.near)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(address: str, near: str = "") -> bytes:
    _public(address, near)
    redirects = _CheckedRedirects()
    redirects.near = near
    # A proxy would look for a computer of this network somewhere else.
    opener = urllib.request.build_opener(redirects, *([urllib.request.ProxyHandler({})] if near else []))
    request = urllib.request.Request(address, headers={
        "User-Agent": "syqenza", "Accept": "application/json, text/plain, */*"})
    try:
        with opener.open(request, timeout=TIMEOUT_S) as response:
            data = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        raise GalleryError(f"the link answered with an error ({exc.code})") from exc
    except (URLError, OSError) as exc:
        raise GalleryError(f"could not read the link: {getattr(exc, 'reason', exc)}") from exc
    if len(data) > MAX_BYTES:
        raise GalleryError("the file is too large for a flow")
    return data


async def fetch(address: str, near: str = "") -> dict:
    """The flow behind a link. One into the own network raises `NearLink` until the user has
    agreed to that very computer (`near`)."""
    address = address.strip()
    if near and near == _place(address):
        data = await asyncio.to_thread(_download, urlsplit(address)._replace(fragment="").geturl(), near)
    else:
        try:
            data = await asyncio.to_thread(_download, raw_address(address))
        except GalleryError:
            if not settings.lan and await asyncio.to_thread(_is_near, address):
                raise NearLink(_place(address)) from None
            raise
    try:
        return read(json.loads(data))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise GalleryError("there is no flow under this link (link to the .json file itself)") from exc


# --------------------------------------------------------------------------- #
#  Adding
# --------------------------------------------------------------------------- #
def _answered(value, answers: dict[str, str]):
    if isinstance(value, str):
        return re.sub(r"<<(\w+)>>", lambda m: answers.get(m[1], m[0]), value)
    if isinstance(value, dict):
        return {k: _answered(v, answers) for k, v in value.items()}
    return [_answered(v, answers) for v in value] if isinstance(value, list) else value


def _filled(node: dict, agents: dict, commands: dict, flows: dict, answers: dict) -> dict:
    """A node of the file as a node of this app."""
    out = _answered({k: v for k, v in node.items()
                     if k not in ("role", "rival_roles", "command_key", "flow_key")}, answers)
    if node.get("role"):
        out["agent_id"] = agents[node["role"]]
    if node.get("rival_roles"):
        out["rivals"] = [agents[r] for r in node["rival_roles"]]
    if node.get("command_key"):
        out["command_id"] = commands[node["command_key"]]
    if node.get("flow_key"):
        out["flow_id"] = flows[node["flow_key"]]
    return out


async def add(db, doc: dict, *, name: str, project_id: str | None, agents: dict[str, str],
              answers: dict[str, str], insert) -> dict:
    """Make the flow (nested ones first). `insert(name, description, graph)` saves one."""
    for role in doc["roles"]:
        agent = await db.get(Agent, agents.get(role["key"]) or "")
        if agent is None:
            raise GalleryError(f"pick an agent for “{role['name']}”")
        if agent.project_id and agent.project_id != project_id:
            raise GalleryError(f"“{agent.name}” belongs to another project")
    answers = {q["key"]: (answers.get(q["key"]) or "").strip() or q["value"]
               for q in doc["questions"]}
    commands: dict[str, str] = {}
    for item in doc["commands"]:
        text = _answered(item["command"], answers)
        row = (await db.execute(sa.select(CommandDef).where(
            CommandDef.command == text, CommandDef.runner_id.is_(None),
            sa.or_(CommandDef.project_id.is_(None), CommandDef.project_id == project_id))
            .limit(1))).scalar()
        if row is None:
            row = CommandDef(name=item["name"], command=text, timeout_s=item["timeout_s"],
                             description=f"Came with the flow “{name}”.", project_id=project_id)
            db.add(row)
            await db.flush()
        commands[item["key"]] = row.id
    flows: dict[str, str] = {}

    def graph(raw: dict) -> dict:
        return {"nodes": [_filled(n, agents, commands, flows, answers) for n in raw["nodes"]],
                "edges": _answered(raw["edges"], answers), "groups": raw["groups"]}

    for nested in _order(doc["flows"]):
        flows[nested["key"]] = (await insert(nested["name"], nested["description"],
                                             graph(nested)))["id"]
    return await insert(name, doc["description"], graph(doc))


# --------------------------------------------------------------------------- #
#  Sharing
# --------------------------------------------------------------------------- #
async def share(db, flow: Flow) -> dict:
    """The flow as a file for somebody else (see the top of this module)."""
    roles: dict[str, dict] = {}
    commands: dict[str, dict] = {}
    flows: dict[str, dict] = {}

    async def role_of(agent_id: str) -> str:
        if agent_id not in roles:
            agent = await db.get(Agent, agent_id)
            roles[agent_id] = {"key": f"agent{len(roles) + 1}",
                               "name": agent.name if agent else "Agent",
                               "about": (agent.description or "")[:500] if agent else ""}
        return roles[agent_id]["key"]

    async def nodes_of(source: Flow) -> dict:
        out = []
        for node in (source.graph or {}).get("nodes") or []:
            item = {k: copy.deepcopy(node[k]) for k in NODE_FIELDS
                    if node.get(k) not in (None, "")}
            who = step_agents(node)
            if who:
                item["role"] = await role_of(who[0])
                if who[1:]:
                    item["rival_roles"] = [await role_of(a) for a in who[1:]]
            if node.get("command_id"):
                row = await db.get(CommandDef, node["command_id"])
                if row is None:
                    raise GalleryError(f"step '{node['key']}' uses a command that was deleted")
                known = commands.setdefault(row.id, {
                    "key": f"command{len(commands) + 1}", "name": row.name,
                    "command": row.command, "timeout_s": row.timeout_s})
                item["command_key"] = known["key"]
                item.pop("command", None)
            if node.get("flow_id") and node.get("kind") in ("subflow", "foreach"):
                item["flow_key"] = await nested(node)
            out.append(item)
        return {"nodes": out, "edges": copy.deepcopy((source.graph or {}).get("edges") or []),
                "groups": copy.deepcopy((source.graph or {}).get("groups") or [])}

    async def nested(node: dict) -> str:
        target = await db.get(Flow, node["flow_id"])
        if target is None:
            raise GalleryError(f"step '{node['key']}' runs a flow that was deleted")
        if target.id not in flows:
            flows[target.id] = {"key": f"flow{len(flows) + 1}"}      # known before its steps are read
            flows[target.id].update(name=target.name, description=target.description or "",
                                    **await nodes_of(target))
        return flows[target.id]["key"]

    graph = await nodes_of(flow)
    return read({"format": FORMAT, "version": VERSION, "name": flow.name,
                 "description": flow.description or "", "roles": list(roles.values()),
                 "commands": list(commands.values()), "flows": list(flows.values()), **graph})
