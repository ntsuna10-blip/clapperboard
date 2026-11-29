"""Release source-tree document patches.

The public source tree already contains the published editorial fixes (no
private work titles or character names in release documents). The internal
patch input that quotes the private values is not published; this module keeps
the contract as an empty list. See tools/release/README.md.
"""
from __future__ import annotations

SOURCE_TREE_REPLACEMENTS: list[dict] = []
PACKAGE_REPLACEMENTS: list[dict] = []
