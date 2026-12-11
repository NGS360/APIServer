"""Create project workflow tables: projectworkflow, workflowversion, workflowversionattribute

Revision ID: fa9f8fa3a57e
Revises: e7d2a4c9b1f0
Create Date: 2026-12-11

Adds the workflow model from docs/WORKFLOW_DESIGN.md:

- projectworkflow: one row per workflow, a reference or a project copy. Holds the
  name, an optional description, and the source link. `source_workflow_id` is null
  for a reference, and after a disconnect.
- projectworkflowattribute: key/value attributes on a workflow. Applies to all of
  its versions.
- workflowversion: one row per immutable version, numbered from 1. A copy keeps the
  source's number and points at the source version through `source_version_id`.
- workflowversionattribute: key/value attributes on a version (Lambda tags).

e7d2a4c9b1f0 dropped the previous workflow tables, so these are created empty. No
data is converted. This feature has not been released.

Downgrade drops the three tables. It does not restore the previous workflow
tables, which e7d2a4c9b1f0 already removed.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from sqlalchemy.dialects import mysql


revision: str = "fa9f8fa3a57e"
down_revision: Union[str, Sequence[str], None] = "e7d2a4c9b1f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "projectworkflow",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("source_workflow_id", sa.Uuid(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["project.project_id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.username"]),
        sa.ForeignKeyConstraint(
            ["source_workflow_id"], ["projectworkflow.id"], ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "name", name="uq_project_workflow_name"),
    )

    op.create_table(
        "projectworkflowattribute",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("projectworkflow_id", sa.Uuid(), nullable=False),
        sa.Column("key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("value", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.ForeignKeyConstraint(["projectworkflow_id"], ["projectworkflow.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "projectworkflow_id", "key", name="uq_project_workflow_attribute_key",
        ),
    )

    op.create_table(
        "workflowversion",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("source_version_id", sa.Uuid(), nullable=True),
        sa.Column("definition_uri", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        # LONGBLOB on MySQL: a BLOB caps at 64 KB.
        sa.Column(
            "body",
            sa.LargeBinary().with_variant(mysql.LONGBLOB(), "mysql"),
            nullable=False,
        ),
        sa.Column("compression", sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column(
            "content_hash", sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False,
        ),
        sa.Column("inputs", sa.JSON(), nullable=True),
        sa.Column("outputs", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "external_engine_workflow_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True,
        ),
        sa.ForeignKeyConstraint(["workflow_id"], ["projectworkflow.id"]),
        sa.ForeignKeyConstraint(
            ["source_version_id"], ["workflowversion.id"], ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(["created_by"], ["users.username"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workflow_id", "version", name="uq_workflow_version"),
    )

    op.create_table(
        "workflowversionattribute",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workflow_version_id", sa.Uuid(), nullable=False),
        sa.Column("key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("value", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.ForeignKeyConstraint(["workflow_version_id"], ["workflowversion.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workflow_version_id", "key", name="uq_workflow_version_attribute_key",
        ),
    )


def downgrade() -> None:
    op.drop_table("workflowversionattribute")
    op.drop_table("workflowversion")
    op.drop_table("projectworkflowattribute")
    op.drop_table("projectworkflow")
