"""
0001_baseline: Baseline schema reconciliation for EasyCart 2.0.

Purpose:
    Establishes the baseline EasyCart schema in the migration system,
    covering all core tables and administrative/audit tables present in
    local SQLite and known production PostgreSQL schemas:
    products, users, orders, order_items, categories, suppliers, coupons,
    coupon_redemptions, order_status_history, user_login_activity,
    admin_login_activity, admin_activity_log, admin_audit_logs,
    account_status_history, and supporting indexes.

Note on production reconciliation:
    Reconciled against local SQLite schema and existing migration scripts.
    If pg_dump --schema-only from production Supabase is not yet verified,
    idempotent IF NOT EXISTS / column-existence checks protect existing data.
"""

VERSION = "0001"
NAME = "baseline"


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
    """Apply baseline schema idempotently."""
    pk_auto = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    real_type = "DOUBLE PRECISION" if is_postgres else "REAL"

    # 1. Products
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS products (
            id {pk_auto},
            name TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'Electronics',
            price {real_type} NOT NULL,
            original_price {real_type},
            quantity INTEGER NOT NULL DEFAULT 0,
            rating {real_type} DEFAULT 4.5,
            rating_count INTEGER DEFAULT 50,
            image TEXT,
            image_url TEXT,
            description TEXT,
            category_id INTEGER,
            subcategory_id INTEGER,
            nested_category_id INTEGER,
            sku TEXT,
            supplier_id INTEGER,
            gallery_images TEXT,
            is_active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    for col_name, col_def in [
        ("image_url", "TEXT"),
        ("category_id", "INTEGER"),
        ("subcategory_id", "INTEGER"),
        ("nested_category_id", "INTEGER"),
        ("sku", "TEXT"),
        ("supplier_id", "INTEGER"),
        ("gallery_images", "TEXT"),
        ("is_active", "INTEGER DEFAULT 1"),
        ("created_at", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP" if is_postgres else "TIMESTAMP"),
    ]:
        _add_column_if_missing(cursor, is_postgres, "products", col_name, col_def)

    # 2. Users
    google_id_def = "TEXT UNIQUE" if is_postgres else "TEXT"
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS users (
            id {pk_auto},
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT DEFAULT 'customer',
            status TEXT DEFAULT 'active',
            last_login TIMESTAMP,
            google_id {google_id_def},
            avatar_url TEXT,
            auth_provider TEXT DEFAULT 'local',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    for col_name, col_def in [
        ("role", "TEXT DEFAULT 'customer'"),
        ("status", "TEXT DEFAULT 'active'"),
        ("last_login", "TIMESTAMP"),
        ("google_id", "TEXT"),
        ("avatar_url", "TEXT"),
        ("auth_provider", "TEXT DEFAULT 'local'"),
        ("created_at", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP" if is_postgres else "TIMESTAMP"),
    ]:
        _add_column_if_missing(cursor, is_postgres, "users", col_name, col_def)

    # 3. Orders
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            customer_name TEXT NOT NULL,
            customer_email TEXT NOT NULL,
            customer_phone TEXT,
            address TEXT NOT NULL,
            city TEXT NOT NULL,
            state TEXT NOT NULL,
            postal_code TEXT NOT NULL,
            subtotal {real_type} NOT NULL,
            discount {real_type} NOT NULL DEFAULT 0,
            delivery_fee {real_type} NOT NULL DEFAULT 0,
            total {real_type} NOT NULL,
            coupon_code TEXT,
            payment_method TEXT NOT NULL,
            payment_status TEXT NOT NULL DEFAULT 'Pending',
            status TEXT NOT NULL DEFAULT 'Confirmed',
            refund_amount {real_type} DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    for col_name, col_def in [
        ("payment_status", "TEXT NOT NULL DEFAULT 'Pending'"),
        ("refund_amount", f"{real_type} DEFAULT 0"),
    ]:
        _add_column_if_missing(cursor, is_postgres, "orders", col_name, col_def)

    # 4. Order Items
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS order_items (
            id {pk_auto},
            order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            product_id INTEGER NOT NULL REFERENCES products(id),
            product_name TEXT NOT NULL,
            unit_price {real_type} NOT NULL,
            quantity INTEGER NOT NULL,
            total_price {real_type} NOT NULL
        )
    """)

    # 5. Categories
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS categories (
            id {pk_auto},
            name TEXT NOT NULL,
            slug TEXT UNIQUE NOT NULL,
            parent_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
            description TEXT,
            image_url TEXT,
            display_order INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 6. Suppliers (contact records only, not marketplace sellers)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS suppliers (
            id {pk_auto},
            name TEXT NOT NULL,
            contact_person TEXT,
            phone TEXT,
            email TEXT,
            address TEXT,
            supplied_categories TEXT,
            status TEXT DEFAULT 'active',
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 7. Coupons
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS coupons (
            id {pk_auto},
            code TEXT UNIQUE NOT NULL,
            type TEXT NOT NULL,
            value {real_type} NOT NULL,
            min_order {real_type} DEFAULT 0,
            max_discount {real_type},
            max_uses INTEGER DEFAULT 10000,
            max_uses_per_user INTEGER DEFAULT 1,
            used_count INTEGER DEFAULT 0,
            description TEXT,
            is_active INTEGER DEFAULT 1,
            expires_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    _add_column_if_missing(cursor, is_postgres, "coupons", "used_count", "INTEGER DEFAULT 0")

    # 8. Order Status History
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS order_status_history (
            id {pk_auto},
            order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            from_status TEXT,
            to_status TEXT NOT NULL,
            from_payment_status TEXT,
            to_payment_status TEXT,
            changed_by TEXT,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 9. Coupon Redemptions
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS coupon_redemptions (
            id {pk_auto},
            coupon_id INTEGER,
            coupon_code TEXT NOT NULL,
            user_id INTEGER,
            customer_email TEXT NOT NULL,
            order_id TEXT NOT NULL,
            discount_amount {real_type} NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 10. User Login Activity (matches existing SQLite & auth/routes.py schema)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS user_login_activity (
            id {pk_auto},
            user_id INTEGER REFERENCES users(id),
            email TEXT NOT NULL,
            event_type TEXT NOT NULL DEFAULT 'login',
            success INTEGER NOT NULL DEFAULT 1,
            ip_address TEXT,
            user_agent TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 11. Admin Login Activity (production / legacy admin migration table)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS admin_login_activity (
            id {pk_auto},
            user_id INTEGER REFERENCES users(id),
            email TEXT NOT NULL,
            event_type TEXT NOT NULL,
            success INTEGER NOT NULL,
            ip_address TEXT,
            user_agent TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 12. Admin Activity Log (production / legacy admin migration table)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS admin_activity_log (
            id {pk_auto},
            admin_id INTEGER NOT NULL REFERENCES users(id),
            admin_email TEXT NOT NULL,
            action TEXT NOT NULL,
            target_type TEXT,
            target_id TEXT,
            details TEXT,
            ip_address TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 13. Admin Audit Logs (used by security.log_admin_action and admin/routes.py)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS admin_audit_logs (
            id {pk_auto},
            admin_id INTEGER,
            admin_email TEXT NOT NULL,
            action TEXT NOT NULL,
            target_type TEXT,
            target_id TEXT,
            details TEXT,
            ip_address TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 14. Account Status History (production / legacy admin migration table)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS account_status_history (
            id {pk_auto},
            user_id INTEGER NOT NULL REFERENCES users(id),
            previous_status TEXT,
            new_status TEXT NOT NULL,
            changed_by_admin_id INTEGER NOT NULL REFERENCES users(id),
            reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 15. Indexes
    indexes = [
        ("idx_users_email", "users", "email"),
        ("idx_users_google_id", "users", "google_id"),
        ("idx_orders_user_id", "orders", "user_id"),
        ("idx_orders_status", "orders", "status"),
        ("idx_orders_created_at", "orders", "created_at"),
        ("idx_order_items_order_id", "order_items", "order_id"),
        ("idx_order_items_product_id", "order_items", "product_id"),
        ("idx_products_category_id", "products", "category_id"),
        ("idx_products_is_active", "products", "is_active"),
        ("idx_products_price", "products", "price"),
        ("idx_categories_slug", "categories", "slug"),
        ("idx_suppliers_status", "suppliers", "status"),
        ("idx_coupons_code", "coupons", "code"),
        ("idx_login_activity_email", "user_login_activity", "email"),
        ("idx_audit_logs_action", "admin_audit_logs", "action"),
        ("idx_order_status_history_order", "order_status_history", "order_id"),
        ("idx_coupon_redemptions_code", "coupon_redemptions", "coupon_code"),
        ("idx_coupon_redemptions_user", "coupon_redemptions", "customer_email"),
    ]
    for idx_name, tbl_name, col_name in indexes:
        cursor.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl_name}({col_name})")
