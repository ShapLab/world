from decimal import Decimal
from ledgerly.invoice import Invoice, LineItem

def test_tax_is_applied_after_line_discounts():
    inv = Invoice(number='INV-100', currency='USD', tax_rate=Decimal('0.20'))
    inv.add_line(LineItem('Logo design', 1, Decimal('100.00'), discount_percent=Decimal('10')))
    inv.add_line(LineItem('Hosting', 2, Decimal('25.00')))
    assert inv.discount_total() == Decimal('10.00')
    assert inv.tax() == Decimal('28.00')
    assert inv.total() == Decimal('168.00')
    assert inv.formatted_total() == '$168.00'
