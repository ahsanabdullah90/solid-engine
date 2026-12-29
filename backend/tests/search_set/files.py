"""The made-up files, oldest first. The keys are paths under a made-up folder."""

from __future__ import annotations


def _long(tail: str) -> str:
    """Text whose last sentence starts after the first 4,000 characters."""
    return "General conditions apply to every clause in this agreement. " * 90 + tail


FILES: dict[str, str] = {
    # The oldest file: the right answer for a question that many newer files also half match.
    "Home/plumber receipt.txt": "Receipt from Northfield Plumbing: boiler valve replaced, 180.",
    "Car/insurance policy.txt": "Motor insurance policy for the hatchback. Cover ends 14 March.",
    "Car/service log.txt": "Oil change and brake pads at 62,000 kilometres.",
    "Home/tenancy agreement.txt": _long("The tenant may keep one cat with written consent."),
    "Home/power bill.txt": "Power supply charges for April: 412 units, total 9,850.",
    "Home/water bill.txt": "Water and sewerage account statement, total 1,120.",
    "Work/offer letter.txt": "We are pleased to offer the position of analyst from 1 June.",
    "Work/payslip May.txt": "Payslip for May. Basic pay, allowances and tax deducted at source.",
    "Identity/card scan.txt": "National identity card number 12345-1234567-1, issued in Lahore.",
    "Identity/passport.txt": "Passport AB1234567, date of expiry 9 September 2031.",
    "Health/blood test.txt": "Laboratory report: haemoglobin 13.9, cholesterol 182.",
    "Health/vaccines.txt": "Vaccination record: tetanus booster given in October.",
    "Travel/flight.txt": "Booking reference QX7PLM, flight to Istanbul, seat 14C.",
    "Travel/hotel.txt": "Hotel reservation for four nights near the old town, breakfast included.",
    "School/fees.txt": "Tuition fee challan for the autumn term, payable at the bank.",
    "School/result card.txt": "Result card: mathematics A, physics B, English A.",
    "Family/شناختی.txt": "یہ میرا شناختی کارڈ ہے تاریخ پیدائش درج ہے",
    "Family/گھر.txt": "گھر کا کرایہ نامہ اور ماہانہ کرایہ کی رسید",
    "Garden/seed order.txt": "Order of tomato, okra and coriander seeds for the spring beds.",
    "Money/loan schedule.txt": "Repayment schedule: 36 instalments, mark-up rate fixed yearly.",
}

# Newer files that share a word with the plumber question, enough to push it out of the
# candidates that are scored.
FILLERS: dict[str, str] = {
    f"Receipts/shop {n:03}.txt": f"Receipt {n} from the corner shop: milk, bread and eggs."
    for n in range(1, 131)
}
