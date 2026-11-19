"""Episode outcome classification from MetaDrive's ``info`` dict.

Two classifications are produced:

* ``classify`` (the one we use): a touch of the sidewalk is an *out-of-road*
  failure, a collision means hitting a vehicle, object, building or person.
* ``classify_legacy``: the rule of the reference theses, which checks
  ``info["crash"]`` first. In MetaDrive 0.4.x ``crash`` also includes
  ``crash_sidewalk``, so leaving the road onto the kerb is counted as a
  collision there. Kept to compare our numbers with SR/CR/ORR/TR reported in
  those theses.
"""
from typing import Iterable, List, Mapping

SUCCESS = "success"
COLLISION = "collision"
OUT_OF_ROAD = "out_of_road"
TIMEOUT = "timeout"
OTHER = "other"
ERROR = "error"

OUTCOMES = (SUCCESS, COLLISION, OUT_OF_ROAD, TIMEOUT, OTHER, ERROR)

COLLISION_KEYS = ("crash_vehicle", "crash_object", "crash_building", "crash_human")
EVENT_KEYS = COLLISION_KEYS + ("crash_sidewalk", "out_of_road")
FLAG_KEYS = ("arrive_dest", "crash") + EVENT_KEYS + ("max_step",)


def classify(info: Mapping, truncated: bool) -> str:
    if info.get("arrive_dest"):
        return SUCCESS
    if any(info.get(k) for k in COLLISION_KEYS):
        return COLLISION
    if info.get("out_of_road") or info.get("crash_sidewalk"):
        return OUT_OF_ROAD
    if truncated or info.get("max_step"):
        return TIMEOUT
    return OTHER


def classify_legacy(info: Mapping, truncated: bool) -> str:
    if info.get("arrive_dest"):
        return SUCCESS
    if info.get("crash") or any(info.get(k) for k in COLLISION_KEYS + ("crash_sidewalk",)):
        return COLLISION
    if info.get("out_of_road"):
        return OUT_OF_ROAD
    if truncated or info.get("max_step"):
        return TIMEOUT
    return OTHER


def final_flags(info: Mapping) -> dict:
    """Raw termination flags of the last step, stored for later re-classification."""
    return {k: bool(info.get(k, False)) for k in FLAG_KEYS}


def active_events(info: Mapping, keys: Iterable[str] = EVENT_KEYS) -> List[str]:
    """Event flags raised in this step's ``info``."""
    return [k for k in keys if info.get(k)]
