"""
EasyCart Phone OTP Provider Abstraction.

Supports:
- Twilio Verify v2 API (production-ready, external OTP generation/delivery/check).
- Development-only safe mock (strictly disabled in production).

Never stores plaintext OTP codes in the application database.
"""
import os
import re
import logging
from typing import Optional
import requests

logger = logging.getLogger('easycart.otp')

E164_INDIA_REGEX = re.compile(r'^\+91[6-9]\d{9}$')


def normalize_india_e164(phone: str) -> Optional[str]:
    """Normalize an Indian mobile number to E.164 (+91XXXXXXXXXX).

    Initial allowlist strictly permits +91 Indian mobile numbers starting with 6-9.
    """
    if not phone or not isinstance(phone, str):
        return None
    cleaned = re.sub(r'[\s\-().]', '', phone.strip())
    if cleaned.startswith('+91'):
        candidate = cleaned
    elif cleaned.startswith('91') and len(cleaned) == 12:
        candidate = '+' + cleaned
    elif cleaned.startswith('0') and len(cleaned) == 11:
        candidate = '+91' + cleaned[1:]
    elif len(cleaned) == 10 and cleaned.isdigit():
        candidate = '+91' + cleaned
    else:
        return None

    return candidate if E164_INDIA_REGEX.match(candidate) else None


class OTPProvider:
    """Base interface for external Verify-style OTP providers."""

    is_configured = False
    is_mock = False

    def start(self, phone: str) -> dict:
        raise NotImplementedError

    def check(self, phone: str, code: str) -> dict:
        raise NotImplementedError


class UnconfiguredOTPProvider(OTPProvider):
    """Returned when no real SMS provider is configured and mock mode is disabled."""

    is_configured = False
    is_mock = False

    def start(self, phone: str) -> dict:
        return {
            'success': False,
            'provider_ref': None,
            'error': 'Real SMS verification is NOT CONFIGURED on this server.'
        }

    def check(self, phone: str, code: str) -> dict:
        return {
            'verified': False,
            'error': 'Real SMS verification is NOT CONFIGURED on this server.'
        }


class TwilioVerifyOTPProvider(OTPProvider):
    """Twilio Verify v2 external OTP provider."""

    is_configured = True
    is_mock = False

    def __init__(self, account_sid: str, auth_token: str, service_sid: str):
        self.account_sid = account_sid
        self.auth_token = auth_token
        self.service_sid = service_sid
        self.base_url = f"https://verify.twilio.com/v2/Services/{service_sid}"

    def start(self, phone: str) -> dict:
        try:
            resp = requests.post(
                f"{self.base_url}/Verifications",
                data={'To': phone, 'Channel': 'sms'},
                auth=(self.account_sid, self.auth_token),
                timeout=10,
            )
            data = resp.json() if resp.content else {}
            if resp.status_code in (200, 201):
                return {'success': True, 'provider_ref': data.get('sid'), 'error': None}
            logger.warning(f"Twilio Verify start failed ({resp.status_code}): {data.get('message')}")
            return {'success': False, 'provider_ref': None, 'error': 'Failed to send verification SMS. Please try again.'}
        except Exception as exc:
            logger.error(f"Twilio Verify start error: {exc}")
            return {'success': False, 'provider_ref': None, 'error': 'SMS verification service temporarily unavailable.'}

    def check(self, phone: str, code: str) -> dict:
        try:
            resp = requests.post(
                f"{self.base_url}/VerificationCheck",
                data={'To': phone, 'Code': code},
                auth=(self.account_sid, self.auth_token),
                timeout=10,
            )
            data = resp.json() if resp.content else {}
            if resp.status_code == 200 and data.get('status') == 'approved':
                return {'verified': True, 'error': None}
            return {'verified': False, 'error': 'Invalid or expired verification code.'}
        except Exception as exc:
            logger.error(f"Twilio Verify check error: {exc}")
            return {'verified': False, 'error': 'SMS verification service temporarily unavailable.'}


class DevMockOTPProvider(OTPProvider):
    """Development/testing-only mock OTP provider. Strictly forbidden in production."""

    is_configured = True
    is_mock = True

    def __init__(self, expected_code: str = '123456'):
        self.expected_code = expected_code

    def start(self, phone: str) -> dict:
        is_prod = os.environ.get('FLASK_ENV') == 'production' or os.environ.get('APP_ENV') == 'production'
        if is_prod:
            raise RuntimeError("SECURITY VIOLATION: DevMockOTPProvider cannot be used in production.")
        return {'success': True, 'provider_ref': 'dev-mock-verify', 'error': None}

    def check(self, phone: str, code: str) -> dict:
        is_prod = os.environ.get('FLASK_ENV') == 'production' or os.environ.get('APP_ENV') == 'production'
        if is_prod:
            raise RuntimeError("SECURITY VIOLATION: DevMockOTPProvider cannot be used in production.")
        if code and str(code).strip() == self.expected_code:
            return {'verified': True, 'error': None}
        return {'verified': False, 'error': 'Invalid verification code.'}


def get_otp_provider() -> OTPProvider:
    """Resolve active OTP provider from environment without ever allowing mock in production."""
    account_sid = os.environ.get('TWILIO_ACCOUNT_SID', '').strip()
    auth_token = os.environ.get('TWILIO_AUTH_TOKEN', '').strip()
    service_sid = os.environ.get('TWILIO_VERIFY_SERVICE_SID', '').strip()

    if account_sid and auth_token and service_sid:
        return TwilioVerifyOTPProvider(account_sid, auth_token, service_sid)

    is_prod = os.environ.get('FLASK_ENV') == 'production' or os.environ.get('APP_ENV') == 'production'
    allow_dev_mock = os.environ.get('ALLOW_DEV_MOCK_OTP', '0') == '1' or os.environ.get('TESTING') == 'True'
    if not is_prod and allow_dev_mock:
        mock_code = os.environ.get('DEV_MOCK_OTP_CODE', '123456')
        return DevMockOTPProvider(expected_code=mock_code)

    return UnconfiguredOTPProvider()
