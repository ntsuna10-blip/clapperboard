"""Release-mode patches that were applied to produce the public source tree.

The public source release is already the release-mode source: developer-machine
absolute paths are replaced with release-environment lookups and private
editorial identifiers are neutralised. The build-machine patch list that
produced it is not published because its old text quotes those private values.
This module records the contract as an empty patch list; a build that starts
from a pristine integrated tree cannot be reproduced from the public tree
alone (see tools/release/README.md).
"""
from __future__ import annotations

# (app-relative path, old, new, note) -- applied to a staged payload.
REPLACEMENTS: list[dict] = []

# Whole-file replacements: app-relative path -> overlay file.
FILE_REPLACEMENTS: dict[str, dict] = {}
