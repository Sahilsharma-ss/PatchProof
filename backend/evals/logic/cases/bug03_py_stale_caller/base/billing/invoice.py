from billing.parse import parse_price

def invoice_total(lines):
    total = 0.0
    for line in lines:
        total += parse_price(line["price"]) * line["qty"]
    return round(total, 2)
