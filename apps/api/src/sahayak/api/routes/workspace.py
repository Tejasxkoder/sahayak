from __future__ import annotations

from fastapi import APIRouter

from sahayak.api.deps import AdminDep, SessionDep, ViewerDep
from sahayak.schemas.workspace import WorkspaceOut, WorkspaceUpdate
from sahayak.services import workspace as workspace_service

router = APIRouter(prefix="/workspace", tags=["workspace"])


@router.get("", response_model=WorkspaceOut, summary="The current workspace and its policy limits")
async def read_workspace(principal: ViewerDep, session: SessionDep) -> WorkspaceOut:
    workspace = await workspace_service.get_workspace(session, principal.workspace_id)
    return WorkspaceOut.model_validate(workspace)


@router.patch("", response_model=WorkspaceOut, summary="Change workspace settings (admin and up)")
async def update_workspace(
    body: WorkspaceUpdate, principal: AdminDep, session: SessionDep
) -> WorkspaceOut:
    workspace = await workspace_service.update_workspace(
        session, principal.workspace_id, body.model_dump(exclude_unset=True), principal.actor
    )
    return WorkspaceOut.model_validate(workspace)
