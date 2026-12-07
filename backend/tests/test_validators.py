from datetime import date

import pytest

from app.intake import validators as V
from tests.conftest import valid_aadhaar


class TestPan:
    def test_normalises_case_and_spaces(self):
        assert V.validate_individual_pan(" abcps 1234k ") == "ABCPS1234K"

    @pytest.mark.parametrize("bad", ["ABCP1234K", "ABCPS12345", "1BCPS1234K", "ABCXS1234K", ""])
    def test_rejects_bad_shape_or_entity(self, bad):
        with pytest.raises(ValueError):
            V.validate_individual_pan(bad)

    def test_company_pan_is_not_individual(self):
        assert V.normalise_pan("ABCCS1234K") == "ABCCS1234K"
        with pytest.raises(ValueError, match="personal PAN"):
            V.validate_individual_pan("ABCCS1234K")

    def test_surname_initial_warning(self):
        assert V.pan_name_warning("ABCPS1234K", "Sharma") is None
        assert V.pan_name_warning("ABCPK1234K", "Sharma", "Rahul") is not None
        assert V.pan_name_warning("ABCPR1234K", "Sharma", "Rahul") is None  # first-name initial also accepted


class TestAadhaar:
    def test_known_valid_checksum(self):
        num = valid_aadhaar()
        assert V.verhoeff_valid(num)
        assert V.normalise_aadhaar(f"{num[:4]} {num[4:8]} {num[8:]}") == num

    def test_single_digit_typo_detected(self):
        num = valid_aadhaar()
        typo = num[:5] + str((int(num[5]) + 1) % 10) + num[6:]
        with pytest.raises(ValueError, match="not valid"):
            V.normalise_aadhaar(typo)

    def test_adjacent_swap_detected(self):
        num = valid_aadhaar("23456789012")
        swapped = num[:3] + num[4] + num[3] + num[5:]
        assert swapped != num
        assert not V.verhoeff_valid(swapped)

    @pytest.mark.parametrize("bad", ["123456789012", "0234567890123", "23456789", "2345678901ab"])
    def test_shape(self, bad):
        with pytest.raises(ValueError):
            V.normalise_aadhaar(bad)


class TestContact:
    @pytest.mark.parametrize("raw", ["9876543210", "+91 98765 43210", "098765-43210"])
    def test_mobile_forms(self, raw):
        assert V.normalise_mobile(raw) == "9876543210"

    @pytest.mark.parametrize("bad", ["5876543210", "987654321", "98765432100"])
    def test_mobile_bad(self, bad):
        with pytest.raises(ValueError):
            V.normalise_mobile(bad)

    def test_pincode(self):
        assert V.normalise_pincode("411 001") == "411001"
        with pytest.raises(ValueError):
            V.normalise_pincode("011001")

    def test_ifsc(self):
        assert V.normalise_ifsc("hdfc0001234") == "HDFC0001234"
        with pytest.raises(ValueError):
            V.normalise_ifsc("HDFC1001234")


class TestGstin:
    def test_check_character_roundtrip(self):
        body = "27ABCPS1234K1Z"
        gstin = body + V.gstin_check_char(body)
        assert V.normalise_gstin(gstin.lower()) == gstin
        assert V.gstin_pan(gstin) == "ABCPS1234K"

    def test_wrong_check_character(self):
        body = "27ABCPS1234K1Z"
        good = V.gstin_check_char(body)
        bad = "0" if good != "0" else "1"
        with pytest.raises(ValueError, match="not valid"):
            V.normalise_gstin(body + bad)

    def test_unknown_state(self):
        body = "45ABCPS1234K1Z"
        with pytest.raises(ValueError, match="state code"):
            V.normalise_gstin(body + V.gstin_check_char(body))


class TestPeople:
    def test_age_boundaries(self):
        assert V.age_on(date(2000, 3, 10), date(2021, 3, 9)) == 20
        assert V.age_on(date(2000, 3, 10), date(2021, 3, 10)) == 21

    def test_leap_day_birthday(self):
        assert V.age_on(date(2004, 2, 29), date(2025, 2, 28)) == 20
        assert V.age_on(date(2004, 2, 29), date(2025, 3, 1)) == 21

    def test_dob_in_future(self):
        with pytest.raises(ValueError):
            V.validate_dob(date(2030, 1, 1), date(2026, 1, 1))

    @pytest.mark.parametrize("name,expected", [("  rahul   kumar ", "rahul kumar"), ("D'Souza", "D'Souza"), ("Anne-Marie", "Anne-Marie")])
    def test_names(self, name, expected):
        assert V.normalise_name(name) == expected

    @pytest.mark.parametrize("bad", ["R4hul", "<script>", "-abc"])
    def test_bad_names(self, bad):
        with pytest.raises(ValueError):
            V.normalise_name(bad)
