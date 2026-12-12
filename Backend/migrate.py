"""
EasyCart Database Migration Runner.

Explicit CLI and programmatic migration system compatible with SQLite and PostgreSQL.
Usage:
    python -m Backend.migrate status
    python -m Backend.migrate backup
    python -m Backend.migrate up [--confirm-backup] [--no-backup]
    python -m Backend.migrate seed-dev
"""
import os
import sys
import shutil
import pkgutil
import importlib
import logging
from datetime import datetime

from .database.connection import get_db, HAS_PSYCOPG, SQLITE_DB_FILE
from .database.seed import SEED_PRODUCTS, COUPONS
from .config import parse_admin_emails

logger = logging.getLogger('easycart.migrate')


def _is_postgres_target(custom_url=None) -> bool:
    db_url = custom_url or os.environ.get('DATABASE_URL', '')
    return bool(db_url and (db_url.startswith('postgres://') or db_url.startswith('postgresql://')) and HAS_PSYCOPG)


def ensure_migrations_table(cursor):
    """Ensure schema_migrations tracking table exists."""
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)


def discover_migrations():
    """Discover and return ordered migration modules from Backend.migrations.versions."""
    from .migrations import versions as versions_pkg
    migrations = []
    for _, module_name, is_pkg in pkgutil.iter_modules(versions_pkg.__path__):
        if is_pkg or module_name.startswith('_'):
            continue
        mod = importlib.import_module(f"Backend.migrations.versions.{module_name}")
        version = getattr(mod, 'VERSION', None)
        name = getattr(mod, 'NAME', module_name)
        upgrade_fn = getattr(mod, 'upgrade', None)
        if not version or not callable(upgrade_fn):
            raise RuntimeError(f"Invalid migration module {module_name}: missing VERSION or upgrade().")
        migrations.append((str(version), str(name), upgrade_fn, mod))
    migrations.sort(key=lambda item: item[0])
    return migrations


def create_sqlite_backup(db_path: str = None) -> str:
    """Create a timestamped backup of the SQLite database file before migration."""
    target = db_path or os.environ.get('SQLITE_DB_PATH', SQLITE_DB_FILE)
    if not os.path.exists(target):
        logger.info(f"No existing SQLite database at {target}; skipping file backup.")
        return ""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = f"{target}.backup.{timestamp}"
    shutil.copy2(target, backup_path)
    logger.info(f"Created SQLite pre-migration backup: {backup_path}")
    return backup_path


def get_applied_versions(cursor) -> dict:
    """Return dict of {version: applied_at} from schema_migrations."""
    ensure_migrations_table(cursor)
    cursor.execute("SELECT version, name, applied_at FROM schema_migrations ORDER BY version ASC")
    return {row['version']: row for row in cursor.fetchall()}


def run_migrations(custom_url=None, auto_backup: bool = True, confirm_backup: bool = False):
    """Execute all pending migrations in strict version order inside transactions."""
    is_postgres = _is_postgres_target(custom_url)
    migrations = discover_migrations()

    conn = get_db(custom_url)
    cursor = conn.cursor()
    try:
        applied = get_applied_versions(cursor)
        conn.commit()
    finally:
        conn.close()

    pending = [m for m in migrations if m[0] not in applied]
    if not pending:
        logger.info("Database schema is up to date. No pending migrations.")
        return []

    # Enforce backup requirement before executing pending migrations
    if is_postgres:
        env_confirmed = os.environ.get('MIGRATION_BACKUP_CONFIRMED', '0') == '1'
        if auto_backup and not (confirm_backup or env_confirmed):
            raise RuntimeError(
                "BACKUP REQUIRED: PostgreSQL migration aborted. "
                "Create a Supabase/pg_dump backup first, then pass --confirm-backup "
                "or set MIGRATION_BACKUP_CONFIRMED=1."
            )
    elif auto_backup:
        sqlite_target = custom_url if (custom_url and not str(custom_url).startswith('postgres')) else None
        create_sqlite_backup(sqlite_target)

    executed = []
    for version, name, upgrade_fn, _ in pending:
        logger.info(f"Applying migration {version}_{name}...")
        conn = get_db(custom_url)
        cursor = conn.cursor()
        try:
            ensure_migrations_table(cursor)
            # Double-check inside transaction to prevent duplicate execution
            cursor.execute("SELECT version FROM schema_migrations WHERE version = %s", (version,))
            if cursor.fetchone():
                conn.rollback()
                continue

            upgrade_fn(cursor, is_postgres)
            cursor.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (%s, %s)",
                (version, name),
            )
            conn.commit()
            executed.append(f"{version}_{name}")
            logger.info(f"Successfully applied migration {version}_{name}.")
        except Exception as exc:
            conn.rollback()
            logger.error(f"Migration {version}_{name} FAILED and was rolled back: {exc}", exc_info=True)
            raise
        finally:
            conn.close()

    return executed


def seed_development_data(custom_url=None):
    """Explicitly seed development products, categories, and coupons (never called at startup)."""
    is_postgres = _is_postgres_target(custom_url)
    conn = get_db(custom_url)
    cursor = conn.cursor()
    try:
        from .products.services import get_official_seller_id, create_product_variant
        official_seller_id = get_official_seller_id(cursor)

        cursor.execute("SELECT COUNT(*) FROM products")
        if cursor.fetchone()[0] == 0:
            for p in SEED_PRODUCTS:
                img_url = p.get('image_url') or p.get('image')
                if is_postgres:
                    cursor.execute('''
                        INSERT INTO products (id, name, category, price, original_price, quantity, rating, rating_count, image, image_url, description, seller_id, status, is_active)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'active', 1)
                        ON CONFLICT (id) DO NOTHING
                    ''', (
                        p['id'], p['name'], p['category'], p['price'], p['original_price'],
                        p['quantity'], p['rating'], p['rating_count'], p.get('image', img_url), img_url, p['description'],
                        official_seller_id
                    ))
                else:
                    cursor.execute('''
                        INSERT OR IGNORE INTO products (id, name, category, price, original_price, quantity, rating, rating_count, image, image_url, description, seller_id, status, is_active)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'active', 1)
                    ''', (
                        p['id'], p['name'], p['category'], p['price'], p['original_price'],
                        p['quantity'], p['rating'], p['rating_count'], p.get('image', img_url), img_url, p['description'],
                        official_seller_id
                    ))
                create_product_variant(
                    cursor,
                    product_id=p['id'],
                    price=p['price'],
                    stock=p['quantity'],
                    sku=f"EC-P{p['id']}-DEF",
                    is_active=1,
                    is_default=1,
                )

        for _, c in COUPONS.items():
            if is_postgres:
                cursor.execute('''
                    INSERT INTO coupons (code, type, value, min_order, max_discount, description, is_active)
                    VALUES (%s, %s, %s, %s, %s, %s, 1)
                    ON CONFLICT (code) DO NOTHING
                ''', (c['code'], c['type'], c['value'], c['min_order'], c['max_discount'], c['description']))
            else:
                cursor.execute('''
                    INSERT OR IGNORE INTO coupons (code, type, value, min_order, max_discount, description, is_active)
                    VALUES (%s, %s, %s, %s, %s, %s, 1)
                ''', (c['code'], c['type'], c['value'], c['min_order'], c['max_discount'], c['description']))

        admin_emails = list(parse_admin_emails())
        if admin_emails:
            placeholders = ', '.join(['%s'] * len(admin_emails))
            cursor.execute(
                f"UPDATE users SET role = 'customer' WHERE role = 'admin' AND LOWER(email) NOT IN ({placeholders})",
                tuple(admin_emails),
            )
        conn.commit()
        logger.info("Development seed data verified.")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def print_status(custom_url=None):
    """Print applied and pending migrations."""
    migrations = discover_migrations()
    conn = get_db(custom_url)
    cursor = conn.cursor()
    try:
        applied = get_applied_versions(cursor)
        conn.commit()
    finally:
        conn.close()

    print("EasyCart Migration Status:")
    for version, name, _, _ in migrations:
        if version in applied:
            print(f"  [APPLIED] {version}_{name} (at {applied[version]['applied_at']})")
        else:
            print(f"  [PENDING] {version}_{name}")


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] easycart.migrate: %(message)s')
    args = list(argv if argv is not None else sys.argv[1:])
    cmd = args[0] if args else 'status'

    if cmd == 'status':
        print_status()
    elif cmd == 'backup':
        if _is_postgres_target():
            print("PostgreSQL target detected. Run: pg_dump --schema-only \"$DATABASE_URL\" > backup.sql")
        else:
            path = create_sqlite_backup()
            print(f"Backup created: {path}" if path else "No SQLite file found to back up.")
    elif cmd == 'up':
        confirm_backup = '--confirm-backup' in args
        auto_backup = '--no-backup' not in args
        applied = run_migrations(auto_backup=auto_backup, confirm_backup=confirm_backup)
        print(f"Applied migrations: {applied}" if applied else "No pending migrations.")
    elif cmd == 'seed-dev':
        seed_development_data()
        print("Development seed data applied.")
    elif cmd == 'cleanup-views':
        from .recommendations.signals import cleanup_expired_product_views
        conn = get_db()
        cursor = conn.cursor()
        try:
            removed = cleanup_expired_product_views(cursor)
            conn.commit()
            print(f"Cleaned up {removed} expired product view record(s).")
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        print("Usage: python -m Backend.migrate [status|backup|up|seed-dev|cleanup-views] [--confirm-backup] [--no-backup]")
        sys.exit(2)


if __name__ == '__main__':
    main()
