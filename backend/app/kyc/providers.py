"""External KYC providers behind small interfaces, with caching, retries and a circuit breaker.

Real adapters (Protean OPV, a licensed KUA/KYC partner for Aadhaar e-KYC, a DigiLocker
partner, CKYCRR v1.3) implement the same methods. Until credentials exist, deterministic
**simulators** stand in: they follow the documented response formats and steps (OTP for
e-KYC and CKYC download) and read a fictional registry (sim_registry.json).
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

from app.core.errors import ApiError
from app.core.time import utcnow

REGISTRY = Path(__file__).with_name("sim_registry.json")
BACKEND = Path(__file__).resolve().parents[2]


class ProviderUnavailable(ApiError):
    status, code, title = 503, "provider_unavailable", "Verification service unavailable"


class ProviderError(Exception):
    """Transient failure (timeout, 5xx). Retried; counts towards the circuit breaker."""


# ---------------------------------------------------------------- resilience
class CircuitBreaker:
    """Opens after ``threshold`` consecutive failures; half-opens after ``cooldown`` seconds."""

    def __init__(self, threshold: int = 5, cooldown: float = 60.0) -> None:
        self.threshold, self.cooldown = threshold, cooldown
        self.failures = 0
        self.opened_at: float | None = None

    def allow(self) -> bool:
        if self.opened_at is None:
            return True
        if time.monotonic() - self.opened_at >= self.cooldown:
            return True  # half-open: let one call through
        return False

    def record(self, ok: bool) -> None:
        if ok:
            self.failures, self.opened_at = 0, None
        else:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.monotonic()


def call_with_retry(name: str, breaker: CircuitBreaker, fn: Callable[[], Any], retries: int = 2) -> Any:
    if not breaker.allow():
        raise ProviderUnavailable(f"The {name} service is temporarily unavailable. Please use another verification method or try later.",
                                  extra={"provider": name})
    for attempt in range(retries + 1):
        try:
            result = fn()
            breaker.record(True)
            return result
        except ProviderError:
            breaker.record(False)
            if attempt == retries or not breaker.allow():
                raise ProviderUnavailable(f"The {name} service did not respond. Please try again or use another method.",
                                          extra={"provider": name}) from None
            time.sleep(min(0.2 * 2 ** attempt, 1.0) * (0.5 + random.random() / 2))  # backoff with jitter
    raise AssertionError("unreachable")  # pragma: no cover


# ---------------------------------------------------------------- simulated registry
class Registry:
    def __init__(self, path: Path = REGISTRY) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        self.by_pan = {p["pan"]: p for p in data["people"]}
        self.by_aadhaar = {p["aadhaar"]: p for p in data["people"] if p.get("aadhaar")}

    def add(self, person: dict[str, Any]) -> None:  # tests
        self.by_pan[person["pan"]] = person
        if person.get("aadhaar"):
            self.by_aadhaar[person["aadhaar"]] = person

    @staticmethod
    def photo_bytes(person: dict[str, Any]) -> bytes | None:
        p = person.get("photo")
        return (BACKEND / p).read_bytes() if p and (BACKEND / p).exists() else None


@dataclass
class PanResult:
    pan_status: str          # E valid · N not found · X fake · D deleted · ED/EA valid with event · I inoperative
    name_match: bool
    dob_match: bool
    seeding: str             # Y linked · R not linked (inoperative) · NA

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _norm(n: str) -> str:
    return " ".join(n.upper().replace(".", " ").split())


class SimulatedPanProvider:
    """Protean OPV semantics: confirms name/DOB with Y/N, never returns the holder's data."""

    name = "protean-opv-sim"

    def __init__(self, registry: Registry, fail: Callable[[], bool] | None = None) -> None:
        self.registry, self.fail, self.calls = registry, fail, 0

    def verify(self, pan: str, name: str, dob: str) -> PanResult:
        self.calls += 1
        if self.fail and self.fail():
            raise ProviderError("timeout")
        p = self.registry.by_pan.get(pan)
        if p is None:
            return PanResult("N", False, False, "NA")
        return PanResult(p["pan_status"], _norm(p["name"]) == _norm(name), p.get("dob") == dob, p.get("aadhaar_seeded", "NA"))


class SimulatedAadhaarEkyc:
    """OTP-based e-KYC through a licensed KUA partner: initiate → OTP to the Aadhaar-linked
    mobile → verified demographic data + photo. Returns only what the lender needs."""

    name = "aadhaar-ekyc-sim"

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def lookup(self, aadhaar: str) -> dict[str, Any] | None:
        return self.registry.by_aadhaar.get(aadhaar)


class SimulatedDigiLocker:
    """Issued documents (PAN, Aadhaar) pulled with the customer's DigiLocker consent."""

    name = "digilocker-sim"

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def issued_documents(self, pan: str) -> dict[str, Any] | None:
        p = self.registry.by_pan.get(pan)
        if not p or p.get("pan_status") not in ("E", "EA", "ED"):
            return None
        docs = [{"doctype": "PANCR", "issuer": "Income Tax Department", "name": p["name"], "dob": p.get("dob")}]
        if p.get("aadhaar"):
            docs.append({"doctype": "ADHAR", "issuer": "UIDAI", "name": p["name"], "dob": p.get("dob"), "gender": p.get("gender"),
                         "aadhaar_last4": p["aadhaar"][-4:], "address": p.get("address")})
        return {"person": p, "documents": docs}


class SimulatedCkyc:
    """CKYCRR v1.3: search by PAN returns a masked KYC number; download needs an OTP sent to
    the mobile registered in the CKYC record (CERSAI communique CKYC/2025/02)."""

    name = "ckycrr-sim"

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def search(self, pan: str) -> dict[str, Any] | None:
        p = self.registry.by_pan.get(pan)
        if not p or not p.get("ckyc_no"):
            return None
        n = p["ckyc_no"]
        return {"ckyc_masked": "X" * 10 + n[-4:], "registered_mobile": p.get("mobile"), "person": p}


@dataclass
class Providers:
    pan: SimulatedPanProvider
    ekyc: SimulatedAadhaarEkyc
    digilocker: SimulatedDigiLocker
    ckyc: SimulatedCkyc
    breakers: dict[str, CircuitBreaker]
    registry: Registry

    @classmethod
    def simulated(cls) -> "Providers":
        reg = Registry()
        return cls(SimulatedPanProvider(reg), SimulatedAadhaarEkyc(reg), SimulatedDigiLocker(reg), SimulatedCkyc(reg),
                   {k: CircuitBreaker() for k in ("pan", "ekyc", "digilocker", "ckyc")}, reg)


CACHE_TTL = timedelta(days=30)


def cache_expiry():
    return utcnow() + CACHE_TTL
