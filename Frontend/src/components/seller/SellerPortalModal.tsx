import React, { useState, useEffect, useRef } from 'react';
import {
  Store,
  Plus,
  Edit2,
  Upload,
  CheckCircle2,
  Clock,
  XCircle,
  AlertTriangle,
  Layers,
  RefreshCw,
  Image as ImageIcon,
} from 'lucide-react';
import { Modal } from '../common/Modal';
import { Button } from '../common/Button';
import { Input } from '../common/Input';
import { api } from '../../services/api';
import { Product, ProductVariant, SellerDashboardResponse } from '../../types';
import { useToast } from '../common/Toast';

interface SellerPortalModalProps {
  isOpen: boolean;
  onClose: () => void;
}

const CATEGORIES = [
  'Electronics',
  'Fashion',
  'Home & Kitchen',
  'Grocery',
  'Beauty & Personal Care',
  'Books & Stationery',
  'Sports & Fitness',
  'Toys & Accessories',
];

export const SellerPortalModal: React.FC<SellerPortalModalProps> = ({ isOpen, onClose }) => {
  const { showToast } = useToast();
  const [tab, setTab] = useState<'dashboard' | 'products'>('dashboard');
  const [loading, setLoading] = useState(false);
  const [dashboard, setDashboard] = useState<SellerDashboardResponse | null>(null);
  const [products, setProducts] = useState<Product[]>([]);
  const [error, setError] = useState<string | null>(null);

  // Add / Edit product state
  const [editingProduct, setEditingProduct] = useState<Product | null>(null);
  const [showProductForm, setShowProductForm] = useState(false);
  const [formName, setFormName] = useState('');
  const [formCategory, setFormCategory] = useState('Electronics');
  const [formSku, setFormSku] = useState('');
  const [formPrice, setFormPrice] = useState<number>(999);
  const [formOriginalPrice, setFormOriginalPrice] = useState<number>(1199);
  const [formStock, setFormStock] = useState<number>(10);
  const [formDescription, setFormDescription] = useState('');
  const [formImageUrl, setFormImageUrl] = useState('');
  const [formImagePublicId, setFormImagePublicId] = useState<string | null>(null);
  const [formStatus, setFormStatus] = useState<'pending' | 'draft' | 'inactive' | 'active'>('pending');
  const [submitting, setSubmitting] = useState(false);

  // Cloudinary upload state
  const [uploadingImage, setUploadingImage] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number>(0);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Variant editor state
  const [variantProduct, setVariantProduct] = useState<Product | null>(null);
  const [varSku, setVarSku] = useState('');
  const [varOptionKey, setVarOptionKey] = useState('Size');
  const [varOptionVal, setVarOptionVal] = useState('');
  const [varPrice, setVarPrice] = useState<number>(999);
  const [varStock, setVarStock] = useState<number>(5);
  const [varSaving, setVarSaving] = useState(false);

  const loadPortalData = async () => {
    try {
      setLoading(true);
      setError(null);
      const [dashRes, prodsRes] = await Promise.all([
        api.getSellerDashboard(),
        api.getSellerProducts(),
      ]);
      setDashboard(dashRes);
      setProducts(prodsRes.products || []);
    } catch (err: any) {
      setError(err.message || 'Seller portal access requires an approved seller account.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen) {
      loadPortalData();
      setShowProductForm(false);
      setVariantProduct(null);
    }
  }, [isOpen]);

  const openAddProduct = () => {
    setEditingProduct(null);
    setFormName('');
    setFormCategory('Electronics');
    setFormSku('');
    setFormPrice(999);
    setFormOriginalPrice(1199);
    setFormStock(10);
    setFormDescription('');
    setFormImageUrl('');
    setFormImagePublicId(null);
    setFormStatus('pending');
    setUploadError(null);
    setShowProductForm(true);
  };

  const openEditProduct = (p: Product) => {
    setEditingProduct(p);
    setFormName(p.name);
    setFormCategory(p.category || 'Electronics');
    setFormSku(p.sku || '');
    setFormPrice(p.price);
    setFormOriginalPrice(p.original_price || p.price);
    const defVar = p.variants?.find((v) => v.is_default) || p.variants?.[0];
    setFormStock(defVar ? defVar.stock : p.quantity);
    setFormDescription(p.description || '');
    setFormImageUrl(p.image_url || p.image || '');
    setFormImagePublicId(p.image_public_id || null);
    setFormStatus((p.status as any) === 'active' ? 'active' : (p.status as any) === 'draft' ? 'draft' : 'pending');
    setUploadError(null);
    setShowProductForm(true);
  };

  const handleCloudinaryUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploadError(null);

    const ext = file.name.split('.').pop()?.toLowerCase() || '';
    const allowed = ['png', 'jpg', 'jpeg', 'webp', 'gif'];
    if (!allowed.includes(ext) || file.type === 'image/svg+xml') {
      setUploadError('Only PNG, JPG, JPEG, WebP, and GIF images are allowed (SVG is blocked).');
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      setUploadError('File size exceeds 5MB limit.');
      return;
    }

    try {
      setUploadingImage(true);
      setUploadProgress(35);
      const res = await api.uploadCloudinaryImage(file);
      setUploadProgress(100);
      setFormImageUrl(res.url);
      setFormImagePublicId(res.public_id);
      showToast('Image uploaded to Cloudinary!', 'success');
    } catch (err: any) {
      setUploadError(err.message || 'Cloudinary upload failed.');
    } finally {
      setUploadingImage(false);
      setTimeout(() => setUploadProgress(0), 500);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const handleSaveProduct = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      setSubmitting(true);
      const payload: Partial<Product> = {
        name: formName.trim(),
        category: formCategory,
        sku: formSku.trim() || undefined,
        price: Number(formPrice),
        original_price: Number(formOriginalPrice),
        quantity: Number(formStock),
        description: formDescription.trim(),
        image_url: formImageUrl.trim() || '/static/images/p1.svg',
        image_public_id: formImagePublicId,
        status: formStatus,
      };
      if (editingProduct) {
        await api.updateSellerProduct(editingProduct.id, payload);
        showToast('Product updated!', 'success');
      } else {
        await api.createSellerProduct(payload);
        showToast('Product created and submitted!', 'success');
      }
      setShowProductForm(false);
      await loadPortalData();
    } catch (err: any) {
      setError(err.message || 'Failed to save product.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleAddVariant = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!variantProduct) return;
    try {
      setVarSaving(true);
      const options: Record<string, string> = {};
      if (varOptionKey.trim() && varOptionVal.trim()) {
        options[varOptionKey.trim()] = varOptionVal.trim();
      }
      await api.addSellerProductVariant(variantProduct.id, {
        sku: varSku.trim() || undefined,
        options,
        price: Number(varPrice),
        stock: Number(varStock),
        is_active: true,
      });
      showToast('Variant added!', 'success');
      setVarSku('');
      setVarOptionVal('');
      await loadPortalData();
      const refreshed = (await api.getSellerProducts()).products.find((p) => p.id === variantProduct.id) || null;
      setVariantProduct(refreshed);
    } catch (err: any) {
      showToast(err.message || 'Failed to add variant', 'error');
    } finally {
      setVarSaving(false);
    }
  };

  const handleToggleVariantActive = async (v: ProductVariant) => {
    if (!variantProduct) return;
    try {
      await api.updateSellerProductVariant(variantProduct.id, v.id, {
        is_active: !(v.is_active === 1 || v.is_active === true),
      });
      const refreshed = (await api.getSellerProducts()).products.find((p) => p.id === variantProduct.id) || null;
      setVariantProduct(refreshed);
      await loadPortalData();
    } catch (err: any) {
      showToast(err.message || 'Failed to update variant', 'error');
    }
  };

  const statusBadge = (status?: string) => {
    switch (status) {
      case 'active':
        return <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-100 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300">Active</span>;
      case 'pending':
        return <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-100 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300">Pending Review</span>;
      case 'rejected':
        return <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-100 text-rose-700 dark:bg-rose-950/40 dark:text-rose-300">Rejected</span>;
      case 'draft':
        return <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-stone-light text-espresso dark:bg-dark-elevated dark:text-porcelain">Draft</span>;
      default:
        return <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-stone-light text-mutedGrey">Inactive</span>;
    }
  };

  return (
    <Modal isOpen={isOpen} onClose={onClose} maxWidth="4xl" title="EasyCart Seller Portal">
      {loading && !dashboard ? (
        <div className="py-12 text-center text-xs text-mutedGrey">Loading seller workspace...</div>
      ) : error && !dashboard ? (
        <div className="p-4 rounded-xl bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900/40 text-xs text-rose-700 dark:text-rose-300">
          {error}
        </div>
      ) : dashboard ? (
        <div className="space-y-5">
          {/* Header & Tabs */}
          <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-softBorder dark:border-dark-border">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-xl bg-bronze/15 flex items-center justify-center">
                <Store className="w-5 h-5 text-bronze" />
              </div>
              <div>
                <h3 className="font-serif text-base font-bold text-espresso dark:text-porcelain">
                  {dashboard.seller.store_name}
                </h3>
                <p className="text-[11px] text-mutedGrey dark:text-dark-muted">
                  Status: <span className="font-semibold text-emerald-600 dark:text-emerald-400 uppercase">{dashboard.seller.status}</span> &middot; {dashboard.seller.contact_phone}
                </p>
              </div>
            </div>

            <div className="flex items-center gap-2">
              <button
                onClick={() => { setTab('dashboard'); setShowProductForm(false); setVariantProduct(null); }}
                className={`px-3.5 py-1.5 rounded-xl text-xs font-semibold transition-colors cursor-pointer ${
                  tab === 'dashboard'
                    ? 'bg-espresso text-porcelain dark:bg-bronze dark:text-espresso'
                    : 'bg-ivory dark:bg-dark-card text-mutedGrey border border-softBorder dark:border-dark-border'
                }`}
              >
                Dashboard
              </button>
              <button
                onClick={() => setTab('products')}
                className={`px-3.5 py-1.5 rounded-xl text-xs font-semibold transition-colors cursor-pointer ${
                  tab === 'products'
                    ? 'bg-espresso text-porcelain dark:bg-bronze dark:text-espresso'
                    : 'bg-ivory dark:bg-dark-card text-mutedGrey border border-softBorder dark:border-dark-border'
                }`}
              >
                My Products ({dashboard.metrics.total_products})
              </button>
            </div>
          </div>

          {error && (
            <div className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900/40 text-xs text-rose-700 dark:text-rose-300">
              {error}
            </div>
          )}

          {tab === 'dashboard' && (
            <div className="space-y-5">
              {/* Metrics Grid */}
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div className="p-4 rounded-2xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border">
                  <div className="text-[11px] text-mutedGrey">Total Products</div>
                  <div className="font-serif text-2xl font-bold text-espresso dark:text-porcelain mt-1">
                    {dashboard.metrics.total_products}
                  </div>
                </div>
                <div className="p-4 rounded-2xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border">
                  <div className="text-[11px] text-mutedGrey flex items-center gap-1">
                    <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" /> Active
                  </div>
                  <div className="font-serif text-2xl font-bold text-emerald-700 dark:text-emerald-400 mt-1">
                    {dashboard.metrics.active_products}
                  </div>
                </div>
                <div className="p-4 rounded-2xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border">
                  <div className="text-[11px] text-mutedGrey flex items-center gap-1">
                    <Clock className="w-3.5 h-3.5 text-amber-600" /> Pending
                  </div>
                  <div className="font-serif text-2xl font-bold text-amber-700 dark:text-amber-400 mt-1">
                    {dashboard.metrics.pending_products}
                  </div>
                </div>
                <div className="p-4 rounded-2xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border">
                  <div className="text-[11px] text-mutedGrey flex items-center gap-1">
                    <XCircle className="w-3.5 h-3.5 text-rose-600" /> Rejected / Draft
                  </div>
                  <div className="font-serif text-2xl font-bold text-espresso dark:text-porcelain mt-1">
                    {dashboard.metrics.rejected_products + dashboard.metrics.draft_products}
                  </div>
                </div>
              </div>

              {/* Inventory Overview */}
              <div className="p-4 rounded-2xl bg-porcelain/50 dark:bg-dark-elevated border border-softBorder dark:border-dark-border flex flex-wrap items-center justify-between gap-4">
                <div>
                  <h4 className="font-serif text-sm font-semibold text-espresso dark:text-porcelain">Inventory Overview</h4>
                  <p className="text-xs text-mutedGrey mt-0.5">
                    Total Stock Units: <strong className="text-espresso dark:text-porcelain">{dashboard.metrics.total_stock}</strong> &middot;
                    Low Stock (&le;5): <strong className="text-amber-600">{dashboard.metrics.low_stock_count}</strong> &middot;
                    Out of Stock: <strong className="text-rose-600">{dashboard.metrics.out_of_stock_count}</strong>
                  </p>
                </div>
                <Button size="sm" variant="primary" leftIcon={<Plus className="w-3.5 h-3.5" />} onClick={() => { setTab('products'); openAddProduct(); }}>
                  Add New Product
                </Button>
              </div>

              {/* Recent Activity */}
              <div className="space-y-2">
                <h4 className="text-xs font-semibold uppercase tracking-wider text-mutedGrey">Recent Account Activity</h4>
                {dashboard.recent_activity.length === 0 ? (
                  <p className="text-xs text-mutedGrey">No recent activity recorded.</p>
                ) : (
                  <div className="space-y-1.5 max-h-40 overflow-y-auto">
                    {dashboard.recent_activity.map((act) => (
                      <div key={act.id} className="p-2.5 rounded-xl bg-white dark:bg-dark-card border border-softBorder dark:border-dark-border text-xs flex justify-between gap-2">
                        <span>
                          Status: <strong>{act.previous_status || 'new'}</strong> &rarr; <strong>{act.new_status}</strong>
                          {act.reason ? ` — ${act.reason}` : ''}
                        </span>
                        <span className="text-[11px] text-mutedGrey shrink-0">{act.created_at}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {tab === 'products' && !showProductForm && !variantProduct && (
            <div className="space-y-4">
              <div className="flex items-center justify-between">
                <p className="text-xs text-mutedGrey">
                  Manage your catalog listings, variants, and Cloudinary imagery. New listings require admin approval before going live.
                </p>
                <div className="flex items-center gap-2">
                  <Button size="sm" variant="outline" leftIcon={<RefreshCw className="w-3.5 h-3.5" />} onClick={loadPortalData}>
                    Refresh
                  </Button>
                  <Button size="sm" variant="primary" leftIcon={<Plus className="w-3.5 h-3.5" />} onClick={openAddProduct}>
                    Add Product
                  </Button>
                </div>
              </div>

              {products.length === 0 ? (
                <div className="p-8 text-center rounded-2xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border text-xs text-mutedGrey">
                  You have not added any products yet. Click &ldquo;Add Product&rdquo; to create your first listing.
                </div>
              ) : (
                <div className="divide-y divide-softBorder dark:divide-dark-border rounded-2xl border border-softBorder dark:border-dark-border overflow-hidden bg-white dark:bg-dark-surface">
                  {products.map((p) => (
                    <div key={p.id} className="p-4 flex flex-wrap items-center justify-between gap-3">
                      <div className="flex items-center gap-3 min-w-0">
                        <img
                          src={p.image_url || p.image || '/static/images/p1.svg'}
                          alt={p.name}
                          className="w-12 h-12 rounded-xl object-contain bg-porcelain/50 p-1 border border-softBorder dark:border-dark-border"
                        />
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="font-serif font-semibold text-sm text-espresso dark:text-porcelain truncate">{p.name}</span>
                            {statusBadge(p.status)}
                          </div>
                          <div className="text-[11px] text-mutedGrey mt-0.5">
                            {p.category} &middot; ₹{p.price.toLocaleString('en-IN')} &middot; Stock: {p.quantity} &middot; Variants: {p.variants?.length || 1}
                          </div>
                        </div>
                      </div>

                      <div className="flex items-center gap-2">
                        <Button size="sm" variant="outline" leftIcon={<Layers className="w-3.5 h-3.5" />} onClick={() => { setVariantProduct(p); setVarPrice(p.price); }}>
                          Variants
                        </Button>
                        <Button size="sm" variant="secondary" leftIcon={<Edit2 className="w-3.5 h-3.5" />} onClick={() => openEditProduct(p)}>
                          Edit
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {tab === 'products' && showProductForm && (
            <form onSubmit={handleSaveProduct} className="space-y-4 p-4 rounded-2xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border">
              <div className="flex items-center justify-between">
                <h4 className="font-serif text-base font-bold text-espresso dark:text-porcelain">
                  {editingProduct ? `Edit Product: ${editingProduct.name}` : 'Create New Marketplace Product'}
                </h4>
                <Button type="button" size="sm" variant="outline" onClick={() => setShowProductForm(false)}>
                  Back to List
                </Button>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <Input label="Product Name" value={formName} onChange={(e) => setFormName(e.target.value)} required />
                <div>
                  <label className="block text-xs font-semibold uppercase tracking-wider text-espresso/80 dark:text-porcelain/80 mb-1.5">
                    Category
                  </label>
                  <select
                    value={formCategory}
                    onChange={(e) => setFormCategory(e.target.value)}
                    className="w-full rounded-xl border border-softBorder dark:border-dark-border bg-white dark:bg-dark-surface px-3 py-2 text-sm text-espresso dark:text-porcelain"
                  >
                    {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <Input label="SKU (optional)" value={formSku} onChange={(e) => setFormSku(e.target.value)} placeholder="Auto-generated" />
                <Input label="Price (₹)" type="number" min={0} value={formPrice} onChange={(e) => setFormPrice(Number(e.target.value))} required />
                <Input label="MRP (₹)" type="number" min={0} value={formOriginalPrice} onChange={(e) => setFormOriginalPrice(Number(e.target.value))} />
                <Input
                  label={editingProduct?.variants && editingProduct.variants.length > 1 ? 'Default Variant Stock' : 'Stock'}
                  type="number"
                  min={0}
                  value={formStock}
                  onChange={(e) => setFormStock(Number(e.target.value))}
                  required
                />
              </div>

              <div>
                <label className="block text-xs font-semibold uppercase tracking-wider text-espresso/80 dark:text-porcelain/80 mb-1.5">
                  Description
                </label>
                <textarea
                  rows={2}
                  value={formDescription}
                  onChange={(e) => setFormDescription(e.target.value)}
                  className="w-full rounded-xl border border-softBorder dark:border-dark-border bg-white dark:bg-dark-surface px-3 py-2 text-sm text-espresso dark:text-porcelain"
                />
              </div>

              {/* Cloudinary Signed Image Upload */}
              <div className="p-3.5 rounded-xl bg-white dark:bg-dark-surface border border-softBorder dark:border-dark-border space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-espresso dark:text-porcelain flex items-center gap-1.5">
                    <ImageIcon className="w-4 h-4 text-bronze" /> Product Image (Cloudinary Signed Upload)
                  </span>
                  <div className="flex items-center gap-2">
                    <input
                      ref={fileInputRef}
                      type="file"
                      accept=".png,.jpg,.jpeg,.webp,.gif"
                      onChange={handleCloudinaryUpload}
                      className="hidden"
                    />
                    <Button
                      type="button"
                      size="sm"
                      variant="secondary"
                      isLoading={uploadingImage}
                      leftIcon={<Upload className="w-3.5 h-3.5" />}
                      onClick={() => fileInputRef.current?.click()}
                    >
                      {formImageUrl ? 'Replace Image' : 'Upload Image'}
                    </Button>
                  </div>
                </div>

                {uploadProgress > 0 && (
                  <div className="w-full h-1.5 bg-stone-light rounded-full overflow-hidden">
                    <div className="h-full bg-bronze transition-all" style={{ width: `${uploadProgress}%` }} />
                  </div>
                )}

                {uploadError && (
                  <p className="text-xs text-rose-600 dark:text-rose-400 flex items-center gap-1">
                    <AlertTriangle className="w-3.5 h-3.5" /> {uploadError}
                  </p>
                )}

                {formImageUrl && (
                  <div className="flex items-center gap-3 text-[11px] text-mutedGrey">
                    <img src={formImageUrl} alt="Preview" className="w-12 h-12 rounded-lg object-contain border border-softBorder" />
                    <div className="min-w-0">
                      <div className="truncate font-mono">{formImageUrl}</div>
                      {formImagePublicId && <div className="text-emerald-600 font-mono">public_id: {formImagePublicId}</div>}
                    </div>
                  </div>
                )}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
                <div className="flex items-center gap-2 text-xs">
                  <span className="font-semibold">Listing Mode:</span>
                  <select
                    value={formStatus}
                    onChange={(e) => setFormStatus(e.target.value as any)}
                    className="rounded-lg border border-softBorder dark:border-dark-border bg-white dark:bg-dark-surface px-2.5 py-1 text-xs"
                  >
                    <option value="pending">Submit for Admin Approval (Pending)</option>
                    <option value="draft">Save as Draft</option>
                    {editingProduct?.status === 'active' && <option value="active">Keep Active</option>}
                    {editingProduct?.status === 'active' && <option value="inactive">Deactivate (Inactive)</option>}
                  </select>
                </div>

                <Button type="submit" variant="primary" isLoading={submitting}>
                  {editingProduct ? 'Save Changes' : 'Create Product'}
                </Button>
              </div>
            </form>
          )}

          {tab === 'products' && variantProduct && (
            <div className="space-y-4 p-4 rounded-2xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border">
              <div className="flex items-center justify-between">
                <div>
                  <h4 className="font-serif text-base font-bold text-espresso dark:text-porcelain">
                    Variants for {variantProduct.name}
                  </h4>
                  <p className="text-xs text-mutedGrey">
                    Total active stock across variants: <strong>{variantProduct.quantity}</strong>
                  </p>
                </div>
                <Button size="sm" variant="outline" onClick={() => setVariantProduct(null)}>
                  Back to Products
                </Button>
              </div>

              <div className="divide-y divide-softBorder dark:divide-dark-border rounded-xl border border-softBorder dark:border-dark-border bg-white dark:bg-dark-surface">
                {(variantProduct.variants || []).map((v) => (
                  <div key={v.id} className="p-3 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div>
                      <span className="font-mono font-semibold">{v.sku || `VAR-${v.id}`}</span>
                      {v.options && Object.keys(v.options).length > 0 && (
                        <span className="ml-2 text-mutedGrey">
                          ({Object.entries(v.options).map(([k, val]) => `${k}: ${val}`).join(', ')})
                        </span>
                      )}
                      <div className="text-[11px] text-mutedGrey mt-0.5">
                        Price: ₹{v.price.toLocaleString('en-IN')} &middot; Stock: {v.stock}
                      </div>
                    </div>
                    <Button size="sm" variant="outline" onClick={() => handleToggleVariantActive(v)}>
                      {v.is_active ? 'Active (Disable)' : 'Inactive (Enable)'}
                    </Button>
                  </div>
                ))}
              </div>

              <form onSubmit={handleAddVariant} className="grid grid-cols-2 sm:grid-cols-6 gap-2 pt-2 items-end">
                <Input label="SKU" value={varSku} onChange={(e) => setVarSku(e.target.value)} placeholder="SKU" />
                <Input label="Option Name" value={varOptionKey} onChange={(e) => setVarOptionKey(e.target.value)} placeholder="Size" />
                <Input label="Option Value" value={varOptionVal} onChange={(e) => setVarOptionVal(e.target.value)} placeholder="Large" />
                <Input label="Price (₹)" type="number" min={0} value={varPrice} onChange={(e) => setVarPrice(Number(e.target.value))} required />
                <Input label="Stock" type="number" min={0} value={varStock} onChange={(e) => setVarStock(Number(e.target.value))} required />
                <Button type="submit" size="md" variant="primary" isLoading={varSaving}>Add Variant</Button>
              </form>
            </div>
          )}
        </div>
      ) : null}
    </Modal>
  );
};
