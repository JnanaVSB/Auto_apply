"""What a running collection, phone-book refresh or scoring has done so far, for the dashboard's progress view."""

import itertools
from dataclasses import dataclass, field
from datetime import UTC, datetime

_runs = itertools.count(1)


@dataclass
class Progress:
    """Fixed wording from the code only; the command line passes none and prints exactly as before. A fresh one per
    run, so its clock starts when it is made."""

    step: str = ""  # plain words, e.g. "Reading company boards"
    done: int = 0
    total: int = 0  # 0: no total known
    new: int = 0  # a collection's new and updated jobs so far
    updated: int = 0
    paused: bool = False  # scoring has let go of the graphics card for a collection or the Writer
    started: datetime = field(default_factory=lambda: datetime.now(UTC))
    ended: datetime | None = None
    # a new number for every run: the poll uses it to see that the box now shows another run
    run: int = field(default_factory=_runs.__next__)

    @property
    def seconds(self) -> int:
        """Whole seconds the run took, or has taken so far (never below 0)."""
        return max(0, int(((self.ended or datetime.now(UTC)) - self.started).total_seconds()))
