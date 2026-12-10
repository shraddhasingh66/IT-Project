"""
EasyCart Seller Identity, OTP Verification, Application & Admin Review Blueprint.
"""
import os
import json
import time
import secrets
import logging
from datetime import datetime, timedelta
from flask import Blueprint, request, jsonify, session

from ..database.connection import get_db
from ..common.security import login_required, admin_required, seller_required, get_current_seller, log_admin_action
from ..extensions import rate_limit, get_client_ip
from ..products.services import (
    sync_product_status_and_active,
    sync_product_quantity,
    create_product_variant,
    set_product_default_variant_stock,
    get_variants_for_product,
    _deserialize_variant,
)
from .otp_provider import normalize_india_e164, get_otp_provider

logger = logging.getLogger('easycart.sellers')

sellers_bp = Blueprint('sellers', __name__)

OTP_COOLDOWN_SECONDS = 60
OTP_MAX_ATTEMPTS = 5
OTP_MAX_RESENDS = 3
OTP_USER_HOURLY_LIMIT = 5
OTP_IP_HOURLY_LIMIT = 10
OTP_DAILY_GLOBAL_CAP = int(os.environ.get('OTP_DAILY_GLOBAL_CAP', '100') or '100')

ALLOWED_SELLER_TRANSITIONS = {
    'pending': {'approved', 'rejected'},
    'approved': {'suspended'},
    'rejected': {'pending'},      # Only via explicit reapplication flow
    'suspended': {'approved'},    # Only via explicit admin reinstatement
}


def _parse_ts(val):
    if not val:
        return None
    if isinstance(val, datetime):
        return val
    try:
        return datetime.fromisoformat(str(val).replace('Z', ''))
    except Exception:
        return None


def _record_status_history(cursor, seller_id, prev_status, new_status, changed_by, reason):
    cursor.execute('''
        INSERT INTO seller_status_history (seller_id, previous_status, new_status, changed_by, reason)
        VALUES (%s, %s, %s, %s, %s)
    ''', (seller_id, prev_status, new_status, changed_by, reason))


@sellers_bp.route('/api/seller/me', methods=['GET'])
@login_required
def get_my_seller_profile():
    """Return authenticated customer's seller profile, verification status, and audit history."""
    user_id = session.get('user_id')
    provider = get_otp_provider()

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM seller_profiles WHERE user_id = %s', (user_id,))
    profile = cursor.fetchone()

    cursor.execute('SELECT phone, phone_verified FROM users WHERE id = %s', (user_id,))
    user_row = cursor.fetchone()

    history = []
    if profile:
        cursor.execute('''
            SELECT id, previous_status, new_status, reason, created_at
            FROM seller_status_history
            WHERE seller_id = %s
            ORDER BY created_at DESC, id DESC
        ''', (profile['id'],))
        history = [dict(r) for r in cursor.fetchall()]

    conn.close()

    return jsonify({
        'has_profile': bool(profile),
        'profile': dict(profile) if profile else None,
        'history': history,
        'user_phone': user_row.get('phone') if user_row else None,
        'user_phone_verified': bool(user_row.get('phone_verified')) if user_row else False,
        'otp_configured': provider.is_configured,
        'otp_is_mock': provider.is_mock,
    })


@sellers_bp.route('/api/seller/otp/start', methods=['POST'])
@login_required
@rate_limit(max_requests=10, window_seconds=60)
def start_seller_otp():
    """Start phone OTP verification for the authenticated user (+91 allowlist)."""
    user_id = session.get('user_id')
    data = request.get_json(silent=True) or {}
    raw_phone = data.get('phone', '')
    phone_e164 = normalize_india_e164(raw_phone)

    if not phone_e164:
        return jsonify({
            'error': 'Please enter a valid Indian mobile number (+91 followed by 10 digits).'
        }), 400

    provider = get_otp_provider()
    if not provider.is_configured:
        return jsonify({
            'error': 'Real SMS verification is NOT CONFIGURED on this server.'
        }), 503

    ip_addr = get_client_ip()
    now = datetime.utcnow()
    one_hour_ago = (now - timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S')
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db()
    cursor = conn.cursor()

    try:
        # 1. Prevent linking a phone already verified by another account (safe generic error)
        cursor.execute('''
            SELECT id FROM users
            WHERE phone = %s AND phone_verified = 1 AND id != %s
        ''', (phone_e164, user_id))
        if cursor.fetchone():
            conn.close()
            return jsonify({'error': 'Unable to verify this phone number. Please use another number or contact support.'}), 400

        # 2. Daily global SMS cap
        cursor.execute('SELECT COUNT(*) FROM phone_otp_daily_log WHERE created_at >= %s', (day_start,))
        if cursor.fetchone()[0] >= OTP_DAILY_GLOBAL_CAP:
            conn.close()
            return jsonify({'error': 'Daily SMS verification capacity reached. Please try again tomorrow.'}), 429

        # 3. Per-user hourly cap
        cursor.execute('SELECT COUNT(*) FROM phone_otp_daily_log WHERE user_id = %s AND created_at >= %s', (user_id, one_hour_ago))
        if cursor.fetchone()[0] >= OTP_USER_HOURLY_LIMIT:
            conn.close()
            return jsonify({'error': 'Too many OTP requests for your account. Please wait before trying again.'}), 429

        # 4. Per-IP hourly cap
        cursor.execute('SELECT COUNT(*) FROM phone_otp_daily_log WHERE ip_address = %s AND created_at >= %s', (ip_addr, one_hour_ago))
        if cursor.fetchone()[0] >= OTP_IP_HOURLY_LIMIT:
            conn.close()
            return jsonify({'error': 'Too many OTP requests from this network. Please wait before trying again.'}), 429

        # 5. Per-phone cooldown & resend restrictions
        cursor.execute('''
            SELECT * FROM phone_otp_state
            WHERE user_id = %s AND phone_e164 = %s
            ORDER BY id DESC LIMIT 1
        ''', (user_id, phone_e164))
        existing_state = cursor.fetchone()

        if existing_state and existing_state['status'] == 'pending':
            last_sent = _parse_ts(existing_state.get('last_sent_at'))
            if last_sent and (now - last_sent).total_seconds() < OTP_COOLDOWN_SECONDS:
                wait_sec = int(OTP_COOLDOWN_SECONDS - (now - last_sent).total_seconds()) + 1
                conn.close()
                return jsonify({'error': f'Please wait {wait_sec} seconds before requesting another OTP.'}), 429
            if (existing_state.get('resend_count') or 0) >= OTP_MAX_RESENDS:
                conn.close()
                return jsonify({'error': 'Maximum OTP resend limit reached for this number. Please try again later.'}), 429

        # 6. Dispatch via external Verify-style provider (never store plaintext OTP)
        result = provider.start(phone_e164)
        if not result.get('success'):
            conn.close()
            return jsonify({'error': result.get('error') or 'Failed to send OTP.'}), 502

        now_str = now.strftime('%Y-%m-%d %H:%M:%S')
        if existing_state and existing_state['status'] == 'pending':
            cursor.execute('''
                UPDATE phone_otp_state
                SET provider_ref = %s, resend_count = resend_count + 1, last_sent_at = %s, attempts = 0
                WHERE id = %s
            ''', (result.get('provider_ref'), now_str, existing_state['id']))
        else:
            cursor.execute('''
                INSERT INTO phone_otp_state (user_id, phone_e164, provider_ref, status, attempts, resend_count, last_sent_at)
                VALUES (%s, %s, %s, 'pending', 0, 0, %s)
            ''', (user_id, phone_e164, result.get('provider_ref'), now_str))

        cursor.execute('''
            INSERT INTO phone_otp_daily_log (user_id, phone_e164, ip_address, created_at)
            VALUES (%s, %s, %s, %s)
        ''', (user_id, phone_e164, ip_addr, now_str))

        conn.commit()
        conn.close()
        return jsonify({
            'success': True,
            'phone': phone_e164,
            'cooldown_seconds': OTP_COOLDOWN_SECONDS,
            'is_mock': provider.is_mock,
            'message': 'Verification code sent to your mobile number.'
        })
    except Exception as exc:
        conn.rollback()
        conn.close()
        logger.error(f"Error starting OTP: {exc}", exc_info=True)
        return jsonify({'error': 'Unable to process OTP request.'}), 500


@sellers_bp.route('/api/seller/otp/verify', methods=['POST'])
@login_required
@rate_limit(max_requests=15, window_seconds=60)
def verify_seller_otp():
    """Verify phone OTP code via external provider and securely link phone to authenticated user."""
    user_id = session.get('user_id')
    data = request.get_json(silent=True) or {}
    phone_e164 = normalize_india_e164(data.get('phone', ''))
    code = str(data.get('code', '')).strip()

    if not phone_e164 or not code:
        return jsonify({'error': 'Valid phone number and verification code are required.'}), 400

    provider = get_otp_provider()
    if not provider.is_configured:
        return jsonify({'error': 'Real SMS verification is NOT CONFIGURED on this server.'}), 503

    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute('''
            SELECT * FROM phone_otp_state
            WHERE user_id = %s AND phone_e164 = %s
            ORDER BY id DESC LIMIT 1
        ''', (user_id, phone_e164))
        state = cursor.fetchone()

        if not state:
            conn.close()
            return jsonify({'error': 'No active verification session found. Please request a new OTP.'}), 400

        if state['status'] == 'verified':
            conn.close()
            return jsonify({'error': 'This verification code has already been used.'}), 400

        if state['status'] == 'locked' or (state.get('attempts') or 0) >= OTP_MAX_ATTEMPTS:
            cursor.execute("UPDATE phone_otp_state SET status = 'locked' WHERE id = %s", (state['id'],))
            conn.commit()
            conn.close()
            return jsonify({'error': 'Maximum verification attempts exceeded. Please request a new OTP.'}), 429

        # Re-check phone uniqueness before linking
        cursor.execute('''
            SELECT id FROM users
            WHERE phone = %s AND phone_verified = 1 AND id != %s
        ''', (phone_e164, user_id))
        if cursor.fetchone():
            conn.close()
            return jsonify({'error': 'Unable to link this phone number.'}), 400

        check_res = provider.check(phone_e164, code)
        if not check_res.get('verified'):
            new_attempts = (state.get('attempts') or 0) + 1
            new_status = 'locked' if new_attempts >= OTP_MAX_ATTEMPTS else 'pending'
            cursor.execute('''
                UPDATE phone_otp_state SET attempts = %s, status = %s WHERE id = %s
            ''', (new_attempts, new_status, state['id']))
            conn.commit()
            conn.close()
            remaining = max(0, OTP_MAX_ATTEMPTS - new_attempts)
            return jsonify({
                'error': check_res.get('error') or 'Invalid verification code.',
                'attempts_remaining': remaining
            }), 400

        # Mark one-time verification complete and link phone to authenticated user
        now_str = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
        cursor.execute('''
            UPDATE phone_otp_state
            SET status = 'verified', verified_at = %s
            WHERE id = %s
        ''', (now_str, state['id']))

        cursor.execute('''
            UPDATE users
            SET phone = %s, phone_verified = 1
            WHERE id = %s
        ''', (phone_e164, user_id))

        conn.commit()
        conn.close()
        return jsonify({
            'success': True,
            'phone': phone_e164,
            'phone_verified': True,
            'message': 'Phone number verified and linked to your account.'
        })
    except Exception as exc:
        conn.rollback()
        conn.close()
        logger.error(f"Error verifying OTP: {exc}", exc_info=True)
        return jsonify({'error': 'Failed to verify OTP.'}), 500


def _user_has_verified_phone(cursor, user_id: int, phone_e164: str) -> bool:
    cursor.execute('SELECT phone, phone_verified FROM users WHERE id = %s', (user_id,))
    u = cursor.fetchone()
    if u and u.get('phone') == phone_e164 and u.get('phone_verified') == 1:
        return True
    cursor.execute('''
        SELECT id FROM phone_otp_state
        WHERE user_id = %s AND phone_e164 = %s AND status = 'verified'
        ORDER BY id DESC LIMIT 1
    ''', (user_id, phone_e164))
    return bool(cursor.fetchone())


@sellers_bp.route('/api/seller/apply', methods=['POST'])
@login_required
@rate_limit(max_requests=10, window_seconds=60)
def apply_as_seller():
    """Submit a new seller application from an authenticated customer account."""
    user_id = session.get('user_id')
    data = request.get_json(silent=True) or {}
    store_name = str(data.get('store_name', '')).strip()
    store_description = str(data.get('store_description', '')).strip()
    phone_e164 = normalize_india_e164(data.get('contact_phone', ''))

    if not store_name or len(store_name) < 2 or len(store_name) > 100:
        return jsonify({'error': 'Store name must be between 2 and 100 characters.'}), 400

    if not phone_e164:
        return jsonify({'error': 'A valid Indian contact phone number (+91) is required.'}), 400

    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute('SELECT * FROM seller_profiles WHERE user_id = %s', (user_id,))
        existing = cursor.fetchone()
        if existing:
            conn.close()
            if existing['status'] == 'rejected':
                return jsonify({'error': 'Your previous application was rejected. Please use the reapplication flow.'}), 409
            return jsonify({'error': f"You already have a seller profile (status: {existing['status']})."}), 409

        if not _user_has_verified_phone(cursor, user_id, phone_e164):
            conn.close()
            return jsonify({'error': 'Please verify your contact phone number via OTP before submitting.'}), 400

        now_str = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
        cursor.execute('''
            INSERT INTO seller_profiles (
                user_id, store_name, store_description, contact_phone,
                phone_verified, phone_verified_at, is_platform, status, verification_status,
                created_at, updated_at
            ) VALUES (%s, %s, %s, %s, 1, %s, 0, 'pending', 'verified', %s, %s)
        ''', (user_id, store_name, store_description, phone_e164, now_str, now_str, now_str))

        cursor.execute('SELECT * FROM seller_profiles WHERE user_id = %s', (user_id,))
        profile = cursor.fetchone()
        _record_status_history(cursor, profile['id'], None, 'pending', user_id, 'Initial seller application submitted')

        conn.commit()
        conn.close()
        return jsonify({
            'success': True,
            'profile': dict(profile),
            'message': 'Seller application submitted and is pending administrator review.'
        }), 201
    except Exception as exc:
        conn.rollback()
        conn.close()
        logger.error(f"Error submitting seller application: {exc}", exc_info=True)
        return jsonify({'error': 'Failed to submit seller application.'}), 500


@sellers_bp.route('/api/seller/reapply', methods=['POST'])
@login_required
@rate_limit(max_requests=5, window_seconds=60)
def reapply_as_seller():
    """Explicit reapplication flow for rejected sellers, preserving audit history."""
    user_id = session.get('user_id')
    data = request.get_json(silent=True) or {}
    store_name = str(data.get('store_name', '')).strip()
    store_description = str(data.get('store_description', '')).strip()
    phone_e164 = normalize_india_e164(data.get('contact_phone', ''))

    if not store_name or len(store_name) < 2 or len(store_name) > 100:
        return jsonify({'error': 'Store name must be between 2 and 100 characters.'}), 400
    if not phone_e164:
        return jsonify({'error': 'A valid Indian contact phone number (+91) is required.'}), 400

    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute('SELECT * FROM seller_profiles WHERE user_id = %s', (user_id,))
        profile = cursor.fetchone()
        if not profile:
            conn.close()
            return jsonify({'error': 'No existing seller application found.'}), 404

        if profile['status'] != 'rejected':
            conn.close()
            return jsonify({'error': f"Reapplication is only allowed for rejected applications (current status: {profile['status']})."}), 400

        if not _user_has_verified_phone(cursor, user_id, phone_e164):
            conn.close()
            return jsonify({'error': 'Please verify your contact phone number via OTP before reapplying.'}), 400

        now_str = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
        cursor.execute('''
            UPDATE seller_profiles
            SET store_name = %s,
                store_description = %s,
                contact_phone = %s,
                phone_verified = 1,
                status = 'pending',
                verification_status = 'verified',
                reapplication_count = COALESCE(reapplication_count, 0) + 1,
                updated_at = %s
            WHERE id = %s
        ''', (store_name, store_description, phone_e164, now_str, profile['id']))

        _record_status_history(cursor, profile['id'], 'rejected', 'pending', user_id, 'Seller reapplied after rejection')
        cursor.execute('SELECT * FROM seller_profiles WHERE id = %s', (profile['id'],))
        updated = cursor.fetchone()

        conn.commit()
        conn.close()
        return jsonify({
            'success': True,
            'profile': dict(updated),
            'message': 'Reapplication submitted and is pending administrator review.'
        })
    except Exception as exc:
        conn.rollback()
        conn.close()
        logger.error(f"Error reapplying as seller: {exc}", exc_info=True)
        return jsonify({'error': 'Failed to submit reapplication.'}), 500


# ===========================================================================
# Admin Seller Application Management Endpoints
# ===========================================================================

@sellers_bp.route('/api/admin/sellers', methods=['GET'])
@admin_required
def admin_list_sellers():
    """List seller applications and profiles for admin review."""
    status_filter = request.args.get('status', 'all').strip().lower()
    conn = get_db()
    cursor = conn.cursor()

    query = '''
        SELECT sp.*, u.name AS applicant_name, u.email AS applicant_email, u.auth_provider
        FROM seller_profiles sp
        LEFT JOIN users u ON sp.user_id = u.id
        WHERE 1=1
    '''
    params = []
    if status_filter != 'all':
        query += ' AND sp.status = %s'
        params.append(status_filter)
    query += ' ORDER BY sp.is_platform DESC, sp.created_at DESC'

    cursor.execute(query, params)
    sellers = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return jsonify({'sellers': sellers})


@sellers_bp.route('/api/admin/sellers/<int:seller_id>', methods=['GET'])
@admin_required
def admin_get_seller_detail(seller_id):
    """Get seller profile, applicant details, and status audit history."""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT sp.*, u.name AS applicant_name, u.email AS applicant_email, u.auth_provider, u.created_at AS user_created_at
        FROM seller_profiles sp
        LEFT JOIN users u ON sp.user_id = u.id
        WHERE sp.id = %s
    ''', (seller_id,))
    seller = cursor.fetchone()
    if not seller:
        conn.close()
        return jsonify({'error': 'Seller profile not found.'}), 404

    cursor.execute('''
        SELECT h.*, u.email AS changed_by_email
        FROM seller_status_history h
        LEFT JOIN users u ON h.changed_by = u.id
        WHERE h.seller_id = %s
        ORDER BY h.created_at DESC, h.id DESC
    ''', (seller_id,))
    history = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return jsonify({'seller': dict(seller), 'history': history})


def _transition_seller_status(seller_id: int, target_status: str, reason: str = ''):
    admin_id = session.get('user_id')
    admin_email = session.get('user_email') or ''

    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute('SELECT * FROM seller_profiles WHERE id = %s', (seller_id,))
        seller = cursor.fetchone()
        if not seller:
            conn.close()
            return jsonify({'error': 'Seller profile not found.'}), 404

        if seller.get('is_platform') == 1 and target_status != 'approved':
            conn.close()
            return jsonify({'error': 'Platform official seller cannot be rejected or suspended.'}), 400

        current_status = seller['status']
        if target_status not in ALLOWED_SELLER_TRANSITIONS.get(current_status, set()):
            conn.close()
            return jsonify({
                'error': f"Invalid seller status transition from '{current_status}' to '{target_status}'."
            }), 400

        now_str = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
        if target_status == 'approved':
            cursor.execute('''
                UPDATE seller_profiles
                SET status = 'approved', approved_at = %s, approved_by = %s, updated_at = %s
                WHERE id = %s
            ''', (now_str, admin_id, now_str, seller_id))
        elif target_status == 'rejected':
            cursor.execute('''
                UPDATE seller_profiles
                SET status = 'rejected', rejected_at = %s, rejected_by = %s, rejection_reason = %s, updated_at = %s
                WHERE id = %s
            ''', (now_str, admin_id, reason, now_str, seller_id))
        elif target_status == 'suspended':
            cursor.execute('''
                UPDATE seller_profiles
                SET status = 'suspended', suspended_at = %s, suspended_by = %s, suspension_reason = %s, updated_at = %s
                WHERE id = %s
            ''', (now_str, admin_id, reason, now_str, seller_id))

        _record_status_history(cursor, seller_id, current_status, target_status, admin_id, reason)
        cursor.execute('SELECT * FROM seller_profiles WHERE id = %s', (seller_id,))
        updated = dict(cursor.fetchone())
        conn.commit()
        conn.close()

        log_admin_action(
            admin_id,
            admin_email,
            f'seller_{target_status}',
            'seller',
            seller_id,
            f"Seller '{updated['store_name']}' transitioned {current_status} -> {target_status}. Reason: {reason or 'N/A'}"
        )
        return jsonify({'success': True, 'seller': updated})
    except Exception as exc:
        conn.rollback()
        conn.close()
        logger.error(f"Error transitioning seller {seller_id} to {target_status}: {exc}", exc_info=True)
        return jsonify({'error': 'Failed to update seller status.'}), 500


@sellers_bp.route('/api/admin/sellers/<int:seller_id>/approve', methods=['POST'])
@admin_required
def admin_approve_seller(seller_id):
    data = request.get_json(silent=True) or {}
    reason = str(data.get('reason', 'Application approved by administrator')).strip()
    return _transition_seller_status(seller_id, 'approved', reason)


@sellers_bp.route('/api/admin/sellers/<int:seller_id>/reject', methods=['POST'])
@admin_required
def admin_reject_seller(seller_id):
    data = request.get_json(silent=True) or {}
    reason = str(data.get('reason', '')).strip()
    if not reason:
        return jsonify({'error': 'Rejection reason is required.'}), 400
    return _transition_seller_status(seller_id, 'rejected', reason)


@sellers_bp.route('/api/admin/sellers/<int:seller_id>/suspend', methods=['POST'])
@admin_required
def admin_suspend_seller(seller_id):
    data = request.get_json(silent=True) or {}
    reason = str(data.get('reason', '')).strip()
    if not reason:
        return jsonify({'error': 'Suspension reason is required.'}), 400
    return _transition_seller_status(seller_id, 'suspended', reason)


@sellers_bp.route('/api/admin/sellers/<int:seller_id>/reinstate', methods=['POST'])
@admin_required
def admin_reinstate_seller(seller_id):
    data = request.get_json(silent=True) or {}
    reason = str(data.get('reason', 'Seller reinstated by administrator')).strip()
    return _transition_seller_status(seller_id, 'approved', reason)


@sellers_bp.route('/api/admin/sellers/<int:seller_id>/products', methods=['GET'])
@admin_required
def admin_get_seller_products(seller_id):
    """List all products and variants owned by a specific seller for administrative review."""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id, store_name, status, is_platform FROM seller_profiles WHERE id = %s', (seller_id,))
    seller = cursor.fetchone()
    if not seller:
        conn.close()
        return jsonify({'error': 'Seller profile not found.'}), 404

    cursor.execute('SELECT * FROM products WHERE seller_id = %s ORDER BY id DESC', (seller_id,))
    rows = cursor.fetchall()
    products = []
    for r in rows:
        p = dict(r)
        if p.get('gallery_images') and isinstance(p['gallery_images'], str):
            try:
                p['gallery_images'] = json.loads(p['gallery_images'])
            except Exception:
                p['gallery_images'] = []
        elif not p.get('gallery_images'):
            p['gallery_images'] = []
        p['variants'] = get_variants_for_product(cursor, p['id'], include_inactive=True)
        products.append(p)
    conn.close()
    return jsonify({'seller': dict(seller), 'products': products})


# ===========================================================================
# Seller Dashboard & Product Management Endpoints (Approved Sellers Only)
# ===========================================================================

def _hydrate_seller_products(cursor, rows):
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
        cursor.execute(
            f"SELECT * FROM product_variants WHERE product_id IN ({placeholders}) ORDER BY is_default DESC, id ASC",
            tuple(product_ids),
        )
        by_pid = {}
        for vr in cursor.fetchall():
            dv = _deserialize_variant(vr)
            by_pid.setdefault(dv['product_id'], []).append(dv)
        for p in products:
            p['variants'] = by_pid.get(p['id'], [])
    return products


@sellers_bp.route('/api/seller/dashboard', methods=['GET'])
@seller_required
def get_seller_dashboard():
    """Return real dashboard metrics, inventory overview, and recent activity for the authenticated seller."""
    seller = get_current_seller()
    seller_id = seller['id']

    conn = get_db()
    cursor = conn.cursor()

    cursor.execute('SELECT * FROM products WHERE seller_id = %s ORDER BY id DESC', (seller_id,))
    products = _hydrate_seller_products(cursor, cursor.fetchall())

    total_products = len(products)
    active_products = sum(1 for p in products if (p.get('status') or 'active') == 'active')
    pending_products = sum(1 for p in products if p.get('status') == 'pending')
    rejected_products = sum(1 for p in products if p.get('status') == 'rejected')
    draft_products = sum(1 for p in products if p.get('status') == 'draft')
    inactive_products = sum(1 for p in products if p.get('status') == 'inactive')

    total_stock = sum(int(p.get('quantity') or 0) for p in products)
    low_stock_count = sum(1 for p in products if 0 < int(p.get('quantity') or 0) <= 5)
    out_of_stock_count = sum(1 for p in products if int(p.get('quantity') or 0) == 0)

    cursor.execute('''
        SELECT id, previous_status, new_status, reason, created_at
        FROM seller_status_history
        WHERE seller_id = %s
        ORDER BY created_at DESC, id DESC
        LIMIT 10
    ''', (seller_id,))
    recent_activity = [dict(r) for r in cursor.fetchall()]

    conn.close()
    return jsonify({
        'seller': seller,
        'metrics': {
            'total_products': total_products,
            'active_products': active_products,
            'pending_products': pending_products,
            'rejected_products': rejected_products,
            'draft_products': draft_products,
            'inactive_products': inactive_products,
            'total_stock': total_stock,
            'low_stock_count': low_stock_count,
            'out_of_stock_count': out_of_stock_count,
        },
        'recent_activity': recent_activity,
        'recent_products': products[:5],
    })


@sellers_bp.route('/api/seller/products', methods=['GET'])
@seller_required
def list_seller_products():
    """List products owned strictly by the authenticated approved seller."""
    seller = get_current_seller()
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM products WHERE seller_id = %s ORDER BY id DESC', (seller['id'],))
    products = _hydrate_seller_products(cursor, cursor.fetchall())
    conn.close()
    return jsonify({'products': products})


@sellers_bp.route('/api/seller/products', methods=['POST'])
@seller_required
def create_seller_product():
    """Create a new product owned by the authenticated approved seller (starts as pending or draft)."""
    seller = get_current_seller()
    data = request.get_json(silent=True) or {}

    name = str(data.get('name', '')).strip()
    category = str(data.get('category', 'Electronics')).strip() or 'Electronics'
    try:
        quantity = int(data.get('quantity', 0))
        price = float(data.get('price', 0.0))
        original_price = float(data.get('original_price', price * 1.2))
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid numeric price or quantity.'}), 400

    if not name or len(name) < 2 or price < 0 or quantity < 0:
        return jsonify({'error': 'Valid product name, non-negative price, and non-negative quantity are required.'}), 400

    # Seller-submitted products can only start as 'draft' or 'pending' (never self-published as 'active')
    requested_status = str(data.get('status', 'pending')).strip().lower()
    if requested_status not in ('draft', 'pending'):
        return jsonify({'error': "New seller products must start as 'pending' or 'draft'."}), 400

    status_str, is_active = sync_product_status_and_active(status=requested_status)

    image_url = str(data.get('image_url') or data.get('image') or '/static/images/p1.svg').strip()
    image_public_id = data.get('image_public_id')
    description = str(data.get('description', '')).strip() or 'Marketplace seller product listing.'
    sku = str(data.get('sku') or '').strip() or f"EC-S{seller['id']}-{int(time.time()) % 100000:05d}-{secrets.token_hex(2).upper()}"
    gallery_images = data.get('gallery_images')
    gallery_images_str = json.dumps(gallery_images) if isinstance(gallery_images, list) else (gallery_images or '[]')

    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute('''
            INSERT INTO products (
                name, category, price, original_price, quantity, rating, rating_count,
                image, image_url, image_public_id, description, category_id, subcategory_id,
                nested_category_id, sku, supplier_id, seller_id, gallery_images, is_active, status
            )
            VALUES (%s, %s, %s, %s, %s, 4.5, 0, %s, %s, %s, %s, %s, %s, %s, %s, NULL, %s, %s, %s, %s)
            RETURNING id
        ''', (
            name, category, price, original_price, quantity,
            image_url, image_url, image_public_id, description,
            data.get('category_id'), data.get('subcategory_id'), data.get('nested_category_id'),
            sku, seller['id'], gallery_images_str, is_active, status_str
        ))
        new_id = cursor.fetchone()['id']

        create_product_variant(
            cursor,
            product_id=new_id,
            price=price,
            stock=quantity,
            sku=sku,
            options=data.get('variant_options') or {},
            is_active=1,
            is_default=1,
        )
        conn.commit()
        cursor.execute('SELECT * FROM products WHERE id = %s', (new_id,))
        product = _hydrate_seller_products(cursor, [cursor.fetchone()])[0]
        conn.close()
        return jsonify({'success': True, 'product': product}), 201
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({'error': f'Failed to create product: {exc}'}), 400


@sellers_bp.route('/api/seller/products/<int:product_id>', methods=['PUT'])
@seller_required
def update_seller_product(product_id):
    """Update a product owned strictly by the authenticated seller."""
    seller = get_current_seller()
    data = request.get_json(silent=True) or {}

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM products WHERE id = %s', (product_id,))
    existing = cursor.fetchone()
    if not existing:
        conn.close()
        return jsonify({'error': 'Product not found.'}), 404
    if existing.get('seller_id') != seller['id']:
        conn.close()
        return jsonify({'error': 'Access denied: you do not own this product.'}), 403

    try:
        name = str(data.get('name', existing['name'])).strip()
        category = str(data.get('category', existing['category'])).strip()
        quantity = int(data.get('quantity', existing['quantity']))
        price = float(data.get('price', existing['price']))
        original_price = float(data.get('original_price', existing.get('original_price') or price))
        description = str(data.get('description', existing.get('description') or '')).strip()
        image_url = str(data.get('image_url', existing.get('image_url') or existing.get('image') or '')).strip()
        image_public_id = data.get('image_public_id', existing.get('image_public_id'))
        sku = str(data.get('sku', existing.get('sku') or '')).strip() or existing.get('sku')
    except (TypeError, ValueError):
        conn.close()
        return jsonify({'error': 'Invalid product field values.'}), 400

    if not name or price < 0 or quantity < 0:
        conn.close()
        return jsonify({'error': 'Product name, price, and stock must be valid.'}), 400

    # Enforce seller lifecycle permissions: sellers cannot self-approve ('active')
    current_status = (existing.get('status') or 'pending').lower()
    requested_status = data.get('status')
    if requested_status is not None:
        req_s = str(requested_status).strip().lower()
        if req_s == 'active' and current_status != 'active':
            conn.close()
            return jsonify({'error': 'Products require administrator approval to become active.'}), 403
        if req_s not in ('draft', 'pending', 'inactive', 'active'):
            conn.close()
            return jsonify({'error': f"Invalid seller status transition to '{req_s}'."}), 400
        status_str, is_active = sync_product_status_and_active(status=req_s)
    else:
        status_str, is_active = sync_product_status_and_active(
            existing_status=current_status,
            existing_active=existing.get('is_active', 1),
        )

    gallery_images = data.get('gallery_images', existing.get('gallery_images'))
    gallery_images_str = json.dumps(gallery_images) if isinstance(gallery_images, list) else (gallery_images or '[]')

    try:
        cursor.execute('''
            UPDATE products
            SET name = %s, category = %s, price = %s, original_price = %s,
                description = %s, image = %s, image_url = %s, image_public_id = %s,
                sku = %s, gallery_images = %s, is_active = %s, status = %s
            WHERE id = %s AND seller_id = %s
        ''', (
            name, category, price, original_price,
            description, image_url, image_url, image_public_id,
            sku, gallery_images_str, is_active, status_str,
            product_id, seller['id']
        ))

        set_product_default_variant_stock(cursor, product_id=product_id, new_stock=quantity, new_price=price, sku=sku)
        conn.commit()
        cursor.execute('SELECT * FROM products WHERE id = %s', (product_id,))
        updated = _hydrate_seller_products(cursor, [cursor.fetchone()])[0]
        conn.close()
        return jsonify({'success': True, 'product': updated})
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({'error': f'Failed to update product: {exc}'}), 400


@sellers_bp.route('/api/seller/products/<int:product_id>/variants', methods=['POST'])
@seller_required
def add_seller_product_variant(product_id):
    """Create a variant for a product owned strictly by the authenticated seller."""
    seller = get_current_seller()
    data = request.get_json(silent=True) or {}

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM products WHERE id = %s', (product_id,))
    prod = cursor.fetchone()
    if not prod:
        conn.close()
        return jsonify({'error': 'Product not found.'}), 404
    if prod.get('seller_id') != seller['id']:
        conn.close()
        return jsonify({'error': 'Access denied: you do not own this product.'}), 403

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


@sellers_bp.route('/api/seller/products/<int:product_id>/variants/<int:variant_id>', methods=['PUT'])
@seller_required
def update_seller_product_variant(product_id, variant_id):
    """Update a variant owned strictly by the authenticated seller."""
    seller = get_current_seller()
    data = request.get_json(silent=True) or {}

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id, seller_id FROM products WHERE id = %s', (product_id,))
    prod = cursor.fetchone()
    if not prod:
        conn.close()
        return jsonify({'error': 'Product not found.'}), 404
    if prod.get('seller_id') != seller['id']:
        conn.close()
        return jsonify({'error': 'Access denied: you do not own this product.'}), 403

    cursor.execute('SELECT * FROM product_variants WHERE id = %s AND product_id = %s', (variant_id, product_id))
    existing = cursor.fetchone()
    if not existing:
        conn.close()
        return jsonify({'error': 'Variant not found for this product.'}), 404

    try:
        price = float(data.get('price', existing['price']))
        stock = int(data.get('stock', existing['stock']))
        if price < 0 or stock < 0:
            conn.close()
            return jsonify({'error': 'Variant price and stock cannot be negative.'}), 400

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
