"""
0003_product_ownership: EasyCart Official Platform Seller & Product Ownership/Status.

Purpose:
    - Enforces uniqueness of the EasyCart Official platform seller (is_platform = 1).
    - Creates the EasyCart Official seller record (user_id = NULL, is_platform = 1,
      status = 'approved', verification_status = 'verified') if not already present.
    - Adds seller_id, status, and image_public_id columns to products.
    - Synchronizes products.status with existing products.is_active without altering
      product availability.
    - Safely backfills products without a valid seller_id to EasyCart Official.

Rollback considerations:
    Non-destructive additive migration. Preserves all existing product IDs, prices,
    quantities, categories, images, and historical order references.
"""

VERSION = "0003"
NAME = "product_ownership"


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
    """Create EasyCart Official seller, add ownership/status columns, and backfill safely."""
    # 1. Enforce uniqueness for platform seller (is_platform = 1)
    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_seller_profiles_platform_unique "
        "ON seller_profiles (is_platform) WHERE is_platform = 1"
    )

    # 2. Ensure EasyCart Official seller exists without a loginable user account
    cursor.execute("SELECT id FROM seller_profiles WHERE is_platform = 1 LIMIT 1")
    official = cursor.fetchone()
    if not official:
        cursor.execute(
            """
            INSERT INTO seller_profiles (
                user_id, store_name, store_description, contact_phone,
                phone_verified, is_platform, status, verification_status
            ) VALUES (
                NULL, 'EasyCart Official', 'Official EasyCart Storefront & Curated Catalog',
                NULL, 1, 1, 'approved', 'verified'
            )
            """
        )
        cursor.execute("SELECT id FROM seller_profiles WHERE is_platform = 1 LIMIT 1")
        official = cursor.fetchone()

    official_seller_id = official['id'] if isinstance(official, dict) else official[0]

    # 3. Extend products table with ownership, lifecycle status, and Cloudinary public_id
    _add_column_if_missing(cursor, is_postgres, "products", "seller_id", "INTEGER REFERENCES seller_profiles(id)")
    _add_column_if_missing(cursor, is_postgres, "products", "status", "TEXT NOT NULL DEFAULT 'active'")
    _add_column_if_missing(cursor, is_postgres, "products", "image_public_id", "TEXT")

    # 4. Synchronize status with existing is_active without altering product availability
    cursor.execute(
        "UPDATE products SET status = 'inactive', is_active = 0 WHERE COALESCE(is_active, 1) = 0"
    )
    cursor.execute(
        "UPDATE products SET status = 'active', is_active = 1 WHERE COALESCE(is_active, 1) = 1 AND (status IS NULL OR status = '')"
    )

    # 5. Backfill missing/invalid seller ownership to EasyCart Official (preserve valid ownership)
    cursor.execute(
        """
        UPDATE products
        SET seller_id = %s
        WHERE seller_id IS NULL
           OR seller_id NOT IN (SELECT id FROM seller_profiles)
        """,
        (official_seller_id,),
    )

    # 6. Supporting indexes
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_products_seller_id ON products(seller_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_products_status ON products(status)")
