"""
Routes/endpoints for the Workflows API
"""
from uuid import UUID

from fastapi import (
    APIRouter, Depends, HTTPException, status
)
from core.deps import SessionDep

from api.rbac.deps import (
    require_permission
)
from api.rbac.permissions import Permission
from api.project import services
from api.project.models import (
    ProjectWorkflowPublic,
    WorkflowVersionPublic,
)
router = APIRouter(prefix="/workflows")


@router.get(
    "/{workflow_id}",
    response_model=ProjectWorkflowPublic,
    tags=["Workflow Endpoints"],
    dependencies=[Depends(require_permission(Permission.WORKFLOW_READ))],
)
def get_workflow_by_id(
    session: SessionDep, workflow_id: UUID,
) -> ProjectWorkflowPublic:
    """Returns a single workflow by its ID, with its versions."""
    workflow = services.get_workflow_by_id(
        session=session, workflow_id=workflow_id,
    )
    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow {workflow_id} not found.",
        )
    return ProjectWorkflowPublic.from_workflow(workflow)


# Declared before /{workflow_id}/{version}, which would otherwise match "versions"
# as a workflow id.
@router.get(
    "/versions/{version_id}",
    response_model=WorkflowVersionPublic,
    tags=["Workflow Endpoints"],
    responses={404: {"description": "The workflow version does not exist"}},
    dependencies=[Depends(require_permission(Permission.WORKFLOW_READ))],
)
def get_workflow_version_by_id(
    session: SessionDep, version_id: UUID,
) -> WorkflowVersionPublic:
    """
    Returns one workflow version by its id. The response includes the execution
    engine's id for the version (`external_engine_workflow_id`), which the GA4GH
    WES service uses to run it.
    """
    version = services.get_workflow_version_by_id(session, version_id)
    if version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow version {version_id} not found.",
        )
    return WorkflowVersionPublic.from_workflowversion(version)


@router.get(
    "/{workflow_id}/{version}",
    response_model=WorkflowVersionPublic,
    tags=["Workflow Endpoints"],
    responses={404: {"description": "The workflow or version does not exist"}},
    dependencies=[Depends(require_permission(Permission.WORKFLOW_READ))],
)
def get_workflow_version(
    session: SessionDep, workflow_id: UUID, version: int,
) -> WorkflowVersionPublic:
    """Returns one version of a workflow, by its version number."""
    workflow = services.get_workflow_by_id(session=session, workflow_id=workflow_id)
    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow {workflow_id} not found.",
        )
    found = services.resolve_version(session, workflow, version)
    return WorkflowVersionPublic.from_workflowversion(found)
