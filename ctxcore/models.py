"""模型能力表。"""

from __future__ import annotations

import copy

REQUIRED_DEFAULTS = {
    "context_window": 8192,
    "max_output": 1024,
    "tools": True,
    "parallel_tools": False,
    "vision": False,
    "reasoning": False,
}


class ModelRegistry:
    def __init__(self):
        self._models: dict[str, dict] = {}
        self._order: list[str] = []

    def add(self, spec: dict) -> dict:
        if not isinstance(spec, dict) or not spec.get("name"):
            raise ValueError("model spec requires name")
        model = copy.deepcopy(REQUIRED_DEFAULTS)
        model.update(copy.deepcopy(spec))
        model["context_window"] = int(model["context_window"])
        model["max_output"] = int(model["max_output"])
        for flag in ("tools", "parallel_tools", "vision", "reasoning"):
            model[flag] = bool(model[flag])
        if model["max_output"] >= model["context_window"]:
            raise ValueError("max_output must be smaller than context_window")
        name = model["name"]
        if name not in self._models:
            self._order.append(name)
        self._models[name] = model
        return copy.deepcopy(model)

    def get(self, name: str) -> dict:
        if name not in self._models:
            raise KeyError(f"unknown model: {name}")
        return copy.deepcopy(self._models[name])

    def list(self) -> list[dict]:
        return [copy.deepcopy(self._models[n]) for n in self._order]

    def __contains__(self, name: str) -> bool:
        return name in self._models
