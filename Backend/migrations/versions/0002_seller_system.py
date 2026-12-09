"""
0002_seller_system: Marketplace Seller Identity, OTP State, and Approval Audit Schema.

Purpose:
    Adds seller_profiles, seller_status_history, phone_otp_state, and phone_otp_daily_log
    tables, plus optional phone/phone_verified columns on users.
    Preserves all existing customer, admin, supplier, product, order, and coupon tables.

Rollback considerations:
    Non-destructive additive migration. Existing users/suppliers/orders remain untouched.
"""

VERSION = "0002"
NAME = "seller_system"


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
    pk_auto = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"

    # 1. Optional phone columns on users for verified phone linking
    _add_column_if_missing(cursor, is_postgres, "users", "phone", "TEXT")
    _add_column_if_missing(cursor, is_postgres, "users", "phone_verified", "INTEGER DEFAULT 0")

    # 2. Seller Profiles (1-to-1 with users; user_id nullable for EasyCart Official platform seller)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS seller_profiles (
            id {pk_auto},
            user_id INTEGER UNIQUE REFERENCES users(id) ON DELETE CASCADE,
            store_name TEXT NOT NULL,
            store_description TEXT,
            contact_phone TEXT,
            phone_verified INTEGER DEFAULT 0,
            phone_verified_at TIMESTAMP,
            is_platform INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            verification_status TEXT NOT NULL DEFAULT 'unverified',
            reapplication_count INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            approved_at TIMESTAMP,
            approved_by INTEGER REFERENCES users(id),
            rejected_at TIMESTAMP,
            rejected_by INTEGER REFERENCES users(id),
            rejection_reason TEXT,
            suspended_at TIMESTAMP,
            suspended_by INTEGER REFERENCES users(id),
            suspension_reason TEXT
        )
    """)

    # 3. Seller Status Audit History
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS seller_status_history (
            id {pk_auto},
            seller_id INTEGER NOT NULL REFERENCES seller_profiles(id) ON DELETE CASCADE,
            previous_status TEXT,
            new_status TEXT NOT NULL,
            changed_by INTEGER REFERENCES users(id),
            reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 4. Phone OTP Application State (never stores plaintext OTP codes)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS phone_otp_state (
            id {pk_auto},
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            phone_e164 TEXT NOT NULL,
            provider_ref TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            resend_count INTEGER NOT NULL DEFAULT 0,
            last_sent_at TIMESTAMP,
            verified_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 5. Daily Global / Per-IP / Per-User OTP Request Log (for abuse prevention)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS phone_otp_daily_log (
            id {pk_auto},
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            phone_e164 TEXT NOT NULL,
            ip_address TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Indexes
    for idx_name, tbl_name, col_name in [
        ("idx_seller_profiles_user_id", "seller_profiles", "user_id"),
        ("idx_seller_profiles_status", "seller_profiles", "status"),
        ("idx_seller_status_history_seller", "seller_status_history", "seller_id"),
        ("idx_phone_otp_state_user_phone", "phone_otp_state", "user_id, phone_e164"),
        ("idx_phone_otp_daily_created", "phone_otp_daily_log", "created_at"),
    ]:
        cursor.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl_name}({col_name})")
