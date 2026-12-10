import React, { useState, useEffect } from 'react';
import { Store, CheckCircle2, XCircle, AlertTriangle, RefreshCw, History, Package } from 'lucide-react';
import { api } from '../../services/api';
import { SellerProfile, SellerStatusHistory, Product } from '../../types';
import { Button } from '../common/Button';
import { useToast } from '../common/Toast';

export const AdminSellers: React.FC = () => {
  const { showToast } = useToast();
  const [sellers, setSellers] = useState<SellerProfile[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const [loading, setLoading] = useState(true);
  const [selectedSeller, setSelectedSeller] = useState<SellerProfile | null>(null);
  const [history, setHistory] = useState<SellerStatusHistory[]>([]);
  const [sellerProducts, setSellerProducts] = useState<Product[]>([]);
  const [actionReason, setActionReason] = useState('');
  const [busy, setBusy] = useState(false);

  const loadSellers = async () => {
    try {
      setLoading(true);
      const res = await api.adminGetSellers(statusFilter);
      setSellers(res.sellers || []);
    } catch (err: any) {
      showToast(err.message || 'Failed to load seller applications', 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadSellers();
  }, [statusFilter]);

  const openDetail = async (seller: SellerProfile) => {
    try {
      const [res, prodRes] = await Promise.all([
        api.adminGetSellerDetail(seller.id),
        api.adminGetSellerProducts(seller.id),
      ]);
      setSelectedSeller(res.seller);
      setHistory(res.history || []);
      setSellerProducts(prodRes.products || []);
      setActionReason('');
    } catch (err: any) {
      showToast(err.message || 'Failed to load seller details', 'error');
    }
  };

  const handleProductModeration = async (productId: number, status: 'active' | 'rejected') => {
    try {
      setBusy(true);
      await api.toggleProductStatus(productId, undefined, status);
      showToast(`Product marked as ${status}`, 'success');
      if (selectedSeller) {
        const prodRes = await api.adminGetSellerProducts(selectedSeller.id);
        setSellerProducts(prodRes.products || []);
      }
    } catch (err: any) {
      showToast(err.message || 'Failed to update product status', 'error');
    } finally {
      setBusy(false);
    }
  };

  const handleAction = async (action: 'approve' | 'reject' | 'suspend' | 'reinstate') => {
    if (!selectedSeller) return;
    if ((action === 'reject' || action === 'suspend') && !actionReason.trim()) {
      showToast(`Please provide a reason to ${action} this seller.`, 'error');
      return;
    }
    try {
      setBusy(true);
      if (action === 'approve') await api.adminApproveSeller(selectedSeller.id, actionReason || 'Approved by admin');
      if (action === 'reject') await api.adminRejectSeller(selectedSeller.id, actionReason);
      if (action === 'suspend') await api.adminSuspendSeller(selectedSeller.id, actionReason);
      if (action === 'reinstate') await api.adminReinstateSeller(selectedSeller.id, actionReason || 'Reinstated by admin');
      showToast(`Seller ${action}d successfully`, 'success');
      await loadSellers();
      await openDetail(selectedSeller);
    } catch (err: any) {
      showToast(err.message || `Failed to ${action} seller`, 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="font-serif text-2xl font-bold text-espresso dark:text-porcelain">
            Seller Applications &amp; Storefronts
          </h2>
          <p className="text-xs text-mutedGrey dark:text-dark-muted mt-1">
            Review verified marketplace seller applications, inspect audit history, and manage approvals.
          </p>
        </div>

        <div className="flex items-center gap-2">
          {['all', 'pending', 'approved', 'rejected', 'suspended'].map((st) => (
            <button
              key={st}
              onClick={() => setStatusFilter(st)}
              className={`px-3 py-1.5 rounded-xl text-xs font-semibold capitalize transition-colors cursor-pointer ${
                statusFilter === st
                  ? 'bg-espresso text-porcelain dark:bg-bronze dark:text-espresso'
                  : 'bg-white dark:bg-dark-surface text-mutedGrey border border-softBorder dark:border-dark-border hover:border-bronze'
              }`}
            >
              {st}
            </button>
          ))}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 bg-white dark:bg-dark-surface rounded-2xl border border-softBorder dark:border-dark-border overflow-hidden shadow-luxury-sm">
          {loading ? (
            <div className="p-8 text-center text-xs text-mutedGrey">Loading applications...</div>
          ) : sellers.length === 0 ? (
            <div className="p-8 text-center text-xs text-mutedGrey">No seller profiles found for this filter.</div>
          ) : (
            <div className="divide-y divide-softBorder dark:divide-dark-border">
              {sellers.map((s) => (
                <button
                  key={s.id}
                  onClick={() => openDetail(s)}
                  className={`w-full text-left p-4 flex items-center justify-between gap-4 hover:bg-ivory/60 dark:hover:bg-dark-elevated/60 transition-colors cursor-pointer ${
                    selectedSeller?.id === s.id ? 'bg-ivory dark:bg-dark-elevated' : ''
                  }`}
                >
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="w-10 h-10 rounded-xl bg-bronze/15 flex items-center justify-center shrink-0">
                      <Store className="w-5 h-5 text-bronze" />
                    </div>
                    <div className="min-w-0">
                      <div className="font-semibold text-sm text-espresso dark:text-porcelain truncate">
                        {s.store_name} {s.is_platform ? '(Platform)' : ''}
                      </div>
                      <div className="text-xs text-mutedGrey dark:text-dark-muted truncate">
                        {s.applicant_email || 'Platform Account'} &middot; {s.contact_phone || 'No phone'}
                      </div>
                    </div>
                  </div>
                  <span className="px-2.5 py-1 rounded-full text-[11px] font-semibold uppercase tracking-wider bg-stone-light dark:bg-dark-card text-espresso dark:text-porcelain border border-softBorder dark:border-dark-border">
                    {s.status}
                  </span>
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="bg-white dark:bg-dark-surface rounded-2xl border border-softBorder dark:border-dark-border p-5 shadow-luxury-sm space-y-4">
          {!selectedSeller ? (
            <div className="py-12 text-center text-xs text-mutedGrey">
              Select a seller application to review details and status history.
            </div>
          ) : (
            <>
              <div>
                <h3 className="font-serif text-lg font-bold text-espresso dark:text-porcelain">
                  {selectedSeller.store_name}
                </h3>
                <p className="text-xs text-mutedGrey dark:text-dark-muted mt-0.5">
                  {selectedSeller.applicant_name} ({selectedSeller.applicant_email || 'Official'})
                </p>
              </div>

              <div className="text-xs space-y-1.5 p-3 rounded-xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border">
                <div><span className="font-semibold">Status:</span> {selectedSeller.status}</div>
                <div><span className="font-semibold">Verification:</span> {selectedSeller.verification_status}</div>
                <div><span className="font-semibold">Phone:</span> {selectedSeller.contact_phone || 'N/A'}</div>
                {selectedSeller.store_description && (
                  <div className="pt-1 text-espresso/80 dark:text-porcelain/80">{selectedSeller.store_description}</div>
                )}
              </div>

              {!selectedSeller.is_platform && (
                <div className="space-y-3 pt-2 border-t border-softBorder dark:border-dark-border">
                  <input
                    type="text"
                    value={actionReason}
                    onChange={(e) => setActionReason(e.target.value)}
                    placeholder="Reason / admin note (required for reject/suspend)"
                    className="w-full rounded-xl border border-softBorder dark:border-dark-border bg-porcelain dark:bg-dark-elevated px-3 py-2 text-xs text-espresso dark:text-porcelain"
                  />

                  <div className="flex flex-wrap gap-2">
                    {selectedSeller.status === 'pending' && (
                      <>
                        <Button size="sm" variant="primary" isLoading={busy} leftIcon={<CheckCircle2 className="w-3.5 h-3.5" />} onClick={() => handleAction('approve')}>
                          Approve
                        </Button>
                        <Button size="sm" variant="outline" isLoading={busy} leftIcon={<XCircle className="w-3.5 h-3.5" />} onClick={() => handleAction('reject')}>
                          Reject
                        </Button>
                      </>
                    )}
                    {selectedSeller.status === 'approved' && (
                      <Button size="sm" variant="outline" isLoading={busy} leftIcon={<AlertTriangle className="w-3.5 h-3.5" />} onClick={() => handleAction('suspend')}>
                        Suspend
                      </Button>
                    )}
                    {selectedSeller.status === 'suspended' && (
                      <Button size="sm" variant="primary" isLoading={busy} leftIcon={<RefreshCw className="w-3.5 h-3.5" />} onClick={() => handleAction('reinstate')}>
                        Reinstate
                      </Button>
                    )}
                  </div>
                </div>
              )}

              <div className="pt-2 border-t border-softBorder dark:border-dark-border space-y-2">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-espresso dark:text-porcelain">
                  <Package className="w-3.5 h-3.5 text-bronze" /> Seller Products ({sellerProducts.length})
                </div>
                {sellerProducts.length === 0 ? (
                  <p className="text-[11px] text-mutedGrey">No products listed by this seller yet.</p>
                ) : (
                  <div className="space-y-2 max-h-48 overflow-y-auto">
                    {sellerProducts.map((p) => (
                      <div key={p.id} className="p-2.5 rounded-lg bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border text-[11px] flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <div className="font-semibold truncate">{p.name}</div>
                          <div className="text-mutedGrey">
                            ₹{p.price.toLocaleString('en-IN')} &middot; Stock: {p.quantity} &middot; <span className="uppercase font-semibold">{p.status || 'active'}</span>
                          </div>
                        </div>
                        <div className="flex items-center gap-1 shrink-0">
                          {p.status !== 'active' && (
                            <Button size="sm" variant="primary" isLoading={busy} onClick={() => handleProductModeration(p.id, 'active')}>
                              Approve
                            </Button>
                          )}
                          {p.status !== 'rejected' && !selectedSeller.is_platform && (
                            <Button size="sm" variant="outline" isLoading={busy} onClick={() => handleProductModeration(p.id, 'rejected')}>
                              Reject
                            </Button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className="pt-2 border-t border-softBorder dark:border-dark-border space-y-2">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-espresso dark:text-porcelain">
                  <History className="w-3.5 h-3.5 text-bronze" /> Status Audit History
                </div>
                <div className="space-y-2 max-h-48 overflow-y-auto">
                  {history.map((h) => (
                    <div key={h.id} className="p-2.5 rounded-lg bg-stone-light/40 dark:bg-dark-elevated text-[11px]">
                      <div className="font-semibold">
                        {h.previous_status || 'new'} &rarr; {h.new_status}
                      </div>
                      {h.reason && <div className="text-mutedGrey dark:text-dark-muted">{h.reason}</div>}
                    </div>
                  ))}
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
