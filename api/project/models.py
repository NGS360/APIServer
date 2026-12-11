"""
Models for the Project API
"""

from datetime import datetime, timezone
import gzip
import hashlib
import uuid
from sqlalchemy import JSON, Column, LargeBinary, Text
from sqlalchemy.dialects import mysql
from sqlmodel import SQLModel, Field, Relationship, UniqueConstraint
from typing import List
from pydantic import field_validator, model_validator

from api.rbac.permissions import Permission
from api.runs.models import SequencingRunPublic
from api.samples.models import Sample
from api.qcmetrics.models import QCRecord

# Shared with samples and workflows: one definition keeps the generated OpenAPI
# schema name stable. Re-exported here so `from api.project.models import
# Attribute` keeps working.
from core.models import Attribute


class ProjectAttribute(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(foreign_key="project.id", primary_key=True)
    key: str
    value: str

    projects: List["Project"] = Relationship(back_populates="attributes")
    __table_args__ = (UniqueConstraint("project_id", "key"),)


class Project(SQLModel, table=True):
    __searchable__ = ["project_id", "name"]

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: str = Field(unique=True)
    name: str | None = Field(max_length=2048)

    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    created_by: str

    # Downloads are open to any authenticated user unless a project opts out by
    # setting this. Only then is `file:download` consulted, against the project
    # plane -- so restriction is expressed by project membership.
    #
    # Default-false means the platform's resting posture is permissive and a
    # project is only as protected as someone actively made it. That is the
    # deliberate trade recorded in docs/RBAC.md: the previous default-deny model
    # made every project safe and made one legitimate 33M-request genomics
    # workload require 66 project grants.
    # Renamed from download_restricted on 2026-10-08. The flag was introduced for
    # downloads alone; it now marks a project locked down for *every* action, so
    # the narrower name was actively misleading. Safe to rename rather than add a
    # second flag because it is set on 0 of 11,156 projects -- there is no data
    # to migrate and no caller relying on the old behaviour.
    restricted: bool = Field(default=False)

    last_modified: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column_kwargs={"onupdate": lambda: datetime.now(timezone.utc)}
    )

    attributes: List[ProjectAttribute] | None = Relationship(back_populates="projects")
    samples: List["Sample"] = Relationship(back_populates="project")
    qcrecords: List["QCRecord"] = Relationship(back_populates="project")


class ProjectCreate(SQLModel):
    name: str
    attributes: List[Attribute] | None = None
    restricted: bool = False
    model_config = {"extra": "forbid"}


class ProjectUpdate(SQLModel):
    """
    Represents the data that can be updated for a project
    """
    name: str | None = None
    attributes: List[Attribute] | None = None
    # The one field on this model that is not covered by `project:update`.
    # Changing it requires `project:restrict`, which `member` does not hold --
    # see require_project_restrict in api/project/routes.py for why, and note
    # the check fires only when the value actually changes, so a client echoing
    # the current value back is unaffected.
    restricted: bool | None = None


class ProjectPublic(SQLModel):
    project_id: str
    name: str | None
    created_by: str
    created_at: datetime | None
    last_modified: datetime | None
    data_folder_uri: str | None
    results_folder_uri: str | None
    # Surfaced deliberately: with an opt-in control, the dangerous state is a
    # project nobody remembered to restrict, and that is only discoverable if
    # the flag is visible rather than implied by its absence.
    restricted: bool = False
    attributes: List[Attribute] | None
    sequencing_runs: List[SequencingRunPublic] | None = None

    # What the *calling* user may do in this project, so a UI can decide which
    # controls to render rather than rendering them all and absorbing 403s.
    #
    # Per-caller, unlike every other field here: two users get different values
    # for the same project_id. This response must therefore never go into a
    # shared or CDN cache.
    #
    # Populated on the detail, update and patch routes, and left None by the
    # list routes, the same way sequencing_runs is. Resolving it costs a membership lookup per
    # project, which on a page of projects is an N+1 for something no list view
    # needs -- there are no per-row actions to gate.
    #
    # None is not the same as []. None means the field was not populated -- the
    # list and create routes return this model without resolving it; [] means
    # this caller genuinely holds nothing here.
    #
    # None once also covered an anonymous caller. It no longer can: the detail
    # route requires a caller and then project:read, so a request that reaches
    # the handler always has somebody to report on.
    permissions: List[Permission] | None = None

    @field_validator("created_at", "last_modified", mode="before")
    @classmethod
    def _nullify_invalid_datetime(cls, value):
        """
        Map unparseable dates to None.

        MySQL can store invalid "zero dates" (e.g. '1000-00-01 00:00:00',
        month value 0) that the driver hands back as a raw string. These
        cannot be parsed into a datetime, so surface them as None instead
        of raising a ValidationError that would fail the whole request.
        """
        if isinstance(value, str):
            try:
                datetime.fromisoformat(value)
            except ValueError:
                return None
        return value


class ProjectsPublic(SQLModel):
    data: List[ProjectPublic]
    total_items: int
    total_pages: int
    current_page: int
    per_page: int
    has_next: bool
    has_prev: bool


class WorkflowVersionAttribute(SQLModel, table=True):
    """ Attribute of a specific version of a workflow. Lambda tags come from these. """
    __table_args__ = (
        UniqueConstraint(
            "workflow_version_id", "key", name="uq_workflow_version_attribute_key",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    workflow_version_id: uuid.UUID = Field(foreign_key="workflowversion.id")
    key: str
    value: str

    # Relationships
    workflow_version: "WorkflowVersion" = Relationship(back_populates="attributes")


class WorkflowVersion(SQLModel, table=True):
    """
    One immutable version of a workflow.

    `version` starts at 1 and is assigned by the service layer (max + 1 per workflow);
    the unique constraint on (workflow_id, version) rejects a concurrent duplicate.
    A copy keeps the source's version number and points at the source version
    through `source_version_id`.

    `body` is the authoritative copy of the workflow text, stored compressed.
    `compression` names the codec used; the default and currently only supported
    value is "gzip". Decode with gzip.decompress(body).
    `content_hash` is the SHA-256 hex digest of the *uncompressed* text, so the
    integrity of `body` can be verified after decompression. It is computed
    from `body` on construction and must not be supplied by the caller.
    `definition_uri` is a source reference only and may be overwritten.
    """

    def __init__(self, **data):
        # SQLModel skips validators on table models, so compute the hash here.
        # Rows loaded from the database do not pass through __init__.
        body = data.get("body")
        if body is not None:
            if data.get("compression", "gzip") != "gzip":
                raise ValueError(
                    f"Unsupported compression: {data.get('compression')!r}")
            computed = hashlib.sha256(gzip.decompress(body)).hexdigest()
            supplied = data.get("content_hash")
            if supplied is not None and supplied != computed:
                raise ValueError("content_hash does not match body")
            data["content_hash"] = computed
        super().__init__(**data)

    __table_args__ = (
        UniqueConstraint("workflow_id", "version", name="uq_workflow_version"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    workflow_id: uuid.UUID = Field(foreign_key="projectworkflow.id")
    version: int
    # For a copy, the version this one was copied from. Null for a reference's own versions.
    source_version_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="workflowversion.id",
        ondelete="SET NULL",
    )

    # Source reference only; may be overwritten, so `body` is the authoritative copy.
    definition_uri: str
    # Compressed binary of the workflow text. LONGBLOB: MySQL BLOB caps at 64 KB.
    body: bytes = Field(
        sa_column=Column(
            LargeBinary().with_variant(mysql.LONGBLOB(), "mysql"),
            nullable=False,
        ),
    )
    # Codec used for `body`. Default and only supported value: "gzip".
    compression: str = Field(default="gzip", max_length=16)
    # SHA-256 hex digest of the uncompressed workflow text.
    content_hash: str = Field(max_length=64)

    inputs: list[dict] | None = Field(default=None, sa_column=Column(JSON))
    outputs: list[dict] | None = Field(default=None, sa_column=Column(JSON))

    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    created_by: str = Field(foreign_key="users.username")

    # Id the execution engine assigned when this version was registered via the Lambda.
    # Null if the Lambda is not configured or registration did not return an id.
    external_engine_workflow_id: str | None = Field(default=None)

    # Relationships
    workflow: "ProjectWorkflow" = Relationship(back_populates="versions")
    attributes: List["WorkflowVersionAttribute"] | None = Relationship(
        back_populates="workflow_version",
    )


class ProjectWorkflowAttribute(SQLModel, table=True):
    """ Attribute of a workflow (a ProjectWorkflow). Applies to all of its versions. """
    __table_args__ = (
        UniqueConstraint(
            "projectworkflow_id", "key", name="uq_project_workflow_attribute_key",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    projectworkflow_id: uuid.UUID = Field(foreign_key="projectworkflow.id")
    key: str
    value: str

    # Relationships
    projectworkflow: "ProjectWorkflow" = Relationship(back_populates="attributes")


class ProjectWorkflow(SQLModel, table=True):
    """
    A workflow in a project: either a reference, or a copy of one.

    This row holds the workflow-level state (name, source link). Its versions are
    WorkflowVersion rows. The latest version is the highest version number.
    `source_workflow_id` is null for a reference, and for a copy that has been
    disconnected from its reference.
    """
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_project_workflow_name"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: str = Field(foreign_key="project.project_id")
    name: str
    # Free text describing the workflow. Null when not given.
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))

    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    created_by: str = Field(foreign_key="users.username")

    # The reference this workflow is a copy of. Cleared by an explicit disconnect.
    source_workflow_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="projectworkflow.id",
        ondelete="SET NULL",
    )

    # Relationships
    versions: List["WorkflowVersion"] | None = Relationship(
        back_populates="workflow",
        sa_relationship_kwargs={"order_by": "WorkflowVersion.version"},
    )
    attributes: List["ProjectWorkflowAttribute"] | None = Relationship(
        back_populates="projectworkflow",
    )


class WorkflowVersionAttributeCreate(SQLModel):
    """ Attribute supplied on a workflow version create request """
    key: str = Field(min_length=1)
    value: str


class WorkflowDefinitionInput(SQLModel):
    """
    The definition and version-level fields shared by
    the create-workflow and create-version requests
    """
    version_attributes: List[WorkflowVersionAttributeCreate] | None = None

    # Provide a definition_uri or body but not both
    definition_uri: str | None = None
    body: bytes | None = None

    inputs: list[dict] | None = None
    outputs: list[dict] | None = None

    @model_validator(mode="after")
    def _definition_uri_or_body_not_both(self):
        if self.definition_uri and self.body:
            raise ValueError("Provide either definition_uri or body, not both")
        return self


class ProjectWorkflowAttributeCreate(SQLModel):
    """ Attribute supplied on a workflow create request """
    key: str = Field(min_length=1)
    value: str


class ProjectWorkflowCreate(WorkflowDefinitionInput):
    """Request body for POST /projects/{project_id}/workflows. Rejects unknown fields."""
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    attributes: List[ProjectWorkflowAttributeCreate] | None = None

    model_config = {"extra": "forbid"}


class ProjectWorkflowVersionCreate(WorkflowDefinitionInput):
    """Request body for POST /projects/{project_id}/workflows/{workflow_id}/versions."""


class WorkflowVersionPublic(SQLModel):
    """ A workflow version as returned by the API. The stored body is left out. """
    id: uuid.UUID
    workflow_id: uuid.UUID
    version: int
    source_version_id: uuid.UUID | None
    definition_uri: str
    compression: str
    content_hash: str
    # The execution engine's id for this version; what the WES service runs.
    external_engine_workflow_id: str | None
    inputs: list[dict] | None
    outputs: list[dict] | None
    created_at: datetime
    created_by: str

    @classmethod
    def from_workflowversion(cls, version: "WorkflowVersion") -> "WorkflowVersionPublic":
        return cls(
            id=version.id,
            workflow_id=version.workflow_id,
            version=version.version,
            source_version_id=version.source_version_id,
            definition_uri=version.definition_uri,
            compression=version.compression,
            content_hash=version.content_hash,
            external_engine_workflow_id=version.external_engine_workflow_id,
            inputs=version.inputs,
            outputs=version.outputs,
            created_at=version.created_at,
            created_by=version.created_by,
        )


class ProjectWorkflowAttributePublic(SQLModel):
    key: str
    value: str


class ProjectWorkflowPublic(SQLModel):
    """
    A workflow as returned by the API, with its versions (oldest first).

    `ProjectWorkflow` itself cannot be the response model: its `versions`
    relationship is not a pydantic field, so FastAPI would silently drop it.
    """
    id: uuid.UUID
    project_id: str
    name: str
    created_at: datetime
    created_by: str
    description: str | None = None
    source_workflow_id: uuid.UUID | None = None
    attributes: list[ProjectWorkflowAttributePublic] = []
    versions: list[WorkflowVersionPublic] = []

    @classmethod
    def from_workflow(cls, workflow: "ProjectWorkflow") -> "ProjectWorkflowPublic":
        versions = sorted(workflow.versions or [], key=lambda v: v.version)
        return cls(
            id=workflow.id,
            project_id=workflow.project_id,
            name=workflow.name,
            description=workflow.description,
            created_at=workflow.created_at,
            created_by=workflow.created_by,
            source_workflow_id=workflow.source_workflow_id,
            attributes=[
                ProjectWorkflowAttributePublic(key=a.key, value=a.value)
                for a in sorted(workflow.attributes or [], key=lambda a: a.key)
            ],
            versions=[
                WorkflowVersionPublic.model_validate(v, from_attributes=True)
                for v in versions
            ],
        )


class ProjectWorkflowCopy(SQLModel):
    """
    Request body for POST /projects/{project_id}/workflows/copy.

    Copies every version of the source workflow. `name` is the name in the target
    project and defaults to the source's name. Rejects unknown fields.
    """
    source_workflow_id: uuid.UUID
    name: str | None = Field(default=None, min_length=1, max_length=255)

    model_config = {"extra": "forbid"}
