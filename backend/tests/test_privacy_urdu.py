"""Urdu words for private things are found; ordinary Urdu stays ordinary."""

# ruff: noqa: RUF001

from __future__ import annotations

import pytest

from app.services.privacy import detect_sensitivity

PRIVATE = [
    "پاسورڈ: hunter2",
    "پاس ورڈ خفیہ رکھیں",
    "نئے پاسورڈز یہ ہیں۔",
    "پاس\u200cورڈ",
    "اے ٹی ایم کا پن کوڈ 4321",
    "پن نمبر کسی کو نہ دیں",
    "آپ کا او ٹی پی یہ ہے",
    "خفیہ کوڈ۔",
    "ٹیکس نمبر درج کریں",
    "دسمبر کی سیلری سلپ",
    "مریض کی میڈیکل رپورٹ",
    "لیبارٹری رپورٹ منسلک ہے",
    "بینک سٹیٹمنٹ بھیج دیں",
    "بينك اسٹيٹمنٹ",  # typed with an Arabic keyboard
    "ڈسچارج سمری",
    "ٹیکس گوشوارے",
    "سی این آئی سی کی کاپی لگائیں",
    "پاس پورٹ دفتر",
    "پاسپورٹس",  # the older words are found with letters attached too
    "شناختی کارڈز",
    "اکاونٹ نمبر",
    "اکاؤنٹ نمبر",
    "میڈیکل رپورٹس",
    "طبی رپورٹیں",
    "لیب رپورٹس",
    "ڈاکٹر کے نسخے",
    "تنخواہ کی سلپ",
    "بلڈ رپورٹ",
    "خون کی رپورٹ آ گئی",
    "your OTP is below",
    "my salary slip",
    "the PIN code of the card",
]

ORDINARY = [
    "یہ بجلی کا بل ہے۔ رقم پانچ سو روپے ہے۔",
    "آج موسم بہت اچھا ہے اور ہم باغ میں گئے۔",
    "میڈیکل کالج میں داخلے شروع ہو گئے ہیں۔",
    "گلی کے کونے پر میڈیکل اسٹور کھلا ہے۔",
    "کھانے کا یہ نسخہ میری دادی کا ہے۔",
    "حکومت نے ٹیکس کے بارے میں اعلان کیا۔",
    "بینک آج بند ہے، کل آنا۔",
    "گمشدہ سامان کی ریکوری کی خبر آئی۔",
    "یہ خبر آئی بین الاقوامی اخبارات میں بھی۔",
    "اس نے خفیہ طور پر تحفہ خریدا۔",
    "کپڑے میں پن لگا دو۔",
    "اس کی تنخواہ اس سال بڑھ گئی۔",
    "سوشل میڈیا پر سیکیورٹی کے مشورے دیے گئے۔",
    "رپورٹ کل تک تیار ہو جائے گی۔",
    "دروازے کی چابی میز پر ہے۔",
    "لڑکے نے پاس ہونے پر مٹھائی بانٹی۔",
    "وہ سلپ پر نام لکھ کر دے گیا۔",
    "خبر کی رپورٹ شام کو نشر ہوئی۔",
    "اس نے کل نیا بینک اکاؤنٹ کھولا۔",
    "اسٹیشن کے پاس کی دکان بند ہے۔",
    "خون کا رشتہ سب سے مضبوط ہے۔",
    "the spinning top and a hot pot",
]


@pytest.mark.parametrize("text", PRIVATE)
def test_a_private_thing_in_urdu_is_found(text: str) -> None:
    assert detect_sensitivity("", "", text, False)


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_text_stays_ordinary(text: str) -> None:
    assert not detect_sensitivity("", "", text, False)


@pytest.mark.parametrize("name", ["پاسورڈ.txt", "بینک_اسٹیٹمنٹ دسمبر.pdf", "میڈیکل-رپورٹ.docx"])
def test_the_same_words_in_a_name(name: str) -> None:
    assert detect_sensitivity(f"D:/files/{name}", name, "", False)
    assert detect_sensitivity(f"D:/{name.rsplit('.', 1)[0]}/scan.txt", "scan.txt", "", False)
