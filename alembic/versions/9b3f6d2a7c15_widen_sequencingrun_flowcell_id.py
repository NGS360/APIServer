"""Widen sequencingrun.flowcell_id

Some instruments report more than one flow cell for a run and write the serial
numbers into the single <Flowcell> element of RunInfo.xml, joined by an
underscore. That value is longer than the 25 characters the column allowed, so
registering such a run failed on insert.

Revision ID: 9b3f6d2a7c15
Revises: e2efaec7ae60
Create Date: 2026-12-11 20:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlmodel

# revision identifiers, used by Alembic.
revision: str = '9b3f6d2a7c15'
down_revision: Union[str, Sequence[str], None] = 'e2efaec7ae60'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.alter_column(
        'sequencingrun',
        'flowcell_id',
        existing_type=sqlmodel.sql.sqltypes.AutoString(length=25),
        type_=sqlmodel.sql.sqltypes.AutoString(length=255),
        existing_nullable=False,
    )


def downgrade() -> None:
    """Downgrade schema.

    Fails if any stored flowcell_id is longer than 25 characters; those rows
    have to be dealt with before the column can be narrowed again.
    """
    op.alter_column(
        'sequencingrun',
        'flowcell_id',
        existing_type=sqlmodel.sql.sqltypes.AutoString(length=255),
        type_=sqlmodel.sql.sqltypes.AutoString(length=25),
        existing_nullable=False,
    )
