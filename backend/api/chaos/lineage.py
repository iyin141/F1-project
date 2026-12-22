"""Stable constructor identity across renames (data/team_lineage.yaml).

`constructor_id("Toro Rosso") == constructor_id("RB") == "racing_bulls"`. Unknown names are slugged, not dropped, so a
new or misspelt name still gets its own history and is logged once (fix the YAML, bump its version).
"""
import functools
import logging
import re
from pathlib import Path

import yaml

DATA = Path(__file__).parent / "data"
logger = logging.getLogger(__name__)
_WARNED: set = set()


def _norm(name) -> str:
    return re.sub(r"\s+", " ", str(name or "").strip().lower())


@functools.lru_cache(maxsize=1)
def load(path=None) -> dict:
    raw = yaml.safe_load(Path(path or DATA / "team_lineage.yaml").read_text(encoding="utf-8"))
    names = {_norm(n): cid for cid, ns in raw["constructors"].items() for n in ns}
    names.update({cid: cid for cid in raw["constructors"]})  # an id maps to itself
    return {"version": str(raw["version"]), "names": names, "new_pu_2026": set(raw.get("new_pu_2026", [])),
            "new_entrants": dict(raw.get("new_entrants", {}))}


def constructor_id(team) -> str:
    n = _norm(team)
    if not n:
        return "unknown"
    cid = load()["names"].get(n)
    if cid is None:
        cid = re.sub(r"[^a-z0-9]+", "_", n).strip("_") or "unknown"
        if n not in _WARNED:
            _WARNED.add(n)
            logger.info("[chaos] team %r is not in team_lineage.yaml; using id %r", team, cid)
    return cid


def mech_key(team, year) -> str:
    """Key for the mechanical-failure rate: the constructor, split at 2026 for a team with a new power unit."""
    cid = constructor_id(team)
    return f"{cid}@pu2026" if year >= 2026 and cid in load()["new_pu_2026"] else cid


def era(year) -> int:
    """Technical-regulation era index: 0 = 2018-2021, 1 = 2022-2025 (ground effect), 2 = 2026 on."""
    return 0 if year < 2022 else (1 if year < 2026 else 2)
