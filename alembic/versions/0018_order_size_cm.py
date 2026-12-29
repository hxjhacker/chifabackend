"""One optional size for all primary units in an order."""

from alembic import op

revision = "0018_order_size_cm"
down_revision = "0017_order_shipping_cost"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS size_cm integer")


def downgrade() -> None:
    op.execute("ALTER TABLE orders DROP COLUMN IF EXISTS size_cm")
