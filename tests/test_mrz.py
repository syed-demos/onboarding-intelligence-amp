"""Passport machine-readable zones have valid check digits, and the reader notices when they do not."""

from app.ocr import parse_lines
from data.documents import check_digit, format_id_number, id_number, luhn_digit, mrz_td3


def test_mrz_check_digits_round_trip():
    line1, line2 = mrz_td3("HASSAN", "OMAR", "300000001", "DML", "880315", "M", "300601")
    assert len(line1) == 44
    assert len(line2) == 44
    assert line2[9] == check_digit(line2[0:9])
    assert line2[19] == check_digit(line2[13:19])
    assert line2[27] == check_digit(line2[21:27])
    assert line2[43] == check_digit(line2[0:10] + line2[13:20] + line2[21:43])


def ocr(*texts):
    return [{"text": text, "score": 0.99} for text in texts]


def test_reader_marks_mrz_valid_and_invalid():
    line1, line2 = mrz_td3("HASSAN", "OMAR", "300000001", "DML", "880315", "M", "300601")
    assert parse_lines(ocr(line1, line2))["mrz"] == "valid"
    broken = line2[:9] + str((int(line2[9]) + 1) % 10) + line2[10:]
    assert parse_lines(ocr(line1, broken))["mrz"] == "invalid"
    assert parse_lines(ocr("FULL NAME: OMAR HASSAN"))["mrz"] == "missing"


def test_id_number_has_a_luhn_check_digit():
    digits = id_number(1992, 3000002)
    assert len(digits) == 15 and digits.startswith("9991992")
    assert digits[-1] == luhn_digit(digits[:-1])
    assert format_id_number(digits).count("-") == 3
