"""export_targets.private_key (SFTP key, sealed) and export_targets.provisioned (the <ID> of the
IMMASCAN_TARGET_<ID> variable that declares the target). Existing targets get neither.

Revision ID: 0012
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"


def upgrade() -> None:
    op.add_column("export_targets", sa.Column("private_key", sa.LargeBinary))
    op.add_column("export_targets", sa.Column("provisioned", sa.String))
    op.create_index("export_targets_provisioned", "export_targets", ["provisioned"], unique=True)


def downgrade() -> None:
    op.drop_index("export_targets_provisioned", "export_targets")
    with op.batch_alter_table("export_targets") as b:
        b.drop_column("provisioned")
        b.drop_column("private_key")
