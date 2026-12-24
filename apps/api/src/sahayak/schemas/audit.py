from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from sahayak.models import ActorType


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    actor_type: ActorType
    actor_id: str | None
    actor_label: str
    action: str
    target_type: str | None
    target_id: str | None
    summary: str
    details: dict[str, Any]
