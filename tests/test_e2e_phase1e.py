"""
EasyCart Phase 1E End-to-End Marketplace Journey & Edge-Case Tests:
- Full 21-step Seller Registration -> OTP -> Admin Approval -> Seller Product + Variants + Image ->
  Admin Product Approval -> Public Storefront -> Variant Cart/Checkout -> Stock Deduction ->
  Admin Order Cancellation -> Stock Restoration
- Repeated cancellation does NOT double-restore stock
- Variant & product deactivation while in cart rejected at checkout
- Zero-stock variant & overselling rejected
- Untrusted frontend seller_id/role claims ignored
"""
import io
import os
from unittest.mock import patch, MagicMock
from tests.base import BaseTestCase


class TestPhase1EEndToEnd(BaseTestCase):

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

    def test_complete_seller_to_customer_21_step_journey(self):
        """Full 21-step Seller-to-Customer E2E journey including variants, Cloudinary, checkout, and cancellation."""
        # 1. Register customer & apply as seller with OTP verification
        self.client.post('/api/auth/logout')
        reg = self.client.post('/api/auth/register', json={
            'name': 'Maya Crafts',
            'email': 'maya.e2e@example.com',
            'password': 'Password123!',
        })
        self.assertEqual(reg.status_code, 200)

        phone = '+919877771111'
        self.assertEqual(self.client.post('/api/seller/otp/start', json={'phone': phone}).status_code, 200)
        self.assertEqual(self.client.post('/api/seller/otp/verify', json={'phone': phone, 'code': '123456'}).status_code, 200)

        app_res = self.client.post('/api/seller/apply', json={
            'store_name': 'Maya Atelier',
            'store_description': 'Handcrafted luxury goods',
            'contact_phone': phone,
        })
        self.assertEqual(app_res.status_code, 201)
        seller_id = app_res.get_json()['profile']['id']

        # Pending seller cannot access dashboard
        self.assertEqual(self.client.get('/api/seller/dashboard').status_code, 403)

        # 2. Admin reviews and approves seller
        self._login_admin()
        self.assertEqual(self.client.post(f'/api/admin/sellers/{seller_id}/approve', json={'reason': 'Verified'}).status_code, 200)

        # 3. Seller logs in, opens dashboard, uploads image via Cloudinary (mocked), creates product + variants
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.post('/api/auth/login', json={'email': 'maya.e2e@example.com', 'password': 'Password123!'}).status_code, 200)
        self.assertEqual(self.client.get('/api/seller/dashboard').status_code, 200)

        png_bytes = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"ok":true}'
        mock_resp.json.return_value = {
            'public_id': f'easycart/sellers/{seller_id}/vase_main',
            'secure_url': f'https://res.cloudinary.com/demo/image/upload/v1/easycart/sellers/{seller_id}/vase_main.png',
            'format': 'png',
            'bytes': 40,
        }
        with patch.dict(os.environ, {
            'CLOUDINARY_CLOUD_NAME': 'demo',
            'CLOUDINARY_API_KEY': 'k1',
            'CLOUDINARY_API_SECRET': 's1',
        }):
            with patch('Backend.products.cloudinary_service.requests.post', return_value=mock_resp):
                up = self.client.post(
                    '/api/media/cloudinary/upload',
                    data={'file': (io.BytesIO(png_bytes), 'vase.png')},
                    content_type='multipart/form-data',
                )
                self.assertEqual(up.status_code, 201)
                img_data = up.get_json()

        # Forged seller_id=1 in payload must be ignored by backend
        prod_res = self.client.post('/api/seller/products', json={
            'name': 'Handcrafted Ceramic Vase',
            'category': 'Home & Kitchen',
            'price': 1500,
            'original_price': 1999,
            'quantity': 5,
            'sku': 'MAYA-VASE-S',
            'image_url': img_data['url'],
            'image_public_id': img_data['public_id'],
            'seller_id': 1,
            'status': 'pending',
        })
        self.assertEqual(prod_res.status_code, 201)
        prod = prod_res.get_json()['product']
        pid = prod['id']
        self.assertEqual(prod['seller_id'], seller_id)
        self.assertEqual(prod['status'], 'pending')

        v2 = self.client.post(f'/api/seller/products/{pid}/variants', json={
            'sku': 'MAYA-VASE-L',
            'options': {'Size': 'Large'},
            'price': 2200,
            'stock': 4,
            'is_active': True,
        }).get_json()['variant']

        # 4. Admin approves the product
        self._login_admin()
        self.assertEqual(self.client.patch(f'/api/products/{pid}/status', json={'status': 'active'}).status_code, 200)

        # 5. Public customer views storefront, inspects product, selects variant, updates qty, checks out
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.post('/api/auth/register', json={
            'name': 'E2E Buyer',
            'email': 'buyer.e2e@example.com',
            'password': 'Password123!',
        }).status_code, 200)

        catalog = self.client.get('/api/products').get_json()
        self.assertTrue(any(p['id'] == pid and p['seller_name'] == 'Maya Atelier' for p in catalog))

        detail = self.client.get(f'/api/products/{pid}').get_json()['product']
        self.assertEqual(len(detail['variants']), 2)

        calc = self.client.post('/api/cart/calculate', json={
            'items': [{'id': pid, 'variant_id': v2['id'], 'quantity': 2}],
        }).get_json()
        self.assertEqual(calc['subtotal'], 4400.0)
        self.assertEqual(calc['items'][0]['max_stock'], 4)

        chk = self.client.post('/api/cart/checkout', json={
            'items': [{'id': pid, 'variant_id': v2['id'], 'quantity': 2}],
            'customer': {
                'name': 'E2E Buyer',
                'email': 'buyer.e2e@example.com',
                'phone': '9876543210',
                'address': '42 Residency Rd',
                'city': 'Bengaluru',
                'pincode': '560001',
            },
        })
        self.assertEqual(chk.status_code, 200)
        order_id = chk.get_json()['order_id']

        conn, cur = self.get_db_cursor()
        cur.execute("SELECT stock FROM product_variants WHERE id = %s", (v2['id'],))
        self.assertEqual(cur.fetchone()['stock'], 2)
        cur.execute("SELECT quantity FROM products WHERE id = %s", (pid,))
        self.assertEqual(cur.fetchone()['quantity'], 7)  # 5 + 2
        conn.close()

        # 6. Admin cancels order -> restores stock once; repeated cancellation does NOT double-restore
        self._login_admin()
        self.assertEqual(self.client.patch(f'/api/admin/orders/{order_id}/status', json={'status': 'Cancelled'}).status_code, 200)
        self.assertEqual(self.client.patch(f'/api/admin/orders/{order_id}/status', json={'status': 'Cancelled'}).status_code, 200)

        conn, cur = self.get_db_cursor()
        cur.execute("SELECT stock FROM product_variants WHERE id = %s", (v2['id'],))
        self.assertEqual(cur.fetchone()['stock'], 4)
        cur.execute("SELECT quantity FROM products WHERE id = %s", (pid,))
        self.assertEqual(cur.fetchone()['quantity'], 9)  # 5 + 4
        conn.close()

    def test_cart_checkout_deactivation_and_zero_stock_edge_cases(self):
        """Zero-stock variants, variant deactivation while in cart, and product deactivation while in cart fail safely."""
        self._login_admin()
        p_res = self.client.post('/api/products', json={
            'name': 'Edge Case Item',
            'category': 'Electronics',
            'price': 1000,
            'quantity': 0,
        }).get_json()
        pid = p_res['id']
        v_zero_id = p_res['variants'][0]['id']

        v_live = self.client.post(f'/api/products/{pid}/variants', json={
            'sku': f'EDGE-LIVE-{pid}',
            'options': {'Edition': 'Standard'},
            'price': 1200,
            'stock': 3,
            'is_active': True,
        }).get_json()['variant']

        buyer = {
            'name': 'Edge Buyer', 'email': 'edge@example.com', 'phone': '9876543210',
            'address': '10 Main', 'city': 'Delhi', 'pincode': '110001',
        }

        # Zero-stock variant rejected
        self.client.post('/api/auth/logout')
        self.assertEqual(
            self.client.post('/api/cart/checkout', json={'items': [{'id': pid, 'variant_id': v_zero_id, 'quantity': 1}], 'customer': buyer}).status_code,
            400,
        )

        # Quantity > available stock rejected
        self.assertEqual(
            self.client.post('/api/cart/checkout', json={'items': [{'id': pid, 'variant_id': v_live['id'], 'quantity': 5}], 'customer': buyer}).status_code,
            400,
        )

        # Deactivate variant while in cart -> checkout rejected
        self._login_admin()
        self.assertEqual(self.client.put(f"/api/products/{pid}/variants/{v_live['id']}", json={'is_active': False}).status_code, 200)
        self.client.post('/api/auth/logout')
        self.assertEqual(
            self.client.post('/api/cart/checkout', json={'items': [{'id': pid, 'variant_id': v_live['id'], 'quantity': 1}], 'customer': buyer}).status_code,
            400,
        )

        # Re-enable variant, then deactivate entire product -> checkout rejected
        self._login_admin()
        self.assertEqual(self.client.put(f"/api/products/{pid}/variants/{v_live['id']}", json={'is_active': True}).status_code, 200)
        self.assertEqual(self.client.patch(f"/api/products/{pid}/status", json={'status': 'inactive'}).status_code, 200)
        self.client.post('/api/auth/logout')
        self.assertEqual(
            self.client.post('/api/cart/checkout', json={'items': [{'id': pid, 'variant_id': v_live['id'], 'quantity': 1}], 'customer': buyer}).status_code,
            400,
        )
