"""
Routes/endpoints for the Project API
"""

from typing import Literal, List as TypingList
from uuid import UUID
from fastapi import (
    APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile, status,
)
from sqlmodel import select
from core.deps import SessionDep, OpenSearchDep, S3ClientDep
from api.auth.deps import CurrentUser
from api.auth.models import User
from api.rbac import services as rbac_services
from api.rbac.models import ProjectMember, ProjectMemberPublic, ProjectMemberRequest, Role
from api.jobs.models import BatchJobPublic
from api.project.deps import ProjectDep
from api.rbac.deps import (
    AuthzDep,
    OptionalAuthzDep,
    decide,
    require_permission,
    require_project_permission,
)
from api.rbac.permissions import Permission
from api.rbac.resolver import AuthzContext
from api.project.models import (
    Project,
    ProjectCreate,
    ProjectUpdate,
    ProjectPublic,
    ProjectsPublic,
    ProjectWorkflowPublic,
    ProjectWorkflowCopy,
    ProjectWorkflowCreate,
    ProjectWorkflowVersionCreate,
    WorkflowVersionPublic,
)
from api.samples.models import (
    SampleCreate,
    SamplePublic,
    SamplesPublic,
    SamplesWithFilesPublic,
    Attribute,
    BulkSampleCreateRequest,
    BulkSampleCreateResponse,
)
from api.project import services
from api.samples import services as sample_services
from api.actions.models import ActionSubmitRequest

router = APIRouter(prefix="/projects")


def require_project_restrict(
    request: Request,
    authz: AuthzDep,
    project: ProjectDep,
    update_request: ProjectUpdate,
) -> None:
    """
    Guard the `restricted` field on PUT/PATCH /projects/{project_id}.

    The route as a whole is `project:update`, which `member` holds, because
    editing a project's description is ordinary work. One field on it is not:
    `restricted` is what takes a project out of the platform's default
    "permissible unless restricted" stance, and before this guard existed any of
    the authenticated users could set it on any project -- including one they had
    never touched. The flag then locks the project behind membership, so the
    person who set it by accident generally could not unset it, and recovery fell
    to an administrator enrolling themselves (see require_project_permission).

    So the field carries its own permission, `project:restrict`, reserved to
    administrators and to the `project_owner` role a creator is granted in the
    same transaction as the project row. Nothing else about the route changes,
    which is deliberate: splitting `restricted` onto a route of its own would
    have been tidier but would have moved a field the UI already sends.

    **Checked only when the value actually changes.** A client that GETs a
    project, edits one field and PUTs the whole object back echoes `restricted`
    unchanged, and refusing that would break ordinary editing for everyone who
    is not an owner. The condition matches what the service persists -- an unset
    or null `restricted` is a no-op there too -- so the guard cannot drift from
    the write.

    `has_in_project` returns true on a global grant, which is correct here and
    is the mechanism by which "administrators" holds: `admin` carries every
    permission globally, `project_owner` carries this one on its own project,
    and `member` carries it nowhere.

    Note this does not exempt the holder from the membership gate in
    require_project_permission, which runs first. Unlocking a restricted project
    you are not a member of is still enrol-then-act, by the same reasoning
    recorded there.
    """
    if update_request.restricted is None:
        return
    if update_request.restricted == project.restricted:
        return

    decide(
        request,
        authz.has_in_project(Permission.PROJECT_RESTRICT, project.id),
        (Permission.PROJECT_RESTRICT,),
        scope=f"project {project.project_id}",
    )


# Tagged like the require_* factories so the route-coverage test and any future
# "what does this endpoint need" introspection see this possibility too.
require_project_restrict.rbac_permissions = (Permission.PROJECT_RESTRICT,)
require_project_restrict.rbac_plane = "project"


###############################################################################
# Projects Endpoints /api/v1/projects/
###############################################################################


@router.post(
    "",
    tags=["Project Endpoints"],
    status_code=status.HTTP_201_CREATED,
    response_model=ProjectPublic,
    dependencies=[Depends(require_permission(Permission.PROJECT_CREATE))],
)
def create_project(
    session: SessionDep,
    opensearch_client: OpenSearchDep,
    project_in: ProjectCreate,
    current_user: CurrentUser
) -> ProjectPublic:
    """
    Create a new project with optional attributes.

    Set `restricted` to lock the project to its members from the moment it
    exists, rather than creating it open and closing it in a second request.
    """
    return services.create_project(
        session=session,
        project_in=project_in,
        current_user=current_user.username,
        opensearch_client=opensearch_client
    )


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    tags=["Project Endpoints"],
    response_model=ProjectsPublic,
    # Global plane, not project: this is a list endpoint with no project in the
    # path, and `member` holds global project:read precisely so that today's
    # read-everything behaviour survives. Narrowing which projects come back is
    # Phase 6's row-level filtering, which belongs in the SQL WHERE rather than
    # here -- a guard can only answer yes or no, and answering no to a list
    # request is the wrong shape.
    dependencies=[Depends(require_permission(Permission.PROJECT_READ))],
)
def get_projects(
    session: SessionDep,
    page: int = Query(1, description="Page number (1-indexed)"),
    per_page: int = Query(20, description="Number of items per page"),
    sort_by: str = Query("project_id", description="Field to sort by"),
    sort_order: Literal["asc", "desc"] = Query(
        "asc", description="Sort order (asc or desc)"
    ),
) -> ProjectsPublic:
    """
    Returns a paginated list of projects.
    """
    return services.get_projects(
        session=session,
        page=page,
        per_page=per_page,
        sort_by=sort_by,
        sort_order=sort_order,
    )


###############################################################################
# Projects Endpoints /api/v1/projects/attributes
###############################################################################

@router.get(
    "/attributes",
    status_code=status.HTTP_200_OK,
    tags=["Project Endpoints"],
    response_model=TypingList[str],
    # Attribute *keys* across all projects, so there is nothing to scope to a
    # single project even in Phase 6.
    dependencies=[Depends(require_permission(Permission.PROJECT_READ))],
)
def get_project_attributes(session: SessionDep) -> TypingList[str]:
    """
    Returns a list of all unique project attributes across all projects.

    This endpoint is useful for clients to discover what attributes are in use
    and to populate dropdowns or autocomplete fields when creating/updating
    projects.  The response is a flat list of unique attribute keys.
    """
    return services.get_project_attributes(session=session)

###############################################################################
# Projects Endpoints /api/v1/projects/search
###############################################################################


@router.get(
    "/search",
    status_code=status.HTTP_200_OK,
    tags=["Project Endpoints"],
    response_model=ProjectsPublic,
    dependencies=[Depends(require_permission(Permission.PROJECT_READ))],
)
def search_projects(
    session: SessionDep,
    client: OpenSearchDep,
    query: str = Query(description="Search query string"),
    page: int = Query(1, description="Page number (1-indexed)"),
    per_page: int = Query(20, description="Number of items per page"),
    sort_by: Literal["project_id", "name"] | None = Query(
        "name", description="Field to sort by"
    ),
    sort_order: Literal["asc", "desc"] | None = Query(
        "asc", description="Sort order (asc or desc)"
    ),
) -> ProjectsPublic:
    """
    Search projects by project_id or name.
    """
    return services.search_projects(
        session=session,
        client=client,
        query=query,
        page=page,
        per_page=per_page,
        sort_by=sort_by,
        sort_order=sort_order,
    )


@router.post(
    "/search",
    status_code=status.HTTP_200_OK,
    tags=["Project Endpoints"],
    dependencies=[Depends(require_permission(Permission.SEARCH_QUERY))],
)
def reindex_projects(
    session: SessionDep,
    client: OpenSearchDep,
):
    """
    Reindex projects in database with OpenSearch
    """
    services.reindex_projects(session, client)
    return {"message": "OK"}

###############################################################################
# Project Endpoints /api/v1/projects/{project_id}
###############################################################################


@router.get(
    "/{project_id}",
    response_model=ProjectPublic,
    tags=["Project Endpoints"],
    dependencies=[Depends(require_project_permission(Permission.PROJECT_READ))],
)
def get_project_by_project_id(
    session: SessionDep, project: ProjectDep, authz: OptionalAuthzDep
) -> ProjectPublic:
    """
    Returns a single project by its project_id.
    Note: This is different from its internal "id".

    Guarded on `project:read`, which is in the default role. A `restricted`
    project is viewable here by every user, member or not (decided 2026-10-29):
    restriction limits a project's files and actions, not who can see it. The
    guard's membership gate exempts this read; see VIEWABLE_WHEN_RESTRICTED.

    Carries `permissions`: what the calling user may do in this project. The
    project plane is the only place that answer exists -- /rbac/me reports global
    grants only -- so without it a UI has no way to gate a project control
    except by making the request and handling the refusal. On a restricted
    project a non-member is reported only what they can still do there.
    """
    result = services.get_project_by_project_id(
        session=session, project_id=project.project_id
    )
    if authz is not None:
        result.permissions = authz.effective_project_permissions(
            project.id, restricted=project.restricted
        )
    return result


def _with_permissions(
    result: ProjectPublic, project: Project, authz: AuthzContext
) -> ProjectPublic:
    """
    Report the caller's permissions on a project they have just written.

    Without this a UI that saves a project gets `permissions: null` back and has
    to re-read the detail route to keep its controls right -- and a save can
    change the answer, because `restricted` is one of the fields it writes.

    So restriction is read from the result, not from the project as loaded
    before the write. A non-member administrator who locks a project has, in
    the same request, stopped being able to act on it, and the response says so.
    """
    result.permissions = authz.effective_project_permissions(
        project.id, restricted=result.restricted
    )
    return result


@router.put(
    "/{project_id}",
    status_code=status.HTTP_200_OK,
    tags=["Project Endpoints"],
    response_model=ProjectPublic,
    dependencies=[
        Depends(require_project_permission(Permission.PROJECT_UPDATE)),
        Depends(require_project_restrict),
    ],
)
def update_project(
    session: SessionDep,
    opensearch_client: OpenSearchDep,
    project: ProjectDep,
    update_request: ProjectUpdate,
    authz: AuthzDep,
) -> ProjectPublic:
    """
    Full replacement update of a project.

    Attributes provided here **replace** all existing attributes.
    To merge/upsert attributes without removing unmentioned ones,
    use ``PATCH /{project_id}`` instead.

    Carries `permissions`, as the detail route does; see _with_permissions.
    """
    result = services.update_project(
        session=session,
        opensearch_client=opensearch_client,
        project_id=project.project_id,
        update_request=update_request,
    )
    return _with_permissions(result, project, authz)


@router.patch(
    "/{project_id}",
    status_code=status.HTTP_200_OK,
    tags=["Project Endpoints"],
    response_model=ProjectPublic,
    dependencies=[
        Depends(require_project_permission(Permission.PROJECT_UPDATE)),
        Depends(require_project_restrict),
    ],
)
def patch_project(
    session: SessionDep,
    opensearch_client: OpenSearchDep,
    project: ProjectDep,
    update_request: ProjectUpdate,
    authz: AuthzDep,
) -> ProjectPublic:
    """
    Partially update a project using merge/upsert semantics.

    Unlike PUT, this does **not** remove attributes that are absent
    from the request.  Each supplied attribute is upserted: existing
    keys are updated, new keys are inserted, and unmentioned keys
    are left untouched.  An empty attributes list is a no-op.

    Carries `permissions`, as the detail route does; see _with_permissions.
    """
    result = services.patch_project(
        session=session,
        opensearch_client=opensearch_client,
        project_id=project.project_id,
        update_request=update_request,
    )
    return _with_permissions(result, project, authz)

###############################################################################
# "Samples" Endpoints /api/v1/projects/{project_id}/samples
###############################################################################


@router.post(
    "/{project_id}/samples",
    tags=["Project Endpoints"],
    status_code=status.HTTP_201_CREATED,
    response_model=SamplePublic,
    dependencies=[Depends(require_project_permission(
        Permission.SAMPLE_CREATE))],
)
def add_sample_to_project(
    session: SessionDep,
    opensearch_client: OpenSearchDep,
    project: ProjectDep,
    sample_in: SampleCreate,
    current_user: CurrentUser,
) -> SamplePublic:
    """
    Create a new sample with optional attributes.

    If ``run_id`` is provided in the request body, the sample is also
    associated with the specified sequencing run in the same transaction.
    """
    sample = services.add_sample_to_project(
        session=session,
        opensearch_client=opensearch_client,
        project=project,
        sample_in=sample_in,
        created_by=current_user.username,
    )
    return SamplePublic(
        sample_id=sample.sample_id,
        project_id=sample.project_id,
        attributes=[
            Attribute(key=a.key, value=a.value)
            for a in (sample.attributes or [])
        ],
        run_id=sample_in.run_id,
    )


@router.post(
    "/{project_id}/samples/upload",
    tags=["Project Endpoints"],
    status_code=status.HTTP_201_CREATED,
    response_model=BulkSampleCreateResponse,
    dependencies=[Depends(require_project_permission(
        Permission.SAMPLE_CREATE))],
)
async def upload_samples_file(
    session: SessionDep,
    opensearch_client: OpenSearchDep,
    project: ProjectDep,
    current_user: CurrentUser,
    file: UploadFile,
) -> BulkSampleCreateResponse:
    """
    Upload a CSV/TSV file to create or update samples in bulk.

    The file must contain a column named ``SampleName`` (or ``Sample_Name``,
    case-insensitive).  All other columns become sample attributes, preserving
    the original column header as the attribute key.

    Parsing and column normalisation are handled by the
    ``api.samples.parsing`` module; the resulting ``SampleCreate`` list is
    fed directly into the existing ``bulk_create_samples()`` service.
    """
    from api.samples.parsing import parse_sample_file

    # Validate content type / extension
    filename = file.filename or ""
    content = await file.read()

    try:
        samples_in = parse_sample_file(file_content=content, filename=filename)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    return sample_services.bulk_create_samples(
        session=session,
        opensearch_client=opensearch_client,
        project=project,
        samples_in=samples_in,
        created_by=current_user.username,
    )


@router.post(
    "/{project_id}/samples/bulk",
    tags=["Project Endpoints"],
    status_code=status.HTTP_201_CREATED,
    response_model=BulkSampleCreateResponse,
    dependencies=[Depends(require_project_permission(
        Permission.SAMPLE_CREATE))],
)
def bulk_create_samples(
    session: SessionDep,
    opensearch_client: OpenSearchDep,
    project: ProjectDep,
    current_user: CurrentUser,
    body: BulkSampleCreateRequest,
) -> BulkSampleCreateResponse:
    """
    Create multiple samples in a single atomic transaction.

    Each sample in the list may optionally include a ``run_barcode``
    to associate the sample with a sequencing run at creation time.
    All samples succeed or fail together.
    """
    return sample_services.bulk_create_samples(
        session=session,
        opensearch_client=opensearch_client,
        project=project,
        samples_in=body.samples,
        created_by=current_user.username,
    )


@router.get(
    "/{project_id}/samples",
    tags=["Project Endpoints"],
    response_model=SamplesWithFilesPublic | SamplesPublic,
    dependencies=[Depends(require_project_permission(Permission.SAMPLE_READ))],
)
def get_project_samples(
    session: SessionDep,
    project: ProjectDep,
    skip: int = Query(0, ge=0, description="Number of records to skip"),
    limit: int = Query(
        100, ge=1, le=10000, description="Maximum number of records to return"
    ),
    sort_by: str = Query("sample_id", description="Field to sort by"),
    sort_order: Literal["asc", "desc"] = Query(
        "asc", description="Sort order (asc or desc)"
    ),
    include: TypingList[str] | None = Query(
        None, description="Include related data: files"
    ),
    file_versions: Literal["latest", "all"] = Query(
        "latest",
        description=(
            "When include=files, controls file version behaviour. "
            "'latest' (default) returns only the newest version per URI; "
            "'all' returns every version."
        ),
    ),
) -> SamplesWithFilesPublic | SamplesPublic:
    """
    Returns a list of samples for a project.

    Pagination is offset-based: ``skip`` is the number of records to skip
    and ``limit`` caps the page size. Pass ``?include=files`` to eagerly
    load file metadata for each sample.

    By default only the latest version of each file (by URI) is returned.
    Pass ``?file_versions=all`` to include all versions.
    """
    return services.get_project_samples(
        session=session,
        project=project,
        skip=skip,
        limit=limit,
        sort_by=sort_by,
        sort_order=sort_order,
        include=include,
        file_versions=file_versions,
    )


@router.delete(
    "/{project_id}/samples/{sample_id}",
    tags=["Project Endpoints"],
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_project_permission(
        Permission.SAMPLE_DELETE))],
)
def delete_sample_from_project(
    session: SessionDep,
    project: ProjectDep,
    sample_id: str,
) -> None:
    """
    Hard-delete a sample and all its child rows (superuser only).

    Deletes: SampleAttribute, FileSample, SampleSequencingRun rows.
    Associated File records are NOT deleted (they may belong to other entities).

    **This action is irreversible.**
    """
    sample_services.delete_sample(
        session=session,
        project_id=project.project_id,
        sample_id=sample_id,
    )


@router.put(
    "/{project_id}/samples/{sample_id}",
    tags=["Project Endpoints"],
    response_model=SamplePublic,
    dependencies=[Depends(require_project_permission(Permission.SAMPLE_UPDATE))],
)
def update_sample_in_project(
    session: SessionDep,
    project: ProjectDep,
    sample_id: str,
    attribute: Attribute,
) -> SamplePublic:
    """
    Update an existing sample in a project.
    """
    return services.update_sample_in_project(
        session=session,
        project=project,
        sample_id=sample_id,
        attribute=attribute,
    )


###############################################################################
# Action Submission Endpoint /api/v1/projects/{project_id}/actions/submit
###############################################################################


@router.post(
    "/{project_id}/actions/submit",
    tags=["Project Endpoints"],
    status_code=status.HTTP_201_CREATED,
    response_model=BatchJobPublic,
    dependencies=[Depends(require_project_permission(
        Permission.PROJECT_SUBMIT_ACTION))],
)
def submit_pipeline_job(
    project: ProjectDep,
    request: ActionSubmitRequest,
    current_user: CurrentUser,
    session: SessionDep,
    s3_client: S3ClientDep,
) -> BatchJobPublic:
    """
    Submit a pipeline job to AWS Batch for a project.

    This endpoint validates the project exists, retrieves the appropriate pipeline
    configuration based on the project type, determines the command to execute
    based on the action (create-project or export-project-results), interpolates
    template variables, and submits the job to AWS Batch.

    Args:
        session: Database session
        project_id: The project ID
        request: Pipeline submission request containing:
            - action: Pipeline action (create-project or export-project-results)
            - platform: Platform name (Arvados or SevenBridges)
            - project_type: Pipeline workflow type (e.g., RNA-Seq, WGS)
            - reference: Export reference (required for export-project-results)
            - auto_release: Auto-release flag for export action (default: False)
        current_user: Currently authenticated user
        s3_client: S3 client for retrieving pipeline configs

    Returns:
        BatchJobPublic: The created batch job information
    """
    batch_job = services.submit_pipeline_job(
        session=session,
        project=project,
        action=request.action,
        platform=request.platform,
        project_type=request.project_type,
        username=current_user.username,
        email=current_user.email,
        reference=request.reference,
        auto_release=request.auto_release,
        s3_client=s3_client
    )

    return BatchJobPublic.model_validate(batch_job)


###############################################################################
# Vendor Ingest Endpoint /api/v1/projects/{project_id}/actions/ingest
###############################################################################

@router.post(
    "/{project_id}/actions/ingest",
    tags=["Project Endpoints"],
    status_code=status.HTTP_201_CREATED,
    response_model=BatchJobPublic,
    dependencies=[Depends(require_project_permission(
        Permission.PROJECT_INGEST))],
)
def ingest_vendor_data(
    session: SessionDep,
    project: ProjectDep,
    user: CurrentUser,
    s3_client: S3ClientDep,
    files_uri: str = Query(
        ..., description="Source Bucket/Prefix of the data to be ingested"
    ),
    manifest_uri: str = Query(
        ..., description="URI (S3) path to the vendor manifest"
    )
) -> BatchJobPublic:
    """
    Ingest vendor data for a project.

    Returns:
        BatchJobPublic: The created batch job information
    """
    batch_job = services.ingest_vendor_data(
        session,
        project,
        user.username,
        files_uri,
        manifest_uri,
        s3_client=s3_client
    )
    return BatchJobPublic.model_validate(batch_job)


###############################################################################
# Project membership /api/v1/projects/{project_id}/members
#
# Guarded by require_project_permission(PROJECT_MANAGE_MEMBERS) alone, which is
# the point of the project plane: an owner adds their own collaborators without
# needing an administrator. There is no CurrentSuperuser dependency on top --
# that would defeat the self-serve case entirely.
#
# The read carries the same permission as the writes, deliberately. Membership is
# who can see the project, so it is not less sensitive than changing it, and it
# lets a successful response stand as evidence the caller may edit -- which is
# what the UI relies on, since project-scoped permissions are not on /rbac/me.
###############################################################################

@router.get(
    "/{project_id}/members",
    response_model=list[ProjectMemberPublic],
    tags=["Project Endpoints"],
    dependencies=[Depends(require_project_permission(
        Permission.PROJECT_MANAGE_MEMBERS))],
)
def list_project_members(
    session: SessionDep,
    project: ProjectDep,
) -> list[ProjectMemberPublic]:
    """Who has a role on this project, and which."""
    rows = session.exec(
        select(User.username, Role.name, ProjectMember.granted_at,
               ProjectMember.source)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .join(Role, Role.id == ProjectMember.role_id)
        .where(ProjectMember.project_id == project.id)
        .order_by(User.username)
    ).all()
    return [
        ProjectMemberPublic(username=u, role=r, granted_at=g, source=str(s.value))
        for u, r, g, s in rows
    ]


@router.post(
    "/{project_id}/members",
    response_model=list[ProjectMemberPublic],
    tags=["Project Endpoints"],
    responses={
        400: {"description": "That role is global, not project-scoped"},
        409: {"description": "Would leave the project without an owner"},
    },
    dependencies=[Depends(require_project_permission(
        Permission.PROJECT_MANAGE_MEMBERS))],
)
def add_project_member(
    session: SessionDep,
    project: ProjectDep,
    body: ProjectMemberRequest,
    current_user: CurrentUser,
) -> list[ProjectMemberPublic]:
    """Add a member, or change an existing member's role."""
    user = rbac_services.get_user_or_404(session, body.username)
    role = rbac_services.get_role_or_404(session, body.role)
    rbac_services.set_project_member(
        session, project.id, user, role, granted_by=current_user.id
    )
    return list_project_members(session, project)


@router.delete(
    "/{project_id}/members/{username}",
    response_model=list[ProjectMemberPublic],
    tags=["Project Endpoints"],
    responses={409: {"description": "Would leave the project without an owner"}},
    dependencies=[Depends(require_project_permission(
        Permission.PROJECT_MANAGE_MEMBERS))],
)
def remove_project_member(
    session: SessionDep,
    project: ProjectDep,
    username: str,
    current_user: CurrentUser,
) -> list[ProjectMemberPublic]:
    user = rbac_services.get_user_or_404(session, username)
    rbac_services.remove_project_member(session, project.id, user)
    return list_project_members(session, project)


###############################################################################
# Project Workflow Endpoints /api/v1/projects/{project_id}/workflows
###############################################################################

@router.get(
    "/{project_id}/workflows",
    response_model=list[ProjectWorkflowPublic],
    tags=["Project Endpoints"],
    dependencies=[Depends(require_project_permission(Permission.PROJECT_READ))],
)
def get_project_workflows(
    session: SessionDep,
    project: ProjectDep,
    name: str | None = Query(None, description="Filter workflows by name"),
) -> list[ProjectWorkflowPublic]:
    """
    Return workflows in a project optionally filtered by workflow name.

    Each workflow carries its `versions` (metadata only, oldest first).
    """
    workflows = services.get_project_workflows(session, project, name)
    return [ProjectWorkflowPublic.from_workflow(w) for w in workflows]


@router.post(
    "/{project_id}/workflows",
    response_model=ProjectWorkflowPublic,
    tags=["Project Endpoints"],
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {"description": "Neither body nor definition_uri was provided, "
                             "or definition_uri could not be read"},
        409: {"description": "The project already has a workflow with this name"},
    },
    dependencies=[Depends(require_project_permission(Permission.WORKFLOW_CREATE))],
)
def create_workflow_in_project(
    session: SessionDep,
    project: ProjectDep,
    workflow_in: ProjectWorkflowCreate,
    current_user: CurrentUser,
) -> ProjectWorkflowPublic:
    """
    Create a workflow in a project along with its first version (version 1).
    The version's definition comes from `body` or `definition_uri`, one of which is required.
    """
    workflow = services.create_project_workflow(
        session, project, workflow_in, created_by=current_user.username,
    )
    return ProjectWorkflowPublic.from_workflow(workflow)


@router.post(
    "/{project_id}/workflows/{workflow_id}/versions",
    response_model=WorkflowVersionPublic,
    tags=["Project Endpoints"],
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {"description": "Neither body nor definition_uri was provided, "
                             "or the definition could not be read"},
        404: {"description": "The workflow does not exist in this project"},
        409: {"description": "A concurrent request added a version first; retry"},
    },
    dependencies=[Depends(require_project_permission(Permission.WORKFLOW_CREATE))],
)
def create_workflow_version(
    session: SessionDep,
    project: ProjectDep,
    workflow_id: UUID,
    version_in: ProjectWorkflowVersionCreate,
    current_user: CurrentUser,
) -> WorkflowVersionPublic:
    """
    Add a new version to a workflow. The version number is one more than the
    workflow's latest version. The definition comes from `body` or `definition_uri`.
    """
    workflow = _workflow_in_project(session, project, workflow_id)
    workflow_version = services.create_project_workflow_version(
        session, workflow, version_in, created_by=current_user.username,
    )
    return WorkflowVersionPublic.from_workflowversion(workflow_version)


def _workflow_in_project(session, project, workflow_id: UUID):
    """ The workflow with this id, which must belong to `project`. Raises 404 otherwise. """
    workflow = services.get_workflow_by_id(session, workflow_id)
    if workflow is None or workflow.project_id != project.project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow {workflow_id} not found in project {project.project_id}.",
        )
    return workflow


def _require_source_read(session, request, authz, source) -> None:
    """
    A copy or update reads the source's definition, so the caller must hold
    project:read on the source's project.
    """
    source_project = services.get_project_of_workflow(session, source)
    decide(
        request,
        authz.has_in_project(Permission.PROJECT_READ, source_project.id),
        (Permission.PROJECT_READ,),
        scope=f"source project {source_project.project_id}",
    )


@router.post(
    "/{project_id}/workflows/copy",
    response_model=ProjectWorkflowPublic,
    tags=["Project Endpoints"],
    responses={
        200: {"description": "The project already has a copy of this source; it is returned"},
        201: {"description": "The source was copied into the project"},
        404: {"description": "The source workflow does not exist"},
        409: {"description": "The project has a workflow with this name that is not a "
                             "copy of the source"},
        502: {"description": "The execution engine could not register a version"},
    },
    dependencies=[Depends(require_project_permission(Permission.WORKFLOW_CREATE))],
)
def copy_workflow_into_project(
    request: Request,
    response: Response,
    session: SessionDep,
    destination_project: ProjectDep,
    source_workflow: ProjectWorkflowCopy,
    current_user: CurrentUser,
    authz: AuthzDep,
) -> ProjectWorkflowPublic:
    """
    Copy a workflow into this project, with every one of its versions.

    Returns 201 when the copy is created. If the project already has a workflow
    with this name that is a copy of the same source, that copy is returned
    unchanged with 200. Any other workflow with the name is a 409.

    The target project is checked by the route guard (workflow:create). The
    source is checked here: the caller must hold project:read on the source
    project, because a copy would otherwise read a workflow they could not view.
    """
    source = services.get_workflow_by_id(session, source_workflow.source_workflow_id)
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow {source_workflow.source_workflow_id} not found.",
        )
    _require_source_read(session, request, authz, source)

    copy, created = services.copy_project_workflow(
        session,
        source=source,
        target=destination_project,
        created_by=current_user.username,
        name=source_workflow.name,
    )
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return ProjectWorkflowPublic.from_workflow(copy)


@router.post(
    "/{project_id}/workflows/{workflow_id}/update",
    response_model=ProjectWorkflowPublic,
    tags=["Project Endpoints"],
    responses={
        404: {"description": "The workflow does not exist in this project"},
        409: {"description": "The workflow is not linked to a reference workflow"},
        502: {"description": "The execution engine could not register a version"},
    },
    dependencies=[Depends(require_project_permission(Permission.WORKFLOW_CREATE))],
)
def update_project_workflow(
    request: Request,
    session: SessionDep,
    project: ProjectDep,
    workflow_id: UUID,
    current_user: CurrentUser,
    authz: AuthzDep,
) -> ProjectWorkflowPublic:
    """
    Bring a linked copy up to its reference's latest version. Versions the copy
    already has are not copied again. The workflow keeps its id and its link.
    """
    workflow = _workflow_in_project(session, project, workflow_id)
    if workflow.source_workflow_id is not None:
        source = services.get_workflow_by_id(session, workflow.source_workflow_id)
        if source is not None:
            _require_source_read(session, request, authz, source)

    updated = services.update_project_workflow(
        session, workflow, created_by=current_user.username,
    )
    return ProjectWorkflowPublic.from_workflow(updated)


@router.post(
    "/{project_id}/workflows/{workflow_id}/disconnect",
    response_model=ProjectWorkflowPublic,
    tags=["Project Endpoints"],
    responses={404: {"description": "The workflow does not exist in this project"}},
    dependencies=[Depends(require_project_permission(Permission.WORKFLOW_CREATE))],
)
def disconnect_project_workflow(
    session: SessionDep,
    project: ProjectDep,
    workflow_id: UUID,
) -> ProjectWorkflowPublic:
    """
    Disconnect a copy from its reference. It keeps its versions and id, and can
    no longer be updated from the reference. Disconnecting twice is a no-op.
    """
    workflow = _workflow_in_project(session, project, workflow_id)
    disconnected = services.disconnect_workflow(session, workflow)
    return ProjectWorkflowPublic.from_workflow(disconnected)
