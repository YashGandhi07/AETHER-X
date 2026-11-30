"""Audit trail: who did what to which device, and how it ended.

Events are written in the SAME transaction as the change they describe, so a
change is never committed without its audit record (and a rolled-back change
leaves none). Denied attempts that change nothing are written in their own
transaction. ``audit_events`` is append-only in the database (trigger).

Details must never contain secrets (passwords, tokens, pairing or
confirmation codes, credentials); callers pass only identifiers, states and
reason codes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal, Optional

from sqlalchemy.orm import Session

from .db_models import AuditEvent

ActorType = Literal["owner", "device", "system", "anonymous"]
Outcome = Literal["success", "denied", "failure"]

# Keys that must never appear in details, whatever the caller.
_FORBIDDEN_KEYS = frozenset({"password", "token", "secret", "credential", "code",
                             "pairing_code", "confirmation_code", "csrf", "cookie"})


@dataclass(frozen=True)
class Actor:
    type: ActorType
    id: Optional[str]           # owner username, device uuid, or None

    @property
    def label(self) -> str:
        return f"{self.type}:{self.id}" if self.id else self.type


SYSTEM = Actor("system", None)
ANONYMOUS = Actor("anonymous", None)


def record(session: Session, actor: Actor, event: str, outcome: Outcome, *,
           device_id: Optional[uuid.UUID] = None, action_id: Optional[uuid.UUID] = None,
           details: Optional[dict[str, Any]] = None) -> None:
    details = dict(details or {})
    leaked = _FORBIDDEN_KEYS.intersection(k.lower() for k in details)
    if leaked:
        raise ValueError(f"audit details must not contain {sorted(leaked)}")
    session.add(AuditEvent(actor_type=actor.type, actor_id=actor.id, event=event, outcome=outcome,
                           device_id=device_id, action_id=action_id, details=details))
