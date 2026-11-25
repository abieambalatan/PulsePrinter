from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import re

from django.db.models import BigIntegerField, Count, F, Q, Sum
from django.db.models.functions import Cast

from ..models import PRICED_PAPER_CHOICES, PaperPrice, PrintJob


CURRENCY = 'PHP'
MAX_PRICE_CENTS = 99_999_999
PRINT_COST_CENTS = Cast('price_per_page_cents', BigIntegerField()) * F('pages')
PAPER_LABELS = dict(PRICED_PAPER_CHOICES)

# Win32_PrintJob dimensions are in tenths of a millimeter.
PAPER_DIMENSIONS = {
    (2159, 2794): 'Short',
    (2100, 2970): 'A4',
    (2159, 3302): 'Folio',
    (2159, 3556): 'Legal',
}
WINDOWS_PAPER_CODES = {
    1: 'Short', 2: 'Short', 54: 'Short', 75: 'Short',
    9: 'A4', 10: 'A4', 55: 'A4', 77: 'A4',
    5: 'Legal', 14: 'Folio', 41: 'Folio',
}
PAPER_NAMES = {
    'a4': 'A4', 'isoa4': 'A4', 'a4small': 'A4', 'a4rotated': 'A4', 'a4transverse': 'A4',
    'short': 'Short', 'shortletter': 'Short', 'letter': 'Short', 'lettersmall': 'Short',
    'letterrotated': 'Short', 'lettertransverse': 'Short', 'usletter': 'Short', 'northamericaletter': 'Short',
    'folio': 'Folio', 'longfolio': 'Folio', 'othermetricfolio': 'Folio',
    'fanfoldlglgerman': 'Folio', 'northamericagermanlegalfanfold': 'Folio',
    'legal': 'Legal', 'uslegal': 'Legal', 'northamericalegal': 'Legal',
    'long': 'Long', 'longlegal': 'Long',  # Older agents used Long for both sizes.
}
DIMENSION_NAME = re.compile(
    r'(?<![\w.])(\d{1,4}(?:\.\d{1,3})?)\s*[x×]\s*(\d{1,4}(?:\.\d{1,3})?)\s*(mm|in(?:ches)?|")?$'
)


def _size_from_edges(width, length):
    short_edge, long_edge = sorted((width, length))
    for (expected_short, expected_long), size in PAPER_DIMENSIONS.items():
        if abs(short_edge - expected_short) <= 10 and abs(long_edge - expected_long) <= 10:
            return size
    return 'Unknown'


def _size_from_name(value):
    name = str(value).strip().lower()
    if name.isascii() and name.isdecimal() and len(name) <= 5:
        return WINDOWS_PAPER_CODES.get(int(name), 'Unknown')
    dimension_label = re.sub(r'\b8(?:\s+1/2|½)', '8.5', name).rstrip(' )')
    dimensions = DIMENSION_NAME.search(dimension_label)
    if dimensions:
        width, length, unit = dimensions.groups()
        # Bare dimensions from driver form names can be in inches or millimeters.
        if unit == 'mm':
            scales = (10,)
        elif unit:
            scales = (254,)
        else:
            scales = (10, 254)
        for scale in scales:
            size = _size_from_edges(Decimal(width) * scale, Decimal(length) * scale)
            if size != 'Unknown':
                return size
        return 'Unknown'
    key = re.sub(r'[^a-z0-9]', '', name).removeprefix('dmpaper')
    return PAPER_NAMES.get(key, 'Unknown')


def identify_paper_size(reported_size, queued_paper=None):
    """Classify the job's media using the queue dimensions and Windows form names."""
    if not isinstance(queued_paper, dict):
        return _size_from_name(reported_size)

    width = queued_paper.get('width_tenths_mm')
    length = queued_paper.get('length_tenths_mm')
    if type(width) is int and type(length) is int and width > 0 and length > 0:
        return _size_from_edges(width, length)

    reported = _size_from_name(reported_size)
    if reported not in PrintJob.UNCONFIRMED_PAPER_SIZES:
        return reported
    queued = _size_from_name(queued_paper.get('name'))
    return reported if queued == 'Unknown' else queued


def parse_price_cents(value):
    if value is None or value == '':
        return None
    try:
        price = Decimal(str(value))
        if not price.is_finite() or not 0 <= price <= Decimal(MAX_PRICE_CENTS).scaleb(-2):
            raise ValueError
        if price != price.quantize(Decimal('0.01')):
            raise ValueError
    except InvalidOperation as exc:
        raise ValueError from exc
    return int(price * 100)


def format_price(cents):
    if cents is None:
        return None
    whole, fraction = divmod(int(cents), 100)
    return f'{whole}.{fraction:02d}'


def lock_paper_price(paper_size):
    if paper_size not in PAPER_LABELS:
        return None
    price, _ = PaperPrice.objects.select_for_update().get_or_create(paper_size=paper_size)
    return price.price_cents


def period_costs(completed_jobs, as_of):
    today = as_of.date()
    start_dates = {
        'daily': today,
        'weekly': today - timedelta(days=today.weekday()),
        'monthly': today.replace(day=1),
        'yearly': today.replace(month=1, day=1),
    }
    starts = {
        period: datetime.combine(day, time.min, tzinfo=as_of.tzinfo)
        for period, day in start_dates.items()
    }
    aggregates = {}
    for period, start in starts.items():
        since_start = Q(created_at__gte=start)
        aggregates[f'{period}_cents'] = Sum(PRINT_COST_CENTS, filter=since_start, default=0)
        aggregates[f'{period}_unpriced'] = Count('pk', filter=since_start & Q(price_per_page_cents__isnull=True))
    totals = completed_jobs.filter(created_at__gte=min(starts.values()), created_at__lte=as_of).aggregate(**aggregates)
    return {
        'currency': CURRENCY,
        'periods': {
            period: {
                'start_date': day.isoformat(),
                'amount': format_price(totals[f'{period}_cents']),
                'unpriced_jobs': totals[f'{period}_unpriced'],
            }
            for period, day in start_dates.items()
        },
    }
