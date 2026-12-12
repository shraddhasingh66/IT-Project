# EasyCart — Phase 2 Recommendation Engine Architecture Audit

> **Status:** Phase 2A–2D Implemented & Hardened on Local SQLite (PostgreSQL & Live Browser QA pending)
> **Target:** Smart Product Recommendation Engine (Phase 2) & Future AI Shopping Advisor Readiness

---

## 0. Implemented Phase 2 Summary (Phases 2A–2D)

- **Database (`0005_recommendation_signals.py`):** `product_views` table with FK cascades (`product_id`, `user_id`), opaque `session_key`, and 4 composite indexes (`idx_product_views_product_time`, `idx_product_views_user_product_time`, `idx_product_views_session_product_time`, `idx_product_views_viewed_at`).
- **Tracking & Privacy (`Backend/recommendations/signals.py`):**
  - `POST /api/recommendations/track-view` (`30 req/min` rate limit, `300s` deduplication window, zero PII stored).
  - Anonymous visitors receive an HttpOnly `SameSite=Lax` cookie `ec_anon_sid` (`Max-Age=30d`).
  - Retention & Deletion: `30 days` (anonymous) / `90 days` (authenticated), runnable via `python -m Backend.migrate cleanup-views`; admin customer soft-delete (`status = 'deleted'`) purges `product_views` immediately.
- **Scoring Service & APIs (`Backend/recommendations/services.py`, `routes.py`):**
  - `GET /api/recommendations/related/<product_id>`
  - `GET /api/recommendations/recently-viewed`
  - `GET /api/recommendations/trending`
  - `GET /api/recommendations/popular`
  - `GET /api/recommendations/category/<category_id>`
  - `GET /api/recommendations/frequently-bought-together/<product_id>`
  - `GET /api/recommendations/personalized`
  - All endpoints validate `limit` (`1..20`, default `8`), enforce `ELIGIBLE_PRODUCT_WHERE` + active in-stock variant checks, batch-hydrate variants (no N+1), and return `match_reason` metadata.
- **Frontend (`Frontend/src/services/recommendations.ts`, `RecommendationShelf.tsx`, `App.tsx`, `ProductDetailsModal.tsx`, `CartDrawer.tsx`):**
  - Parallel fetching with `AbortController`, StrictMode `trackView` guard, cross-shelf deduplication, and cart duplicate filtering.
- **Local Testing Commands:**
  - `python -m unittest tests.test_recommendation_signals_2a tests.test_recommendations_2b -v`
  - `cd Frontend ; node --test src/services/recommendations.test.mjs`
  - `python run_tests.py`
  - `cd Frontend ; npm run build`
  - `python -m Backend.migrate status`
  - `python -m Backend.migrate cleanup-views`

---

## 1. Current Architecture Findings

| Area | Current State Observed in Codebase |
|---|---|
| **Product, Category & Subcategory Schemas** | `products` (`0001_baseline` + `0003_product_ownership`) stores `id`, `name`, `category` (text), `category_id`, `subcategory_id`, `nested_category_id`, `price`, `original_price`, `quantity`, `rating`, `rating_count`, `description`, `sku`, `seller_id`, `status`, `is_active`, `created_at`. `categories` supports a 3-level hierarchy via `parent_id`, `slug`, `display_order`, `is_active`. `product_variants` (`0004_product_variants`) stores `id`, `product_id`, `sku`, `options` (JSON string), `price`, `stock`, `is_active`, `is_default`. |
| **Product Attributes, Brands & Tags** | `products` has `name`, `description`, `category` hierarchy, and `product_variants.options` (JSON key/value attributes such as `Size` or `Color`). There are **no** `brand` or `tags` columns on `products` today. |
| **Product Lifecycle & Seller Approval** | Public visibility and purchase eligibility are enforced server-side in `Backend/products/routes.py` and `Backend/products/services.py` (`check_product_purchasable`): `COALESCE(p.status, 'active') = 'active'`, `COALESCE(p.is_active, 1) = 1`, `sp.is_platform = 1 OR sp.status = 'approved'`, and `product_variants.stock > 0` for in-stock items. |
| **Customer Identity** | Authenticated users have Flask session (`session['user_id']`, `user_role`) backed by `users`. Guest shoppers are **not** assigned a persistent server-side user ID; guest carts are stored in `localStorage` (`easycart_cart`). |
| **Cart & Order History** | Cart is client-persisted in `localStorage` (`CartContext.tsx`) and calculated server-side via `POST /api/cart/calculate` (`Backend/cart/services.py`). Completed orders live in `orders` (`user_id`, `status`, `payment_status`, `created_at`) and `order_items` (`order_id`, `product_id`, `variant_id`, `unit_price`, `quantity`, `total_price`). |
| **Product View Tracking** | **None exists.** Neither `Backend/` nor `Frontend/` records product views, clicks, or search queries. |
| **Search & Filtering** | `GET /api/products` supports `category`, `category_id`, `subcategory_id`, `search` (`LOWER(name) LIKE` / `LOWER(description) LIKE`), `in_stock`, `min_price`, `max_price`, and `sort` (`price_asc`, `price_desc`, `discount`, `rating`, `name`). |
| **Frontend Homepage & Detail Layouts** | `App.tsx` renders `HeroBanner`, `CategoryShowcase`, and `#our-collection` (`FilterToolbar` + `ProductGrid`). `ProductDetailsModal.tsx` renders product details, variant chips, and a 4-item `Related Items in {product.category}` grid sourced from `GET /api/products/<id>`. |
| **Analytics & Activity Logging** | `Backend/admin/routes.py` (`api_admin_sales_analytics`) already computes `best_selling`, `least_selling`, `daily_revenue`, and `category_performance` from `orders` + `order_items`. `user_login_activity` and `admin_audit_logs` log auth/admin events only. |
| **Database Migration System** | Explicit, transactional runner `Backend/migrate.py` with `schema_migrations` tracking (`0001`–`0004` applied on local SQLite; dual SQLite/PostgreSQL syntax helpers). |

---

## 2. Available Data Sources

1. **Catalog Metadata (`products`, `categories`, `product_variants`):**
   - Hierarchy (`category`, `category_id`, `subcategory_id`, `nested_category_id`), pricing (`price`, `original_price` discount ratio), `rating`, `rating_count`, `seller_id`, variant `options` & `stock`.
2. **Purchase & Co-Occurrence Signals (`orders`, `order_items`):**
   - Historical purchase counts (`SUM(oi.quantity)`), recency (`o.created_at`), user-level purchase history (`o.user_id`), and **co-purchased product pairs** (products appearing together in the same `order_id`, excluding `Cancelled` orders).
3. **Live Cart Context (`items` in `POST /api/cart/calculate`):**
   - Current product IDs and quantities in the shopper's bag (works for both guests and logged-in customers).
4. **Live Inventory & Seller Eligibility (`product_variants`, `seller_profiles`):**
   - Authoritative stock (`product_variants.stock`), active status, and approved/platform seller gating.

---

## 3. Missing Data Requirements

1. **Product View / Interaction Events:** No table tracks product impressions/views or recently viewed items per user or anonymous session.
2. **Search Query Signals (Optional / Phase 2C+):** No log of search terms or zero-result searches.
3. **Structured Merchandising Attributes:** `products` lacks optional `brand` and `tags` columns (useful for content-based similarity and future AI Shopping Advisor attribute matching).
4. **Anonymous Session Token:** Guest shoppers have no stable server-side session identifier for recently-viewed / behavioral continuity across requests (can use an HttpOnly or CSRF-paired anonymous `ec_sid` cookie, or `localStorage` IDs passed cleanly without PII).

---

## 4. Proposed Database Changes

All changes should be introduced via a future migration (e.g., `0005_recommendation_signals.py`) compatible with SQLite and PostgreSQL:

1. **`products` additive columns (nullable, non-breaking):**
   - `brand TEXT` — optional brand/maker name.
   - `tags TEXT DEFAULT '[]'` — JSON array of normalized attribute tags (e.g., `["wireless", "usb-c", "travel"]`).
2. **`product_views` table (lightweight interaction log):**
   - `id` (`SERIAL PRIMARY KEY` / `INTEGER PRIMARY KEY AUTOINCREMENT`)
   - `product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE`
   - `user_id INTEGER REFERENCES users(id) ON DELETE SET NULL` (nullable for guests)
   - `session_key TEXT` (opaque random session token, never IP/email/PII)
   - `viewed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP`
   - Indexes: `(product_id, viewed_at)`, `(user_id, viewed_at)`, `(session_key, viewed_at)`.
3. **No separate "recommendations cache" table initially:** Live SQL queries + short-TTL in-memory caching keep stock and seller-approval filtering 100% real-time.

---

## 5. Recommendation Scoring Strategy

Every candidate pool **must** first pass the shared **Eligibility Filter**:
- `COALESCE(p.status, 'active') = 'active'`
- `COALESCE(p.is_active, 1) = 1`
- `sp.is_platform = 1 OR sp.status = 'approved'`
- `p.quantity > 0` (at least one active variant with `stock > 0`)
- Exclude products already in the caller's cart or currently being viewed, and deduplicate by `product_id`.

### Surface-Specific Strategies
1. **Related Products (`product_id` context):**
   - Weighted score combining:
     - Same `nested_category_id` (+40) / `subcategory_id` (+25) / `category_id` or `category` (+15)
     - Co-purchase frequency in `order_items` (+30 normalized)
     - Same `brand` / overlapping `tags` (+15)
     - Price band proximity (`abs(p.price - target.price) <= 35%`, +10)
     - Rating & popularity tie-breaker (`rating * log(1 + rating_count)`).
2. **Recently Viewed Products:**
   - Ordered by `MAX(viewed_at) DESC` from `product_views` for authenticated `user_id` or opaque `session_key` (filtered through live Eligibility Filter so deactivated/out-of-stock items drop out automatically).
3. **Trending Products:**
   - Recent velocity window (last 7–14 days): `0.7 * recent_order_units + 0.3 * recent_unique_views` with time decay; falls back to `order_items` + `rating_count` if view data is sparse.
4. **Popular Products:**
   - All-time/30-day units sold from non-cancelled `order_items` combined with `rating` and `rating_count`.
5. **Category-Based Recommendations:**
   - Top-scoring eligible products within `category` / `category_id` / `subcategory_id` ranked by popularity + rating + discount value.
6. **Cart-Based Recommendations ("Complete Your Bag"):**
   - Given `cart_product_ids`: prioritize products frequently co-purchased with cart items (`order_items` self-join on `order_id`), followed by complementary categories/subcategories, excluding items already in the cart.
7. **Personalized Recommendations:**
   - For authenticated users: combine category/brand/tag affinity from past `orders` + recent `product_views` (excluding already-purchased consumables only if desired, or boosting complementary categories).
   - Cold-start fallback (guests / zero-history users): seamlessly blend **Trending** + **Popular** eligible products.

---

## 6. API Design

Keep all recommendation logic in a dedicated backend service module (`Backend/recommendations/services.py` + `Backend/recommendations/routes.py` registered as `recommendations_bp`):

- `POST /api/recommendations/track-view`
  - Body: `{ "product_id": int }`
  - Records a view in `product_views` (rate-limited, deduplicated per `(user_or_session, product_id)` within e.g. 5 minutes).
- `GET /api/recommendations/home`
  - Query: `limit` (default `8`, max `20`)
  - Returns `{ trending: Product[], popular: Product[], personalized: Product[], recently_viewed: Product[] }` (deduplicated across carousels where appropriate or annotated with `reason` metadata for future AI advisor use).
- `GET /api/recommendations/related/<int:product_id>`
  - Returns `{ related: Product[] }` (replaces the naive `LIMIT 4` same-category query in `GET /api/products/<id>`).
- `POST /api/recommendations/cart`
  - Body: `{ "items": [{ "id": int, "variant_id"?: int }], "limit"?: int }`
  - Returns `{ recommendations: Product[] }` for the Cart Drawer.
- `GET /api/recommendations/category`
  - Query: `category`, `category_id`, `subcategory_id`, `limit`
  - Returns `{ recommendations: Product[] }`.

*AI Shopping Advisor Readiness:* Each recommendation service helper should return structured candidate objects + `match_reason` tags (e.g. `"frequently_bought_with"`, `"trending_in_category"`, `"matches_viewed_style"`) so a future Phase 3 AI advisor can call the same service directly as grounded tool/context data without hallucinating SKUs or prices.

---

## 7. Frontend Integration Plan

- **Zero Business Logic in React:** React components only call `api.getHomeRecommendations()`, `api.getRelatedRecommendations(id)`, `api.getCartRecommendations(items)`, and `api.trackProductView(id)`.
- **Homepage (`App.tsx`):** Add clean, Editorial Luxury horizontal/grid shelves below/around `#our-collection` for **Trending Now**, **Recommended for You** (when personalized/history exists), and **Recently Viewed** (hidden cleanly if empty — never showing fake placeholders).
- **Product Detail (`ProductDetailsModal.tsx`):** Fire `trackProductView(product.id)` on open; display scored **Related Products** (with variant/stock/seller awareness).
- **Cart Drawer (`CartDrawer.tsx`):** Show a compact **Pair With Your Bag** strip driven by `POST /api/recommendations/cart` when `items.length > 0`.

---

## 8. Privacy and Security Considerations

1. **Data Minimization:** Never store IP addresses, User-Agents, emails, or device fingerprints in `product_views`. Only store `user_id` (if logged in) or an opaque random `session_key` cookie.
2. **Retention Policy:** Prune `product_views` older than 90 days via maintenance/cleanup helper.
3. **Strict Eligibility & No Leakage:** Never expose `draft`, `pending`, `rejected`, `inactive`, out-of-stock, or unapproved/suspended-seller products in any recommendation response.
4. **Abuse & Rate Limiting:** Apply `@rate_limit` to `POST /api/recommendations/track-view` and `POST /api/recommendations/cart` so view counts cannot be artificially inflated via scripted spam.
5. **No Untrusted Client Input:** Validate `product_id` exists and is active before recording a view; cap `limit` query parameters (`1 <= limit <= 24`).

---

## 9. Testing Strategy

- **Unit Tests (`tests/test_recommendations.py`):**
  - Eligibility gate: verify `draft`, `pending`, `rejected`, `inactive`, zero-stock, and suspended-seller products are **never** recommended.
  - Related scoring: same-subcategory & co-purchased items rank above unrelated items.
  - Cart recommendations: exclude items already in cart; rank co-purchased items highest.
  - Recently viewed: respects user/session isolation (User A does not see User B's views) and view deduplication.
  - Cold-start fallback: guest/new user receives non-empty Trending/Popular eligible products.
  - Rate limiting & invalid `product_id` handling on `track-view`.
- **Regression & Build:** Run `python run_tests.py` and `cd Frontend ; npm run build`.

---

## 10. Suggested Implementation Sequence (Phase 2A–2D)

- **Phase 2A — Schema & View Tracking Foundation:**
  - Migration `0005_recommendation_signals.py` (`product_views`, optional `products.brand` / `products.tags`), anonymous session key helper, and `POST /api/recommendations/track-view` with deduplication and rate limiting.
- **Phase 2B — Core Recommendation Service & Endpoints:**
  - Implement `Backend/recommendations/services.py` and `routes.py` (Eligibility filter, Related, Popular, Trending, Category, Cart co-purchase, Personalized + cold-start fallback) and upgrade `GET /api/products/<id>` related items.
- **Phase 2C — Storefront, Detail Modal & Cart Integration:**
  - Wire `api.ts`, Homepage shelves (`App.tsx`), `ProductDetailsModal` view tracking + related items, and `CartDrawer` cart recommendations in EasyCart's Editorial Luxury design.
- **Phase 2D — Testing, Performance & AI Advisor Contract Verification:**
  - Full unit/E2E recommendation test suite, query/index review (SQLite & PostgreSQL compatibility), retention cleanup check, and verification of structured `match_reason` payloads for Phase 3 AI Shopping Advisor integration.
