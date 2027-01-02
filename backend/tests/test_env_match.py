"""Env sets that go with an agent by their names: Python and JavaScript say the same."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.flows.validate import lint_graph
from app.services import env_match

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

CASES = [
    # set name, engine, agent name, attached
    ("Claude envs", "claude", "Backend dev", True),
    ("claude", "claude", "", True),
    ("CLAUDE_CODE_KEYS", "claude", "x", True),
    ("ClaudeKeys", "claude", "x", True),
    ("Codex envs", "claude", "Backend dev", False),
    ("Codex envs", "codex", "Backend dev", True),
    ("Copilot env", "copilot", "", True),
    ("Opencode", "opencode", "", True),
    ("Open Code", "opencode", "", True),
    ("open-code keys", "opencode", "", True),
    ("Claude + Codex", "codex", "", True),
    ("Backend dev keys", "claude", "Backend dev", True),
    ("backend-dev", "codex", "Backend dev", True),
    ("Backend keys", "claude", "Backend dev", False),
    ("Prebackend dev", "claude", "Backend dev", False),
    ("UI keys", "claude", "UI", False),                         # too short to tell
    ("Claude reviewer", "codex", "Reviewer", False),            # for another engine
    ("Claude reviewer", "custom", "Reviewer", True),
    ("demo", "demo", "Helper", False),
    ("Klucze żółw", "claude", "Żółw", True),
    ("", "claude", "Backend", False),
    ("Shared", "claude", "", False),
]


@pytest.mark.parametrize("name,engine,agent,expected", CASES)
def test_belongs(name, engine, agent, expected):
    assert env_match.belongs(name, engine, agent) is expected


def test_find_takes_an_id_or_a_name():
    sets = [SimpleNamespace(id="1", name="Claude envs"), SimpleNamespace(id="2", name="1")]
    assert env_match.find(sets, "1") == "1"
    assert env_match.find(sets, " claude ENVS") == "1"
    assert env_match.find(sets, "nope") is None


def _node(script: str, payload):
    if shutil.which("node") is None:
        pytest.skip("node not available")
    done = subprocess.run(["node", "--input-type=module", "-e", script], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


READ = "import { readFileSync } from 'node:fs'; const input = JSON.parse(readFileSync(0, 'utf8'));"


def test_the_browser_says_the_same():
    got = _node(f"{READ} import {{ envBelongs }} from '{(JS / 'env-match.js').as_uri()}';"
                "console.log(JSON.stringify(input.map(([s, e, a]) => envBelongs(s, e, a))));", CASES)
    assert got == [case[3] for case in CASES]


def test_ticks_follow_the_engine_until_touched():
    script = f"""import {{ followEnvs }} from '{(JS / 'env-match.js').as_uri()}';
    const sets = [{{id:'c',name:'Claude envs'}},{{id:'x',name:'Codex envs'}},{{id:'s',name:'Shared'}}];
    const make = (on) => sets.map((s) => ({{value:s.id, checked:on.includes(s.id),
      addEventListener(_, fn) {{ this.fn = fn; }}, click() {{ this.checked = !this.checked; this.fn(); }} }}));
    const on = (boxes) => boxes.filter((b) => b.checked).map((b) => b.value).join('');
    const out = [];
    let agent = {{engine:'claude', name:''}};
    let boxes = make([]); let follow = followEnvs(boxes, sets, () => agent);
    out.push(on(boxes)); agent.engine = 'codex'; follow(); out.push(on(boxes));
    boxes[1].click(); agent.engine = 'claude'; follow(); agent.engine = 'codex'; follow(); out.push(on(boxes));
    agent = {{engine:'claude', name:''}};
    boxes = make(['s']); follow = followEnvs(boxes, sets, () => agent, {{fresh:false}});
    out.push(on(boxes)); agent.engine = 'codex'; follow(); out.push(on(boxes));
    console.log(JSON.stringify(out));"""
    assert _node(script, None) == ["c", "x", "", "s", "xs"]


def test_card_settings_and_effort():
    script = f"""{READ} import {{ agentSettings, stepEffort }} from '{(JS / 'views' / 'draft-settings.js').as_uri()}';
    const [sets, def] = input;
    const draft = {{definitions: {{agents: [def, {{key:'old', name:'Old', engine:'claude'}}]}}}};
    const agents = [{{id:'1', name:'Old', effort:'low'}}];
    const ask = (node, general) => stepEffort(node, {{draft, general, settingsOf: (d) => agentSettings(d, sets),
      agentById: (id) => agents.find((a) => a.id === id), agentByName: (n) => agents.find((a) => a.name === n)}});
    console.log(JSON.stringify([agentSettings(def, sets), agentSettings(def, sets, {{env: [], effort: ''}}),
      ask({{agent_key:'n'}}, 'high'), ask({{agent_key:'n', effort:'low'}}, 'high'), ask({{agent_key:'old'}}, ''),
      ask({{agent_id:'1'}}, 'high'), ask({{agent_id:'1'}}, ''), ask({{kind:'script'}}, 'high')]));"""
    sets = [{"id": "c", "name": "Claude envs"}, {"id": "s", "name": "Shared"}, {"id": "x", "name": "Codex"}]
    got = _node(script, [sets, {"key": "n", "name": "New", "engine": "claude", "effort": "max",
                                "env_set_ids": ["shared", "gone"]}])
    assert got == [{"env": ["c", "s"], "effort": "max"}, {"env": [], "effort": ""},
                   "max", "low", "low", "high", "low", ""]


def test_a_level_nobody_knows_is_named_on_both_sides():
    draft = {"nodes": [{"key": "a", "agent_key": "n", "prompt": "x", "effort": "huge"},
                       {"key": "b", "agent_key": "n", "prompt": "x", "effort": "High"}],
             "edges": [{"from": "a", "to": "b", "condition": "on_success"}],
             "definitions": {"agents": [{"key": "n", "name": "N", "engine": "claude", "effort": "turbo"}]}}
    script = f"""{READ} import {{ validateDraft }} from '{(JS / 'views' / 'draft-validate.js').as_uri()}';
    console.log(JSON.stringify(validateDraft(input).warnings));"""
    ours = [w for w in lint_graph(draft) if "unknown effort" in w]
    assert len(ours) == 2
    assert [w for w in _node(script, draft) if "unknown effort" in w] == ours
