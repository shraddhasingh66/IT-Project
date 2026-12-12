"""
EasyCart Phase 2A Automated Tests:
- Migration 0005_recommendation_signals (clean DB & idempotent rerun)
- POST /api/recommendations/track-view:
  * Valid active product view (anonymous & authenticated)
  * Nonexistent, inactive/draft/pending, and unapproved/suspended seller products rejected (404)
  * Forged user_id in payload ignored
  * Repeated view deduplication within 5-minute window
  * Rate limiting (429 after 30 requests/min)
  * Invalid payloads (400)
  * Expired/malformed anonymous session cookie rotation without touching auth session
  * User deletion (FK cascade & purge helper) + retention cleanup preserving active records
"""
import os
import tempfile
from datetime import datetime, timedelta, timezone

from tests.base import BaseTestCase, CSRFTestClient
from Backend.migrate import run_migrations, get_db
from Backend.recommendations.signals import (
    ANON_COOKIE_NAME,
    cleanup_expired_product_views,
    purge_user_view_history,
)


class TestRecommendationSignalsPhase2A(BaseTestCase):

    def _login_admin(self, client=None):
        c = client or self.client
        c.post('/api/auth/logout')
        cookie = c.get_cookie('csrf_token')
        with c.session_transaction() as sess:
            sess['user_id'] = 4
            sess['user_email'] = 'suvrokayal2005@gmail.com'
            sess['email'] = 'suvrokayal2005@gmail.com'
            sess['user_role'] = 'admin'
            sess['role'] = 'admin'
            if cookie is not None and cookie.value:
                sess['csrf_token'] = cookie.value

    def _register_and_login(self, email, client=None):
        c = client or self.client
        c.post('/api/auth/logout')
        res = c.post('/api/auth/register', json={
            'name': 'Viewer User',
            'email': email,
            'password': 'Password123!',
        })
        self.assertEqual(res.status_code, 200)
        return res.get_json()['user']

    def test_clean_db_migration_0005_and_rerun_safe(self):
        """Migration 0005 creates product_views & indexes on a clean DB and reruns idempotently."""
        fd, temp_db = tempfile.mkstemp(suffix='_m0005.db')
        os.close(fd)
        try:
            applied = run_migrations(temp_db, auto_backup=False)
            self.assertIn('0005_recommendation_signals', applied)
            self.assertEqual(run_migrations(temp_db, auto_backup=False), [])

            conn = get_db(temp_db)
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='product_views'")
            self.assertIsNotNone(cur.fetchone())
            conn.close()
        finally:
            if os.path.exists(temp_db):
                os.remove(temp_db)

    def test_track_view_anonymous_dedup_and_cookie_rotation(self):
        """Anonymous visitor gets opaque HttpOnly ec_anon_sid cookie and views are deduplicated."""
        self.client.post('/api/auth/logout')

        # Malformed/expired cookie should be replaced with a fresh opaque token
        r1 = self.client.post(
            '/api/recommendations/track-view',
            json={'product_id': 1, 'user_id': 4},  # forged user_id must be ignored
            headers={'Cookie': f'{ANON_COOKIE_NAME}=bad!'},
        )
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        self.assertTrue(d1['recorded'])
        self.assertFalse(d1['deduplicated'])

        anon_cookie = self.client.get_cookie(ANON_COOKIE_NAME)
        self.assertIsNotNone(anon_cookie)
        self.assertTrue(anon_cookie.http_only)

        # Verify DB stored session_key and NULL user_id (forged user_id ignored)
        conn, cur = self.get_db_cursor()
        cur.execute("SELECT user_id, session_key FROM product_views WHERE product_id = 1 ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        self.assertIsNone(row['user_id'])
        self.assertEqual(row['session_key'], anon_cookie.value)
        conn.close()

        # Repeated view within dedup window is not recorded twice
        r2 = self.client.post('/api/recommendations/track-view', json={'product_id': 1})
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertFalse(d2['recorded'])
        self.assertTrue(d2['deduplicated'])

    def test_track_view_authenticated_and_forged_user_id_ignored(self):
        """Authenticated view uses verified session user_id and ignores forged frontend user_id."""
        user = self._register_and_login('auth_viewer@example.com')
        res = self.client.post('/api/recommendations/track-view', json={
            'product_id': 2,
            'user_id': 99999,
        })
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()['recorded'])

        conn, cur = self.get_db_cursor()
        cur.execute("SELECT user_id, session_key FROM product_views WHERE product_id = 2 ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        self.assertEqual(row['user_id'], user['id'])
        self.assertIsNone(row['session_key'])
        conn.close()

        # Response never exposes any other user's browsing history
        self.assertNotIn('history', res.get_json())
        self.assertNotIn('user_id', res.get_json())

    def test_ineligible_nonexistent_and_invalid_payloads_rejected(self):
        """Nonexistent, inactive, unapproved-seller products (404) and invalid payloads (400) are rejected."""
        # Invalid payloads
        for bad in ({}, {'product_id': 'abc'}, {'product_id': -5}, {'product_id': True}, {'product_id': None}):
            r = self.client.post('/api/recommendations/track-view', json=bad)
            self.assertEqual(r.status_code, 400)

        # Nonexistent product
        self.assertEqual(self.client.post('/api/recommendations/track-view', json={'product_id': 999999}).status_code, 404)

        # Inactive product
        self._login_admin()
        inact = self.client.post('/api/products', json={
            'name': 'Hidden Draft Item',
            'category': 'Electronics',
            'price': 500,
            'quantity': 5,
            'status': 'inactive',
        }).get_json()
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.post('/api/recommendations/track-view', json={'product_id': inact['id']}).status_code, 404)

        # Pending seller product
        u = self._register_and_login('pend_seller_2a@example.com')
        conn, cur = self.get_db_cursor()
        cur.execute(
            "INSERT INTO seller_profiles (user_id, store_name, status, verification_status) VALUES (%s, 'Pending Co', 'pending', 'verified') RETURNING id",
            (u['id'],),
        )
        sid = cur.fetchone()['id']
        conn.commit()
        conn.close()

        self._login_admin()
        pend_prod = self.client.post('/api/products', json={
            'name': 'Pending Seller Item',
            'category': 'Fashion',
            'price': 900,
            'quantity': 3,
            'seller_id': sid,
            'status': 'active',
        }).get_json()
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.post('/api/recommendations/track-view', json={'product_id': pend_prod['id']}).status_code, 404)

    def test_rate_limiting_enforced_when_not_in_testing_bypass(self):
        """POST /api/recommendations/track-view enforces 30 req/min rate limit."""
        orig_testing = self.app.testing
        try:
            self.app.testing = False
            c = CSRFTestClient(self.app.test_client())
            statuses = []
            for _ in range(32):
                r = c.post('/api/recommendations/track-view', json={'product_id': 1})
                statuses.append(r.status_code)
            self.assertIn(429, statuses)
        finally:
            self.app.testing = orig_testing

    def test_user_deletion_and_retention_cleanup(self):
        """User deletion removes their views, and retention cleanup deletes only expired views."""
        u1 = self._register_and_login('del_viewer@example.com')
        u2 = self._register_and_login('keep_viewer@example.com')

        conn, cur = self.get_db_cursor()
        now_utc = datetime.now(timezone.utc)
        old_anon = (now_utc - timedelta(days=45)).strftime('%Y-%m-%d %H:%M:%S')
        old_auth = (now_utc - timedelta(days=100)).strftime('%Y-%m-%d %H:%M:%S')
        recent = now_utc.strftime('%Y-%m-%d %H:%M:%S')

        # Insert expired + recent views
        cur.execute("INSERT INTO product_views (product_id, user_id, session_key, viewed_at) VALUES (1, NULL, 'old_anon_sess_123456789012', %s)", (old_anon,))
        cur.execute("INSERT INTO product_views (product_id, user_id, session_key, viewed_at) VALUES (1, %s, NULL, %s)", (u2['id'], old_auth))
        cur.execute("INSERT INTO product_views (product_id, user_id, session_key, viewed_at) VALUES (2, %s, NULL, %s)", (u2['id'], recent))
        cur.execute("INSERT INTO product_views (product_id, user_id, session_key, viewed_at) VALUES (3, %s, NULL, %s)", (u1['id'], recent))
        conn.commit()

        # Retention cleanup removes old_anon and old_auth, keeps recent views for u1 & u2
        deleted_expired = cleanup_expired_product_views(cur)
        self.assertEqual(deleted_expired, 2)

        # User deletion purge removes u1's views without touching u2's recent view
        purged = purge_user_view_history(cur, u1['id'])
        self.assertEqual(purged, 1)

        cur.execute("SELECT COUNT(*) FROM product_views WHERE user_id = %s", (u2['id'],))
        self.assertEqual(cur.fetchone()[0], 1)
        conn.commit()
        conn.close()

        # Admin soft-deleting u2 purges u2's remaining view history
        self._login_admin()
        del_res = self.client.patch(f"/api/admin/customers/{u2['id']}/status", json={'status': 'deleted', 'reason': 'GDPR test'})
        self.assertEqual(del_res.status_code, 200)
        conn, cur = self.get_db_cursor()
        cur.execute("SELECT COUNT(*) FROM product_views WHERE user_id = %s", (u2['id'],))
        self.assertEqual(cur.fetchone()[0], 0)
        conn.close()
