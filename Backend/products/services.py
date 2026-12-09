"""
EasyCart Product Lifecycle, Ownership, and Authoritative Variant Inventory Services.

Enforces:
- Single source of truth for product status ('draft', 'pending', 'active', 'rejected', 'inactive')
  and backward-compatible `is_active` flag.
- Single authoritative stock source (`product_variants.stock`) with synchronized
  `products.quantity` compatibility column.
- Server-side purchase eligibility (active product + approved/platform seller + active variant + stock).
"""
import json
import logging
from typing import Optional, Tuple, Dict, Any

logger = logging.getLogger('easycart.products.services')

VALID_PRODUCT_STATUSES = ('draft', 'pending', 'active', 'rejected', 'inactive')

ALLOWED_PRODUCT_TRANSITIONS = {
    'draft': {'pending', 'active', 'inactive'},
    'pending': {'active', 'rejected', 'inactive', 'draft'},
    'active': {'inactive', 'rejected', 'pending'},
    'rejected': {'pending', 'draft', 'active', 'inactive'},
    'inactive': {'active', 'draft', 'pending'},
}


def sync_product_status_and_active(
    status: Optional[str] = None,
    is_active: Any = None,
    existing_status: str = 'active',
    existing_active: int = 1,
) -> Tuple[str, int]:
    """Derive consistent (status, is_active) pair so the two fields never contradict."""
    if status is not None:
        norm_status = str(status).strip().lower()
        if norm_status not in VALID_PRODUCT_STATUSES:
            raise ValueError(
                f"Invalid product status '{status}'. Must be one of: {', '.join(VALID_PRODUCT_STATUSES)}"
            )
        return norm_status, (1 if norm_status == 'active' else 0)

    if is_active is not None:
        active_flag = 1 if is_active in (1, True, '1', 'true', 'True') else 0
        derived_status = 'active' if active_flag == 1 else 'inactive'
        return derived_status, active_flag

    norm_existing = str(existing_status or ('active' if existing_active else 'inactive')).strip().lower()
    if norm_existing not in VALID_PRODUCT_STATUSES:
        norm_existing = 'active' if existing_active else 'inactive'
    return norm_existing, (1 if norm_existing == 'active' else 0)


def get_official_seller_id(cursor) -> int:
    """Return the EasyCart Official platform seller ID, creating it idempotently if absent."""
    cursor.execute("SELECT id FROM seller_profiles WHERE is_platform = 1 LIMIT 1")
    row = cursor.fetchone()
    if row:
        return row['id'] if isinstance(row, dict) else row[0]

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
    row = cursor.fetchone()
    return row['id'] if isinstance(row, dict) else row[0]


def sync_product_quantity(cursor, product_id: int) -> int:
    """Synchronize products.quantity strictly from active product_variants.stock."""
    cursor.execute(
        """
        SELECT COUNT(*) AS cnt, COALESCE(SUM(CASE WHEN is_active = 1 THEN stock ELSE 0 END), 0) AS total_stock
        FROM product_variants
        WHERE product_id = %s
        """,
        (product_id,),
    )
    row = cursor.fetchone()
    cnt = row['cnt'] if isinstance(row, dict) else row[0]
    total_stock = int((row['total_stock'] if isinstance(row, dict) else row[1]) or 0)

    if cnt > 0:
        cursor.execute("UPDATE products SET quantity = %s WHERE id = %s", (total_stock, product_id))
        return total_stock

    cursor.execute("SELECT quantity FROM products WHERE id = %s", (product_id,))
    p = cursor.fetchone()
    return int((p['quantity'] if isinstance(p, dict) else p[0]) or 0) if p else 0


def _normalize_options_json(options: Any) -> str:
    if options is None:
        return '{}'
    if isinstance(options, str):
        stripped = options.strip()
        if not stripped:
            return '{}'
        parsed = json.loads(stripped)
        if not isinstance(parsed, dict):
            raise ValueError("Variant options must be a JSON object.")
        return json.dumps(parsed, sort_keys=True)
    if isinstance(options, dict):
        return json.dumps(options, sort_keys=True)
    raise ValueError("Variant options must be a dictionary or JSON object string.")


def create_product_variant(
    cursor,
    product_id: int,
    price: float,
    stock: int,
    sku: Optional[str] = None,
    options: Any = None,
    is_active: int = 1,
    is_default: int = 0,
) -> Dict[str, Any]:
    """Create a product variant and synchronize product-level stock."""
    if float(price) < 0:
        raise ValueError("Variant price cannot be negative.")
    if int(stock) < 0:
        raise ValueError("Variant stock cannot be negative.")

    options_json = _normalize_options_json(options)
    clean_sku = str(sku).strip() if sku else None
    if clean_sku == '':
        clean_sku = None

    if is_default:
        cursor.execute("UPDATE product_variants SET is_default = 0 WHERE product_id = %s", (product_id,))

    cursor.execute(
        """
        INSERT INTO product_variants (product_id, sku, options, price, stock, is_active, is_default)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (product_id, clean_sku, options_json, float(price), int(stock), 1 if is_active else 0, 1 if is_default else 0),
    )
    vid_row = cursor.fetchone()
    vid = vid_row['id'] if isinstance(vid_row, dict) else vid_row[0]

    sync_product_quantity(cursor, product_id)
    cursor.execute("SELECT * FROM product_variants WHERE id = %s", (vid,))
    return _deserialize_variant(cursor.fetchone())


def set_product_default_variant_stock(
    cursor,
    product_id: int,
    new_stock: int,
    new_price: Optional[float] = None,
    is_active: Optional[int] = None,
    sku: Optional[str] = None,
) -> int:
    """Central inventory mutation helper for updating default variant stock and syncing products.quantity."""
    if int(new_stock) < 0:
        raise ValueError("Quantity cannot be negative.")

    cursor.execute(
        "SELECT * FROM product_variants WHERE product_id = %s ORDER BY is_default DESC, id ASC LIMIT 1",
        (product_id,),
    )
    variant = cursor.fetchone()
    if not variant:
        cursor.execute("SELECT price, sku, is_active FROM products WHERE id = %s", (product_id,))
        prod = cursor.fetchone()
        if not prod:
            raise ValueError("Product not found.")
        p_price = float(new_price if new_price is not None else prod['price'])
        p_sku = sku or prod.get('sku') or f"EC-P{product_id}-DEF"
        p_active = is_active if is_active is not None else (prod.get('is_active') if prod.get('is_active') is not None else 1)
        create_product_variant(cursor, product_id, p_price, int(new_stock), sku=p_sku, is_active=p_active, is_default=1)
        return sync_product_quantity(cursor, product_id)

    updates = ["stock = %s", "updated_at = CURRENT_TIMESTAMP"]
    params = [int(new_stock)]
    if new_price is not None:
        if float(new_price) < 0:
            raise ValueError("Price cannot be negative.")
        updates.append("price = %s")
        params.append(float(new_price))
    if is_active is not None:
        updates.append("is_active = %s")
        params.append(1 if is_active else 0)
    if sku is not None and str(sku).strip():
        updates.append("sku = %s")
        params.append(str(sku).strip())

    params.append(variant['id'])
    cursor.execute(f"UPDATE product_variants SET {', '.join(updates)} WHERE id = %s", tuple(params))
    return sync_product_quantity(cursor, product_id)


def deduct_variant_stock_atomic(cursor, product_id: int, variant_id: Optional[int], qty: int) -> bool:
    """Atomically deduct stock from product_variants and synchronize products.quantity."""
    if int(qty) <= 0:
        return False

    target_vid = variant_id
    if target_vid is None:
        cursor.execute(
            """
            SELECT id FROM product_variants
            WHERE product_id = %s AND is_active = 1
            ORDER BY is_default DESC, id ASC LIMIT 1
            """,
            (product_id,),
        )
        row = cursor.fetchone()
        if not row:
            return False
        target_vid = row['id'] if isinstance(row, dict) else row[0]

    cursor.execute(
        """
        UPDATE product_variants
        SET stock = stock - %s, updated_at = CURRENT_TIMESTAMP
        WHERE id = %s AND product_id = %s AND is_active = 1 AND stock >= %s
        """,
        (int(qty), target_vid, product_id, int(qty)),
    )
    if cursor.rowcount == 0:
        return False

    sync_product_quantity(cursor, product_id)
    return True


def restore_variant_stock_atomic(cursor, product_id: int, variant_id: Optional[int], qty: int) -> bool:
    """Restore stock to product_variants (e.g. on order cancellation) and sync products.quantity."""
    if int(qty) <= 0:
        return False

    target_vid = variant_id
    if target_vid is None:
        cursor.execute(
            "SELECT id FROM product_variants WHERE product_id = %s ORDER BY is_default DESC, id ASC LIMIT 1",
            (product_id,),
        )
        row = cursor.fetchone()
        if not row:
            return False
        target_vid = row['id'] if isinstance(row, dict) else row[0]

    cursor.execute(
        """
        UPDATE product_variants
        SET stock = stock + %s, updated_at = CURRENT_TIMESTAMP
        WHERE id = %s AND product_id = %s
        """,
        (int(qty), target_vid, product_id),
    )
    if cursor.rowcount == 0:
        return False

    sync_product_quantity(cursor, product_id)
    return True


def _deserialize_variant(row) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    v = dict(row)
    raw_opts = v.get('options')
    if isinstance(raw_opts, str):
        try:
            v['options'] = json.loads(raw_opts)
        except Exception:
            v['options'] = {}
    elif raw_opts is None:
        v['options'] = {}
    return v


def get_variants_for_product(cursor, product_id: int, include_inactive: bool = False) -> list:
    query = "SELECT * FROM product_variants WHERE product_id = %s"
    if not include_inactive:
        query += " AND is_active = 1"
    query += " ORDER BY is_default DESC, id ASC"
    cursor.execute(query, (product_id,))
    return [_deserialize_variant(r) for r in cursor.fetchall()]


def check_product_purchasable(
    cursor,
    product_id: int,
    variant_id: Optional[int] = None,
    req_qty: int = 1,
) -> Tuple[bool, Optional[str], Optional[Dict[str, Any]]]:
    """Enforce complete server-side purchase eligibility for product, seller, variant, and stock."""
    cursor.execute(
        """
        SELECT p.*, sp.id AS sp_id, sp.store_name AS seller_name,
               sp.status AS seller_status, sp.is_platform AS seller_is_platform
        FROM products p
        LEFT JOIN seller_profiles sp ON p.seller_id = sp.id
        WHERE p.id = %s
        """,
        (product_id,),
    )
    prod = cursor.fetchone()
    if not prod:
        return False, f"Product ID {product_id} is no longer available.", None

    prod_status = (prod.get('status') or ('active' if prod.get('is_active', 1) else 'inactive')).lower()
    prod_active = prod.get('is_active')
    if prod_active is None:
        prod_active = 1

    if prod_status != 'active' or prod_active != 1:
        return False, f"'{prod['name']}' is currently unavailable for purchase.", None

    if not prod.get('sp_id'):
        return False, f"'{prod['name']}' has no valid seller assigned.", None

    is_platform = int(prod.get('seller_is_platform') or 0) == 1
    seller_status = (prod.get('seller_status') or '').lower()
    if not is_platform and seller_status != 'approved':
        return False, f"'{prod['name']}' is currently unavailable because its seller is not active.", None

    # Resolve variant
    cursor.execute("SELECT COUNT(*) FROM product_variants WHERE product_id = %s", (product_id,))
    has_variants = cursor.fetchone()[0] > 0

    resolved_variant = None
    if variant_id is not None:
        try:
            vid_int = int(variant_id)
        except (TypeError, ValueError):
            return False, f"Invalid variant selected for '{prod['name']}'.", None

        cursor.execute(
            "SELECT * FROM product_variants WHERE id = %s AND product_id = %s",
            (vid_int, product_id),
        )
        v_row = cursor.fetchone()
        if not v_row:
            return False, f"Selected variant does not belong to '{prod['name']}'.", None
        if int(v_row.get('is_active') or 0) != 1:
            return False, f"Selected variant for '{prod['name']}' is currently inactive.", None
        resolved_variant = _deserialize_variant(v_row)
    elif has_variants:
        cursor.execute(
            """
            SELECT * FROM product_variants
            WHERE product_id = %s AND is_active = 1
            ORDER BY is_default DESC, id ASC LIMIT 1
            """,
            (product_id,),
        )
        v_row = cursor.fetchone()
        if not v_row:
            return False, f"'{prod['name']}' has no active variants available.", None
        resolved_variant = _deserialize_variant(v_row)

    if resolved_variant:
        available_stock = int(resolved_variant['stock'] or 0)
        unit_price = float(resolved_variant['price'])
        variant_sku = resolved_variant.get('sku')
        variant_opts = json.dumps(resolved_variant.get('options') or {}, sort_keys=True)
        resolved_vid = resolved_variant['id']
    else:
        available_stock = int(prod.get('quantity') or 0)
        unit_price = float(prod['price'])
        variant_sku = prod.get('sku')
        variant_opts = '{}'
        resolved_vid = None

    if available_stock < req_qty:
        return False, f"'{prod['name']}' has only {available_stock} units available.", None

    return True, None, {
        'product_id': prod['id'],
        'variant_id': resolved_vid,
        'variant_sku': variant_sku,
        'variant_options': variant_opts,
        'name': prod['name'],
        'price': unit_price,
        'stock': available_stock,
        'category': prod['category'],
        'image': prod.get('image') or prod.get('image_url'),
        'image_url': prod.get('image_url') or prod.get('image'),
        'seller_id': prod.get('seller_id'),
        'seller_name': prod.get('seller_name'),
    }
