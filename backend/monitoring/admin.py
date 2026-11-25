from django.contrib import admin

from .models import Alert, PaperUsage, PrintJob, Printer
from .services.pricing import CURRENCY, format_price, lock_paper_price


@admin.register(PrintJob)
class PrintJobAdmin(admin.ModelAdmin):
    exclude = ['price_per_page_cents']
    readonly_fields = ['applied_price']

    @admin.display(description='Price per page')
    def applied_price(self, job):
        price = format_price(job.price_per_page_cents)
        return f'{CURRENCY} {price}' if price is not None else 'Unpriced'

    def save_model(self, request, obj, form, change):
        if obj.status != PrintJob.COMPLETED:
            obj.price_per_page_cents = None
        elif obj.price_per_page_cents is None or 'paper_size' in form.changed_data:
            obj.price_per_page_cents = lock_paper_price(obj.paper_size)
        super().save_model(request, obj, form, change)


admin.site.register(Printer)
admin.site.register(PaperUsage)
admin.site.register(Alert)

admin.site.site_header = 'PrintPulse Admin Office'
admin.site.site_title = 'PrintPulse Administration'
admin.site.index_title = 'Manage your printing workspace'
