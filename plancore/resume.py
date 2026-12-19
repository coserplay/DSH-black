"""断点续跑：冷启/跨设备从磁盘恢复执行状态，不重跑已完成步骤。"""

from __future__ import annotations

import os

from .executor import PlanExecutor


def resume(root: str | os.PathLike = "data/exec", store=None) -> PlanExecutor:
    ex = PlanExecutor(root, store=store)
    ex.resume()
    return ex
