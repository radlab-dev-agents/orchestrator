"""Which setting decides whether an agent node gets its own worktree?

An explicit per-node setting (canvas: Inherit / Own worktree / Share) wins;
otherwise the run's `isolate_agents` decides. The run's own `isolate` flag
does not isolate nodes — it only creates the run's shared worktree.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.flows.engine import node_isolated


@pytest.mark.parametrize(("node", "ctx", "expected"), [
    ({"isolate": True}, {}, True),                    # node says isolate
    ({"isolate": True}, {"isolate_agents": False}, True),
    ({"isolate": False}, {"isolate_agents": True}, False),   # node overrides run
    ({"isolate": False}, {}, False),
    ({}, {"isolate_agents": True}, True),             # inherit the run's choice
    ({}, {"isolate_agents": False}, False),
    ({}, {}, False),
    ({}, {"isolate": True}, False),                   # run isolation alone is not enough
    ({"isolate": None}, {"isolate_agents": True}, True),
])
def test_node_isolated_resolution(node, ctx, expected):
    assert node_isolated(node, ctx) is expected
