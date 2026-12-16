"""people.birth_month and birth_day: a birth date as year, month and year, or a full date.
Existing rows keep their birth year and gain no month or day.

Revision ID: 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"


def upgrade() -> None:
    op.add_column("people", sa.Column("birth_month", sa.Integer))
    op.add_column("people", sa.Column("birth_day", sa.Integer))


def downgrade() -> None:
    with op.batch_alter_table("people") as b:
        b.drop_column("birth_day")
        b.drop_column("birth_month")
