"""
EasyCart Recommendation Signals Service (Phase 2A).

Handles:
- Public product visibility verification (active product + approved/platform seller)
- Opaque anonymous session key generation & validation
- Deduplicated product view recording (no PII stored)
- Retention cleanup & user history deletion helpers
"""
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

ANON_COOKIE_NAME = 'ec_anon_sid'
ANON_COOKIE_MAX_AGE_SECONDS = 30 * 86400  # 30 days
VIEW_DEDUP_WINDOW_SECONDS = 300          # 5 minutes
ANON_VIEW_RETENTION_DAYS = 30
AUTH_VIEW_RETENTION_DAYS = 90

_ANON_KEY_REGEX = re.compile(r'^[A-Za-z0-9_-]{24,64}$')


def is_valid_anon_session_key(val: Optional[str]) -> bool:
    return bool(val and isinstance(val, str) and _ANON_KEY_REGEX.match(val))


def generate_anon_session_key() -> str:
    return secrets.token_urlsafe(24)


def is_product_publicly_visible(cursor, product_id: int) -> bool:
    """Return True only if product exists, is active, and belongs to an approved or platform seller."""
    cursor.execute(
        """
        SELECT p.id, p.status, p.is_active, sp.id AS sp_id, sp.status AS seller_status, sp.is_platform
        FROM products p
        LEFT JOIN seller_profiles sp ON p.seller_id = sp.id
        WHERE p.id = %s
        """,
        (product_id,),
    )
    row = cursor.fetchone()
    if not row:
        return False

    prod_status = (row.get('status') or ('active' if row.get('is_active', 1) else 'inactive')).lower()
    prod_active = row.get('is_active')
    if prod_active is None:
        prod_active = 1
    if prod_status != 'active' or prod_active != 1:
        return False

    if not row.get('sp_id'):
        return False
    is_platform = int(row.get('is_platform') or 0) == 1
    seller_status = (row.get('seller_status') or '').lower()
    return is_platform or seller_status == 'approved'


def record_product_view(
    cursor,
    product_id: int,
    user_id: Optional[int] = None,
    session_key: Optional[str] = None,
    dedup_seconds: int = VIEW_DEDUP_WINDOW_SECONDS,
) -> Tuple[bool, bool]:
    """Record a product view if not already recorded within dedup_seconds.

    Returns (recorded, deduplicated).
    """
    now_utc = datetime.now(timezone.utc)
    now_str = now_utc.strftime('%Y-%m-%d %H:%M:%S')
    cutoff_str = (now_utc - timedelta(seconds=dedup_seconds)).strftime('%Y-%m-%d %H:%M:%S')

    if user_id is not None:
        cursor.execute(
            """
            SELECT id FROM product_views
            WHERE user_id = %s AND product_id = %s AND viewed_at >= %s
            LIMIT 1
            """,
            (user_id, product_id, cutoff_str),
        )
        if cursor.fetchone():
            return False, True

        cursor.execute(
            """
            INSERT INTO product_views (product_id, user_id, session_key, viewed_at)
            VALUES (%s, %s, NULL, %s)
            """,
            (product_id, user_id, now_str),
        )
        return True, False

    if session_key:
        cursor.execute(
            """
            SELECT id FROM product_views
            WHERE session_key = %s AND product_id = %s AND viewed_at >= %s
            LIMIT 1
            """,
            (session_key, product_id, cutoff_str),
        )
        if cursor.fetchone():
            return False, True

        cursor.execute(
            """
            INSERT INTO product_views (product_id, user_id, session_key, viewed_at)
            VALUES (%s, NULL, %s, %s)
            """,
            (product_id, session_key, now_str),
        )
        return True, False

    return False, False


def cleanup_expired_product_views(
    cursor,
    anon_days: int = ANON_VIEW_RETENTION_DAYS,
    auth_days: int = AUTH_VIEW_RETENTION_DAYS,
) -> int:
    """Delete expired anonymous and authenticated product views without touching active records."""
    now_utc = datetime.now(timezone.utc)
    anon_cutoff = (now_utc - timedelta(days=anon_days)).strftime('%Y-%m-%d %H:%M:%S')
    auth_cutoff = (now_utc - timedelta(days=auth_days)).strftime('%Y-%m-%d %H:%M:%S')

    cursor.execute(
        """
        DELETE FROM product_views
        WHERE (user_id IS NULL AND viewed_at < %s)
           OR (user_id IS NOT NULL AND viewed_at < %s)
        """,
        (anon_cutoff, auth_cutoff),
    )
    return cursor.rowcount or 0


def purge_user_view_history(cursor, user_id: int) -> int:
    """Explicitly remove all recorded product views for a deleted or requesting user."""
    cursor.execute("DELETE FROM product_views WHERE user_id = %s", (user_id,))
    return cursor.rowcount or 0
