"""
EasyCart Phase 1D Automated Tests:
- Seller Dashboard & Product/Variant Portal APIs
- Cross-seller ownership isolation (Seller A cannot access/modify Seller B's products or variants)
- Seller approval & self-publish prevention
- Admin Seller Product Review & Approval workflow
- Cloudinary seller-scoped signed upload & authorization
"""
import io
import os
from unittest.mock import patch, MagicMock
from tests.base import BaseTestCase


class TestSellerPortalPhase1D(BaseTestCase):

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

    def _register_and_login(self, email, name='Seller User'):
        self.client.post('/api/auth/logout')
        res = self.client.post('/api/auth/register', json={
            'name': name,
            'email': email,
            'password': 'Password123!',
        })
        self.assertEqual(res.status_code, 200)
        return res.get_json()['user']

    def _create_seller(self, email, status='approved', phone='+919844445555'):
        user = self._register_and_login(email)
        conn, cur = self.get_db_cursor()
        cur.execute(
            """
            INSERT INTO seller_profiles (user_id, store_name, contact_phone, phone_verified, is_platform, status, verification_status)
            VALUES (%s, %s, %s, 1, 0, %s, 'verified')
            RETURNING id
            """,
            (user['id'], f"Atelier {email.split('@')[0]}", phone, status),
        )
        sid = cur.fetchone()['id']
        conn.commit()
        conn.close()
        return user, sid

    def test_seller_dashboard_authorization_and_real_metrics(self):
        """Only approved sellers can access /api/seller/dashboard; metrics reflect real DB records."""
        # Unauthenticated -> 401
        self.assertEqual(self.client.get('/api/seller/dashboard').status_code, 401)

        # Regular customer -> 403
        self._register_and_login('plain_cust@example.com')
        self.assertEqual(self.client.get('/api/seller/dashboard').status_code, 403)

        # Pending seller -> 403
        self._create_seller('pending_d@example.com', status='pending', phone='+919844440001')
        self.assertEqual(self.client.get('/api/seller/dashboard').status_code, 403)

        # Approved seller -> 200 with zeroed real metrics initially
        self._create_seller('approved_d@example.com', status='approved', phone='+919844440002')
        res = self.client.get('/api/seller/dashboard')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['seller']['status'], 'approved')
        self.assertEqual(data['metrics']['total_products'], 0)

    def test_seller_product_lifecycle_cross_seller_isolation_and_admin_approval(self):
        """Sellers manage only their own products, cannot self-approve, and admin approval makes them purchasable."""
        _, seller_a_id = self._create_seller('sellera@example.com', status='approved', phone='+919855550001')

        # Seller A cannot self-publish as active
        bad_active = self.client.post('/api/seller/products', json={
            'name': 'Self Active Attempt',
            'category': 'Fashion',
            'price': 1000,
            'quantity': 5,
            'status': 'active',
        })
        self.assertEqual(bad_active.status_code, 400)

        # Seller A creates pending product
        ok_create = self.client.post('/api/seller/products', json={
            'name': 'Artisan Silk Scarf',
            'category': 'Fashion',
            'price': 1800,
            'quantity': 6,
            'status': 'pending',
        })
        self.assertEqual(ok_create.status_code, 201)
        prod = ok_create.get_json()['product']
        pid = prod['id']
        self.assertEqual(prod['seller_id'], seller_a_id)
        self.assertEqual(prod['status'], 'pending')

        # Seller A adds a variant
        var_res = self.client.post(f'/api/seller/products/{pid}/variants', json={
            'sku': f'SCARF-L-{pid}',
            'options': {'Size': 'Large'},
            'price': 2100,
            'stock': 4,
            'is_active': True,
        })
        self.assertEqual(var_res.status_code, 201)
        vid = var_res.get_json()['variant']['id']

        # Negative stock rejected
        neg_var = self.client.put(f'/api/seller/products/{pid}/variants/{vid}', json={'stock': -2})
        self.assertEqual(neg_var.status_code, 400)

        # Dashboard reflects real counts (1 pending, 6 + 4 = 10 stock)
        dash = self.client.get('/api/seller/dashboard').get_json()
        self.assertEqual(dash['metrics']['total_products'], 1)
        self.assertEqual(dash['metrics']['pending_products'], 1)
        self.assertEqual(dash['metrics']['total_stock'], 10)

        # Seller B cannot edit Seller A's product or variants (403)
        self._create_seller('sellerb@example.com', status='approved', phone='+919855550002')
        self.assertEqual(
            self.client.put(f'/api/seller/products/{pid}', json={'name': 'Hijacked'}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(f'/api/seller/products/{pid}/variants', json={'price': 1, 'stock': 99}).status_code,
            403,
        )
        self.assertEqual(
            self.client.put(f'/api/seller/products/{pid}/variants/{vid}', json={'price': 1}).status_code,
            403,
        )

        # Admin reviews Seller A's products and approves
        self._login_admin()
        adm_list = self.client.get(f'/api/admin/sellers/{seller_a_id}/products')
        self.assertEqual(adm_list.status_code, 200)
        self.assertEqual(len(adm_list.get_json()['products']), 1)

        approve_res = self.client.patch(f'/api/products/{pid}/status', json={'status': 'active'})
        self.assertEqual(approve_res.status_code, 200)
        self.assertEqual(approve_res.get_json()['status'], 'active')

        # Now public customer can view and buy the selected variant
        self._register_and_login('shopper_1d@example.com')
        pub_detail = self.client.get(f'/api/products/{pid}')
        self.assertEqual(pub_detail.status_code, 200)
        self.assertEqual(len(pub_detail.get_json()['product']['variants']), 2)

        chk = self.client.post('/api/cart/checkout', json={
            'items': [{'id': pid, 'variant_id': vid, 'quantity': 2}],
            'customer': {
                'name': 'Shopper 1D', 'email': 'shopper_1d@example.com',
                'phone': '9876543210', 'address': '12 Lane', 'city': 'Pune', 'pincode': '411001',
            },
        })
        self.assertEqual(chk.status_code, 200)
        self.assertEqual(chk.get_json()['order']['subtotal'], 4200.0)

    def test_seller_cloudinary_upload_scoped_and_customer_blocked(self):
        """Approved sellers upload to easycart/sellers/<id>; plain customers are blocked (403)."""
        png_bytes = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32

        self._register_and_login('cust_no_upload@example.com')
        r_cust = self.client.post(
            '/api/media/cloudinary/upload',
            data={'file': (io.BytesIO(png_bytes), 'pic.png')},
            content_type='multipart/form-data',
        )
        self.assertEqual(r_cust.status_code, 403)

        _, sid = self._create_seller('seller_up@example.com', status='approved', phone='+919866660001')
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"ok":true}'
        mock_resp.json.return_value = {
            'public_id': f'easycart/sellers/{sid}/item_img',
            'secure_url': f'https://res.cloudinary.com/demo/image/upload/v1/easycart/sellers/{sid}/item_img.png',
            'format': 'png',
            'bytes': 40,
        }
        with patch.dict(os.environ, {
            'CLOUDINARY_CLOUD_NAME': 'demo',
            'CLOUDINARY_API_KEY': 'key123',
            'CLOUDINARY_API_SECRET': 'secret123',
        }):
            with patch('Backend.products.cloudinary_service.requests.post', return_value=mock_resp):
                r_ok = self.client.post(
                    '/api/media/cloudinary/upload',
                    data={'file': (io.BytesIO(png_bytes), 'item.png')},
                    content_type='multipart/form-data',
                )
                self.assertEqual(r_ok.status_code, 201)
                self.assertEqual(r_ok.get_json()['public_id'], f'easycart/sellers/{sid}/item_img')
