import csv
import json
import sys


def summarize_csv(path):
    totals = {}
    with open(path, newline='', encoding='utf-8') as stream:
        for row in csv.DictReader(stream):
            customer = row['customer']
            totals[customer] = totals.get(customer, 0) + float(row['amount'])
    return totals


if __name__ == '__main__':
    print(json.dumps(summarize_csv(sys.argv[1]), sort_keys=True))
