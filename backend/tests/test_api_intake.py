from tests.conftest import Api, fill_complete, fill_primary


def test_create_draft(borrower: Api):
    app = borrower.create()
    assert app["status"] == "DRAFT"
    assert app["case_no"].startswith("NIR-") and app["case_no"].endswith("000001")
    assert app["version"] == 1
    assert len(app["applicants"]) == 1 and app["applicants"][0]["role"] == "PRIMARY"
    assert app["allowed_actions"] == ["edit", "submit", "withdraw"]
    second = borrower.create()
    assert second["case_no"].endswith("000002")


def test_purpose_must_match_product(borrower: Api):
    r = borrower.call("POST", "/api/v1/applications", json={"product": "LAP", "purpose": "PURCHASE_BUILDER"})
    assert r.status_code == 422
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["errors"][0]["field"] == "purpose"


def test_staff_cannot_create(staff: Api):
    r = staff.call("POST", "/api/v1/applications", json={"product": "HOME_LOAN", "purpose": "TOP_UP"})
    assert r.status_code == 403


def test_auth_required(client):
    assert client.get("/api/v1/applications").status_code == 401


def test_autosave_requires_and_checks_version(borrower: Api):
    app = borrower.create()
    r = borrower.call("PATCH", f"/api/v1/applications/{app['id']}/sections/loan", app_id=app["id"],
                      json={"amount": "2500000"}, if_match=False)
    assert r.status_code == 428
    r = borrower.patch(app["id"], "loan", {"amount": "2500000"})
    assert r.status_code == 200 and r.json()["version"] == 2 and r.headers["ETag"] == '"v2"'
    assert r.json()["loan"]["amount"] == "2500000"
    # a stale writer (still on v1) is rejected instead of silently overwriting
    stale = borrower.call("PATCH", f"/api/v1/applications/{app['id']}/sections/loan", app_id=app["id"],
                          json={"amount": "999999"}, headers={"If-Match": '"v1"'})
    assert stale.status_code == 409 and stale.json()["code"] == "version_conflict"
    assert stale.json()["current_version"] == 2


def test_patch_is_partial_and_null_clears(borrower: Api):
    app = borrower.create()
    borrower.patch(app["id"], "loan", {"amount": "2500000", "tenure_months": 240})
    r = borrower.patch(app["id"], "loan", {"tenure_months": 180})
    assert r.json()["loan"] == {**r.json()["loan"], "amount": "2500000", "tenure_months": 180}
    r = borrower.patch(app["id"], "loan", {"tenure_months": None})
    assert r.json()["loan"]["tenure_months"] is None


def test_money_keeps_paise_exactly(borrower: Api):
    app = borrower.create()
    r = borrower.patch(app["id"], "loan", {"amount": "2500000.75"})
    assert r.json()["loan"]["amount"] == "2500000.75"
    r = borrower.patch(app["id"], "loan", {"amount": "10.123"})
    assert r.status_code == 422


def test_unknown_fields_rejected(borrower: Api):
    app = borrower.create()
    r = borrower.patch(app["id"], "loan", {"amount": "100000", "interest": "1%"})
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "interest"


def test_field_errors_point_to_inputs(borrower: Api):
    app = borrower.create()
    aid = app["applicants"][0]["id"]
    r = borrower.patch_applicant(app["id"], aid, "personal", {"pan": "ABCCS1234K", "mobile": "12345"})
    assert r.status_code == 422
    fields = {e["field"] for e in r.json()["errors"]}
    assert fields == {"pan", "mobile"}


def test_switching_product_resets_purpose(borrower: Api):
    app = borrower.create()
    r = borrower.patch(app["id"], "loan", {"product": "LAP"})
    assert r.json()["product"] == "LAP" and r.json()["purpose"] == "BUSINESS_EXPANSION"


def test_co_applicants_limit_and_removal(borrower: Api):
    app = borrower.create()
    for rel in ("SPOUSE", "PARENT", "SIBLING"):
        r = borrower.call("POST", f"/api/v1/applications/{app['id']}/applicants", app_id=app["id"],
                          json={"relationship_to_primary": rel})
        assert r.status_code == 201, r.text
    r = borrower.call("POST", f"/api/v1/applications/{app['id']}/applicants", app_id=app["id"],
                      json={"relationship_to_primary": "CHILD"})
    assert r.status_code == 409
    co = borrower.get(app["id"])["applicants"][1]
    r = borrower.call("DELETE", f"/api/v1/applications/{app['id']}/applicants/{co['id']}", app_id=app["id"])
    assert r.status_code == 200 and len(r.json()["applicants"]) == 3
    primary = r.json()["applicants"][0]
    r = borrower.call("DELETE", f"/api/v1/applications/{app['id']}/applicants/{primary['id']}", app_id=app["id"])
    assert r.status_code == 409


def test_same_pan_twice_in_one_case_rejected(borrower: Api):
    app = borrower.create()
    fill_primary(borrower, app["id"])
    r = borrower.call("POST", f"/api/v1/applications/{app['id']}/applicants", app_id=app["id"],
                      json={"relationship_to_primary": "SPOUSE"})
    co_id = r.json()["applicants"][1]["id"]
    r = borrower.patch_applicant(app["id"], co_id, "personal", {"pan": "ABCPS1234K"})
    assert r.status_code == 409


def test_primary_must_earn(borrower: Api):
    app = borrower.create()
    aid = app["applicants"][0]["id"]
    r = borrower.patch_applicant(app["id"], aid, "employment", {"employment_type": "NOT_EARNING"})
    assert r.status_code == 422


def test_cross_field_validation(borrower: Api):
    app = borrower.create()
    aid = app["applicants"][0]["id"]
    r = borrower.patch_applicant(app["id"], aid, "financials", {"gross_monthly_income": "50000", "net_monthly_income": "60000"})
    assert r.status_code == 422
    r = borrower.patch_applicant(app["id"], aid, "employment", {"months_in_current_job": 60, "total_experience_months": 12})
    assert r.status_code == 422


def test_submit_lists_everything_missing(borrower: Api):
    app = borrower.create()
    r = borrower.submit(app["id"])
    assert r.status_code == 422
    fields = {e["field"] for e in r.json()["errors"]}
    assert {"loan/amount", "loan/tenure_months", "applicants/0/personal/pan",
            "applicants/0/consents/CREDIT_ASSESSMENT"} <= fields


def test_submit_happy_path(borrower: Api, staff: Api):
    app = borrower.create()
    fill_complete(borrower, app["id"])
    r = borrower.submit(app["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "SUBMITTED" and body["submitted_at"]
    assert body["precheck"]["outcome"] == "LIKELY_ELIGIBLE"
    codes = {i["code"] for i in body["checklist"]}
    assert {"PAN_CARD", "SALARY_SLIPS_3M", "FORM_16_2Y", "ALLOTMENT_LETTER", "LOAN_STATEMENTS_12M"} <= codes
    assert body["allowed_actions"] == ["withdraw"]
    # no further edits
    r = borrower.patch(app["id"], "loan", {"amount": "100000"})
    assert r.status_code == 409
    # staff sees it in the queue and can hand it off
    q = staff.call("GET", "/api/v1/applications?status=SUBMITTED").json()
    assert [i["case_no"] for i in q["items"]] == [app["case_no"]]
    staff.get(app["id"])
    r = staff.call("POST", f"/api/v1/applications/{app['id']}/handoff", app_id=app["id"], json={"note": "to KYC"})
    assert r.status_code == 200 and r.json()["status"] == "IN_PROCESSING"
    hist = staff.call("GET", f"/api/v1/applications/{app['id']}/history").json()
    assert [h["to_status"] for h in hist] == ["DRAFT", "SUBMITTED", "IN_PROCESSING"]
    assert staff.call("GET", "/api/v1/queue/counts").json() == {
        "DRAFT": 0, "SUBMITTED": 0, "IN_PROCESSING": 1, "WITHDRAWN": 0, "EXPIRED": 0, "ON_HOLD": 0, "APPROVED": 0, "DECLINED": 0, "SANCTIONED": 0}


def test_borrower_cannot_handoff_or_see_others(borrower: Api, client):
    app = borrower.create()
    fill_complete(borrower, app["id"])
    borrower.submit(app["id"])
    r = borrower.call("POST", f"/api/v1/applications/{app['id']}/handoff", app_id=app["id"], json={})
    assert r.status_code == 403
    other = Api(client, "someone-else")
    assert other.call("GET", f"/api/v1/applications/{app['id']}").status_code == 404
    assert other.call("GET", "/api/v1/applications").json()["items"] == []


def test_age_rule_on_submit(borrower: Api):
    app = borrower.create()
    fill_complete(borrower, app["id"], dob="2010-01-01")
    r = borrower.submit(app["id"])
    assert r.status_code == 422
    assert any(e["field"] == "applicants/0/personal/date_of_birth" for e in r.json()["errors"])


def test_duplicate_active_application_blocked_until_withdrawn(borrower: Api):
    first = borrower.create()
    fill_complete(borrower, first["id"])
    assert borrower.submit(first["id"]).status_code == 200
    second = borrower.create()
    fill_complete(borrower, second["id"])
    r = borrower.submit(second["id"])
    assert r.status_code == 409 and r.json()["code"] == "duplicate_application"
    assert r.json()["existing_case_no"] == first["case_no"]
    borrower.get(first["id"])
    r = borrower.call("POST", f"/api/v1/applications/{first['id']}/withdraw", app_id=first["id"],
                      json={"reason": "Applying with a different co-applicant"})
    assert r.status_code == 200 and r.json()["status"] == "WITHDRAWN" and r.json()["closed_at"]
    borrower.get(second["id"])
    assert borrower.submit(second["id"]).status_code == 200


def test_consent_notice_version_and_withdrawal(borrower: Api):
    app = borrower.create()
    aid = app["applicants"][0]["id"]
    r = borrower.call("POST", f"/api/v1/applications/{app['id']}/consents",
                      json={"applicant_id": aid, "purpose": "BUREAU_PULL", "granted": True, "notice_version": "old"})
    assert r.status_code == 409 and r.json()["current_notice_version"] == "2026-12-v1"
    borrower.consent_all(app["id"], aid)
    r = borrower.call("POST", f"/api/v1/applications/{app['id']}/consents",
                      json={"applicant_id": aid, "purpose": "BUREAU_PULL", "granted": False, "notice_version": "2026-12-v1"})
    consents = r.json()["applicants"][0]["consents"]
    assert consents["BUREAU_PULL"]["granted"] is False and consents["CREDIT_ASSESSMENT"]["granted"] is True
    assert consents["MARKETING"] is None


def test_precheck_endpoint(borrower: Api):
    app = borrower.create()
    assert borrower.call("GET", f"/api/v1/applications/{app['id']}/precheck").status_code == 422
    fill_complete(borrower, app["id"])
    r = borrower.call("GET", f"/api/v1/applications/{app['id']}/precheck")
    assert r.status_code == 200
    assert r.json()["outcome"] == "LIKELY_ELIGIBLE" and r.json()["indicative_emi_paise"] > 0


def test_lap_requires_owned_property(borrower: Api):
    app = borrower.create("LAP", "BUSINESS_EXPANSION")
    fill_complete(borrower, app["id"])  # uses BUILDER_PURCHASE, which is wrong for LAP
    r = borrower.submit(app["id"])
    assert r.status_code == 422
    assert any(e["field"] == "property/transaction_type" for e in r.json()["errors"])


def test_form_config(client):
    r = client.get("/api/v1/meta/form-config")
    assert r.status_code == 200
    cfg = r.json()
    assert {p["value"] for p in cfg["products"]} == {"HOME_LOAN", "LAP"}
    assert any(p["required"] for p in cfg["consents"]["purposes"])
    assert client.get("/api/v1/meta/form-config", headers={"If-None-Match": r.headers["ETag"]}).status_code == 304
