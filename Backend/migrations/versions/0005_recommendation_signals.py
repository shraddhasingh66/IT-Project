"""
0005_recommendation_signals: Product View Signal Tracking Infrastructure (Phase 2A).

Purpose:
    - Creates `product_views` table to record privacy-safe product view signals
      for authenticated users and opaque-session anonymous visitors.
    - Enforces FK cascade deletion when a product or user is deleted.
    - Adds composite indexes for deduplication lookups and retention cleanup.

Privacy & Data Minimization:
    - Stores zero PII (no IP addresses, user agents, emails, or device fingerprints).

Rollback considerations:
    Non-destructive additive migration. Existing tables and data are untouched.
"""

VERSION = "0005"
NAME = "recommendation_signals"


def upgrade(cursor, is_postgres: bool):
    """Create product_views table and supporting indexes idempotently."""
    pk_auto = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS product_views (
            id {pk_auto},
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            session_key TEXT,
            viewed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    for idx_name, cols in [
        ("idx_product_views_product_time", "product_id, viewed_at"),
        ("idx_product_views_user_product_time", "user_id, product_id, viewed_at"),
        ("idx_product_views_session_product_time", "session_key, product_id, viewed_at"),
        ("idx_product_views_viewed_at", "viewed_at"),
    ]:
        cursor.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON product_views({cols})")
