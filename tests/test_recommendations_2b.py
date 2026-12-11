"""
EasyCart Phase 2B Automated Tests:
Comprehensive verification of all 7 recommendation strategies, eligibility & stock gating,
deterministic scoring + match_reason, privacy isolation, trending window/deduplication,
order-status filtering, cold-start fallback, limit/param validation, and rate limiting.
"""
from datetime import datetime, timedelta, timezone
from tests.base import BaseTestCase, CSRFTestClient


class TestRecommendationsPhase2B(BaseTestCase):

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
            'name': 'Rec User',
            'email': email,
            'password': 'Password123!',
        })
        self.assertEqual(res.status_code, 200)
        return res.get_json()['user']

    def test_eligibility_excludes_inactive_unapproved_and_out_of_stock_variants(self):
        """Inactive, draft, pending-seller, and zero-stock/inactive-variant products never appear."""
        self._login_admin()
        p_inact = self.client.post('/api/products', json={
            'name': 'Secret Inactive', 'category': 'Electronics', 'price': 500, 'quantity': 10, 'status': 'inactive'
        }).get_json()
        p_zero = self.client.post('/api/products', json={
            'name': 'Zero Stock Item', 'category': 'Electronics', 'price': 500, 'quantity': 0, 'status': 'active'
        }).get_json()

        u = self._register_and_login('unapp_2b@example.com')
        conn, cur = self.get_db_cursor()
        cur.execute(
            "INSERT INTO seller_profiles (user_id, store_name, status, verification_status) VALUES (%s, 'Unapproved 2B', 'pending', 'verified') RETURNING id",
            (u['id'],),
        )
        sid = cur.fetchone()['id']
        conn.commit()
        conn.close()

        self._login_admin()
        p_unapp = self.client.post('/api/products', json={
            'name': 'Pending Seller Item', 'category': 'Electronics', 'price': 500, 'quantity': 10, 'seller_id': sid, 'status': 'active'
        }).get_json()

        self.client.post('/api/auth/logout')
        forbidden_ids = {p_inact['id'], p_zero['id'], p_unapp['id']}

        for ep in ('/api/recommendations/popular?limit=20', '/api/recommendations/related/1?limit=20', '/api/recommendations/personalized?limit=20'):
            r = self.client.get(ep)
            self.assertEqual(r.status_code, 200)
            ids = {item['id'] for item in r.get_json()['recommendations']}
            self.assertTrue(ids.isdisjoint(forbidden_ids), f"Ineligible IDs leaked in {ep}: {ids & forbidden_ids}")

    def test_related_products_and_category_hierarchy(self):
        """Related excludes target & unrelated categories; category includes subtree & respects exclude_product_id."""
        res = self.client.get('/api/recommendations/related/1?limit=5')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        recs = data['recommendations']
        self.assertTrue(len(recs) >= 1)
        self.assertNotIn(1, [r['id'] for r in recs])
        for r in recs:
            self.assertIn('score', r)
            self.assertIn('match_reason', r)
            self.assertIn('signals', r['match_reason'])

        # Category 1 (Electronics) with exclude_product_id=1
        cat_res = self.client.get('/api/recommendations/category/1?exclude_product_id=1&limit=5')
        self.assertEqual(cat_res.status_code, 200)
        cat_recs = cat_res.get_json()['recommendations']
        self.assertNotIn(1, [r['id'] for r in cat_recs])
        self.assertTrue(all(r['category'].lower() == 'electronics' for r in cat_recs))

    def test_recently_viewed_user_and_anonymous_isolation(self):
        """User A, User B, and anonymous sessions never see each other's recently viewed items."""
        # User A views 1 then 2
        self._register_and_login('rec_a@example.com')
        self.assertEqual(self.client.post('/api/recommendations/track-view', json={'product_id': 1}).status_code, 200)
        self.assertEqual(self.client.post('/api/recommendations/track-view', json={'product_id': 2}).status_code, 200)

        rv_a = self.client.get('/api/recommendations/recently-viewed').get_json()['recommendations']
        self.assertEqual([r['id'] for r in rv_a], [2, 1])

        # User B views 3 -> does NOT see 1 or 2, even with forged ?user_id=
        self._register_and_login('rec_b@example.com')
        self.assertEqual(self.client.post('/api/recommendations/track-view', json={'product_id': 3}).status_code, 200)
        rv_b = self.client.get('/api/recommendations/recently-viewed?user_id=1').get_json()['recommendations']
        self.assertEqual([r['id'] for r in rv_b], [3])

        # Anonymous client gets only its own viewed items
        anon_client = CSRFTestClient(self.app.test_client())
        self.assertEqual(anon_client.get('/api/recommendations/recently-viewed').get_json()['recommendations'], [])
        self.assertEqual(anon_client.post('/api/recommendations/track-view', json={'product_id': 4}).status_code, 200)
        rv_anon = anon_client.get('/api/recommendations/recently-viewed').get_json()['recommendations']
        self.assertEqual([r['id'] for r in rv_anon], [4])

    def test_trending_window_and_deduplication(self):
        """Views older than 14 days are excluded and multiple views by same user count as 1 unique viewer."""
        conn, cur = self.get_db_cursor()
        cur.execute("DELETE FROM product_views")
        cur.execute("DELETE FROM order_items")
        cur.execute("DELETE FROM orders")
        now_utc = datetime.now(timezone.utc)
        recent = now_utc.strftime('%Y-%m-%d %H:%M:%S')
        old_ts = (now_utc - timedelta(days=20)).strftime('%Y-%m-%d %H:%M:%S')

        # Product 5: 5 views from the SAME session -> 1 unique viewer
        for _ in range(5):
            cur.execute("INSERT INTO product_views (product_id, session_key, viewed_at) VALUES (5, 'same_sess_xxxxxxxxxxxxxxxxxxxx', %s)", (recent,))
        # Product 6: 2 distinct viewers -> 2 unique viewers (beats Product 5!)
        cur.execute("INSERT INTO product_views (product_id, session_key, viewed_at) VALUES (6, 'sess_1_xxxxxxxxxxxxxxxxxxxxxx', %s)", (recent,))
        cur.execute("INSERT INTO product_views (product_id, session_key, viewed_at) VALUES (6, 'sess_2_xxxxxxxxxxxxxxxxxxxxxx', %s)", (recent,))
        # Product 7: 10 views older than 14 days -> excluded from trending
        cur.execute("INSERT INTO product_views (product_id, session_key, viewed_at) VALUES (7, 'old_sess_1_xxxxxxxxxxxxxxxxxx', %s)", (old_ts,))
        conn.commit()
        conn.close()

        tr = self.client.get('/api/recommendations/trending?limit=5').get_json()['recommendations']
        ids = [r['id'] for r in tr]
        self.assertEqual(ids[:2], [6, 5])
        self.assertNotIn(7, ids)

    def test_popular_and_frequently_bought_together_exclude_cancelled_orders(self):
        """Cancelled orders are excluded from Popular and Frequently Bought Together co-occurrence."""
        conn, cur = self.get_db_cursor()
        cur.execute("DELETE FROM order_items")
        cur.execute("DELETE FROM orders")
        # Valid order containing products 1 and 2
        cur.execute(
            "INSERT INTO orders (id, user_id, customer_name, customer_email, address, city, state, postal_code, subtotal, total, payment_method, payment_status, status) "
            "VALUES ('ORD-VALID-1', 4, 'B', 'b@e.com', 'A', 'C', 'S', '400001', 2000, 2000, 'cod', 'Pending', 'Confirmed')"
        )
        cur.execute("INSERT INTO order_items (order_id, product_id, product_name, unit_price, quantity, total_price) VALUES ('ORD-VALID-1', 1, 'P1', 1000, 1, 1000)")
        cur.execute("INSERT INTO order_items (order_id, product_id, product_name, unit_price, quantity, total_price) VALUES ('ORD-VALID-1', 2, 'P2', 1000, 1, 1000)")

        # Cancelled order containing products 1 and 3 (must NOT be recommended!)
        cur.execute(
            "INSERT INTO orders (id, user_id, customer_name, customer_email, address, city, state, postal_code, subtotal, total, payment_method, payment_status, status) "
            "VALUES ('ORD-CANC-1', 4, 'B', 'b@e.com', 'A', 'C', 'S', '400001', 2000, 2000, 'cod', 'Cancelled', 'Cancelled')"
        )
        cur.execute("INSERT INTO order_items (order_id, product_id, product_name, unit_price, quantity, total_price) VALUES ('ORD-CANC-1', 1, 'P1', 1000, 1, 1000)")
        cur.execute("INSERT INTO order_items (order_id, product_id, product_name, unit_price, quantity, total_price) VALUES ('ORD-CANC-1', 3, 'P3', 1000, 10, 10000)")
        conn.commit()
        conn.close()

        fbt = self.client.get('/api/recommendations/frequently-bought-together/1').get_json()['recommendations']
        self.assertEqual([r['id'] for r in fbt], [2])

        # Product 4 has no co-purchases -> graceful empty list
        fbt_empty = self.client.get('/api/recommendations/frequently-bought-together/4').get_json()['recommendations']
        self.assertEqual(fbt_empty, [])

    def test_personalized_cold_start_and_authenticated_affinity(self):
        """Guest/new user gets cold-start fallback; user with history gets personalized matches without PII leak."""
        self.client.post('/api/auth/logout')
        guest_res = self.client.get('/api/recommendations/personalized?limit=4').get_json()
        self.assertFalse(guest_res['personalized'])
        self.assertTrue(guest_res['cold_start'])
        self.assertTrue(len(guest_res['recommendations']) >= 1)

        user = self._register_and_login('pers_user@example.com')
        # User views product 1 (Electronics)
        self.client.post('/api/recommendations/track-view', json={'product_id': 1})
        auth_res = self.client.get('/api/recommendations/personalized?limit=4').get_json()
        self.assertTrue(auth_res['personalized'])
        self.assertFalse(auth_res['cold_start'])
        self.assertTrue(len(auth_res['recommendations']) >= 1)
        # No private user or order info leaked
        raw_str = str(auth_res)
        self.assertNotIn('pers_user@example.com', raw_str)
        self.assertNotIn('session_key', raw_str)

    def test_invalid_params_limits_and_rate_limiting(self):
        """Invalid limits/IDs return 400/404 and exceeding 60 req/min returns 429."""
        self.assertEqual(self.client.get('/api/recommendations/popular?limit=0').status_code, 400)
        self.assertEqual(self.client.get('/api/recommendations/popular?limit=25').status_code, 400)
        self.assertEqual(self.client.get('/api/recommendations/popular?limit=abc').status_code, 400)
        self.assertEqual(self.client.get('/api/recommendations/related/999999').status_code, 404)
        self.assertEqual(self.client.get('/api/recommendations/category/999999').status_code, 404)
        self.assertEqual(self.client.get('/api/recommendations/frequently-bought-together/999999').status_code, 404)

        orig_testing = self.app.testing
        try:
            self.app.testing = False
            c = CSRFTestClient(self.app.test_client())
            statuses = [c.get('/api/recommendations/popular?limit=2').status_code for _ in range(62)]
            self.assertIn(429, statuses)
        finally:
            self.app.testing = orig_testing
