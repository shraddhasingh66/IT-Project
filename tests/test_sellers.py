"""
EasyCart Stage 1B Seller Identity, OTP Verification, Approval & Authorization Tests.
"""
import os
from datetime import datetime, timedelta
from tests.base import BaseTestCase
from Backend.common.security import seller_required, get_current_seller
from Backend.sellers.otp_provider import normalize_india_e164, DevMockOTPProvider


class TestSellers(BaseTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Register a lightweight test-only route using @seller_required
        @cls.app.route('/api/test-only/seller-protected', methods=['GET'])
        @seller_required
        def _test_seller_protected():
            from flask import jsonify
            s = get_current_seller()
            return jsonify({'ok': True, 'seller_id': s['id'], 'status': s['status']})

    def _register_customer(self, email, password='Password123!', name='Seller Candidate'):
        self.client.post('/api/auth/logout')
        res = self.client.post('/api/auth/register', json={
            'name': name,
            'email': email,
            'password': password,
        })
        self.assertEqual(res.status_code, 200)
        return res.get_json()['user']

    def _login_admin(self):
        self.client.post('/api/auth/logout')
        cookie = self.client.get_cookie('csrf_token')
        with self.client.session_transaction() as sess:
            sess['user_id'] = 4
            sess['user_email'] = 'suvrokayal2005@gmail.com'
            sess['email'] = 'suvrokayal2005@gmail.com'
            sess['user_role'] = 'admin'
            sess['role'] = 'admin'
            if cookie is not None and cookie.value:
                sess['csrf_token'] = cookie.value

    def test_phone_normalization_india_allowlist(self):
        self.assertEqual(normalize_india_e164('9876543210'), '+919876543210')
        self.assertEqual(normalize_india_e164('+91 98765-43210'), '+919876543210')
        self.assertEqual(normalize_india_e164('09876543210'), '+919876543210')
        self.assertIsNone(normalize_india_e164('+14155552671'))
        self.assertIsNone(normalize_india_e164('1234567890'))

    def test_dev_mock_forbidden_in_production(self):
        orig = os.environ.get('FLASK_ENV')
        try:
            os.environ['FLASK_ENV'] = 'production'
            with self.assertRaises(RuntimeError):
                DevMockOTPProvider().start('+919876543210')
        finally:
            os.environ['FLASK_ENV'] = orig or 'testing'

    def test_otp_cooldown_attempt_limits_and_one_time_use(self):
        self._register_customer('otp_flow@example.com')
        phone = '+919811112222'

        # 1. Start OTP
        r1 = self.client.post('/api/seller/otp/start', json={'phone': phone})
        self.assertEqual(r1.status_code, 200)

        # 2. Immediate resend blocked by 60s cooldown
        r_cool = self.client.post('/api/seller/otp/start', json={'phone': phone})
        self.assertEqual(r_cool.status_code, 429)

        # 3. Wrong OTP attempts decrement and lock after 5 tries
        for i in range(4):
            bad = self.client.post('/api/seller/otp/verify', json={'phone': phone, 'code': '000000'})
            self.assertEqual(bad.status_code, 400)
        bad5 = self.client.post('/api/seller/otp/verify', json={'phone': phone, 'code': '000000'})
        self.assertEqual(bad5.status_code, 400)

        locked = self.client.post('/api/seller/otp/verify', json={'phone': phone, 'code': '123456'})
        self.assertEqual(locked.status_code, 429)

        # 4. Reset cooldown in DB and start fresh OTP, then verify once and ensure one-time semantics
        conn, cursor = self.get_db_cursor()
        past = (datetime.utcnow() - timedelta(minutes=2)).strftime('%Y-%m-%d %H:%M:%S')
        cursor.execute("UPDATE phone_otp_state SET status = 'pending', attempts = 0, last_sent_at = %s WHERE phone_e164 = %s", (past, phone))
        conn.commit()
        conn.close()

        ok_verify = self.client.post('/api/seller/otp/verify', json={'phone': phone, 'code': '123456'})
        self.assertEqual(ok_verify.status_code, 200)
        self.assertTrue(ok_verify.get_json().get('phone_verified'))

        # Reuse rejected
        reuse = self.client.post('/api/seller/otp/verify', json={'phone': phone, 'code': '123456'})
        self.assertEqual(reuse.status_code, 400)

    def test_phone_linking_isolation_across_accounts(self):
        self._register_customer('owner_a@example.com')
        phone = '+919822223333'
        self.assertEqual(self.client.post('/api/seller/otp/start', json={'phone': phone}).status_code, 200)
        self.assertEqual(self.client.post('/api/seller/otp/verify', json={'phone': phone, 'code': '123456'}).status_code, 200)

        # Second account cannot link the same verified phone and receives generic error
        self._register_customer('owner_b@example.com')
        conflict = self.client.post('/api/seller/otp/start', json={'phone': phone})
        self.assertEqual(conflict.status_code, 400)
        self.assertNotIn('owner_a', conflict.get_json().get('error', '').lower())

    def test_seller_lifecycle_approval_rejection_suspension_reapplication(self):
        user = self._register_customer('artisan@example.com')
        phone = '+919833334444'

        # Cannot apply without verified phone
        no_phone = self.client.post('/api/seller/apply', json={
            'store_name': 'Artisan Studio',
            'store_description': 'Handcrafted goods',
            'contact_phone': phone,
        })
        self.assertEqual(no_phone.status_code, 400)

        # Verify phone and apply
        self.assertEqual(self.client.post('/api/seller/otp/start', json={'phone': phone}).status_code, 200)
        self.assertEqual(self.client.post('/api/seller/otp/verify', json={'phone': phone, 'code': '123456'}).status_code, 200)

        applied = self.client.post('/api/seller/apply', json={
            'store_name': 'Artisan Studio',
            'store_description': 'Handcrafted goods',
            'contact_phone': phone,
        })
        self.assertEqual(applied.status_code, 201)
        seller_id = applied.get_json()['profile']['id']
        self.assertEqual(applied.get_json()['profile']['status'], 'pending')

        # Duplicate application prevented
        dup = self.client.post('/api/seller/apply', json={
            'store_name': 'Artisan Studio 2',
            'store_description': 'Duplicate',
            'contact_phone': phone,
        })
        self.assertEqual(dup.status_code, 409)

        # Pending seller blocked by @seller_required
        self.assertEqual(self.client.get('/api/test-only/seller-protected').status_code, 403)

        # Customer cannot approve themselves
        self.assertEqual(self.client.post(f'/api/admin/sellers/{seller_id}/approve', json={}).status_code, 403)

        # Admin rejects with reason
        self._login_admin()
        rej = self.client.post(f'/api/admin/sellers/{seller_id}/reject', json={'reason': 'Incomplete catalog details'})
        self.assertEqual(rej.status_code, 200)
        self.assertEqual(rej.get_json()['seller']['status'], 'rejected')

        # Customer logs back in, still blocked by @seller_required, then reapplies
        self.client.post('/api/auth/logout')
        self.client.post('/api/auth/login', json={'email': 'artisan@example.com', 'password': 'Password123!'})
        self.assertEqual(self.client.get('/api/test-only/seller-protected').status_code, 403)

        reapp = self.client.post('/api/seller/reapply', json={
            'store_name': 'Artisan Studio Updated',
            'store_description': 'Full catalog details included',
            'contact_phone': phone,
        })
        self.assertEqual(reapp.status_code, 200)
        self.assertEqual(reapp.get_json()['profile']['status'], 'pending')
        self.assertEqual(reapp.get_json()['profile']['reapplication_count'], 1)

        # Admin approves -> @seller_required now grants access
        self._login_admin()
        app_res = self.client.post(f'/api/admin/sellers/{seller_id}/approve', json={'reason': 'Verified'})
        self.assertEqual(app_res.status_code, 200)

        self.client.post('/api/auth/logout')
        self.client.post('/api/auth/login', json={'email': 'artisan@example.com', 'password': 'Password123!'})
        ok_seller = self.client.get('/api/test-only/seller-protected')
        self.assertEqual(ok_seller.status_code, 200)
        self.assertEqual(ok_seller.get_json()['seller_id'], seller_id)

        # Admin suspends -> @seller_required blocks again, then reinstates
        self._login_admin()
        susp = self.client.post(f'/api/admin/sellers/{seller_id}/suspend', json={'reason': 'Policy check'})
        self.assertEqual(susp.status_code, 200)

        self.client.post('/api/auth/logout')
        self.client.post('/api/auth/login', json={'email': 'artisan@example.com', 'password': 'Password123!'})
        self.assertEqual(self.client.get('/api/test-only/seller-protected').status_code, 403)

        self._login_admin()
        rein = self.client.post(f'/api/admin/sellers/{seller_id}/reinstate', json={'reason': 'Cleared'})
        self.assertEqual(rein.status_code, 200)
        detail = self.client.get(f'/api/admin/sellers/{seller_id}')
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(len(detail.get_json()['history']) >= 5)
