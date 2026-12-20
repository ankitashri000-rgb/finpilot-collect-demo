"""Rebuild the two fictional supplier PDFs. Requires ReportLab."""

from pathlib import Path

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

OUT = Path(__file__).resolve().parents[1] / "prototype/assets/payment-demo"
INK = HexColor("#152839")
MUTED = HexColor("#4F6375")
TEAL = HexColor("#116963")
PALE = HexColor("#EDF6F3")
LINE = HexColor("#DCE6E9")
WIDTH, HEIGHT = A4
LEFT, RIGHT = 48, WIDTH - 48


def text(pdf, x, y, value, *, size=10, bold=False, color=INK):
    pdf.setFillColor(color)
    pdf.setFont("Helvetica-Bold" if bold else "Helvetica", size)
    pdf.drawString(x, y, value)


def right(pdf, y, value, *, x=RIGHT, size=10, bold=False, color=INK):
    pdf.setFillColor(color)
    pdf.setFont("Helvetica-Bold" if bold else "Helvetica", size)
    pdf.drawRightString(x, y, value)


def rule(pdf, y):
    pdf.setStrokeColor(LINE)
    pdf.line(LEFT, y, RIGHT, y)


def header(pdf, title, reference, subtitle):
    pdf.setFillColor(TEAL)
    pdf.rect(0, HEIGHT - 8, WIDTH, 8, fill=1, stroke=0)
    text(pdf, LEFT, 781, "NORTHSTAR SYSTEMS", size=18, bold=True, color=TEAL)
    text(pdf, LEFT, 761, "PRIVATE LIMITED", size=9, color=MUTED)
    right(pdf, 781, "SYNTHETIC DEMO DOCUMENT", size=9, bold=True, color=TEAL)
    right(pdf, 762, reference, size=10, color=MUTED)
    rule(pdf, 740)
    text(pdf, LEFT, 700, title, size=26, bold=True)
    text(pdf, LEFT, 679, subtitle, size=10, color=MUTED)


def footer(pdf, page):
    rule(pdf, 62)
    text(
        pdf,
        LEFT,
        43,
        "Fictional parties and values. Prepared for the FinPilot AI showcase.",
        size=8,
        color=MUTED,
    )
    right(pdf, 43, page, size=8, color=MUTED)


def paragraph(pdf, y, lines):
    for line in lines:
        text(pdf, LEFT, y, line)
        y -= 16


def agreement():
    pdf = Canvas(str(OUT / "supplier-agreement.pdf"), pagesize=A4)
    pdf.setTitle("Synthetic Supplier Services Agreement | DEMO-AGR-01")
    header(
        pdf,
        "Supplier Services Agreement",
        "DEMO-AGR-01",
        "Managed infrastructure and warehouse operations support",
    )
    text(pdf, LEFT, 628, "SUPPLIER", size=9, bold=True, color=TEAL)
    text(pdf, LEFT, 608, "Northstar Systems Private Limited", size=12, bold=True)
    text(pdf, LEFT, 588, "Supplier ID: DEMO-SUPPLIER-01")
    text(pdf, LEFT, 568, "14 Meridian Park, Bengaluru, India")
    text(pdf, 310, 628, "CUSTOMER", size=9, bold=True, color=TEAL)
    text(pdf, 310, 608, "Cedarline Distribution Limited", size=12, bold=True)
    text(pdf, 310, 588, "Procurement reference: DEMO-PO-45017")
    text(pdf, 310, 568, "22 Rivergate Estate, Bengaluru, India")
    rule(pdf, 540)
    text(pdf, LEFT, 511, "1. Purpose and scope", size=13, bold=True)
    paragraph(
        pdf,
        485,
        [
            "Northstar will provide managed cloud operations, monitoring and warehouse",
            "service-desk coverage for Cedarline's November service period.",
            "The detailed charges and invoice references appear on the supplier invoice.",
        ],
    )
    text(pdf, LEFT, 407, "2. Invoicing and service evidence", size=13, bold=True)
    paragraph(
        pdf,
        381,
        [
            "Each invoice identifies the supplier, service period and procurement reference.",
            "Cedarline finance may request service evidence when a charge is disputed.",
            "The payment schedule and verification controls appear on page 2.",
        ],
    )
    text(pdf, LEFT, 301, "Service period", size=10, bold=True)
    text(pdf, LEFT, 281, "1–30 November 2026")
    footer(pdf, "Page 1 of 2")
    pdf.showPage()
    header(pdf, "Commercial Terms", "DEMO-AGR-01", "Schedule A · Invoicing and payment")
    text(pdf, LEFT, 625, "3. Payment schedule", size=13, bold=True)
    pdf.setFillColor(PALE)
    pdf.roundRect(LEFT, 542, RIGHT - LEFT, 64, 7, fill=1, stroke=0)
    text(pdf, LEFT + 14, 582, "CONTRACTUAL DUE DATE", size=9, bold=True, color=TEAL)
    text(
        pdf,
        LEFT + 14,
        560,
        "Payment is due 2 calendar days after the invoice date.",
        size=12,
        bold=True,
    )
    paragraph(
        pdf,
        510,
        [
            "Invoice currency is INR. Quote the invoice ID and procurement reference",
            "when arranging a payment or requesting clarification.",
        ],
    )
    text(pdf, LEFT, 440, "4. Payment controls", size=13, bold=True)
    paragraph(
        pdf,
        415,
        [
            "Customer finance reviews invoice evidence before recording approval.",
            "Any change in remittance instructions requires separate verification.",
        ],
    )
    rule(pdf, 342)
    text(pdf, LEFT, 315, "Supplier representative", size=10, bold=True)
    text(pdf, LEFT, 295, "Anika Rao · Commercial Operations")
    text(pdf, 310, 315, "Customer representative", size=10, bold=True)
    text(pdf, 310, 295, "Rohan Mehta · Procurement")
    text(
        pdf,
        LEFT,
        261,
        "Demonstration copy. Execution signatures omitted.",
        size=9,
        color=MUTED,
    )
    footer(pdf, "Page 2 of 2")
    pdf.save()


def invoice():
    pdf = Canvas(str(OUT / "supplier-invoice.pdf"), pagesize=A4)
    pdf.setTitle("Synthetic Supplier Invoice | DEMO-AP-170")
    header(pdf, "Supplier Invoice", "DEMO-AP-170", "Managed services · November 2026")
    text(pdf, LEFT, 638, "BILL FROM", size=9, bold=True, color=TEAL)
    text(pdf, LEFT, 618, "Northstar Systems Private Limited", size=12, bold=True)
    text(pdf, LEFT, 598, "Supplier ID: DEMO-SUPPLIER-01")
    text(pdf, LEFT, 579, "14 Meridian Park, Bengaluru, India")
    text(pdf, 310, 638, "BILL TO", size=9, bold=True, color=TEAL)
    text(pdf, 310, 618, "Cedarline Distribution Limited", size=12, bold=True)
    text(pdf, 310, 598, "Procurement reference: DEMO-PO-45017")
    text(pdf, 310, 579, "22 Rivergate Estate, Bengaluru, India")
    rule(pdf, 552)
    text(pdf, LEFT, 525, "Invoice ID: DEMO-AP-170", bold=True)
    text(pdf, LEFT, 505, "Invoice date: 2026-12-01")
    text(pdf, 310, 525, "Agreement: DEMO-AGR-01")
    text(pdf, 310, 505, "Service period: 1–30 November 2026")
    pdf.setFillColor(TEAL)
    pdf.roundRect(LEFT, 445, RIGHT - LEFT, 31, 5, fill=1, stroke=0)
    text(pdf, LEFT + 10, 456, "DESCRIPTION", bold=True, color=white)
    right(pdf, 456, "AMOUNT (INR)", x=RIGHT - 10, bold=True, color=white)
    for y, label, amount in [
        (423, "Managed cloud operations", "120,000.00"),
        (394, "Warehouse service-desk coverage", "15,000.00"),
        (365, "Monitoring and reporting", "9,067.80"),
    ]:
        text(pdf, LEFT + 10, y, label)
        right(pdf, y, amount, x=RIGHT - 10)
        rule(pdf, y - 12)
    for y, label, amount in [
        (323, "Subtotal", "144,067.80"),
        (302, "Illustrative CGST", "12,966.10"),
        (281, "Illustrative SGST", "12,966.10"),
    ]:
        text(pdf, 310, y, label, color=MUTED)
        right(pdf, y, amount)
    pdf.setFillColor(PALE)
    pdf.roundRect(LEFT, 213, RIGHT - LEFT, 46, 7, fill=1, stroke=0)
    right(pdf, 231, "Invoice total: INR 170,000.00", x=RIGHT - 12, size=14, bold=True)
    text(pdf, LEFT, 184, "Payment terms: See the signed supplier agreement.")
    text(
        pdf,
        LEFT,
        165,
        "No bank or tax registration details are included in this demonstration copy.",
        size=9,
        color=MUTED,
    )
    footer(pdf, "Page 1 of 1")
    pdf.save()


if __name__ == "__main__":
    agreement()
    invoice()
