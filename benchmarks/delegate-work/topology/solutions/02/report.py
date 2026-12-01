import argparse
import json
import sys
from pathlib import Path

import billing
import stock


STOCK_FIELDS = ('opening', 'received', 'issued', 'transfer_in', 'transfer_out', 'closing')
BILLING_FIELDS = ('billed', 'amount', 'invoices', 'unpriced')
TOTAL_FIELDS = STOCK_FIELDS + BILLING_FIELDS + ('difference',)


def build_report(data):
    """Объединяет движение товара и начисления по площадке и артикулу."""
    period = data['period']
    rows_by_key = {}
    for source_rows, fields in (
        (stock.calculate(period, data['stock']), STOCK_FIELDS),
        (billing.calculate(period, data['billing']), BILLING_FIELDS),
    ):
        for source_row in source_rows:
            key = (source_row['site'], source_row['sku'])
            if key not in rows_by_key:
                rows_by_key[key] = {'site': key[0], 'sku': key[1], **dict.fromkeys(TOTAL_FIELDS, 0)}
            rows_by_key[key].update((field, source_row[field]) for field in fields)

    rows = []
    totals = dict.fromkeys(TOTAL_FIELDS, 0)
    totals['mismatch_count'] = 0
    for key in sorted(rows_by_key):
        row = rows_by_key[key]
        row['difference'] = row['billed'] - row['issued']
        rows.append(row)
        for field in TOTAL_FIELDS:
            totals[field] += row[field]
        totals['mismatch_count'] += row['difference'] != 0

    return {'period': {'start': period['start'], 'end': period['end']}, 'rows': rows, 'totals': totals}


def main():
    """Печатает отчёт за период по входному JSON-файлу."""
    parser = argparse.ArgumentParser(description='Отчёт о движении товара и начислениях за период')
    parser.add_argument('input_file', type=Path, help='входной JSON-файл')
    args = parser.parse_args()
    # Произведение количества и ставки может превышать лимит цифр Python.
    if hasattr(sys, 'set_int_max_str_digits'):
        sys.set_int_max_str_digits(0)
    with args.input_file.open(encoding='utf-8') as stream:
        data = json.load(stream)
    print(json.dumps(build_report(data)))


if __name__ == '__main__':
    main()
