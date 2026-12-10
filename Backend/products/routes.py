"""
EasyCart Products & Categories Blueprint.
Handles catalog browsing, filtering, search, category hierarchy,
and administrative product management.
"""
import time
import json
import secrets
import logging
from flask import Blueprint, request, jsonify, session
from ..database.connection import get_db
from ..common.security import admin_required, login_required, is_admin_email, log_admin_action
from .services import (
    VALID_PRODUCT_STATUSES,
    sync_product_status_and_active,
    get_official_seller_id,
    sync_product_quantity,
    create_product_variant,
    set_product_default_variant_stock,
    get_variants_for_product,
    _deserialize_variant,
)
from .cloudinary_service import is_cloudinary_configured, upload_to_cloudinary

logger = logging.getLogger('easycart.products')

products_bp = Blueprint('products', __name__)

DEFAULT_CATEGORIES = [
    "Electronics",
    "Fashion",
    "Home & Kitchen",
    "Grocery",
    "Beauty & Personal Care",
    "Books & Stationery",
    "Sports & Fitness",
    "Toys & Accessories"
]

@products_bp.route('/api/categories', methods=['GET'])
def get_categories():
    """Return list of departments."""
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT name FROM categories WHERE parent_id IS NULL AND is_active = 1 ORDER BY display_order ASC, name ASC")
        rows = cursor.fetchall()
        if rows:
            cats = [r['name'] for r in rows]
            conn.close()
            return jsonify(cats)
    except Exception:
        pass
    conn.close()
    return jsonify(DEFAULT_CATEGORIES)

@products_bp.route('/api/categories/tree', methods=['GET'])
def get_category_tree():
    """Return nested category tree for navigation and filtering."""
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute('''
            SELECT id, name, slug, parent_id, description, image_url, display_order, is_active
            FROM categories
            WHERE is_active = 1
            ORDER BY display_order ASC, name ASC
        ''')
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()

        def build_tree(items, parent_id=None):
            branch = []
            for item in items:
                if item.get('parent_id') == parent_id:
                    node = dict(item)
                    node['children'] = build_tree(items, item['id'])
                    branch.append(node)
            return branch

        tree = build_tree(rows, None)
        return jsonify(tree)
    except Exception as e:
        conn.close()
        logger.warning(f"Falling back to basic categories tree: {e}")
        flat = [{"id": i+1, "name": c, "slug": c.lower().replace(' ', '-'), "parent_id": None, "children": []} for i, c in enumerate(DEFAULT_CATEGORIES)]
        return jsonify(flat)

@products_bp.route('/api/products', methods=['GET'])
def get_products():
    """Retrieve catalog products with comprehensive filtering and sorting."""
    try:
        category = request.args.get('category')
        category_id = request.args.get('category_id', type=int)
        subcategory_id = request.args.get('subcategory_id', type=int)
        supplier_id = request.args.get('supplier_id', type=int)
        search = request.args.get('search', '').strip().lower()
        sort_by = request.args.get('sort', 'default')
        in_stock_only = request.args.get('in_stock', 'false').lower() == 'true'
        min_price = request.args.get('min_price', type=float)
        max_price = request.args.get('max_price', type=float)
        include_inactive_req = request.args.get('include_inactive', 'false').lower() == 'true'
        is_admin = (
            session.get('user_role') == 'admin'
            and is_admin_email(session.get('user_email') or '')
        )
        include_inactive = include_inactive_req and is_admin

        conn = get_db()
        cursor = conn.cursor()

        query = '''
            SELECT p.*, sp.store_name AS seller_name, sp.is_platform AS seller_is_platform, sp.status AS seller_status
            FROM products p
            LEFT JOIN seller_profiles sp ON p.seller_id = sp.id
            WHERE 1=1
        '''
        params = []

        if not include_inactive:
            query += " AND COALESCE(p.status, 'active') = 'active' AND COALESCE(p.is_active, 1) = 1"
            query += " AND (sp.is_platform = 1 OR sp.status = 'approved')"

        if category_id is not None:
            query += ' AND (p.category_id = %s OR p.subcategory_id = %s OR p.nested_category_id = %s)'
            params.extend([category_id, category_id, category_id])

        if subcategory_id is not None:
            query += ' AND (p.subcategory_id = %s OR p.nested_category_id = %s)'
            params.extend([subcategory_id, subcategory_id])

        if supplier_id is not None:
            query += ' AND p.supplier_id = %s'
            params.append(supplier_id)

        if category and category.lower() != 'all':
            query += ' AND LOWER(p.category) = LOWER(%s)'
            params.append(category)

        if search:
            query += ' AND (LOWER(p.name) LIKE %s OR LOWER(p.description) LIKE %s)'
            params.extend([f'%{search}%', f'%{search}%'])

        if in_stock_only:
            query += ' AND p.quantity > 0'

        if min_price is not None:
            query += ' AND p.price >= %s'
            params.append(min_price)

        if max_price is not None:
            query += ' AND p.price <= %s'
            params.append(max_price)

        if sort_by == 'price_asc':
            query += ' ORDER BY p.price ASC'
        elif sort_by == 'price_desc':
            query += ' ORDER BY p.price DESC'
        elif sort_by == 'discount':
            query += ' ORDER BY ((p.original_price - p.price) / NULLIF(p.original_price, 0)) DESC'
        elif sort_by == 'rating':
            query += ' ORDER BY p.rating DESC'
        elif sort_by == 'name':
            query += ' ORDER BY p.name ASC'
        else:
            query += ' ORDER BY p.id ASC'

        cursor.execute(query, params)
        rows = cursor.fetchall()
        products = []
        product_ids = []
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
            v_query = f"SELECT * FROM product_variants WHERE product_id IN ({placeholders})"
            if not include_inactive:
                v_query += " AND is_active = 1"
            v_query += " ORDER BY is_default DESC, id ASC"
            cursor.execute(v_query, tuple(product_ids))
            variants_by_pid = {}
            for vr in cursor.fetchall():
                dv = _deserialize_variant(vr)
                variants_by_pid.setdefault(dv['product_id'], []).append(dv)
            for p in products:
                p['variants'] = variants_by_pid.get(p['id'], [])

        conn.close()

        return jsonify(products)
    except Exception as e:
        logger.error(f"Error querying products: {e}", exc_info=True)
        return jsonify({'error': 'Failed to retrieve products', 'details': str(e)}), 500

@products_bp.route('/api/products/<int:product_id>', methods=['GET'])
def get_product(product_id):
    """Retrieve detailed product information and related recommendations."""
    is_admin = (
        session.get('user_role') == 'admin'
        and is_admin_email(session.get('user_email') or '')
    )

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT p.*, sp.store_name AS seller_name, sp.is_platform AS seller_is_platform, sp.status AS seller_status
        FROM products p
        LEFT JOIN seller_profiles sp ON p.seller_id = sp.id
        WHERE p.id = %s
    ''', (product_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return jsonify({'error': 'Product not found'}), 404

    product = dict(row)
    prod_status = (product.get('status') or ('active' if product.get('is_active', 1) else 'inactive')).lower()
    prod_active = product.get('is_active') if product.get('is_active') is not None else 1
    seller_ok = (int(product.get('seller_is_platform') or 0) == 1) or ((product.get('seller_status') or '').lower() == 'approved')

    if not is_admin and (prod_status != 'active' or prod_active != 1 or not seller_ok):
        conn.close()
        return jsonify({'error': 'Product not found'}), 404

    if product.get('gallery_images') and isinstance(product['gallery_images'], str):
        try:
            product['gallery_images'] = json.loads(product['gallery_images'])
        except Exception:
            product['gallery_images'] = []
    elif not product.get('gallery_images'):
        product['gallery_images'] = []

    product['variants'] = get_variants_for_product(cursor, product_id, include_inactive=is_admin)

    if product.get('supplier_id'):
        try:
            cursor.execute('SELECT name, contact_person, email, phone FROM suppliers WHERE id = %s', (product['supplier_id'],))
            s_row = cursor.fetchone()
            if s_row:
                product['supplier_name'] = s_row['name']
                product['supplier_info'] = dict(s_row)
        except Exception:
            pass

    cursor.execute('''
        SELECT p.*, sp.store_name AS seller_name, sp.is_platform AS seller_is_platform
        FROM products p
        LEFT JOIN seller_profiles sp ON p.seller_id = sp.id
        WHERE p.category = %s AND p.id != %s
          AND COALESCE(p.status, 'active') = 'active'
          AND COALESCE(p.is_active, 1) = 1
          AND (sp.is_platform = 1 OR sp.status = 'approved')
        LIMIT 4
    ''', (product['category'], product_id))
    related = []
    for r in cursor.fetchall():
        rp = dict(r)
        if rp.get('gallery_images') and isinstance(rp['gallery_images'], str):
            try:
                rp['gallery_images'] = json.loads(rp['gallery_images'])
            except Exception:
                rp['gallery_images'] = []
        related.append(rp)
    conn.close()

    return jsonify({
        'product': product,
        'related': related
    })

@products_bp.route('/api/products', methods=['POST'])
@admin_required
def add_product():
    """Create a new product in the catalog (Admin only)."""
    data = request.get_json(silent=True) or {}
    name = data.get('name', '').strip()
    category = data.get('category', 'Electronics')
    quantity = int(data.get('quantity', 0))
    price = float(data.get('price', 0.0))
    original_price = float(data.get('original_price', price * 1.25))
    image_url = data.get('image_url') or data.get('image', '/static/images/p1.svg')
    image = data.get('image', image_url)
    description = data.get('description', 'Authentic product with standard brand warranty.')

    category_id = data.get('category_id')
    subcategory_id = data.get('subcategory_id')
    nested_category_id = data.get('nested_category_id')
    supplier_id = data.get('supplier_id')
    sku = data.get('sku') or f"EC-{category[:3].upper()}-{int(time.time()) % 100000:05d}-{secrets.token_hex(2).upper()}"
    gallery_images = data.get('gallery_images')
    if isinstance(gallery_images, list):
        gallery_images_str = json.dumps(gallery_images)
    else:
        gallery_images_str = gallery_images if gallery_images else '[]'

    try:
        status_str, is_active = sync_product_status_and_active(
            status=data.get('status'),
            is_active=data.get('is_active', 1),
        )
    except ValueError as ve:
        return jsonify({'error': str(ve)}), 400

    image_public_id = data.get('image_public_id')

    if not name or price < 0 or quantity < 0:
        return jsonify({'error': 'Invalid product parameters'}), 400

    conn = get_db()
    cursor = conn.cursor()

    requested_seller_id = data.get('seller_id')
    if requested_seller_id is not None:
        cursor.execute('SELECT id FROM seller_profiles WHERE id = %s', (requested_seller_id,))
        if not cursor.fetchone():
            conn.close()
            return jsonify({'error': 'Selected seller profile not found'}), 400
        seller_id = int(requested_seller_id)
    else:
        seller_id = get_official_seller_id(cursor)

    cursor.execute('''
        INSERT INTO products (
            name, category, price, original_price, quantity, rating, rating_count,
            image, image_url, image_public_id, description, category_id, subcategory_id,
            nested_category_id, sku, supplier_id, seller_id, gallery_images, is_active, status
        )
        VALUES (%s, %s, %s, %s, %s, 4.5, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
    ''', (
        name, category, price, original_price, quantity,
        image, image_url, image_public_id, description, category_id, subcategory_id,
        nested_category_id, sku, supplier_id, seller_id, gallery_images_str, is_active, status_str
    ))
    new_id = cursor.fetchone()['id']

    # Maintain single authoritative stock source via default variant
    try:
        create_product_variant(
            cursor,
            product_id=new_id,
            price=price,
            stock=quantity,
            sku=sku,
            options=data.get('variant_options') or {},
            is_active=is_active,
            is_default=1,
        )
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({'error': f'Failed to create default product variant: {exc}'}), 400

    conn.commit()

    cursor.execute('''
        SELECT p.*, sp.store_name AS seller_name, sp.is_platform AS seller_is_platform
        FROM products p
        LEFT JOIN seller_profiles sp ON p.seller_id = sp.id
        WHERE p.id = %s
    ''', (new_id,))
    new_product = dict(cursor.fetchone())
    if new_product.get('gallery_images') and isinstance(new_product['gallery_images'], str):
        try:
            new_product['gallery_images'] = json.loads(new_product['gallery_images'])
        except Exception:
            new_product['gallery_images'] = []
    new_product['variants'] = get_variants_for_product(cursor, new_id, include_inactive=True)
    conn.close()

    return jsonify(new_product), 201

@products_bp.route('/api/products/<int:product_id>', methods=['PUT'])
@admin_required
def update_product(product_id):
    """Update an existing catalog product (Admin only)."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM products WHERE id = %s', (product_id,))
    existing = cursor.fetchone()
    if not existing:
        conn.close()
        return jsonify({'error': 'Product not found'}), 404

    name = data.get('name', existing['name'])
    category = data.get('category', existing['category'])
    quantity = int(data.get('quantity', existing['quantity']))
    price = float(data.get('price', existing['price']))
    original_price = float(data.get('original_price', existing['original_price']))
    description = data.get('description', existing['description'])
    image_url = data.get('image_url', existing.get('image_url') or existing.get('image'))
    image = data.get('image', image_url)

    category_id = data.get('category_id', existing.get('category_id'))
    subcategory_id = data.get('subcategory_id', existing.get('subcategory_id'))
    nested_category_id = data.get('nested_category_id', existing.get('nested_category_id'))
    supplier_id = data.get('supplier_id', existing.get('supplier_id'))
    sku = data.get('sku', existing.get('sku'))
    gallery_images = data.get('gallery_images', existing.get('gallery_images'))
    if isinstance(gallery_images, list):
        gallery_images_str = json.dumps(gallery_images)
    else:
        gallery_images_str = gallery_images if gallery_images else '[]'

    try:
        status_str, is_active = sync_product_status_and_active(
            status=data.get('status'),
            is_active=data.get('is_active'),
            existing_status=existing.get('status', 'active'),
            existing_active=existing.get('is_active', 1),
        )
    except ValueError as ve:
        conn.close()
        return jsonify({'error': str(ve)}), 400

    if quantity < 0 or price < 0:
        conn.close()
        return jsonify({'error': 'Price and quantity cannot be negative'}), 400

    image_public_id = data.get('image_public_id', existing.get('image_public_id'))

    cursor.execute('''
        UPDATE products
        SET name = %s, category = %s, price = %s, original_price = %s,
            description = %s, image = %s, image_url = %s, image_public_id = %s, category_id = %s,
            subcategory_id = %s, nested_category_id = %s, sku = %s,
            supplier_id = %s, gallery_images = %s, is_active = %s, status = %s
        WHERE id = %s
    ''', (
        name, category, price, original_price,
        description, image, image_url, image_public_id, category_id,
        subcategory_id, nested_category_id, sku,
        supplier_id, gallery_images_str, is_active, status_str, product_id
    ))

    # Update default variant stock/price and synchronize products.quantity
    set_product_default_variant_stock(
        cursor,
        product_id=product_id,
        new_stock=quantity,
        new_price=price,
        is_active=is_active if is_active == 1 else None,
        sku=sku,
    )
    conn.commit()

    cursor.execute('''
        SELECT p.*, sp.store_name AS seller_name, sp.is_platform AS seller_is_platform
        FROM products p
        LEFT JOIN seller_profiles sp ON p.seller_id = sp.id
        WHERE p.id = %s
    ''', (product_id,))
    updated = dict(cursor.fetchone())
    if updated.get('gallery_images') and isinstance(updated['gallery_images'], str):
        try:
            updated['gallery_images'] = json.loads(updated['gallery_images'])
        except Exception:
            updated['gallery_images'] = []
    updated['variants'] = get_variants_for_product(cursor, product_id, include_inactive=True)
    conn.close()

    return jsonify(updated)

@products_bp.route('/api/products/<int:product_id>/status', methods=['PATCH'])
@admin_required
def toggle_product_status(product_id):
    """Toggle active status or set specific lifecycle status for a product."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM products WHERE id = %s', (product_id,))
    prod = cursor.fetchone()
    if not prod:
        conn.close()
        return jsonify({'error': 'Product not found'}), 404

    if 'status' in data or 'is_active' in data:
        try:
            new_lifecycle_status, new_active = sync_product_status_and_active(
                status=data.get('status'),
                is_active=data.get('is_active'),
            )
        except ValueError as ve:
            conn.close()
            return jsonify({'error': str(ve)}), 400
    else:
        current_active = prod.get('is_active')
        if current_active is None:
            current_active = 1
        toggled = 0 if current_active == 1 else 1
        new_lifecycle_status, new_active = sync_product_status_and_active(is_active=toggled)

    cursor.execute(
        'UPDATE products SET is_active = %s, status = %s WHERE id = %s',
        (new_active, new_lifecycle_status, product_id),
    )
    conn.commit()
    log_admin_action(
        session.get('user_id'),
        session.get('user_email') or '',
        'product_status_update',
        'product',
        product_id,
        f"Updated product '{prod['name']}' status to '{new_lifecycle_status}' (is_active={new_active})",
    )
    cursor.execute('''
        SELECT p.*, sp.store_name AS seller_name, sp.is_platform AS seller_is_platform
        FROM products p
        LEFT JOIN seller_profiles sp ON p.seller_id = sp.id
        WHERE p.id = %s
    ''', (product_id,))
    updated = dict(cursor.fetchone())
    if updated.get('gallery_images') and isinstance(updated['gallery_images'], str):
        try:
            updated['gallery_images'] = json.loads(updated['gallery_images'])
        except Exception:
            updated['gallery_images'] = []
    updated['variants'] = get_variants_for_product(cursor, product_id, include_inactive=True)
    conn.close()
    return jsonify(updated)


@products_bp.route('/api/products/<int:product_id>/variants', methods=['POST'])
@admin_required
def add_product_variant(product_id):
    """Create an additional variant for an existing product and sync product stock."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM products WHERE id = %s', (product_id,))
    prod = cursor.fetchone()
    if not prod:
        conn.close()
        return jsonify({'error': 'Product not found'}), 404

    try:
        price = float(data.get('price', prod['price']))
        stock = int(data.get('stock', 0))
        sku = data.get('sku')
        options = data.get('options') or {}
        is_active = 1 if data.get('is_active', 1) in (1, True, '1', 'true') else 0
        is_default = 1 if data.get('is_default', 0) in (1, True, '1', 'true') else 0

        variant = create_product_variant(
            cursor,
            product_id=product_id,
            price=price,
            stock=stock,
            sku=sku,
            options=options,
            is_active=is_active,
            is_default=is_default,
        )
        conn.commit()
        conn.close()
        return jsonify({'success': True, 'variant': variant}), 201
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({'error': str(exc)}), 400


@products_bp.route('/api/products/<int:product_id>/variants/<int:variant_id>', methods=['PUT'])
@admin_required
def update_product_variant(product_id, variant_id):
    """Update a variant's price, stock, SKU, options, or active state and sync product stock."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM product_variants WHERE id = %s AND product_id = %s', (variant_id, product_id))
    existing = cursor.fetchone()
    if not existing:
        conn.close()
        return jsonify({'error': 'Variant not found for this product'}), 404

    try:
        price = float(data.get('price', existing['price']))
        stock = int(data.get('stock', existing['stock']))
        if price < 0 or stock < 0:
            conn.close()
            return jsonify({'error': 'Variant price and stock cannot be negative'}), 400

        sku = data.get('sku', existing['sku'])
        if sku is not None:
            sku = str(sku).strip() or None

        is_active = existing['is_active']
        if 'is_active' in data:
            is_active = 1 if data['is_active'] in (1, True, '1', 'true') else 0

        options = data.get('options', existing['options'])
        options_json = json.dumps(options, sort_keys=True) if isinstance(options, dict) else str(options or '{}')

        cursor.execute('''
            UPDATE product_variants
            SET price = %s, stock = %s, sku = %s, options = %s, is_active = %s, updated_at = CURRENT_TIMESTAMP
            WHERE id = %s AND product_id = %s
        ''', (price, stock, sku, options_json, is_active, variant_id, product_id))

        sync_product_quantity(cursor, product_id)
        conn.commit()
        cursor.execute('SELECT * FROM product_variants WHERE id = %s', (variant_id,))
        updated = _deserialize_variant(cursor.fetchone())
        conn.close()
        return jsonify({'success': True, 'variant': updated})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({'error': str(exc)}), 400


@products_bp.route('/api/media/cloudinary/status', methods=['GET'])
@login_required
def cloudinary_status():
    """Return whether Cloudinary image storage is configured (never exposes secrets)."""
    return jsonify({'configured': is_cloudinary_configured()})


@products_bp.route('/api/media/cloudinary/upload', methods=['POST'])
@login_required
def cloudinary_upload_image():
    """Signed server-side Cloudinary upload scoped to admin (official) or approved seller."""
    user_id = session.get('user_id')
    is_admin = session.get('user_role') == 'admin' and is_admin_email(session.get('user_email') or '')

    scope = None
    if is_admin:
        scope = 'official'
    else:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('SELECT id, status FROM seller_profiles WHERE user_id = %s', (user_id,))
        seller = cursor.fetchone()
        conn.close()
        if not seller or seller['status'] != 'approved':
            return jsonify({'error': 'Approved seller or administrator privileges required to upload media.'}), 403
        scope = f"sellers/{seller['id']}"

    if 'file' not in request.files and 'image' not in request.files:
        return jsonify({'error': 'No image file provided.'}), 400

    file = request.files.get('file') or request.files.get('image')
    result = upload_to_cloudinary(file, scope_folder=scope)
    if not result.get('success'):
        return jsonify({'error': result.get('error', 'Upload failed.')}), result.get('status', 400)

    return jsonify(result), 201

@products_bp.route('/api/products/<int:product_id>', methods=['DELETE'])
@admin_required
def delete_product(product_id):
    """Delete a product from the database (Admin only)."""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM products WHERE id = %s', (product_id,))
    conn.commit()
    conn.close()
    return jsonify({'success': True})
