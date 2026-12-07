from __future__ import annotations

import base64
import secrets
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.intake.validators import verhoeff_check_digit
from app.main import create_app


def _key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def valid_aadhaar(prefix11: str = "23456789012") -> str:
    return prefix11 + verhoeff_check_digit(prefix11)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        env="test",
        database_url=f"sqlite:///{(tmp_path / 'nirnay.db').as_posix()}",
        vault_database_url=f"sqlite:///{(tmp_path / 'vault.db').as_posix()}",
        data_key=_key(), hmac_key=_key(), vault_key=_key(), blob_key=_key(),
        blob_dir=(tmp_path / 'blobs').as_posix(),
        run_background_jobs=False,
        market_seed_per_locality=150,
    )


_OCR = None


def shared_ocr():
    """One RapidOCR engine for the whole test session (model loading is paid once)."""
    global _OCR
    if _OCR is None:
        from app.documents.ocr import RapidOcrEngine
        _OCR = RapidOcrEngine(threads=4, max_side=1600)
    return _OCR


@pytest.fixture
def app(settings):
    from app.container import build
    application = create_app(settings, container=build(settings, ocr=shared_ocr()))
    yield application


class Api:
    """Small helper around TestClient that tracks the ETag version for us."""

    def __init__(self, client: TestClient, user: str, role: str = "borrower") -> None:
        self.c = client
        self.headers = {"X-User-Id": user, "X-User-Role": role}
        self.version: dict[str, int] = {}

    def _remember(self, resp) -> None:
        if resp.status_code < 300 and isinstance(resp.json(), dict) and "version" in resp.json():
            self.version[resp.json()["id"]] = resp.json()["version"]

    def call(self, method: str, url: str, *, app_id: str | None = None, json: Any = None,
             headers: dict[str, str] | None = None, if_match: bool = True):
        h = dict(self.headers)
        if app_id and if_match and app_id in self.version:
            h["If-Match"] = f'"v{self.version[app_id]}"'
        h.update(headers or {})
        resp = self.c.request(method, url, json=json, headers=h)
        if resp.headers.get("content-type", "").startswith("application/json"):
            self._remember(resp)
        return resp

    # convenience wrappers
    def create(self, product="HOME_LOAN", purpose="PURCHASE_BUILDER"):
        r = self.call("POST", "/api/v1/applications", json={"product": product, "purpose": purpose})
        assert r.status_code == 201, r.text
        return r.json()

    def get(self, app_id):
        r = self.call("GET", f"/api/v1/applications/{app_id}")
        assert r.status_code == 200, r.text
        return r.json()

    def patch(self, app_id, section, body):
        return self.call("PATCH", f"/api/v1/applications/{app_id}/sections/{section}", app_id=app_id, json=body)

    def patch_applicant(self, app_id, applicant_id, section, body):
        return self.call("PATCH", f"/api/v1/applications/{app_id}/applicants/{applicant_id}/sections/{section}",
                         app_id=app_id, json=body)

    def consent_all(self, app_id, applicant_id, notice_version="2026-12-v1"):
        for purpose in ("CREDIT_ASSESSMENT", "KYC_VERIFICATION", "BUREAU_PULL"):
            r = self.call("POST", f"/api/v1/applications/{app_id}/consents",
                          json={"applicant_id": applicant_id, "purpose": purpose, "granted": True,
                                "notice_version": notice_version})
            assert r.status_code == 201, r.text

    def submit(self, app_id, key=None):
        return self.call("POST", f"/api/v1/applications/{app_id}/submit", app_id=app_id,
                         json={"declaration_accepted": True},
                         headers={"Idempotency-Key": key or f"submit-{uuid.uuid4()}"})


ADDRESS = {"line1": "Flat 402, Sunrise Towers, MG Road", "city": "Pune", "state": "maharashtra", "pincode": "411001"}
PROPERTY_ADDRESS = {"line1": "Tower B, Unit 1203, Green Meadows", "city": "Pune", "state": "Maharashtra", "pincode": "411045"}


def fill_primary(api: Api, app_id: str, *, pan="ABCPS1234K", income="150000", dob="1990-05-15", aadhaar=True):
    applicant_id = api.get(app_id)["applicants"][0]["id"]
    personal = {
        "first_name": "Rahul", "last_name": "Sharma", "father_or_spouse_name": "Suresh Sharma",
        "date_of_birth": dob, "gender": "MALE", "marital_status": "MARRIED", "dependents": 2,
        "education": "GRADUATE", "pan": pan, "email": "Rahul.Sharma@example.com", "mobile": "+91 98765 43210",
        "current_address": ADDRESS, "permanent_same_as_current": True, "years_at_current_address": 5,
        "residence_type": "RENTED",
    }
    if aadhaar:
        personal["aadhaar"] = valid_aadhaar()
    r = api.patch_applicant(app_id, applicant_id, "personal", personal)
    assert r.status_code == 200, r.text
    r = api.patch_applicant(app_id, applicant_id, "employment", {
        "employment_type": "SALARIED", "employer_name": "Infosys Limited", "organisation_type": "PUBLIC_LIMITED",
        "designation": "Senior Engineer", "months_in_current_job": 48, "total_experience_months": 96,
    })
    assert r.status_code == 200, r.text
    r = api.patch_applicant(app_id, applicant_id, "financials", {
        "gross_monthly_income": str(int(income) + 30000), "net_monthly_income": income,
        "obligations": [{"type": "AUTO_LOAN", "lender": "HDFC Bank", "emi": "12000", "outstanding": "300000", "months_remaining": 30}],
    })
    assert r.status_code == 200, r.text
    return applicant_id


def fill_complete(api: Api, app_id: str, **kw) -> str:
    r = api.patch(app_id, "loan", {"amount": "5000000", "tenure_months": 240, "emi_day": 5})
    assert r.status_code == 200, r.text
    r = api.patch(app_id, "property", {
        "identified": True, "transaction_type": "BUILDER_PURCHASE", "property_type": "APARTMENT",
        "value": "8000000", "stamp_duty_and_registration": "560000", "address": PROPERTY_ADDRESS,
        "project_name": "Green Meadows", "builder_name": "Kolte Patil", "occupancy": "UNDER_CONSTRUCTION",
    })
    assert r.status_code == 200, r.text
    applicant_id = fill_primary(api, app_id, **kw)
    api.consent_all(app_id, applicant_id)
    api.get(app_id)  # refresh version
    return applicant_id


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


@pytest.fixture
def borrower(client) -> Api:
    return Api(client, "user-rahul")


@pytest.fixture
def staff(client) -> Api:
    return Api(client, "uw-priya", "underwriter")
