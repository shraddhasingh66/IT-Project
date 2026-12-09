"""
EasyCart Cloudinary Image Infrastructure.

Server-side signed upload workflow:
- Reads CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET from environment.
- Never exposes API secret to the frontend.
- Validates MIME/extension/magic-bytes (rejects SVG, executables, non-image payloads).
- Validates Cloudinary response host and folder ownership.
- Stores `public_id` as the primary image reference while preserving URL compatibility.
"""
import os
import time
import hashlib
import logging
from urllib.parse import urlparse
from typing import Dict, Any, Optional
import requests

from ..common.validators import validate_image_file

logger = logging.getLogger('easycart.cloudinary')

ALLOWED_IMAGE_MIMES = {
    'image/png',
    'image/jpeg',
    'image/jpg',
    'image/webp',
    'image/gif',
}


def get_cloudinary_config() -> Dict[str, str]:
    return {
        'cloud_name': os.environ.get('CLOUDINARY_CLOUD_NAME', '').strip(),
        'api_key': os.environ.get('CLOUDINARY_API_KEY', '').strip(),
        'api_secret': os.environ.get('CLOUDINARY_API_SECRET', '').strip(),
    }


def is_cloudinary_configured() -> bool:
    cfg = get_cloudinary_config()
    return bool(cfg['cloud_name'] and cfg['api_key'] and cfg['api_secret'])


def generate_cloudinary_signature(params: Dict[str, Any], api_secret: str) -> str:
    """Compute SHA-1 signature required by Cloudinary signed upload API."""
    filtered = {k: v for k, v in params.items() if v is not None and v != ''}
    sorted_str = '&'.join(f"{k}={filtered[k]}" for k in sorted(filtered.keys()))
    to_sign = f"{sorted_str}{api_secret}"
    return hashlib.sha1(to_sign.encode('utf-8')).hexdigest()


def validate_cloudinary_response(payload: dict, expected_folder: str) -> Optional[str]:
    """Validate returned Cloudinary secure_url host and public_id folder ownership."""
    secure_url = payload.get('secure_url') or ''
    public_id = payload.get('public_id') or ''
    parsed = urlparse(secure_url)

    if parsed.scheme != 'https' or parsed.hostname != 'res.cloudinary.com':
        return 'Invalid Cloudinary response host.'

    if not public_id.startswith(f"{expected_folder}/") and public_id != expected_folder:
        return 'Cloudinary asset folder ownership mismatch.'

    return None


def upload_to_cloudinary(file_storage, scope_folder: str = 'official') -> Dict[str, Any]:
    """Validate and upload an image to Cloudinary using server-side signed parameters."""
    # 1. Strict server-side file validation (rejects SVG, executables, oversized files, invalid magic bytes)
    if file_storage and getattr(file_storage, 'mimetype', None):
        mime = str(file_storage.mimetype).lower().split(';')[0].strip()
        if mime == 'image/svg+xml' or (mime and mime not in ALLOWED_IMAGE_MIMES and mime != 'application/octet-stream'):
            return {'success': False, 'status': 400, 'error': f"Unsupported image MIME type '{mime}'."}

    is_valid, ext, err_msg = validate_image_file(file_storage)
    if not is_valid:
        return {'success': False, 'status': 400, 'error': err_msg}

    # 2. Check Cloudinary configuration (never fake uploads)
    if not is_cloudinary_configured():
        return {
            'success': False,
            'configured': False,
            'status': 503,
            'error': 'Cloudinary image storage is not configured on this server.',
        }

    cfg = get_cloudinary_config()
    clean_scope = ''.join(c for c in str(scope_folder) if c.isalnum() or c in ('_', '-', '/')).strip('/') or 'official'
    folder = f"easycart/{clean_scope}"
    timestamp = int(time.time())

    sign_params = {
        'folder': folder,
        'timestamp': timestamp,
    }
    signature = generate_cloudinary_signature(sign_params, cfg['api_secret'])

    file_storage.seek(0)
    file_bytes = file_storage.read()
    filename = file_storage.filename or f"upload.{ext}"

    try:
        resp = requests.post(
            f"https://api.cloudinary.com/v1_1/{cfg['cloud_name']}/image/upload",
            data={
                'api_key': cfg['api_key'],
                'timestamp': str(timestamp),
                'folder': folder,
                'signature': signature,
            },
            files={'file': (filename, file_bytes)},
            timeout=15,
        )
        data = resp.json() if resp.content else {}
        if resp.status_code not in (200, 201):
            logger.warning(f"Cloudinary upload rejected ({resp.status_code}): {data.get('error')}")
            return {'success': False, 'status': 502, 'error': 'Cloudinary upload failed.'}

        val_err = validate_cloudinary_response(data, folder)
        if val_err:
            logger.warning(f"Cloudinary response validation failed: {val_err}")
            return {'success': False, 'status': 502, 'error': val_err}

        return {
            'success': True,
            'configured': True,
            'public_id': data.get('public_id'),
            'url': data.get('secure_url'),
            'format': data.get('format', ext),
            'bytes': data.get('bytes', len(file_bytes)),
        }
    except Exception as exc:
        logger.error(f"Cloudinary upload error: {exc}")
        return {'success': False, 'status': 502, 'error': 'Cloudinary upload service unavailable.'}
