import React, { useState, useEffect } from 'react';
import {
  Store,
  Phone,
  CheckCircle2,
  Clock,
  XCircle,
  AlertTriangle,
  ShieldCheck,
  RefreshCw,
} from 'lucide-react';
import { Modal } from '../common/Modal';
import { Input } from '../common/Input';
import { Button } from '../common/Button';
import { api } from '../../services/api';
import { SellerMeResponse } from '../../types';
import { useToast } from '../common/Toast';

interface SellerOnboardingModalProps {
  isOpen: boolean;
  onClose: () => void;
  onOpenPortal?: () => void;
}

export const SellerOnboardingModal: React.FC<SellerOnboardingModalProps> = ({ isOpen, onClose, onOpenPortal }) => {
  const { showToast } = useToast();
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [sellerState, setSellerState] = useState<SellerMeResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [storeName, setStoreName] = useState('');
  const [storeDescription, setStoreDescription] = useState('');
  const [phone, setPhone] = useState('');
  const [otpCode, setOtpCode] = useState('');
  const [otpSent, setOtpSent] = useState(false);
  const [phoneVerified, setPhoneVerified] = useState(false);
  const [reapplying, setReapplying] = useState(false);

  const loadSellerState = async () => {
    try {
      setLoading(true);
      setError(null);
      const data = await api.getSellerMe();
      setSellerState(data);
      if (data.profile) {
        setStoreName(data.profile.store_name || '');
        setStoreDescription(data.profile.store_description || '');
        setPhone(data.profile.contact_phone || data.user_phone || '');
      } else if (data.user_phone) {
        setPhone(data.user_phone);
      }
      setPhoneVerified(Boolean(data.user_phone_verified));
    } catch (err: any) {
      setError(err.message || 'Unable to load seller application status.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen) {
      loadSellerState();
      setReapplying(false);
      setOtpCode('');
      setOtpSent(false);
    }
  }, [isOpen]);

  const handleSendOtp = async () => {
    setError(null);
    try {
      setSubmitting(true);
      const res = await api.startSellerOtp(phone);
      setPhone(res.phone);
      setOtpSent(true);
      showToast(res.message, 'success');
    } catch (err: any) {
      setError(err.message || 'Failed to send verification code.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleVerifyOtp = async () => {
    setError(null);
    try {
      setSubmitting(true);
      const res = await api.verifySellerOtp(phone, otpCode);
      setPhone(res.phone);
      setPhoneVerified(true);
      setOtpSent(false);
      setOtpCode('');
      showToast(res.message, 'success');
    } catch (err: any) {
      setError(err.message || 'Invalid verification code.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleSubmitApplication = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      setSubmitting(true);
      if (reapplying) {
        const res = await api.reapplyAsSeller({
          store_name: storeName.trim(),
          store_description: storeDescription.trim(),
          contact_phone: phone.trim(),
        });
        showToast(res.message, 'success');
      } else {
        const res = await api.applyAsSeller({
          store_name: storeName.trim(),
          store_description: storeDescription.trim(),
          contact_phone: phone.trim(),
        });
        showToast(res.message, 'success');
      }
      setReapplying(false);
      await loadSellerState();
    } catch (err: any) {
      setError(err.message || 'Failed to submit seller application.');
    } finally {
      setSubmitting(false);
    }
  };

  const profile = sellerState?.profile;

  const renderStatusBadge = (status: string) => {
    switch (status) {
      case 'approved':
        return (
          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-emerald-100 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800/40">
            <CheckCircle2 className="w-3.5 h-3.5" /> Approved Seller
          </span>
        );
      case 'rejected':
        return (
          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-rose-100 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-800/40">
            <XCircle className="w-3.5 h-3.5" /> Application Rejected
          </span>
        );
      case 'suspended':
        return (
          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-amber-100 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800/40">
            <AlertTriangle className="w-3.5 h-3.5" /> Account Suspended
          </span>
        );
      default:
        return (
          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-bronze/15 text-espresso dark:text-bronze-gold border border-bronze/30">
            <Clock className="w-3.5 h-3.5 text-bronze" /> Pending Review
          </span>
        );
    }
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      maxWidth="lg"
      title="EasyCart Marketplace — Seller Program"
    >
      {loading ? (
        <div className="py-12 text-center text-xs text-mutedGrey dark:text-dark-muted">
          Loading seller profile...
        </div>
      ) : (
        <div className="space-y-5">
          {error && (
            <div className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-900/40 text-rose-600 dark:text-rose-400 text-xs">
              {error}
            </div>
          )}

          {profile && !reapplying ? (
            <div className="space-y-4">
              <div className="p-5 rounded-2xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2.5">
                    <div className="w-10 h-10 rounded-xl bg-bronze/15 flex items-center justify-center">
                      <Store className="w-5 h-5 text-bronze" />
                    </div>
                    <div>
                      <h4 className="font-serif text-base font-semibold text-espresso dark:text-porcelain">
                        {profile.store_name}
                      </h4>
                      <p className="text-[11px] text-mutedGrey dark:text-dark-muted">
                        Verification: {profile.verification_status} &middot; Phone: {profile.contact_phone}
                      </p>
                    </div>
                  </div>
                  {renderStatusBadge(profile.status)}
                </div>

                {profile.store_description && (
                  <p className="text-xs text-espresso/80 dark:text-porcelain/80 leading-relaxed">
                    {profile.store_description}
                  </p>
                )}

                {profile.status === 'pending' && (
                  <div className="p-3 rounded-xl bg-white/70 dark:bg-dark-surface border border-softBorder dark:border-dark-border text-xs text-mutedGrey dark:text-dark-muted">
                    Your seller application is currently under review by EasyCart administrators. Your customer account and shopping privileges remain active.
                  </div>
                )}

                {profile.status === 'approved' && (
                  <div className="p-3 rounded-xl bg-emerald-50/70 dark:bg-emerald-950/20 border border-emerald-200 dark:border-emerald-900/40 text-xs text-emerald-700 dark:text-emerald-300 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <ShieldCheck className="w-4 h-4 shrink-0" />
                      <span>Your seller account is approved and verified.</span>
                    </div>
                    {onOpenPortal && (
                      <Button
                        size="sm"
                        variant="primary"
                        onClick={() => {
                          onClose();
                          onOpenPortal();
                        }}
                      >
                        Open Seller Portal
                      </Button>
                    )}
                  </div>
                )}

                {profile.status === 'rejected' && (
                  <div className="p-3.5 rounded-xl bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900/40 space-y-2">
                    <p className="text-xs font-semibold text-rose-700 dark:text-rose-300">
                      Rejection Reason: {profile.rejection_reason || 'Application did not meet marketplace criteria.'}
                    </p>
                    <Button
                      size="sm"
                      variant="primary"
                      leftIcon={<RefreshCw className="w-3.5 h-3.5" />}
                      onClick={() => setReapplying(true)}
                    >
                      Update Details &amp; Reapply
                    </Button>
                  </div>
                )}

                {profile.status === 'suspended' && (
                  <div className="p-3.5 rounded-xl bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-900/40 text-xs text-amber-800 dark:text-amber-300">
                    <span className="font-semibold">Suspension Notice: </span>
                    {profile.suspension_reason || 'Suspended by administrator.'} Reinstatement requires administrative review.
                  </div>
                )}
              </div>
            </div>
          ) : (
            <form onSubmit={handleSubmitApplication} className="space-y-4">
              <div className="p-3.5 rounded-xl bg-ivory dark:bg-dark-card border border-softBorder dark:border-dark-border text-xs text-mutedGrey dark:text-dark-muted">
                Apply to sell on EasyCart using your existing customer account. Phone OTP verification (+91) is required before submission.
              </div>

              <Input
                label="Store Name"
                placeholder="e.g. Atelier Luxe Crafts"
                value={storeName}
                onChange={(e) => setStoreName(e.target.value)}
                leftIcon={<Store className="w-4 h-4" />}
                required
              />

              <div>
                <label className="block text-xs font-semibold uppercase tracking-wider text-espresso/80 dark:text-porcelain/80 mb-1.5">
                  Store Description
                </label>
                <textarea
                  rows={3}
                  value={storeDescription}
                  onChange={(e) => setStoreDescription(e.target.value)}
                  placeholder="Describe the products and craftsmanship you plan to offer..."
                  className="w-full rounded-xl border border-softBorder dark:border-dark-border bg-white dark:bg-dark-surface px-3.5 py-2.5 text-sm text-espresso dark:text-porcelain focus:outline-none focus:ring-2 focus:ring-bronze/40"
                />
              </div>

              <div className="p-4 rounded-xl bg-stone-light/50 dark:bg-dark-elevated border border-softBorder dark:border-dark-border space-y-3">
                <div className="flex items-end gap-2">
                  <div className="flex-1">
                    <Input
                      label="Contact Mobile (+91)"
                      placeholder="+91 9876543210"
                      value={phone}
                      onChange={(e) => {
                        setPhone(e.target.value);
                        setPhoneVerified(false);
                      }}
                      leftIcon={<Phone className="w-4 h-4" />}
                      required
                    />
                  </div>
                  <Button
                    type="button"
                    variant="secondary"
                    size="md"
                    isLoading={submitting}
                    onClick={handleSendOtp}
                    disabled={!sellerState?.otp_configured}
                  >
                    {otpSent ? 'Resend OTP' : 'Send OTP'}
                  </Button>
                </div>

                {!sellerState?.otp_configured && (
                  <p className="text-[11px] text-amber-600 dark:text-amber-400">
                    Real SMS verification is not configured on this server. Configure Twilio Verify credentials to send OTPs.
                  </p>
                )}

                {phoneVerified && (
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-emerald-600 dark:text-emerald-400">
                    <CheckCircle2 className="w-4 h-4" /> Mobile number verified
                  </div>
                )}

                {otpSent && !phoneVerified && (
                  <div className="flex items-end gap-2 pt-1">
                    <div className="flex-1">
                      <Input
                        label="Verification Code"
                        placeholder="Enter 6-digit OTP"
                        value={otpCode}
                        onChange={(e) => setOtpCode(e.target.value)}
                      />
                    </div>
                    <Button
                      type="button"
                      variant="primary"
                      size="md"
                      isLoading={submitting}
                      onClick={handleVerifyOtp}
                    >
                      Verify Code
                    </Button>
                  </div>
                )}
              </div>

              <div className="flex items-center justify-end gap-2 pt-2">
                {reapplying && (
                  <Button type="button" variant="outline" onClick={() => setReapplying(false)}>
                    Cancel
                  </Button>
                )}
                <Button
                  type="submit"
                  variant="primary"
                  isLoading={submitting}
                  disabled={!phoneVerified}
                >
                  {reapplying ? 'Submit Reapplication' : 'Submit Seller Application'}
                </Button>
              </div>
            </form>
          )}
        </div>
      )}
    </Modal>
  );
};
