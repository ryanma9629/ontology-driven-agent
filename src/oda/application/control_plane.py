"""PostgreSQL control-plane ownership for the current Oda deployment."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import sqlalchemy as sa

from ..tbox.model import TBox
from .readiness import readiness


class ControlPlane(Protocol):
    """Operational state services owned separately from the A-Box query path.

    Oda currently keeps this state in PostgreSQL, but service callers depend
    only on the readiness operation and the shared store required by the
    existing recall, feedback, and action modules.
    """

    engine: sa.Engine

    def readiness(self, tbox: TBox) -> dict:
        """Check operational dependencies before serving tools."""


@dataclass(frozen=True)
class PostgresControlPlane:
    """Oda operational services backed by the current PostgreSQL engine."""

    engine: sa.Engine

    def readiness(self, tbox: TBox) -> dict:
        return readiness(tbox, self.engine)
