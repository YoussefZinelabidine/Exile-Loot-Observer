"""Passive tree: allocated nodes from GGG's skill tree export (``data.json``).

ASSUMED SHAPE (to confirm at the first real download): ``nodes`` is an object keyed by node id,
or a list of nodes with a ``skill`` id; each node has ``name``, ``stats`` (text lines) and
``isKeystone`` / ``isNotable``. The character's allocated ids are ``hashes`` of the character API
``get-passive-skills`` response.
"""

import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TreeNode:
    node_id: int
    name: str
    stats: tuple[str, ...]
    keystone: bool
    notable: bool


class TreeIndex:
    def __init__(self, data: dict[str, Any]):
        raw = data.get("nodes") or {}
        entries = raw.values() if isinstance(raw, dict) else raw
        self._nodes: dict[int, TreeNode] = {}
        for entry in entries:
            node_id = entry.get("skill")
            if node_id is None:
                continue
            self._nodes[int(node_id)] = TreeNode(
                int(node_id),
                entry.get("name", ""),
                tuple(entry.get("stats") or ()),
                bool(entry.get("isKeystone")),
                bool(entry.get("isNotable")),
            )

    @classmethod
    def from_json(cls, text: str) -> "TreeIndex":
        return cls(json.loads(text))

    def allocated(self, passive: dict[str, Any]) -> list[TreeNode]:
        """Known allocated nodes; ids the export does not know are skipped."""
        return [self._nodes[h] for h in passive.get("hashes") or [] if h in self._nodes]
