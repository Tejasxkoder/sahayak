from __future__ import annotations

from fastapi import APIRouter

from sahayak.api.deps import SessionDep, ViewerDep
from sahayak.schemas.auth import MeResponse
from sahayak.schemas.user import UserOut
from sahayak.schemas.workspace import WorkspaceOut
from sahayak.services.workspace import get_workspace

router = APIRouter(tags=["auth"])


@router.get("/me", response_model=MeResponse, summary="Who am I, and where")
async def me(principal: ViewerDep, session: SessionDep) -> MeResponse:
    workspace = await get_workspace(session, principal.workspace_id)
    return MeResponse(
        user=UserOut.model_validate(principal.user),
        workspace=WorkspaceOut.model_validate(workspace),
        role=principal.role,
    )
