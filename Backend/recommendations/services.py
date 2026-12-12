"""
EasyCart Recommendation Scoring & Ranking Service (Phase 2B).

Pure backend business logic (no Flask request/response coupling).
All strategies share a single centralized eligibility + purchasable-variant filter:
- products.status = 'active' AND products.is_active = 1
- seller_profiles.is_platform = 1 OR seller_profiles.status = 'approved'
- At least one active variant (product_variants.is_active = 1 AND stock > 0)

Uses parameterized SQL compatible with both SQLite and PostgreSQL, with batch
variant hydration to avoid N+1 queries.
"""
import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from ..products.services import _deserialize_variant

DEFAULT_LIMIT = 8
MAX_LIMIT = 20
TRENDING_WINDOW_DAYS = 14
POPULAR_WINDOW_DAYS = 90
PERSONALIZED_VIEW_WINDOW_DAYS = 30

# Eligible order statuses for popularity, trending, and co-purchase signals
EXCLUDED_ORDER_STATUSES = ('Cancelled', 'Returned', 'Refunded', 'Failed')

# Centralized, documented deterministic scoring weights
SCORING_WEIGHTS = {
    'related': {
        'nested_category': 40.0,
        'subcategory': 25.0,
        'category': 15.0,
        'co_purchase': 25.0,
        'price_proximity': 10.0,
        'rating_quality': 10.0,
    },
    'trending': {
        'recent_order_units': 60.0,
        'unique_viewers': 40.0,
    },
    'popular': {
        'order_units': 55.0,
        'unique_viewers': 25.0,
        'rating_quality': 20.0,
    },
    'personalized': {
        'order_category_affinity': 40.0,
        'view_category_affinity': 30.0,
        'co_purchase_with_history': 20.0,
        'rating_quality': 10.0,
    },
}

ELIGIBLE_PRODUCT_WHERE = """
    COALESCE(p.status, 'active') = 'active'
    AND COALESCE(p.is_active, 1) = 1
    AND (sp.is_platform = 1 OR sp.status = 'approved')
    AND EXISTS (
        SELECT 1 FROM product_variants pv
        WHERE pv.product_id = p.id AND pv.is_active = 1 AND pv.stock > 0
    )
"""


def _hydrate_eligible_products(cursor, rows) -> List[Dict[str, Any]]:
    """Convert product rows to dicts and batch-load purchasable variants (no N+1)."""
    products: List[Dict[str, Any]] = []
    product_ids: List[int] = []
    for r in rows:
        p = dict(r)
        if p.get('gallery_images') and isinstance(p['gallery_images'], str):
            try:
                p['gallery_images'] = json.loads(p['gallery_images'])
            except Exception:
                p['gallery_images'] = []
        elif not p.get('gallery_images'):
            p['gallery_images'] = []
        p['variants'] = []
        products.append(p)
        product_ids.append(p['id'])

    if product_ids:
        placeholders = ', '.join(['%s'] * len(product_ids))
        cursor.execute(
            f"""
            SELECT * FROM product_variants
            WHERE product_id IN ({placeholders})
              AND is_active = 1 AND stock > 0
            ORDER BY is_default DESC, id ASC
            """,
            tuple(product_ids),
        )
        by_pid: Dict[int, List[Dict[str, Any]]] = {}
        for vr in cursor.fetchall():
            dv = _deserialize_variant(vr)
            by_pid.setdefault(dv['product_id'], []).append(dv)
        for p in products:
            p['variants'] = by_pid.get(p['id'], [])

    # Defensive filter: ensure every returned product has at least one purchasable variant
    return [p for p in products if len(p['variants']) > 0]


def _fetch_all_eligible_products(cursor, exclude_ids: Optional[set] = None) -> List[Dict[str, Any]]:
    cursor.execute(
        f"""
        SELECT p.*, sp.store_name AS seller_name, sp.is_platform AS seller_is_platform
        FROM products p
        INNER JOIN seller_profiles sp ON p.seller_id = sp.id
        WHERE {ELIGIBLE_PRODUCT_WHERE}
        ORDER BY p.id ASC
        """
    )
    rows = cursor.fetchall()
    if exclude_ids:
        rows = [r for r in rows if r['id'] not in exclude_ids]
    return _hydrate_eligible_products(cursor, rows)


def _rating_quality_norm(product: Dict[str, Any]) -> float:
    rating = float(product.get('rating') or 4.0)
    rating_count = int(product.get('rating_count') or 0)
    rate_part = min(1.0, max(0.0, rating / 5.0))
    count_part = min(1.0, math.log1p(max(0, rating_count)) / 5.0)
    return 0.7 * rate_part + 0.3 * count_part


def _attach_reason(product: Dict[str, Any], score: float, code: str, label: str, signals: List[str]) -> Dict[str, Any]:
    item = dict(product)
    item['score'] = round(score, 4)
    item['match_reason'] = {
        'code': code,
        'label': label,
        'signals': signals,
    }
    return item


# ---------------------------------------------------------------------------
# A. Related Products
# ---------------------------------------------------------------------------

def get_related_recommendations(cursor, product_id: int, limit: int = DEFAULT_LIMIT) -> Optional[List[Dict[str, Any]]]:
    """Return related eligible products scored by category hierarchy, co-purchase, price band, and rating.
    Returns None if product_id does not exist.
    """
    cursor.execute("SELECT * FROM products WHERE id = %s", (product_id,))
    target = cursor.fetchone()
    if not target:
        return None

    candidates = _fetch_all_eligible_products(cursor, exclude_ids={product_id})
    if not candidates:
        return []

    # Co-purchase counts from valid orders
    excl_ph = ', '.join(['%s'] * len(EXCLUDED_ORDER_STATUSES))
    cursor.execute(
        f"""
        SELECT oi2.product_id, COUNT(DISTINCT oi2.order_id) AS co_orders
        FROM order_items oi1
        INNER JOIN order_items oi2 ON oi1.order_id = oi2.order_id AND oi2.product_id != oi1.product_id
        INNER JOIN orders o ON oi1.order_id = o.id
        WHERE oi1.product_id = %s
          AND o.status NOT IN ({excl_ph})
          AND COALESCE(o.payment_status, 'Pending') NOT IN ({excl_ph})
        GROUP BY oi2.product_id
        """,
        (product_id, *EXCLUDED_ORDER_STATUSES, *EXCLUDED_ORDER_STATUSES),
    )
    co_counts = {r['product_id']: int(r['co_orders'] or 0) for r in cursor.fetchall()}
    max_co = max(co_counts.values()) if co_counts else 1

    w = SCORING_WEIGHTS['related']
    target_price = max(1.0, float(target.get('price') or 1.0))
    target_cat = (target.get('category') or '').strip().lower()

    scored: List[Dict[str, Any]] = []
    for p in candidates:
        signals: List[str] = []
        score = 0.0

        if target.get('nested_category_id') and p.get('nested_category_id') == target.get('nested_category_id'):
            score += w['nested_category']
            signals.append('same_nested_category')
        elif target.get('subcategory_id') and p.get('subcategory_id') == target.get('subcategory_id'):
            score += w['subcategory']
            signals.append('same_subcategory')
        elif (target.get('category_id') and p.get('category_id') == target.get('category_id')) or (
            target_cat and (p.get('category') or '').strip().lower() == target_cat
        ):
            score += w['category']
            signals.append('same_category')

        co = co_counts.get(p['id'], 0)
        if co > 0:
            score += w['co_purchase'] * min(1.0, co / max(1, max_co))
            signals.append('co_purchased')

        # Exclude completely unrelated products so we never pad with random items
        if not signals:
            continue

        p_price = float(p.get('price') or 0.0)
        rel_diff = abs(p_price - target_price) / target_price
        if rel_diff <= 0.5:
            score += w['price_proximity'] * (1.0 - rel_diff / 0.5)
            signals.append('similar_price_band')

        score += w['rating_quality'] * _rating_quality_norm(p)

        code = '_'.join(signals[:2])
        label = 'Frequently bought with this item' if 'co_purchased' in signals else f"Related in {p.get('category')}"
        scored.append(_attach_reason(p, score, code, label, signals))

    scored.sort(key=lambda x: (-x['score'], -float(x.get('rating') or 0), x['id']))
    return scored[:limit]


# ---------------------------------------------------------------------------
# B. Recently Viewed Products
# ---------------------------------------------------------------------------

def get_recently_viewed_recommendations(
    cursor,
    user_id: Optional[int] = None,
    session_key: Optional[str] = None,
    limit: int = DEFAULT_LIMIT,
) -> List[Dict[str, Any]]:
    """Return deduplicated recently viewed eligible products for the caller only."""
    if user_id is not None:
        cursor.execute(
            """
            SELECT product_id, MAX(viewed_at) AS last_viewed, MAX(id) AS last_id
            FROM product_views
            WHERE user_id = %s
            GROUP BY product_id
            ORDER BY last_viewed DESC, last_id DESC
            LIMIT %s
            """,
            (user_id, limit * 3),
        )
    elif session_key:
        cursor.execute(
            """
            SELECT product_id, MAX(viewed_at) AS last_viewed, MAX(id) AS last_id
            FROM product_views
            WHERE session_key = %s AND user_id IS NULL
            GROUP BY product_id
            ORDER BY last_viewed DESC, last_id DESC
            LIMIT %s
            """,
            (session_key, limit * 3),
        )
    else:
        return []

    view_rows = cursor.fetchall()
    if not view_rows:
        return []

    ordered_pids = [r['product_id'] for r in view_rows]
    eligible_map = {p['id']: p for p in _fetch_all_eligible_products(cursor)}

    results: List[Dict[str, Any]] = []
    for idx, pid in enumerate(ordered_pids):
        if pid in eligible_map:
            recency_score = max(1.0, float(len(ordered_pids) - idx))
            results.append(_attach_reason(
                eligible_map[pid],
                recency_score,
                'recently_viewed',
                'Recently viewed by you',
                ['recently_viewed'],
            ))
            if len(results) >= limit:
                break
    return results


# ---------------------------------------------------------------------------
# C. Trending Products
# ---------------------------------------------------------------------------

def get_trending_recommendations(
    cursor,
    limit: int = DEFAULT_LIMIT,
    eligible_candidates: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Rank eligible products by recent deduplicated unique viewers and recent order velocity."""
    cutoff_str = (datetime.now(timezone.utc) - timedelta(days=TRENDING_WINDOW_DAYS)).strftime('%Y-%m-%d %H:%M:%S')

    cursor.execute(
        """
        SELECT product_id,
               COUNT(DISTINCT COALESCE(CAST(user_id AS TEXT), session_key)) AS unique_viewers
        FROM product_views
        WHERE viewed_at >= %s
          AND (user_id IS NOT NULL OR session_key IS NOT NULL)
        GROUP BY product_id
        """,
        (cutoff_str,),
    )
    view_counts = {r['product_id']: int(r['unique_viewers'] or 0) for r in cursor.fetchall()}

    excl_ph = ', '.join(['%s'] * len(EXCLUDED_ORDER_STATUSES))
    cursor.execute(
        f"""
        SELECT oi.product_id, COALESCE(SUM(oi.quantity), 0) AS recent_units
        FROM order_items oi
        INNER JOIN orders o ON oi.order_id = o.id
        WHERE o.created_at >= %s
          AND o.status NOT IN ({excl_ph})
          AND COALESCE(o.payment_status, 'Pending') NOT IN ({excl_ph})
        GROUP BY oi.product_id
        """,
        (cutoff_str, *EXCLUDED_ORDER_STATUSES, *EXCLUDED_ORDER_STATUSES),
    )
    order_units = {r['product_id']: int(r['recent_units'] or 0) for r in cursor.fetchall()}

    candidates = eligible_candidates if eligible_candidates is not None else _fetch_all_eligible_products(cursor)
    if not candidates:
        return []

    max_views = max(view_counts.values()) if view_counts else 1
    max_units = max(order_units.values()) if order_units else 1
    w = SCORING_WEIGHTS['trending']

    scored: List[Dict[str, Any]] = []
    for p in candidates:
        pid = p['id']
        uv = view_counts.get(pid, 0)
        ru = order_units.get(pid, 0)
        if uv == 0 and ru == 0:
            continue

        norm_u = ru / max(1, max_units) if ru > 0 else 0.0
        norm_v = uv / max(1, max_views) if uv > 0 else 0.0
        score = w['recent_order_units'] * norm_u + w['unique_viewers'] * norm_v

        signals: List[str] = []
        if ru > 0:
            signals.append('recent_purchases')
        if uv > 0:
            signals.append('recent_unique_views')

        scored.append(_attach_reason(
            p,
            score,
            'trending_now',
            f'Trending over the last {TRENDING_WINDOW_DAYS} days',
            signals,
        ))

    scored.sort(key=lambda x: (-x['score'], -view_counts.get(x['id'], 0), x['id']))
    return scored[:limit]


# ---------------------------------------------------------------------------
# D. Popular Products
# ---------------------------------------------------------------------------

def get_popular_recommendations(
    cursor,
    limit: int = DEFAULT_LIMIT,
    eligible_candidates: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Rank eligible products using bounded-window valid orders, unique views, and rating quality."""
    cutoff_str = (datetime.now(timezone.utc) - timedelta(days=POPULAR_WINDOW_DAYS)).strftime('%Y-%m-%d %H:%M:%S')
    excl_ph = ', '.join(['%s'] * len(EXCLUDED_ORDER_STATUSES))

    cursor.execute(
        f"""
        SELECT oi.product_id, COALESCE(SUM(oi.quantity), 0) AS units_sold
        FROM order_items oi
        INNER JOIN orders o ON oi.order_id = o.id
        WHERE o.created_at >= %s
          AND o.status NOT IN ({excl_ph})
          AND COALESCE(o.payment_status, 'Pending') NOT IN ({excl_ph})
        GROUP BY oi.product_id
        """,
        (cutoff_str, *EXCLUDED_ORDER_STATUSES, *EXCLUDED_ORDER_STATUSES),
    )
    sales = {r['product_id']: int(r['units_sold'] or 0) for r in cursor.fetchall()}

    cursor.execute(
        """
        SELECT product_id,
               COUNT(DISTINCT COALESCE(CAST(user_id AS TEXT), session_key)) AS unique_viewers
        FROM product_views
        WHERE viewed_at >= %s
          AND (user_id IS NOT NULL OR session_key IS NOT NULL)
        GROUP BY product_id
        """,
        (cutoff_str,),
    )
    views = {r['product_id']: int(r['unique_viewers'] or 0) for r in cursor.fetchall()}

    candidates = eligible_candidates if eligible_candidates is not None else _fetch_all_eligible_products(cursor)
    if not candidates:
        return []

    max_sales = max(sales.values()) if sales else 1
    max_views = max(views.values()) if views else 1
    w = SCORING_WEIGHTS['popular']

    scored: List[Dict[str, Any]] = []
    for p in candidates:
        pid = p['id']
        s_cnt = sales.get(pid, 0)
        v_cnt = views.get(pid, 0)
        norm_s = (s_cnt / max(1, max_sales)) if s_cnt > 0 else 0.0
        norm_v = (v_cnt / max(1, max_views)) if v_cnt > 0 else 0.0
        norm_r = _rating_quality_norm(p)

        score = w['order_units'] * norm_s + w['unique_viewers'] * norm_v + w['rating_quality'] * norm_r
        signals: List[str] = []
        if s_cnt > 0:
            signals.append('verified_orders')
        if v_cnt > 0:
            signals.append('customer_views')
        signals.append('customer_rating')

        scored.append(_attach_reason(
            p,
            score,
            'popular_choice',
            'Popular among EasyCart shoppers',
            signals,
        ))

    scored.sort(key=lambda x: (-x['score'], -sales.get(x['id'], 0), x['id']))
    return scored[:limit]


# ---------------------------------------------------------------------------
# E. Category Recommendations
# ---------------------------------------------------------------------------

def get_category_recommendations(
    cursor,
    category_id: int,
    exclude_product_id: Optional[int] = None,
    limit: int = DEFAULT_LIMIT,
) -> Optional[List[Dict[str, Any]]]:
    """Recommend eligible products within a category/subcategory hierarchy."""
    cursor.execute("SELECT id, name, is_active FROM categories WHERE id = %s", (category_id,))
    cat = cursor.fetchone()
    if not cat or int(cat.get('is_active') if cat.get('is_active') is not None else 1) != 1:
        return None

    # Collect category_id and all active descendant category IDs (3-level hierarchy)
    cursor.execute("SELECT id, parent_id FROM categories WHERE is_active = 1")
    children_map: Dict[Optional[int], List[int]] = {}
    for row in cursor.fetchall():
        children_map.setdefault(row.get('parent_id'), []).append(row['id'])

    subtree_ids = {category_id}
    queue = [category_id]
    while queue:
        curr = queue.pop(0)
        for child_id in children_map.get(curr, []):
            if child_id not in subtree_ids:
                subtree_ids.add(child_id)
                queue.append(child_id)

    cat_name_lower = (cat.get('name') or '').strip().lower()
    exclude_set = {exclude_product_id} if exclude_product_id else set()
    popular_pool = get_popular_recommendations(cursor, limit=200)

    results: List[Dict[str, Any]] = []
    for p in popular_pool:
        if p['id'] in exclude_set:
            continue
        in_subtree = (
            p.get('category_id') in subtree_ids
            or p.get('subcategory_id') in subtree_ids
            or p.get('nested_category_id') in subtree_ids
            or (cat_name_lower and (p.get('category') or '').strip().lower() == cat_name_lower)
        )
        if in_subtree:
            results.append(_attach_reason(
                p,
                float(p.get('score') or 0.0),
                'category_top_pick',
                f"Top rated in {cat['name']}",
                ['category_match', 'popularity'],
            ))
            if len(results) >= limit:
                break

    return results


# ---------------------------------------------------------------------------
# F. Frequently Bought Together
# ---------------------------------------------------------------------------

def get_frequently_bought_together(cursor, product_id: int, limit: int = DEFAULT_LIMIT) -> Optional[List[Dict[str, Any]]]:
    """Return eligible products co-purchased with product_id in valid non-cancelled orders."""
    cursor.execute("SELECT id FROM products WHERE id = %s", (product_id,))
    if not cursor.fetchone():
        return None

    excl_ph = ', '.join(['%s'] * len(EXCLUDED_ORDER_STATUSES))
    cursor.execute(
        f"""
        SELECT oi2.product_id,
               COUNT(DISTINCT oi2.order_id) AS co_order_count,
               SUM(oi2.quantity) AS co_units
        FROM order_items oi1
        INNER JOIN order_items oi2 ON oi1.order_id = oi2.order_id AND oi2.product_id != oi1.product_id
        INNER JOIN orders o ON oi1.order_id = o.id
        WHERE oi1.product_id = %s
          AND o.status NOT IN ({excl_ph})
          AND COALESCE(o.payment_status, 'Pending') NOT IN ({excl_ph})
        GROUP BY oi2.product_id
        ORDER BY co_order_count DESC, co_units DESC, oi2.product_id ASC
        """,
        (product_id, *EXCLUDED_ORDER_STATUSES, *EXCLUDED_ORDER_STATUSES),
    )
    co_rows = cursor.fetchall()
    if not co_rows:
        return []

    eligible_map = {p['id']: p for p in _fetch_all_eligible_products(cursor, exclude_ids={product_id})}
    max_co = max(int(r['co_order_count']) for r in co_rows) or 1

    results: List[Dict[str, Any]] = []
    for r in co_rows:
        pid = r['product_id']
        if pid not in eligible_map:
            continue
        co_cnt = int(r['co_order_count'] or 0)
        score = 100.0 * (co_cnt / max(1, max_co))
        results.append(_attach_reason(
            eligible_map[pid],
            score,
            'frequently_bought_together',
            f'Bought together in {co_cnt} order(s)',
            ['order_co_occurrence'],
        ))
        if len(results) >= limit:
            break

    return results


# ---------------------------------------------------------------------------
# G. Personalized Recommendations (Authenticated Only + Cold-Start Fallback)
# ---------------------------------------------------------------------------

def get_personalized_recommendations(
    cursor,
    user_id: Optional[int] = None,
    limit: int = DEFAULT_LIMIT,
) -> Dict[str, Any]:
    """Return personalized recommendations strictly from authenticated user's own history.
    Anonymous callers or users with no history receive a safe cold-start fallback.
    """
    candidates = _fetch_all_eligible_products(cursor)
    if user_id is None:
        fallback = get_trending_recommendations(cursor, limit=limit, eligible_candidates=candidates)
        if len(fallback) < limit:
            seen = {p['id'] for p in fallback}
            for p in get_popular_recommendations(cursor, limit=limit, eligible_candidates=candidates):
                if p['id'] not in seen:
                    fallback.append(p)
                    seen.add(p['id'])
                if len(fallback) >= limit:
                    break
        return {'personalized': False, 'cold_start': True, 'recommendations': fallback[:limit]}

    excl_ph = ', '.join(['%s'] * len(EXCLUDED_ORDER_STATUSES))
    cursor.execute(
        f"""
        SELECT DISTINCT oi.product_id, p.category, p.category_id, p.subcategory_id
        FROM orders o
        INNER JOIN order_items oi ON o.id = oi.order_id
        LEFT JOIN products p ON oi.product_id = p.id
        WHERE o.user_id = %s
          AND o.status NOT IN ({excl_ph})
          AND COALESCE(o.payment_status, 'Pending') NOT IN ({excl_ph})
        """,
        (user_id, *EXCLUDED_ORDER_STATUSES, *EXCLUDED_ORDER_STATUSES),
    )
    purchased_rows = cursor.fetchall()

    view_cutoff = (datetime.now(timezone.utc) - timedelta(days=PERSONALIZED_VIEW_WINDOW_DAYS)).strftime('%Y-%m-%d %H:%M:%S')
    cursor.execute(
        """
        SELECT pv.product_id, p.category, p.category_id, p.subcategory_id
        FROM product_views pv
        INNER JOIN products p ON pv.product_id = p.id
        WHERE pv.user_id = %s AND pv.viewed_at >= %s
        """,
        (user_id, view_cutoff),
    )
    viewed_rows = cursor.fetchall()

    if not purchased_rows and not viewed_rows:
        fallback = get_trending_recommendations(cursor, limit=limit, eligible_candidates=candidates)
        if len(fallback) < limit:
            seen = {p['id'] for p in fallback}
            for p in get_popular_recommendations(cursor, limit=limit, eligible_candidates=candidates):
                if p['id'] not in seen:
                    fallback.append(p)
                    seen.add(p['id'])
                if len(fallback) >= limit:
                    break
        return {'personalized': False, 'cold_start': True, 'recommendations': fallback[:limit]}

    purchased_pids = {r['product_id'] for r in purchased_rows}
    order_cats = {(r.get('category') or '').strip().lower() for r in purchased_rows if r.get('category')}
    order_cat_ids = {r.get('category_id') for r in purchased_rows if r.get('category_id')}
    view_cats = {(r.get('category') or '').strip().lower() for r in viewed_rows if r.get('category')}
    view_cat_ids = {r.get('category_id') for r in viewed_rows if r.get('category_id')}

    # Co-purchase candidates based on user's past orders
    co_pids = set()
    if purchased_pids:
        p_ph = ', '.join(['%s'] * len(purchased_pids))
        cursor.execute(
            f"""
            SELECT DISTINCT oi2.product_id
            FROM order_items oi1
            INNER JOIN order_items oi2 ON oi1.order_id = oi2.order_id
            INNER JOIN orders o ON oi1.order_id = o.id
            WHERE oi1.product_id IN ({p_ph})
              AND o.status NOT IN ({excl_ph})
              AND COALESCE(o.payment_status, 'Pending') NOT IN ({excl_ph})
            """,
            (*list(purchased_pids), *EXCLUDED_ORDER_STATUSES, *EXCLUDED_ORDER_STATUSES),
        )
        co_pids = {r['product_id'] for r in cursor.fetchall()}

    w = SCORING_WEIGHTS['personalized']
    scored: List[Dict[str, Any]] = []

    for p in candidates:
        pid = p['id']
        p_cat = (p.get('category') or '').strip().lower()
        p_cid = p.get('category_id')
        score = 0.0
        signals: List[str] = []

        if (p_cat and p_cat in order_cats) or (p_cid and p_cid in order_cat_ids):
            score += w['order_category_affinity']
            signals.append('purchase_category_affinity')
        if (p_cat and p_cat in view_cats) or (p_cid and p_cid in view_cat_ids):
            score += w['view_category_affinity']
            signals.append('viewed_category_affinity')
        if pid in co_pids and pid not in purchased_pids:
            score += w['co_purchase_with_history']
            signals.append('complements_past_order')

        if not signals:
            continue

        score += w['rating_quality'] * _rating_quality_norm(p)
        scored.append(_attach_reason(
            p,
            score,
            'personalized_for_you',
            'Picked based on your browsing and order history',
            signals,
        ))

    scored.sort(key=lambda x: (-x['score'], -float(x.get('rating') or 0), x['id']))
    results = scored[:limit]

    # Top up with popular fallback if personalized matches < limit
    if len(results) < limit:
        seen = {p['id'] for p in results}
        for p in get_popular_recommendations(cursor, limit=limit, eligible_candidates=candidates):
            if p['id'] not in seen:
                results.append(p)
                seen.add(p['id'])
            if len(results) >= limit:
                break

    return {'personalized': True, 'cold_start': False, 'recommendations': results[:limit]}
