from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from .models import PaperUsage, PrintJob, Printer
from .services.pricing import identify_paper_size, period_costs


@override_settings(PRINTPULSE_AGENT_TOKEN='test-agent-token')
class PrintPricingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_user(username='pricing-admin', is_staff=True)
        cls.printer = Printer.objects.create(name='Test printer')

    def setUp(self):
        self.client.force_login(self.admin)

    def set_prices(self, **prices):
        return self.client.post('/api/paper-prices/', {'prices': prices}, content_type='application/json')

    def ingest(self, event_id, **metadata):
        return self.client.post(
            '/api/print-jobs/ingest/',
            {
                'printer_name': self.printer.name,
                'user_name': 'Print operator',
                'source_machine': 'Test computer',
                'source_event_id': event_id,
                'pages': 3,
                **metadata,
            },
            content_type='application/json',
            headers={'Authorization': 'Bearer test-agent-token'},
        )

    def test_identifies_short_and_a4_from_dimensions_or_windows_names(self):
        self.assertEqual(identify_paper_size('DMPAPER_LETTER'), 'Short')
        self.assertEqual(identify_paper_size(9), 'A4')
        self.assertEqual(identify_paper_size('8.5 x 11'), 'Short')
        self.assertEqual(identify_paper_size('A4 (210 × 297 mm)'), 'A4')
        self.assertEqual(identify_paper_size('Unknown', {'name': 'ISO A4'}), 'A4')
        self.assertEqual(identify_paper_size(None, {'width_tenths_mm': 2794, 'length_tenths_mm': 2159}), 'Short')
        self.assertEqual(identify_paper_size('Letter', {'width_tenths_mm': 2100, 'length_tenths_mm': 2970}), 'A4')
        self.assertEqual(identify_paper_size('Letter', {'width_tenths_mm': 1000, 'length_tenths_mm': 1500}), 'Unknown')
        self.assertEqual(identify_paper_size('Long'), 'Long')

    def test_prices_old_jobs_and_keeps_saved_rates_across_updates_and_retries(self):
        self.assertEqual(self.ingest('1', paper_size='Letter').json(), {'status': 'recorded'})
        self.assertEqual(self.set_prices(Short='0.10', A4='1.25').status_code, 200)
        self.assertEqual(self.ingest('2', queued_paper={'width_tenths_mm': 2100, 'length_tenths_mm': 2970}).json(), {'status': 'recorded'})
        self.assertEqual(self.set_prices(Short='0.20').status_code, 200)
        self.assertEqual(self.ingest('1', paper_size='Letter').json(), {'status': 'duplicate'})
        self.assertEqual(self.ingest('3', paper_size='Short').json(), {'status': 'recorded'})
        self.assertEqual(self.ingest('4', paper_size='Short', pages=1.5).status_code, 400)

        jobs = self.client.get('/api/print-jobs/').json()['results']
        amounts = {row['print_cost'] for row in jobs}
        self.assertEqual(amounts, {'0.30', '0.60', '3.75'})
        self.assertEqual(len(jobs), 3)
        self.printer.refresh_from_db()
        self.assertEqual(self.printer.total_pages, 9)

    def test_rate_settings_require_admin_and_validate_the_entire_update(self):
        anonymous = Client()
        self.assertEqual(anonymous.get('/api/paper-prices/').status_code, 401)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        self.assertEqual(csrf_client.post('/api/paper-prices/', {'prices': {'A4': '1.00'}}, content_type='application/json').status_code, 403)

        for invalid_price in ('-1', '1.001', 'NaN', '1000000', True):
            with self.subTest(price=invalid_price):
                self.assertEqual(self.set_prices(A4='1.25', Short=invalid_price).status_code, 400)
        self.assertEqual(self.set_prices(Long='1.25').status_code, 400)
        self.assertTrue(all(row['price_per_page'] is None for row in self.client.get('/api/paper-prices/').json()['results']))
        self.assertEqual(self.set_prices(A4='0').status_code, 200)

    def test_confirming_unknown_paper_prices_the_job_once(self):
        self.set_prices(Short='1.50')
        self.assertEqual(self.ingest('1').json(), {'status': 'recorded'})
        job = PrintJob.objects.get(source_event_id='1')
        self.assertEqual(job.paper_size, 'Unknown')
        self.assertIsNone(job.cost_cents)
        url = f'/api/print-jobs/{job.pk}/paper-size/'
        for _ in range(2):
            response = self.client.post(url, {'paper_size': 'Short'}, content_type='application/json')
            self.assertEqual(response.json()['job']['print_cost'], '4.50')
        self.assertEqual(PaperUsage.objects.get(paper_size='Short').sheets, 3)
        self.assertEqual(self.client.post(url, {'paper_size': 'A4'}, content_type='application/json').status_code, 409)

    def test_prices_long_separately_from_legal_and_confirms_legacy_jobs(self):
        self.assertEqual(identify_paper_size('DMPAPER_FOLIO'), 'Folio')
        self.assertEqual(identify_paper_size('8 1/2 x 13 in'), 'Folio')
        self.assertEqual(identify_paper_size('Long', {'name': 'Folio'}), 'Folio')
        self.assertEqual(identify_paper_size(5), 'Legal')

        printed_at = timezone.localtime()
        jobs = [
            ('folio', 'Legal', {'width_tenths_mm': 2159, 'length_tenths_mm': 3302}),
            ('legal', 'Long', {'width_tenths_mm': 3556, 'length_tenths_mm': 2159}),
            ('legacy', 'Long', None),
        ]
        for event_id, reported_size, queued_paper in jobs:
            self.assertEqual(self.ingest(
                event_id, paper_size=reported_size, queued_paper=queued_paper, created_at=printed_at.isoformat(),
            ).json(), {'status': 'recorded'})

        response = self.set_prices(Folio='2.50')
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            {'paper_size': 'Folio', 'label': 'Long / Folio (8.5 × 13 in)', 'price_per_page': '2.50'},
            response.json()['results'],
        )
        self.assertEqual(PrintJob.objects.get(source_event_id='folio').cost_cents, 750)
        self.assertIsNone(PrintJob.objects.get(source_event_id='legal', paper_size='Legal').cost_cents)

        legacy = PrintJob.objects.get(source_event_id='legacy', paper_size='Long')
        self.assertIsNone(legacy.cost_cents)
        url = f'/api/print-jobs/{legacy.pk}/paper-size/'
        for _ in range(2):
            response = self.client.post(url, {'paper_size': 'Folio'}, content_type='application/json')
            self.assertEqual(response.json()['job']['print_cost'], '7.50')
        usage = dict(PaperUsage.objects.values_list('paper_size', 'sheets'))
        self.assertEqual(usage, {'Long': 0, 'Folio': 6, 'Legal': 3})

        completed = PrintJob.objects.filter(status=PrintJob.COMPLETED)
        for period in period_costs(completed, printed_at)['periods'].values():
            self.assertEqual(period['amount'], '15.00')
            self.assertEqual(period['unpriced_jobs'], 1)

    def test_dashboard_and_reports_use_manila_calendar_periods(self):
        manila = ZoneInfo('Asia/Manila')
        report_at = datetime(2026, 11, 25, 12, tzinfo=manila)
        rows = [
            (datetime(2026, 11, 25, 0, 1, tzinfo=manila), 10, PrintJob.COMPLETED),
            (datetime(2026, 11, 24, 23, 59, tzinfo=manila), 25, PrintJob.COMPLETED),
            (datetime(2026, 11, 1, tzinfo=manila), 40, PrintJob.COMPLETED),
            (datetime(2026, 1, 1, tzinfo=manila), 100, PrintJob.COMPLETED),
            (datetime(2025, 12, 31, 23, 59, tzinfo=manila), 100, PrintJob.COMPLETED),
            (datetime(2026, 11, 25, 13, tzinfo=manila), 100, PrintJob.COMPLETED),
            (datetime(2026, 11, 25, tzinfo=manila), 100, PrintJob.FAILED),
            (datetime(2026, 11, 25, tzinfo=manila), None, PrintJob.COMPLETED),
            (datetime(2026, 11, 25, tzinfo=manila), 0, PrintJob.COMPLETED),
        ]
        for printed_at, rate, status in rows:
            PrintJob.objects.create(
                printer=self.printer,
                user_name='Print operator',
                pages=3,
                created_at=printed_at,
                price_per_page_cents=rate,
                status=status,
            )

        with timezone.override(manila), patch('django.utils.timezone.now', return_value=report_at):
            client = Client()
            client.force_login(self.admin)
            for path in ('/api/dashboard/', '/api/reports/summary/'):
                totals = client.get(path).json()['print_costs']
                self.assertEqual(totals['currency'], 'PHP')
                self.assertEqual(
                    {period: row['amount'] for period, row in totals['periods'].items()},
                    {'daily': '0.30', 'weekly': '1.05', 'monthly': '2.25', 'yearly': '5.25'},
                )
                self.assertEqual(totals['periods']['weekly']['start_date'], '2026-11-23')
                self.assertEqual(totals['periods']['daily']['unpriced_jobs'], 1)

        completed = PrintJob.objects.filter(status=PrintJob.COMPLETED)
        new_year = period_costs(completed, datetime(2026, 1, 1, 12, tzinfo=manila))['periods']
        self.assertEqual(new_year['weekly']['amount'], '6.00')
        self.assertEqual(new_year['yearly']['amount'], '3.00')

    def test_export_handles_unpriced_jobs_with_unknown_paper(self):
        printed_at = timezone.localtime()
        self.ingest('1', created_at=printed_at.isoformat())
        self.set_prices(A4='1.25')
        self.ingest('2', paper_size='A4', created_at=printed_at.isoformat())
        today = printed_at.date().isoformat()
        response = self.client.get('/api/reports/export/', {'start_date': today, 'end_date': today})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))
