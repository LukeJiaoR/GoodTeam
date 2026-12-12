from __future__ import annotations

import json
from typing import Any


REVIEW_WORKBENCH_SCHEMA_VERSION = "review_workbench.v1"
REVIEW_DECISION_TRANSITION = "review_decision_recorded"


def json_ready(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    return json.loads(json.dumps(value))
