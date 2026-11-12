# Copyright (c) 2026 Desert Ant Labs B.V.
# SPDX-License-Identifier: LicenseRef-DAL-Source-Available-1.0
# Python adaptation of Desert Ant Core 4.0.0, Sources/Usage, at
# https://github.com/Desert-Ant-Labs/desert-ant-core/tree/9ac125cc4b10696a7ae1d18723fb585b8c025ee1
# Licensed under https://license.desertant.com/1.0
"""Desert Ant model licensing. No audio, transcripts, or device context is sent.

``model_loaded`` queues work on daemon threads; ``close`` cancels future retries
without waiting for an in-flight request. Network failures never stop inference.
DAL_APP_ID, DAL_API_KEY, and DAL_LICENSE_ENDPOINT override the host identity,
publishable key, and service endpoint. DAL_DEVICE_ID is unused, as in Core 4.0.0.
"""

import base64
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import random
import re
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uuid

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from PySide6.QtCore import QSettings


_LOG = logging.getLogger(__name__)
_ENDPOINT = "https://events.desertant.com/api/v1"
_PUBLIC_KEYS = {
    "prod-20261008": "BHkp0y3mP25qGm6pUkD52BxFH9NB2/px8QMf/fPemZH45msFUHbn+pVE0hgJ2QRmuou1QEFQru3zbUTQY2udOp8=",
}
_DAY_MS = 24 * 60 * 60 * 1000
_MAX_BACKOFF_MS = 6 * 60 * 60 * 1000
_DEVICE_ID_KEY = "ai.desertant.usage.deviceId"
_ISO8601 = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]+))?Z"
)


def _now_ms():
    return time.time_ns() // 1_000_000


def _parse_time(value):
    """Match Core's UTC parser, including millisecond truncation and leap seconds."""
    if not isinstance(value, str) or (match := _ISO8601.fullmatch(value)) is None:
        return None
    year, month, day, hour, minute, second = map(int, match.groups()[:6])
    if not (1 <= month <= 12 and 1 <= day <= 31 and hour < 24 and minute < 60 and second < 61):
        return None
    fraction = int(((match[7] or "") + "000")[:3])
    try:
        # Core permits days through 31 in every month and normalizes overflow.
        stamp = datetime(year, month, 1, tzinfo=timezone.utc) + timedelta(
            days=day - 1, hours=hour, minutes=minute, seconds=second,
            milliseconds=fraction,
        )
        return int(stamp.timestamp() * 1000)
    except (ValueError, OverflowError):
        return None


def _verified_token(token):
    """Verify the pinned P-256 signature and Core's required token fields."""
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "ES256" or header.get("typ") != "dal-license+jwt":
            return None
        encoded_key = _PUBLIC_KEYS.get(header.get("kid"))
        if encoded_key is None:
            return None
        public_key = ec.EllipticCurvePublicKey.from_encoded_point(
            ec.SECP256R1(), base64.b64decode(encoded_key, validate=True)
        )
        payload = jwt.decode(
            token, public_key, algorithms=["ES256"],
            options={
                "verify_exp": False, "verify_iat": False, "verify_nbf": False,
                "verify_aud": False, "verify_iss": False,
                "verify_sub": False, "verify_jti": False,
            },
        )
        if (type(payload.get("v")) is not int or payload["v"] != 1
                or type(payload.get("iat")) is not int
                or not -(2**63) <= payload["iat"] < 2**63
                or any(not isinstance(payload.get(key), str)
                       for key in ("lid", "period", "periodEnd"))):
            return None
        end = _parse_time(payload["periodEnd"])
        return (payload, end) if end is not None else None
    except (jwt.PyJWTError, ValueError, TypeError, KeyError):
        return None


class _Storage:
    """DAL string keys in a separate persistent store, outside portable backups."""

    def __init__(self):
        self._lock = threading.Lock()
        self._values = {}

    def get(self, key):
        with self._lock:
            if key in self._values:
                return self._values[key]
            settings = QSettings(QSettings.defaultFormat(), QSettings.Scope.UserScope,
                                 "Neyra", "DesertAnt")
            value = settings.value(key)
            return value if isinstance(value, str) else None

    def set(self, key, value):
        with self._lock:
            # Retain state even if the platform store is temporarily unwritable.
            self._values[key] = value
            settings = QSettings(QSettings.defaultFormat(), QSettings.Scope.UserScope,
                                 "Neyra", "DesertAnt")
            settings.setValue(key, value)
            settings.sync()


def _empty_license():
    return {"activated": False, "serverOffset": 0}


def _drop_token(license):
    for key in ("token", "licenseId", "period"):
        license.pop(key, None)
    license["activated"] = False


def _identity():
    key = os.environ.get("DAL_API_KEY", "").strip() or None
    return os.environ.get("DAL_APP_ID") or "neyra", key


def _post(url, payload, headers):
    request = Request(url, data=json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        status = response.code
        # The license protocol has small JSON responses. Bound untrusted input.
        raw = response.read(1024 * 1024 + 1)
        retry_after = response.headers.get("Retry-After")
    try:
        body = json.loads(raw) if len(raw) <= 1024 * 1024 else None
    except (ValueError, UnicodeError):
        body = None
    return status, body, retry_after


class LicenseClient:
    """Process-local grant/activate scheduler; failures do not gate model use."""

    def __init__(self, storage=None):
        self._storage = storage if storage is not None else _Storage()
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._running = set()
        self._waiting = {}
        self._attempts = {}
        self._install_id = None
        self._closed = False

    def model_loaded(self, model, model_version):
        if not isinstance(model, str) or not model or not isinstance(model_version, str):
            return
        who = _identity()
        slot = (who[1] or who[0], model)
        with self._lock:
            if self._closed or slot in self._running or slot in self._waiting:
                return
            self._running.add(slot)
            threading.Thread(target=self._run, args=(slot, who, model, model_version),
                             name="neyra-model-license", daemon=True).start()

    def close(self):
        with self._lock:
            self._closed = True
            for timer in self._waiting.values():
                timer.cancel()
            self._waiting.clear()

    def _run(self, slot, who, model, model_version):
        try:
            outcome, retry_after = self._advance(who, model, model_version)
        except Exception:
            # Avoid logging payloads, credentials, or service response bodies.
            _LOG.warning("Desert Ant model licensing could not complete; retrying later.")
            outcome, retry_after = "network", None
        with self._lock:
            self._running.discard(slot)
            if self._closed:
                return
            if outcome == "settled":
                self._attempts.pop(slot, None)
                return
            if outcome == "network":
                delay = 5 * 60 * 1000
            else:
                attempt = self._attempts.get(slot, 0)
                self._attempts[slot] = attempt + 1
                ceiling = min(_MAX_BACKOFF_MS, 60_000 << min(attempt, 16))
                delay = min(_MAX_BACKOFF_MS, max(random.randint(0, ceiling), retry_after or 0))
            timer = threading.Timer(delay / 1000, self._retry, args=(slot, model, model_version))
            timer.daemon = True
            self._waiting[slot] = timer
            timer.start()

    def _retry(self, slot, model, model_version):
        with self._lock:
            self._waiting.pop(slot, None)
        # Identity and endpoint overrides are resolved again for each retry.
        self.model_loaded(model, model_version)

    def _load(self, namespace, model):
        key = f"ai.desertant.license.{namespace}.{model}"
        try:
            license = json.loads(self._storage.get(key) or "null")
        except (ValueError, TypeError):
            return _empty_license()
        if (not isinstance(license, dict) or type(license.get("activated")) is not bool
                or type(license.get("serverOffset")) is not int
                or any(license.get(field) is not None and not isinstance(license[field], str)
                       for field in ("token", "licenseId", "period"))
                or (license.get("lastFailedGrantAt") is not None
                    and type(license["lastFailedGrantAt"]) is not int)):
            return _empty_license()
        return license

    def _save(self, license, namespace, model):
        self._storage.set(f"ai.desertant.license.{namespace}.{model}", json.dumps(license))

    def _install(self):
        with self._state_lock:
            if self._install_id is None:
                self._install_id = self._storage.get(_DEVICE_ID_KEY) or str(uuid.uuid4())
                self._storage.set(_DEVICE_ID_KEY, self._install_id)
            return self._install_id

    def _advance(self, who, model, model_version):
        namespace = who[1] or who[0]
        license = self._load(namespace, model)
        device_now = _now_ms()
        if license.get("token") is not None:
            verified = _verified_token(license["token"])
            server_now = device_now + license["serverOffset"]
            if verified is not None and server_now // 1000 >= verified[0]["iat"]:
                if server_now < verified[1]:
                    return (("settled", None) if license["activated"]
                            else self._activate(license, who, model))
                if not license["activated"]:
                    outcome = self._activate(license, who, model)
                    if outcome[0] != "settled":
                        return outcome
            _drop_token(license)
            self._save(license, namespace, model)
        failed_at = license.get("lastFailedGrantAt")
        if failed_at is not None and 0 <= device_now - failed_at < _DAY_MS:
            return "settled", None
        return self._grant(license, who, model, model_version)

    def _send(self, path, payload, who):
        headers = {"Authorization": f"Bearer {who[1]}"} if who[1] else {}
        endpoint = os.environ.get("DAL_LICENSE_ENDPOINT") or _ENDPOINT
        try:
            status, body, raw_retry_after = _post(endpoint.rstrip("/") + "/" + path, payload, headers)
        except Exception:
            return "network", None, None
        retry_after = None
        if raw_retry_after is not None and re.fullmatch(r"\s*\+?[0-9]+\s*", raw_retry_after):
            try:
                retry_after = min(_MAX_BACKOFF_MS, int(raw_retry_after) * 1000)
            except ValueError:
                pass
        if status == 0:
            action = "network"
        elif 200 <= status < 300:
            action = "done"
        elif (status in (400, 422) and isinstance(body, dict)
              and isinstance(body.get("error"), str) and body["error"]):
            action = "terminal"
        else:
            action = "backoff"
        return action, body, retry_after

    def _grant(self, license, who, model, model_version):
        namespace = who[1] or who[0]
        payload = {
            "installId": self._install(), "model": model, "modelVersion": model_version,
            "sdk": {"name": "desert-ant-core", "version": "4.0.0"},
            "platform": "server", "app": {"id": who[0]},
        }
        action, body, retry_after = self._send("license", payload, who)
        received = _now_ms()
        if action == "terminal":
            license["lastFailedGrantAt"] = received
            self._save(license, namespace, model)
            return "settled", None
        if action != "done":
            return action, retry_after
        if (not isinstance(body, dict) or not isinstance(body.get("token"), str)
                or (body.get("serverTime") is not None and not isinstance(body["serverTime"], str))):
            return "backoff", retry_after
        server_time = _parse_time(body.get("serverTime"))
        if server_time is not None:
            license["serverOffset"] = server_time - received
        verified = _verified_token(body["token"])
        if verified is None:
            license["lastFailedGrantAt"] = received
            self._save(license, namespace, model)
            return "settled", None
        license.update(token=body["token"], licenseId=verified[0]["lid"],
                       period=verified[0]["period"], activated=False)
        license.pop("lastFailedGrantAt", None)
        self._save(license, namespace, model)
        return self._activate(license, who, model)

    def _activate(self, license, who, model):
        if license.get("token") is None:
            return "settled", None
        action, body, retry_after = self._send("activate", {"license": license["token"]}, who)
        received = _now_ms()
        if action == "done":
            if (not isinstance(body, dict) or body.get("activated") is not True
                    or (body.get("serverTime") is not None and not isinstance(body["serverTime"], str))):
                return "backoff", retry_after
            server_time = _parse_time(body.get("serverTime"))
            if server_time is not None:
                license["serverOffset"] = server_time - received
            license["activated"] = True
        elif action == "terminal":
            _drop_token(license)
            license["lastFailedGrantAt"] = received
        else:
            return action, retry_after
        self._save(license, who[1] or who[0], model)
        return "settled", None


_client = None
_client_lock = threading.Lock()
_event_callback = None


def set_event_callback(callback):
    """Route model-load notices over the meeting subprocess protocol if set."""
    global _event_callback
    with _client_lock:
        _event_callback = callback


def model_loaded(model, model_version):
    """Report a successfully loaded Desert Ant model without blocking inference."""
    global _client
    try:
        with _client_lock:
            callback = _event_callback
            if callback is not None:
                callback(model, model_version)
                return
            if _client is None:
                _client = LicenseClient()
            client = _client
        client.model_loaded(model, model_version)
    except Exception:
        _LOG.warning("Desert Ant model licensing could not start.")


def close():
    """Cancel pending licensing retries; an in-flight request may finish."""
    with _client_lock:
        client = _client
    if client is not None:
        client.close()
