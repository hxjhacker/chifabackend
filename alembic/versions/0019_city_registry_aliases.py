"""Add canonical city key and persistent city aliases."""

from alembic import op

revision = "0019_city_registry_aliases"
down_revision = "0018_order_size_cm"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS city_key varchar(80)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_orders_city_key ON orders (city_key)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS city_aliases (
          id uuid PRIMARY KEY,
          alias_raw varchar(180) NOT NULL,
          alias_norm varchar(180) NOT NULL,
          city_key varchar(80) NOT NULL,
          created_by varchar(80) NOT NULL DEFAULT 'admin',
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_city_aliases_alias_norm ON city_aliases (alias_norm)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_city_aliases_city_key ON city_aliases (city_key)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_city_aliases_city_key")
    op.execute("DROP INDEX IF EXISTS ix_city_aliases_alias_norm")
    op.execute("DROP TABLE IF EXISTS city_aliases")
    op.execute("DROP INDEX IF EXISTS ix_orders_city_key")
    op.execute("ALTER TABLE orders DROP COLUMN IF EXISTS city_key")
