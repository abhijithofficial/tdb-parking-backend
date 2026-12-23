"""Receipt numbers for a ground and an Indian financial year.

The year follows the server clock in Asia/Kolkata. It does not follow the
parking window date. April through March is one year: 31 March 2027 is
2026-27, and 1 April 2027 is 2027-28.
"""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

KOLKATA = ZoneInfo("Asia/Kolkata")


def financial_year(moment: datetime) -> str:
    """Return ``YYYY-YY`` for the Indian financial year containing ``moment``.

    A naive value is an Asia/Kolkata wall time. An aware value is converted
    to Asia/Kolkata before the month is read.
    """
    local = _in_kolkata(moment)
    start_year = local.year if local.month >= 4 else local.year - 1
    end_two_digits = (start_year + 1) % 100
    return f"{start_year}-{end_two_digits:02d}"


def format_receipt(ground_code: str, year: str, number: int) -> str:
    """Format ``GROUND/YYYY-YY/NNNNNN``. Numbers start at 000001."""
    if "/" in ground_code or ground_code != ground_code.strip().upper() or not ground_code:
        raise ValueError("ground code must already be canonical")
    if number < 1:
        raise ValueError("receipt numbers start at 1")
    return f"{ground_code}/{year}/{number:06d}"


def canonical_json(payload: object) -> str:
    """Serialize a stored response so retries compare equal."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _in_kolkata(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=KOLKATA)
    return moment.astimezone(KOLKATA)
