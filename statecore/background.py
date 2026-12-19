"""Background/resume lifecycle: checkpoint before going to background."""
from __future__ import annotations

from .durability import CommitLog


class BackgroundLifecycle:
    def __init__(self, log: CommitLog):
        self.log = log
        self.in_background = False
        self.last_checkpoint = None
        self.last_resume = None

    def on_background(self) -> dict:
        receipt = self.log.checkpoint()
        self.last_checkpoint = receipt
        self.in_background = True
        return receipt

    def on_resume(self) -> dict:
        rec = self.log.recover()
        self.last_resume = rec
        self.in_background = False
        return rec
