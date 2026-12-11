"""
EasyCart Recommendations Blueprint (Phase 2A Signals + Phase 2B Scoring APIs).
"""
import os
import logging
from flask import Blueprint, request, jsonify, session, make_response

from ..database.connection import get_db
from ..extensions import rate_limit
from .signals import (
    ANON_COOKIE_NAME,
    ANON_COOKIE_MAX_AGE_SECONDS,
    is_valid_anon_session_key,
    generate_anon_session_key,
    is_product_publicly_visible,
    record_product_view,
)
from .services import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    get_related_recommendations,
    get_recently_viewed_recommendations,
    get_trending_recommendations,
    get_popular_recommendations,
    get_category_recommendations,
    get_frequently_bought_together,
    get_personalized_recommendations,
)

logger = logging.getLogger('easycart.recommendations')

recommendations_bp = Blueprint('recommendations', __name__, url_prefix='/api/recommendations')


@recommendations_bp.route('/track-view', methods=['POST'])
@rate_limit(max_requests=30, window_seconds=60)
def track_product_view():
    """Record a deduplicated, privacy-safe product view for eligible public products."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'product_id' not in data:
        return jsonify({'success': False, 'error': 'Valid product_id is required.'}), 400

    raw_pid = data.get('product_id')
    if isinstance(raw_pid, bool):
        return jsonify({'success': False, 'error': 'Invalid product_id.'}), 400
    try:
        product_id = int(raw_pid)
        if product_id <= 0:
            raise ValueError('non-positive')
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Invalid product_id.'}), 400

    # Strictly derive user identity from authenticated backend session; never trust frontend user_id
    auth_user_id = session.get('user_id')
    anon_key = None
    set_anon_cookie = False

    if auth_user_id is None:
        incoming_cookie = request.cookies.get(ANON_COOKIE_NAME)
        if is_valid_anon_session_key(incoming_cookie):
            anon_key = incoming_cookie
        else:
            anon_key = generate_anon_session_key()
            set_anon_cookie = True

    conn = get_db()
    cursor = conn.cursor()
    try:
        if auth_user_id is not None:
            cursor.execute("SELECT id, status FROM users WHERE id = %s", (auth_user_id,))
            u_row = cursor.fetchone()
            if not u_row or u_row.get('status') != 'active':
                conn.close()
                return jsonify({'success': False, 'error': 'Authentication session is invalid.'}), 401

        if not is_product_publicly_visible(cursor, product_id):
            conn.close()
            return jsonify({'success': False, 'recorded': False, 'error': 'Product not found or unavailable.'}), 404

        recorded, deduplicated = record_product_view(
            cursor,
            product_id=product_id,
            user_id=int(auth_user_id) if auth_user_id is not None else None,
            session_key=anon_key,
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        logger.error(f"Error recording product view for {product_id}: {exc}", exc_info=True)
        conn.close()
        return jsonify({'success': False, 'recorded': False, 'error': 'Unable to record view.'}), 500
    finally:
        try:
            conn.close()
        except Exception:
            pass

    resp = make_response(jsonify({
        'success': True,
        'recorded': recorded,
        'deduplicated': deduplicated,
    }), 200)

    if set_anon_cookie and anon_key:
        is_prod = os.environ.get('FLASK_ENV') == 'production' or os.environ.get('APP_ENV') == 'production'
        resp.set_cookie(
            ANON_COOKIE_NAME,
            anon_key,
            max_age=ANON_COOKIE_MAX_AGE_SECONDS,
            httponly=True,
            samesite='Lax',
            secure=is_prod,
        )

    return resp


def _parse_limit_param():
    raw = request.args.get('limit')
    if raw is None or raw == '':
        return DEFAULT_LIMIT, None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None, f"Invalid limit parameter '{raw}'. Must be an integer between 1 and {MAX_LIMIT}."
    if val < 1 or val > MAX_LIMIT:
        return None, f"Limit must be between 1 and {MAX_LIMIT}."
    return val, None


def _resolve_verified_user_id(cursor):
    auth_uid = session.get('user_id')
    if auth_uid is None:
        return None
    cursor.execute("SELECT id, status FROM users WHERE id = %s", (auth_uid,))
    u = cursor.fetchone()
    if u and u.get('status') == 'active':
        return int(u['id'])
    return None


@recommendations_bp.route('/related/<int:product_id>', methods=['GET'])
@rate_limit(max_requests=60, window_seconds=60)
def api_related_recommendations(product_id):
    limit, err = _parse_limit_param()
    if err:
        return jsonify({'success': False, 'error': err}), 400
    if product_id <= 0:
        return jsonify({'success': False, 'error': 'Invalid product_id.'}), 400

    conn = get_db()
    cursor = conn.cursor()
    try:
        recs = get_related_recommendations(cursor, product_id, limit=limit)
        if recs is None:
            return jsonify({'success': False, 'error': 'Product not found.'}), 404
        return jsonify({'success': True, 'strategy': 'related', 'count': len(recs), 'recommendations': recs}), 200
    finally:
        conn.close()


@recommendations_bp.route('/recently-viewed', methods=['GET'])
@rate_limit(max_requests=60, window_seconds=60)
def api_recently_viewed():
    limit, err = _parse_limit_param()
    if err:
        return jsonify({'success': False, 'error': err}), 400

    conn = get_db()
    cursor = conn.cursor()
    try:
        uid = _resolve_verified_user_id(cursor)
        anon_key = None
        if uid is None:
            incoming = request.cookies.get(ANON_COOKIE_NAME)
            if is_valid_anon_session_key(incoming):
                anon_key = incoming

        recs = get_recently_viewed_recommendations(cursor, user_id=uid, session_key=anon_key, limit=limit)
        return jsonify({'success': True, 'strategy': 'recently_viewed', 'count': len(recs), 'recommendations': recs}), 200
    finally:
        conn.close()


@recommendations_bp.route('/trending', methods=['GET'])
@rate_limit(max_requests=60, window_seconds=60)
def api_trending():
    limit, err = _parse_limit_param()
    if err:
        return jsonify({'success': False, 'error': err}), 400

    conn = get_db()
    cursor = conn.cursor()
    try:
        recs = get_trending_recommendations(cursor, limit=limit)
        return jsonify({'success': True, 'strategy': 'trending', 'count': len(recs), 'recommendations': recs}), 200
    finally:
        conn.close()


@recommendations_bp.route('/popular', methods=['GET'])
@rate_limit(max_requests=60, window_seconds=60)
def api_popular():
    limit, err = _parse_limit_param()
    if err:
        return jsonify({'success': False, 'error': err}), 400

    conn = get_db()
    cursor = conn.cursor()
    try:
        recs = get_popular_recommendations(cursor, limit=limit)
        return jsonify({'success': True, 'strategy': 'popular', 'count': len(recs), 'recommendations': recs}), 200
    finally:
        conn.close()


@recommendations_bp.route('/category/<int:category_id>', methods=['GET'])
@rate_limit(max_requests=60, window_seconds=60)
def api_category_recommendations(category_id):
    limit, err = _parse_limit_param()
    if err:
        return jsonify({'success': False, 'error': err}), 400
    if category_id <= 0:
        return jsonify({'success': False, 'error': 'Invalid category_id.'}), 400

    exclude_pid = request.args.get('exclude_product_id', type=int)

    conn = get_db()
    cursor = conn.cursor()
    try:
        recs = get_category_recommendations(cursor, category_id, exclude_product_id=exclude_pid, limit=limit)
        if recs is None:
            return jsonify({'success': False, 'error': 'Category not found or inactive.'}), 404
        return jsonify({'success': True, 'strategy': 'category', 'count': len(recs), 'recommendations': recs}), 200
    finally:
        conn.close()


@recommendations_bp.route('/frequently-bought-together/<int:product_id>', methods=['GET'])
@rate_limit(max_requests=60, window_seconds=60)
def api_frequently_bought_together(product_id):
    limit, err = _parse_limit_param()
    if err:
        return jsonify({'success': False, 'error': err}), 400
    if product_id <= 0:
        return jsonify({'success': False, 'error': 'Invalid product_id.'}), 400

    conn = get_db()
    cursor = conn.cursor()
    try:
        recs = get_frequently_bought_together(cursor, product_id, limit=limit)
        if recs is None:
            return jsonify({'success': False, 'error': 'Product not found.'}), 404
        return jsonify({
            'success': True,
            'strategy': 'frequently_bought_together',
            'count': len(recs),
            'recommendations': recs,
        }), 200
    finally:
        conn.close()


@recommendations_bp.route('/personalized', methods=['GET'])
@rate_limit(max_requests=60, window_seconds=60)
def api_personalized_recommendations():
    limit, err = _parse_limit_param()
    if err:
        return jsonify({'success': False, 'error': err}), 400

    conn = get_db()
    cursor = conn.cursor()
    try:
        uid = _resolve_verified_user_id(cursor)
        res = get_personalized_recommendations(cursor, user_id=uid, limit=limit)
        recs = res['recommendations']
        return jsonify({
            'success': True,
            'strategy': 'personalized',
            'personalized': res['personalized'],
            'cold_start': res['cold_start'],
            'count': len(recs),
            'recommendations': recs,
        }), 200
    finally:
        conn.close()
