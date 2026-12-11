"""
EasyCart Phase 1C Automated Tests:
- EasyCart Official platform seller creation & uniqueness
- Existing product ownership & variant backfill on pre-existing DB
- Product lifecycle status <-> is_active consistency
- Purchase eligibility enforcement (inactive, draft, pending, rejected, unapproved/suspended seller)
- Authoritative variant stock, mismatched/inactive variant rejection, atomic & concurrent checkout
- Order cancellation stock restoration & historical price snapshot preservation
- Cloudinary signed upload validation, SVG/executable rejection, and missing-config 503
"""
import io
import os
import sqlite3
import tempfile
import threading
from unittest.mock import patch, MagicMock

from tests.base import BaseTestCase, CSRFTestClient
from Backend.migrate import run_migrations, get_db


class TestMarketplacePhase1C(BaseTestCase):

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

    def _register_and_login_customer(self, email, client=None):
        c = client or self.client
        c.post('/api/auth/logout')
        res = c.post('/api/auth/register', json={
            'name': 'Test Buyer',
            'email': email,
            'password': 'Password123!',
        })
        self.assertEqual(res.status_code, 200)
        return res.get_json()['user']

    def _create_seller_in_db(self, email, status='approved'):
        user = self._register_and_login_customer(email)
        conn, cursor = self.get_db_cursor()
        cursor.execute(
            """
            INSERT INTO seller_profiles (user_id, store_name, contact_phone, phone_verified, is_platform, status, verification_status)
            VALUES (%s, %s, '+919800001111', 1, 0, %s, 'verified')
            RETURNING id
            """,
            (user['id'], f"Store {email}", status),
        )
        sid = cursor.fetchone()['id']
        conn.commit()
        conn.close()
        return user['id'], sid

    def test_official_seller_exists_and_is_unique(self):
        """EasyCart Official has is_platform=1, user_id=NULL, and duplicate platform sellers are blocked."""
        conn, cursor = self.get_db_cursor()
        cursor.execute("SELECT * FROM seller_profiles WHERE is_platform = 1")
        rows = cursor.fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['store_name'], 'EasyCart Official')
        self.assertIsNone(rows[0]['user_id'])
        self.assertEqual(rows[0]['status'], 'approved')

        with self.assertRaises(sqlite3.IntegrityError):
            cursor.execute(
                """
                INSERT INTO seller_profiles (user_id, store_name, is_platform, status, verification_status)
                VALUES (NULL, 'Fake Official', 1, 'approved', 'verified')
                """
            )
        conn.rollback()
        conn.close()

    def test_preexisting_db_backfill_preserves_data_and_assigns_official_seller(self):
        """Running 0003 & 0004 on a DB with pre-existing products backfills Official seller & variants safely."""
        fd, temp_db = tempfile.mkstemp(suffix='_pre1c.db')
        os.close(fd)
        try:
            # Apply only 0001 and 0002 manually, then insert pre-existing products
            from Backend.migrations.versions import __path__ as _vp
            import importlib
            conn = get_db(temp_db)
            cur = conn.cursor()
            from Backend.migrate import ensure_migrations_table
            ensure_migrations_table(cur)
            for mod_name in ('0001_baseline', '0002_seller_system'):
                mod = importlib.import_module(f"Backend.migrations.versions.{mod_name}")
                mod.upgrade(cur, False)
                cur.execute("INSERT INTO schema_migrations (version, name) VALUES (%s, %s)", (mod.VERSION, mod.NAME))
            cur.execute(
                "INSERT INTO products (id, name, category, price, quantity, sku, is_active) VALUES (101, 'Legacy Active', 'Electronics', 500.0, 12, 'LEG-101', 1)"
            )
            cur.execute(
                "INSERT INTO products (id, name, category, price, quantity, sku, is_active) VALUES (102, 'Legacy Inactive', 'Fashion', 800.0, 4, 'LEG-102', 0)"
            )
            conn.commit()
            conn.close()

            # Now run migrations (applies 0003 and 0004 and any later migrations)
            applied = run_migrations(temp_db, auto_backup=False)
            self.assertIn('0003_product_ownership', applied)
            self.assertIn('0004_product_variants', applied)

            # Rerun is idempotent
            self.assertEqual(run_migrations(temp_db, auto_backup=False), [])

            conn = get_db(temp_db)
            cur = conn.cursor()
            cur.execute("SELECT id FROM seller_profiles WHERE is_platform = 1")
            official_id = cur.fetchone()['id']

            cur.execute("SELECT id, seller_id, status, is_active, price, quantity FROM products ORDER BY id")
            prods = {r['id']: dict(r) for r in cur.fetchall()}
            self.assertEqual(prods[101]['seller_id'], official_id)
            self.assertEqual(prods[101]['status'], 'active')
            self.assertEqual(prods[101]['is_active'], 1)
            self.assertEqual(prods[102]['seller_id'], official_id)
            self.assertEqual(prods[102]['status'], 'inactive')
            self.assertEqual(prods[102]['is_active'], 0)

            cur.execute("SELECT product_id, price, stock, is_active, is_default FROM product_variants ORDER BY product_id")
            variants = {r['product_id']: dict(r) for r in cur.fetchall()}
            self.assertEqual(variants[101]['stock'], 12)
            self.assertEqual(variants[101]['price'], 500.0)
            self.assertEqual(variants[101]['is_active'], 1)
            self.assertEqual(variants[102]['stock'], 4)
            self.assertEqual(variants[102]['is_active'], 0)
            conn.close()
        finally:
            if os.path.exists(temp_db):
                os.remove(temp_db)

    def test_admin_new_product_defaults_to_official_and_syncs_status(self):
        """Admin-created products default to EasyCart Official, create a default variant, and sync status/is_active."""
        self._login_admin()
        res = self.client.post('/api/products', json={
            'name': 'Official Test Lamp',
            'category': 'Home & Kitchen',
            'price': 1200,
            'quantity': 7,
            'status': 'draft',
        })
        self.assertEqual(res.status_code, 201)
        prod = res.get_json()
        self.assertEqual(prod['seller_name'], 'EasyCart Official')
        self.assertEqual(prod['status'], 'draft')
        self.assertEqual(prod['is_active'], 0)
        self.assertEqual(len(prod['variants']), 1)
        self.assertEqual(prod['variants'][0]['stock'], 7)

        # Draft product is hidden from public detail & rejected at checkout
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.get(f"/api/products/{prod['id']}").status_code, 404)
        checkout_draft = self.client.post('/api/cart/checkout', json={
            'items': [{'id': prod['id'], 'quantity': 1}],
            'customer': {
                'name': 'Buyer', 'email': 'b@example.com', 'phone': '9876543210',
                'address': '12 Road', 'city': 'Mumbai', 'pincode': '400001',
            },
        })
        self.assertEqual(checkout_draft.status_code, 400)

        # Admin activates it -> now visible and purchasable
        self._login_admin()
        act = self.client.patch(f"/api/products/{prod['id']}/status", json={'status': 'active'})
        self.assertEqual(act.status_code, 200)
        self.assertEqual(act.get_json()['is_active'], 1)

        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.get(f"/api/products/{prod['id']}").status_code, 200)

    def test_unapproved_and_suspended_seller_products_blocked(self):
        """Products belonging to pending or suspended sellers cannot be viewed publicly or purchased."""
        _, seller_id = self._create_seller_in_db('seller_gate@example.com', status='pending')

        self._login_admin()
        res = self.client.post('/api/products', json={
            'name': 'Pending Seller Item',
            'category': 'Fashion',
            'price': 1500,
            'quantity': 10,
            'seller_id': seller_id,
            'status': 'active',
        })
        self.assertEqual(res.status_code, 201)
        pid = res.get_json()['id']

        # Public cannot see or buy while seller is pending
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.get(f'/api/products/{pid}').status_code, 404)
        bad_chk = self.client.post('/api/cart/checkout', json={
            'items': [{'id': pid, 'quantity': 1}],
            'customer': {
                'name': 'Buyer', 'email': 'b2@example.com', 'phone': '9876543210',
                'address': '12 Road', 'city': 'Delhi', 'pincode': '110001',
            },
        })
        self.assertEqual(bad_chk.status_code, 400)

        # Admin approves seller -> product becomes purchasable; then suspends seller -> blocked again
        self._login_admin()
        self.assertEqual(self.client.post(f'/api/admin/sellers/{seller_id}/approve', json={}).status_code, 200)
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.get(f'/api/products/{pid}').status_code, 200)

        self._login_admin()
        self.assertEqual(self.client.post(f'/api/admin/sellers/{seller_id}/suspend', json={'reason': 'Audit'}).status_code, 200)
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.get(f'/api/products/{pid}').status_code, 404)

    def test_variants_ownership_stock_sync_and_cancellation_restore(self):
        """Variants validate product ownership, active state, historical price snapshot, and cancellation restore."""
        self._login_admin()
        p_res = self.client.post('/api/products', json={
            'name': 'Variant Jacket',
            'category': 'Fashion',
            'price': 2000,
            'quantity': 3,
        })
        self.assertEqual(p_res.status_code, 201)
        prod = p_res.get_json()
        pid = prod['id']
        def_vid = prod['variants'][0]['id']

        # Add inactive variant and active second variant
        v_inact = self.client.post(f'/api/products/{pid}/variants', json={
            'sku': f'VAR-INACT-{pid}',
            'options': {'size': 'XL'},
            'price': 2500,
            'stock': 5,
            'is_active': False,
        }).get_json()['variant']

        v_act = self.client.post(f'/api/products/{pid}/variants', json={
            'sku': f'VAR-ACT-{pid}',
            'options': {'size': 'M'},
            'price': 2200,
            'stock': 4,
            'is_active': True,
        }).get_json()['variant']

        # Product quantity synced to sum of active variant stocks: 3 + 4 = 7
        conn, cur = self.get_db_cursor()
        cur.execute("SELECT quantity FROM products WHERE id = %s", (pid,))
        self.assertEqual(cur.fetchone()['quantity'], 7)
        conn.close()

        # Inactive variant rejected
        self.client.post('/api/auth/logout')
        buyer_payload = {
            'name': 'Variant Buyer', 'email': 'vbuyer@example.com', 'phone': '9876543210',
            'address': '99 Park St', 'city': 'Kolkata', 'pincode': '700016',
        }
        r_inact = self.client.post('/api/cart/checkout', json={
            'items': [{'id': pid, 'variant_id': v_inact['id'], 'quantity': 1}],
            'customer': buyer_payload,
        })
        self.assertEqual(r_inact.status_code, 400)

        # Mismatched variant_id (belongs to product 1, sent with pid) rejected
        conn, cur = self.get_db_cursor()
        cur.execute("SELECT id FROM product_variants WHERE product_id = 1 LIMIT 1")
        other_vid = cur.fetchone()['id']
        conn.close()
        r_mismatch = self.client.post('/api/cart/checkout', json={
            'items': [{'id': pid, 'variant_id': other_vid, 'quantity': 1}],
            'customer': buyer_payload,
        })
        self.assertEqual(r_mismatch.status_code, 400)

        # Valid active variant checkout succeeds & deducts stock
        r_ok = self.client.post('/api/cart/checkout', json={
            'items': [{'id': pid, 'variant_id': v_act['id'], 'quantity': 2}],
            'customer': buyer_payload,
        })
        self.assertEqual(r_ok.status_code, 200)
        order_id = r_ok.get_json()['order_id']

        conn, cur = self.get_db_cursor()
        cur.execute("SELECT stock FROM product_variants WHERE id = %s", (v_act['id'],))
        self.assertEqual(cur.fetchone()['stock'], 2)
        cur.execute("SELECT quantity FROM products WHERE id = %s", (pid,))
        self.assertEqual(cur.fetchone()['quantity'], 5)
        conn.close()

        # Admin updates variant price -> historical order_items.unit_price stays 2200.0
        self._login_admin()
        self.client.put(f"/api/products/{pid}/variants/{v_act['id']}", json={'price': 2999})
        conn, cur = self.get_db_cursor()
        cur.execute("SELECT unit_price FROM order_items WHERE order_id = %s", (order_id,))
        self.assertEqual(cur.fetchone()['unit_price'], 2200.0)
        conn.close()

        # Admin cancels order -> restores 2 units back to v_act
        c_res = self.client.patch(f"/api/admin/orders/{order_id}/status", json={'status': 'Cancelled'})
        self.assertEqual(c_res.status_code, 200)
        conn, cur = self.get_db_cursor()
        cur.execute("SELECT stock FROM product_variants WHERE id = %s", (v_act['id'],))
        self.assertEqual(cur.fetchone()['stock'], 4)
        cur.execute("SELECT quantity FROM products WHERE id = %s", (pid,))
        self.assertEqual(cur.fetchone()['quantity'], 7)
        conn.close()

    def test_concurrent_checkout_prevents_overselling(self):
        """Two concurrent checkouts for the final 1 unit must allow exactly 1 success and 1 failure."""
        self._login_admin()
        res = self.client.post('/api/products', json={
            'name': 'Limited Last Unit Watch',
            'category': 'Electronics',
            'price': 5000,
            'quantity': 1,
        })
        self.assertEqual(res.status_code, 201)
        prod = res.get_json()
        pid = prod['id']
        vid = prod['variants'][0]['id']

        results = []
        barrier = threading.Barrier(2)

        def attempt_buy(idx):
            c = CSRFTestClient(self.app.test_client())
            barrier.wait()
            r = c.post('/api/cart/checkout', json={
                'items': [{'id': pid, 'variant_id': vid, 'quantity': 1}],
                'customer': {
                    'name': f'Racer {idx}',
                    'email': f'racer{idx}@example.com',
                    'phone': '9876543210',
                    'address': '10 Race Rd',
                    'city': 'Mumbai',
                    'pincode': '400001',
                },
            })
            results.append(r.status_code)

        t1 = threading.Thread(target=attempt_buy, args=(1,))
        t2 = threading.Thread(target=attempt_buy, args=(2,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(sorted(results), [200, 400])
        conn, cur = self.get_db_cursor()
        cur.execute("SELECT stock FROM product_variants WHERE id = %s", (vid,))
        self.assertEqual(cur.fetchone()['stock'], 0)
        cur.execute("SELECT quantity FROM products WHERE id = %s", (pid,))
        self.assertEqual(cur.fetchone()['quantity'], 0)
        conn.close()

    def test_cloudinary_validation_missing_config_and_signed_upload(self):
        """Cloudinary rejects SVG/executables, returns 503 when unconfigured, and validates signed upload."""
        self._login_admin()

        # 1. SVG rejected (400) even before config check
        svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        r_svg = self.client.post(
            '/api/media/cloudinary/upload',
            data={'file': (io.BytesIO(svg_bytes), 'evil.svg')},
            content_type='multipart/form-data',
        )
        self.assertEqual(r_svg.status_code, 400)

        # 2. Valid PNG without Cloudinary credentials returns 503 (never faked)
        png_bytes = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
        r_unconf = self.client.post(
            '/api/media/cloudinary/upload',
            data={'file': (io.BytesIO(png_bytes), 'valid.png')},
            content_type='multipart/form-data',
        )
        self.assertEqual(r_unconf.status_code, 503)

        # 3. With env configured + mocked Cloudinary response -> validates host & folder
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"ok":true}'
        mock_resp.json.return_value = {
            'public_id': 'easycart/official/sample_img',
            'secure_url': 'https://res.cloudinary.com/demo/image/upload/v1/easycart/official/sample_img.png',
            'format': 'png',
            'bytes': 40,
        }
        with patch.dict(os.environ, {
            'CLOUDINARY_CLOUD_NAME': 'demo',
            'CLOUDINARY_API_KEY': '12345',
            'CLOUDINARY_API_SECRET': 'supersecret',
        }):
            with patch('Backend.products.cloudinary_service.requests.post', return_value=mock_resp):
                r_ok = self.client.post(
                    '/api/media/cloudinary/upload',
                    data={'file': (io.BytesIO(png_bytes), 'valid.png')},
                    content_type='multipart/form-data',
                )
                self.assertEqual(r_ok.status_code, 201)
                self.assertEqual(r_ok.get_json()['public_id'], 'easycart/official/sample_img')
