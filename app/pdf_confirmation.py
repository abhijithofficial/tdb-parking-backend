"""Printable A4 confirmation. The QR image is the only copy of the verify URL."""

import io
from datetime import datetime
from zoneinfo import ZoneInfo

import segno
from reportlab.lib.colors import HexColor, black, white
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.verification import ConfirmationView

NAVY = HexColor("#102c4b")
GOLD = HexColor("#e1b965")
INK = HexColor("#1c2b3a")
MUTED = HexColor("#52657a")


def qr_png(url: str) -> bytes:
    buffer = io.BytesIO()
    segno.make(url, error="m").save(buffer, kind="png", scale=8, border=4)
    return buffer.getvalue()


def render_confirmation_pdf(view: ConfirmationView, generated_at: datetime) -> bytes:
    """Build the PDF in memory. The booking row is not modified here."""
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=28 * mm,
        bottomMargin=18 * mm,
        title="Parking Booking Confirmation",
        author="TDB Parking Booking Service (assessment prototype)",
    )
    styles = _styles()
    qr_buffer = io.BytesIO(qr_png(view.verification_url))
    story = _story(view, generated_at, styles, qr_buffer)
    document.build(
        story,
        onFirstPage=lambda canvas, doc: _decorate(canvas, view.status),
        onLaterPages=lambda canvas, doc: _decorate(canvas, view.status),
    )
    return buffer.getvalue()


def _story(view, generated_at, styles, qr_buffer):
    status_text = (
        "CANCELLED — not valid for entry"
        if view.status == "CANCELLED"
        else "ACTIVE — spaces are held until the window starts"
    )
    details = [
        ["Booking ID", str(view.booking_id)],
        ["Receipt number", view.receipt],
        ["Parking ground", view.ground_code],
        ["Parking date", view.service_date],
        ["Start time", f"{view.start_time} IST"],
        ["Spaces", str(view.spaces)],
        ["Pilgrim name", view.name],
        ["Phone", view.masked_phone],
        ["Booked at", _booked_at(view.created_at)],
        ["Status", view.status],
    ]
    detail_table = Table(details, colWidths=[36 * mm, 78 * mm])
    detail_table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (0, -1), "Times-Bold"),
                ("FONTNAME", (1, 0), (1, -1), "Times-Roman"),
                ("FONTSIZE", (0, 0), (-1, -1), 11),
                ("TEXTCOLOR", (0, 0), (0, -1), MUTED),
                ("TEXTCOLOR", (1, 0), (1, -1), INK),
                ("FONTNAME", (1, 1), (1, 1), "Times-Bold"),
                ("FONTSIZE", (1, 1), (1, 1), 14),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("LINEBELOW", (0, 0), (-1, -2), 0.2, HexColor("#d6e0eb")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    vehicles = [["Vehicle registrations"]]
    vehicles.extend([registration] for registration in view.vehicles)
    vehicle_table = Table(vehicles, colWidths=[170 * mm], repeatRows=1)
    vehicle_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("TEXTCOLOR", (0, 0), (-1, 0), white),
                ("FONTNAME", (0, 0), (-1, 0), "Times-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Times-Roman"),
                ("FONTSIZE", (0, 0), (-1, -1), 11),
                ("TEXTCOLOR", (0, 1), (-1, -1), INK),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("BOX", (0, 0), (-1, -1), 0.6, NAVY),
                ("LINEBELOW", (0, 1), (-1, -2), 0.2, HexColor("#d6e0eb")),
            ]
        )
    )
    instructions = (
        "Show this page at the gate and let the staff scan the QR code. "
        "The scan opens a read-only check of the receipt, ground, date, start time, "
        "spaces, and current status. It does not cancel the booking or change the "
        "spaces held. A later download of this PDF uses the same code. "
        "A cancelled booking is not valid for entry. At or after the start time, "
        "an active booking is reported as expired. "
        "This prototype is not an official government document."
    )
    return [
        Paragraph("Parking Booking Confirmation", styles["title"]),
        Spacer(1, 2 * mm),
        Paragraph(status_text, styles["status"]),
        Spacer(1, 4 * mm),
        KeepTogether(
            [
                Table(
                    [[
                        detail_table,
                        Image(qr_buffer, width=42 * mm, height=42 * mm),
                    ]],
                    colWidths=[120 * mm, 48 * mm],
                ),
            ]
        ),
        Spacer(1, 6 * mm),
        Paragraph("Vehicles", styles["section"]),
        Spacer(1, 2 * mm),
        vehicle_table,
        Spacer(1, 6 * mm),
        Paragraph("Entry check", styles["section"]),
        Spacer(1, 2 * mm),
        Paragraph(instructions, styles["body"]),
        Spacer(1, 4 * mm),
        Paragraph(
            f"Document generated {generated_at.strftime('%Y-%m-%d %H:%M:%S')} IST.",
            styles["fine"],
        ),
    ]


def _booked_at(value: str) -> str:
    moment = datetime.fromisoformat(value)
    kolkata = ZoneInfo("Asia/Kolkata")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=kolkata)
    else:
        moment = moment.astimezone(kolkata)
    return moment.strftime("%Y-%m-%d %H:%M:%S") + " IST"


def _decorate(canvas, status: str) -> None:
    canvas.saveState()
    width, height = A4
    canvas.setFillColor(NAVY)
    canvas.rect(0, height - 16 * mm, width, 16 * mm, fill=1, stroke=0)
    canvas.setFillColor(GOLD)
    canvas.rect(0, height - 18 * mm, width, 2 * mm, fill=1, stroke=0)
    canvas.setFillColor(white)
    canvas.setFont("Times-Bold", 12)
    canvas.drawString(16 * mm, height - 10 * mm, "TDB Parking Booking Service")
    canvas.setFont("Times-Roman", 8)
    canvas.drawRightString(width - 16 * mm, height - 10 * mm, "Assessment prototype")
    if status == "CANCELLED":
        canvas.setFillColor(black)
        canvas.setFont("Times-Bold", 9)
        canvas.drawRightString(width - 16 * mm, height - 24 * mm, "CANCELLED")
    canvas.setFillColor(black)
    canvas.setFont("Times-Roman", 8)
    canvas.drawString(
        16 * mm,
        8 * mm,
        "Assessment prototype. Not an official government document.",
    )
    canvas.restoreState()


def _styles():
    return {
        "title": ParagraphStyle(
            "ConfirmTitle",
            fontName="Times-Bold",
            fontSize=18,
            leading=22,
            textColor=NAVY,
            alignment=TA_LEFT,
            spaceAfter=0,
        ),
        "status": ParagraphStyle(
            "ConfirmStatus",
            fontName="Times-Bold",
            fontSize=12,
            leading=15,
            textColor=black,
            borderPadding=4,
            borderWidth=1,
            borderColor=black,
        ),
        "section": ParagraphStyle(
            "ConfirmSection",
            fontName="Times-Bold",
            fontSize=13,
            leading=16,
            textColor=NAVY,
        ),
        "body": ParagraphStyle(
            "ConfirmBody",
            fontName="Times-Roman",
            fontSize=10,
            leading=14,
            textColor=INK,
        ),
        "fine": ParagraphStyle(
            "ConfirmFine",
            fontName="Times-Roman",
            fontSize=9,
            leading=12,
            textColor=MUTED,
        ),
    }
