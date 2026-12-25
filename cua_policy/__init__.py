"""cua_policy: deterministic computer-use target selection as a small library.

Pure Python, no screen access. Give it an instruction and a tree of nodes; it
returns the chosen node (id / rect / role / label + reason) or a refusal.
"""

from .adapters import (AX_ROLES, UIA_ROLES, MacAXAdapter, WindowsUiaAdapter,
                       adapt, node_to_ax, node_to_uia, normalise_ax_role,
                       normalise_uia_role)
from .nodes import Rect, Tree, TreeNode, visible_nodes
from .policy import (Decision, ModelChoice, Policy, choose, explain)
from ._pruner import Query, parse

__all__ = [
    "Rect", "Tree", "TreeNode", "visible_nodes",
    "Decision", "ModelChoice", "Policy", "choose", "explain",
    "MacAXAdapter", "WindowsUiaAdapter", "adapt",
    "normalise_ax_role", "normalise_uia_role", "node_to_ax", "node_to_uia",
    "AX_ROLES", "UIA_ROLES", "Query", "parse",
]
