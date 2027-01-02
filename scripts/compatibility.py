"""Verify that signed package evidence covers this exact source closure."""
import hashlib
import json
import re

HEX64_RE = re.compile(r'^[0-9a-f]{64}$')


def package_lock(lock_bytes):
    """Return the Omarchy desktop/package portion of sources.lock.json (excluding ALARM pins)."""
    data = json.loads(lock_bytes)
    return {key: value for key, value in data.items() if key != 'alarm'}


def package_lock_sha256(lock_bytes):
    """Deterministic SHA-256 of the non-ALARM portion of sources.lock.json."""
    canonical = json.dumps(package_lock(lock_bytes), sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(canonical).hexdigest()


def verify(validation, lock_bytes):
    lock = json.loads(lock_bytes)
    sources_digest = validation.get('sources_lock_sha256')
    if not isinstance(sources_digest, str) or not HEX64_RE.fullmatch(sources_digest):
        raise ValueError('overlay lacks matching, passing source compatibility evidence')
    if 'package_lock_sha256' in validation:
        lock_matches = validation.get('package_lock_sha256') == package_lock_sha256(lock_bytes)
    else:
        lock_matches = sources_digest == hashlib.sha256(lock_bytes).hexdigest()
    if (validation.get('mac_unit_suite') is not True
            or validation.get('mac_integration_suite') is not True
            or validation.get('integration_scope') != 'omarchy-mac'
            or validation.get('runtime_tests') != lock['validation']['mac_runtime_tests']
            or not validation.get('runtime_tests')
            or not lock_matches
            or validation.get('mac_source') != lock['omarchy_mac']['commit']
            or validation.get('runtime_source') != lock['omarchy']['commit']):
        raise ValueError('overlay lacks matching, passing source compatibility evidence')


def verify_dev(validation, dev_lock_bytes):
    """Verify signed dev-track evidence covers this exact sources-dev.lock.json."""
    lock = json.loads(dev_lock_bytes)
    sources_digest = validation.get('sources_dev_lock_sha256')
    if not isinstance(sources_digest, str) or not HEX64_RE.fullmatch(sources_digest):
        raise ValueError('dev overlay lacks matching source compatibility evidence')
    if (validation.get('track') != 'dev'
            or sources_digest != hashlib.sha256(dev_lock_bytes).hexdigest()
            or validation.get('runtime_source') != lock['omarchy']['commit']):
        raise ValueError('dev overlay lacks matching source compatibility evidence')
