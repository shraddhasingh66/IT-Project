"""
0004_product_variants: Authoritative Variant Inventory & Order Item Snapshot Columns.

Purpose:
    - Creates product_variants table as the single authoritative stock source.
    - Adds variant_id, variant_sku, and variant_options snapshot columns to order_items
      so historical orders preserve variant metadata without altering historical prices.
    - Backfills a default variant for every existing product without a variant,
      preserving existing price, quantity, SKU, and active status.

Rollback considerations:
    Non-destructive additive migration. Existing products.quantity is preserved as a
    synchronized compatibility column; order_items history is untouched.
"""

VERSION = "0004"
NAME = "product_variants"


def _add_column_if_missing(cursor, is_postgres, table_name, col_name, col_def):
    if is_postgres:
        cursor.execute(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_name = %s AND column_name = %s
            """,
            (table_name, col_name),
        )
        if not cursor.fetchone():
            cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")
    else:
        cursor.execute(f"PRAGMA table_info({table_name})")
        existing = [c[1] for c in cursor.fetchall()]
        if col_name not in existing:
            cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")


def upgrade(cursor, is_postgres: bool):
    """Create product_variants table and backfill default variants for existing products."""
    pk_auto = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    real_type = "DOUBLE PRECISION" if is_postgres else "REAL"

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS product_variants (
            id {pk_auto},
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            sku TEXT UNIQUE,
            options TEXT NOT NULL DEFAULT '{{}}',
            price {real_type} NOT NULL,
            stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
            is_active INTEGER NOT NULL DEFAULT 1,
            is_default INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    _add_column_if_missing(cursor, is_postgres, "order_items", "variant_id", "INTEGER")
    _add_column_if_missing(cursor, is_postgres, "order_items", "variant_sku", "TEXT")
    _add_column_if_missing(cursor, is_postgres, "order_items", "variant_options", "TEXT")

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_product_variants_product_id ON product_variants(product_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_product_variants_active ON product_variants(product_id, is_active)")

    # Backfill default variant for any existing product that has no variants yet
    cursor.execute(
        """
        SELECT p.id, p.sku, p.price, p.quantity, p.is_active
        FROM products p
        WHERE NOT EXISTS (
            SELECT 1 FROM product_variants pv WHERE pv.product_id = p.id
        )
        ORDER BY p.id ASC
        """
    )
    products_to_backfill = cursor.fetchall()

    cursor.execute("SELECT sku FROM product_variants WHERE sku IS NOT NULL")
    used_skus = {
        (r['sku'] if isinstance(r, dict) else r[0])
        for r in cursor.fetchall()
    }

    for p in products_to_backfill:
        pid = p['id'] if isinstance(p, dict) else p[0]
        raw_sku = p['sku'] if isinstance(p, dict) else p[1]
        raw_price = p['price'] if isinstance(p, dict) else p[2]
        raw_qty = p['quantity'] if isinstance(p, dict) else p[3]
        raw_active = p['is_active'] if isinstance(p, dict) else p[4]

        stock = max(0, int(raw_qty or 0))
        price = max(0.0, float(raw_price or 0.0))
        is_active = 1 if (1 if raw_active is None else raw_active) else 0

        candidate_sku = (str(raw_sku).strip() if raw_sku else '') or f"EC-P{pid}-DEF"
        if candidate_sku in used_skus:
            candidate_sku = f"{candidate_sku}-V{pid}"
        used_skus.add(candidate_sku)

        cursor.execute(
            """
            INSERT INTO product_variants (product_id, sku, options, price, stock, is_active, is_default)
            VALUES (%s, %s, '{}', %s, %s, %s, 1)
            """,
            (pid, candidate_sku, price, stock, is_active),
        )
