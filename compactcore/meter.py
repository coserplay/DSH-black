"""Token budget meter with 70 / 85 / 95 warning thresholds."""
from __future__ import annotations

THRESHOLDS = (70, 85, 95)


class BudgetMeter:
    def __init__(self, limit: int):
        if isinstance(limit, bool) or not isinstance(limit, (int, float)):
            raise TypeError("limit must be a number")
        if limit < 0:
            raise ValueError("limit must be >= 0")
        self.limit = int(limit)
        self.used = 0

    def set(self, used: int) -> None:
        if used < 0:
            raise ValueError("used must be >= 0")
        self.used = int(used)

    def add(self, n: int) -> None:
        if n < 0:
            raise ValueError("n must be >= 0")
        self.used += int(n)

    def usage(self) -> float:
        """Percent of the limit currently used (0.0–100.0+; 100.0 when limit is 0)."""
        if self.limit <= 0:
            return 100.0 if self.used > 0 else 0.0
        return 100.0 * self.used / self.limit

    def threshold(self) -> int:
        """Highest crossed warning tier: 0, 70, 85 or 95."""
        u = self.usage()
        for t in reversed(THRESHOLDS):
            if u >= t:
                return t
        return 0

    def exceeded(self) -> bool:
        return self.used > self.limit
