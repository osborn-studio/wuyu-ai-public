from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

import pandas as pd


STORE_ALIASES = {}

# This code alias was confirmed by the project's prior same-day zero-difference audit.
CODE_ALIASES = {}


def read_table(path: Path, required: list[str]) -> pd.DataFrame:
    raw = pd.read_excel(path, header=None, nrows=8)
    required = set(required)
    for idx, row in raw.iterrows():
        values = {str(v).strip() for v in row.tolist() if not pd.isna(v)}
        if len(required & values) >= max(2, min(4, len(required))):
            df = pd.read_excel(path, header=int(idx))
            df.columns = [str(c).strip() for c in df.columns]
            return df
    raise ValueError(f'Could not locate header in {path.name}; required={sorted(required)}')


def clean_store(value) -> str:
    if pd.isna(value):
        return ''
    text = str(value).strip()
    if not text or text.lower() == 'nan':
        return ''
    text = unicodedata.normalize('NFKC', text)
    text = text.replace('（', '(').replace('）', ')')
    text = text.replace('·', '.').replace('・', '.').replace('•', '.')
    text = re.sub(r'\s+', '', text)
    for source, target in STORE_ALIASES.items():
        text = text.replace(source, target)
    return text


def display_store(value: str) -> str:
    return value.replace('(', '（').replace(')', '）')


def is_store_name(value) -> bool:
    text = clean_store(value)
    return bool(text and '(' in text and ')' in text and text not in {'采购部门', '供应甲仓库A', '供应甲仓库B'})


def amount(value) -> float:
    if pd.isna(value):
        return 0.0
    text = str(value).replace(',', '').replace('￥', '').replace('¥', '').strip()
    parsed = pd.to_numeric(text, errors='coerce')
    return 0.0 if pd.isna(parsed) else round(float(parsed), 2)


def parse_shimei_date(note, audit):
    text = '' if pd.isna(note) else str(note).strip()
    match = re.search(r'(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', text)
    if match:
        return pd.Timestamp(int(match.group(1)), int(match.group(2)), int(match.group(3))) + pd.Timedelta(days=1)
    match = re.search(r'(?<!\d)(\d{1,2})\s*[./月-]\s*(\d{1,2})(?!\d)', text)
    if match:
        audit_date = pd.to_datetime(audit, errors='coerce')
        year = int(audit_date.year) if not pd.isna(audit_date) else 2026
        return pd.Timestamp(year, int(match.group(1)), int(match.group(2)))
    audit_date = pd.to_datetime(audit, errors='coerce')
    return audit_date.normalize() if not pd.isna(audit_date) else pd.NaT


def norm_product(value) -> str:
    if pd.isna(value):
        return ''
    text = unicodedata.normalize('NFKC', str(value).strip()).lower()
    if not text or text == 'nan':
        return ''
    text = text.replace('味增', '味噌').replace('色拉', '沙拉')
    text = re.sub(r'千克|公斤', 'kg', text)
    text = re.sub(r'克', 'g', text)
    text = re.sub(r'毫升', 'ml', text)
    text = re.sub(r'升', 'l', text)
    text = re.sub(r'\s+', '', text)
    text = re.sub(r'[-_]+', '-', text)
    return text.strip('-')


def norm_code(value) -> str:
    if pd.isna(value):
        return ''
    text = unicodedata.normalize('NFKC', str(value)).replace(' ', '').strip().upper()
    if not text or text == 'NAN':
        return ''
    match = re.search(r'[A-Z]+\d+', text)
    prefix = match.group(0) if match else text
    return CODE_ALIASES.get(prefix, prefix)


def col(df: pd.DataFrame, *names: str) -> str:
    available = {str(c).strip(): c for c in df.columns}
    for name in names:
        if name.strip() in available:
            return available[name.strip()]
    raise KeyError(f'Missing columns: {list(names)}')


def optional_cols(df: pd.DataFrame, *names: str) -> list[str]:
    available = {str(c).strip(): c for c in df.columns}
    return [available[name.strip()] for name in names if name.strip() in available]


def first_value(row, columns):
    for column in columns:
        value = row[column]
        if not pd.isna(value) and str(value).strip() and str(value).strip().lower() != 'nan':
            return value
    return None


def load_delivery(path: Path, supplier: str, start: str, end: str):
    if supplier == '供应商甲':
        df = read_table(path, ['客户名称', '商品名称', '金额小计'])
        store_c, product_c, amount_c = col(df, '客户名称'), col(df, '商品名称'), col(df, '金额小计')
        code_cs = optional_cols(df, '物语编码', '货号')
        audit_c, note_c = col(df, '审核日期'), col(df, '单据备注')
        dates = df.apply(lambda r: parse_shimei_date(r[note_c], r[audit_c]), axis=1)
        df['_date'] = dates
    else:
        df = read_table(path, ['销售日期', '客户名称', '商品名称', '销售收入'])
        store_c, product_c, amount_c = col(df, '客户名称'), col(df, '商品名称'), col(df, '销售收入')
        code_cs = optional_cols(df, '物语编码', '商品编号')
        df['_date'] = pd.to_datetime(df[col(df, '销售日期')], errors='coerce')

    start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
    rows = []
    for idx, row in df.iterrows():
        store = clean_store(row[store_c])
        date = row['_date']
        if not is_store_name(store) or pd.isna(date) or not (start_ts <= date.normalize() <= end_ts):
            continue
        rows.append({
            'side': 'supplier', 'store': store, 'date': date.strftime('%Y-%m-%d'),
            'product': '' if pd.isna(row[product_c]) else str(row[product_c]).strip(),
            'code': norm_code(first_value(row, code_cs)), 'amount': amount(row[amount_c]), 'source_row': int(idx) + 2,
        })
    return rows


def load_payable(path: Path, supplier: str, start: str, end: str):
    df = read_table(path, ['往来单位', '采购机构', '出入库单据日期', '物品名称'])
    supplier_c, store_c = col(df, '往来单位'), col(df, '采购机构')
    date_c, product_c = col(df, '出入库单据日期'), col(df, '物品名称')
    code_c, amount_c = col(df, '物品编码'), col(df, '结算金额')
    mask = df[supplier_c].astype(str).str.contains(supplier, na=False)
    start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
    rows = []
    for idx, row in df[mask].iterrows():
        store = clean_store(row[store_c])
        date = pd.to_datetime(row[date_c], errors='coerce')
        if not is_store_name(store) or pd.isna(date) or not (start_ts <= date.normalize() <= end_ts):
            continue
        rows.append({
            'side': 'system', 'store': store, 'date': date.strftime('%Y-%m-%d'),
            'product': '' if pd.isna(row[product_c]) else str(row[product_c]).strip(),
            'code': norm_code(row[code_c]), 'amount': amount(row[amount_c]), 'source_row': int(idx) + 3,
        })
    return rows


def build_groups(delivery_rows, system_rows):
    all_rows = system_rows + delivery_rows
    code_groups = defaultdict(list)
    name_groups = defaultdict(list)
    for row in all_rows:
        if row['code']:
            code_groups[(row['store'], row['date'], row['code'])].append(row)

    groups = []
    assigned = set()
    for key, rows in code_groups.items():
        sides = {r['side'] for r in rows}
        if sides == {'system', 'supplier'}:
            groups.append((key, rows))
            assigned.update(id(r) for r in rows)
    for row in all_rows:
        if id(row) in assigned:
            continue
        name_groups[(row['store'], row['date'], norm_product(row['product']))].append(row)
    for key, rows in name_groups.items():
        groups.append((key, rows))

    out = []
    for key, rows in groups:
        system = [r for r in rows if r['side'] == 'system']
        supplier = [r for r in rows if r['side'] == 'supplier']
        sys_amt = round(sum(r['amount'] for r in system), 2)
        sup_amt = round(sum(r['amount'] for r in supplier), 2)
        diff = round(sys_amt - sup_amt, 2)
        if abs(diff) < 0.005:
            continue
        product = next((r['product'] for r in system if r['product']), None) or next((r['product'] for r in supplier if r['product']), '') or '未填写商品名'
        out.append({'门店名称': display_store(key[0]), '日期': key[1], '商品名': product,
                    '入库金额': sys_amt, '供应商送货金额': sup_amt, '差异': diff})
    return sorted(out, key=lambda r: (r['门店名称'], r['日期'], r['商品名']))


def build_daily(delivery_rows, system_rows):
    stores = {r['store'] for r in delivery_rows}
    grouped = defaultdict(lambda: [0.0, 0.0])
    for row in system_rows:
        if row['store'] in stores:
            grouped[(row['store'], row['date'])][0] += row['amount']
    for row in delivery_rows:
        grouped[(row['store'], row['date'])][1] += row['amount']
    out = []
    for (store, date), (sys_amt, sup_amt) in sorted(grouped.items()):
        sys_amt, sup_amt = round(sys_amt, 2), round(sup_amt, 2)
        out.append({'门店名称': display_store(store), '日期': date, '入库金额': sys_amt,
                    '供应商送货金额': sup_amt, '差异': round(sys_amt - sup_amt, 2)})
    return out


def run(args):
    delivery = load_delivery(args.delivery, args.supplier, args.start, args.end)
    system = load_payable(args.payable, args.supplier, args.start, args.end)
    daily = build_daily(delivery, system)
    item = build_groups(delivery, system)
    daily_check = defaultdict(float)
    item_check = defaultdict(float)
    for r in daily:
        daily_check[(r['门店名称'], r['日期'])] += r['差异']
    for r in item:
        item_check[(r['门店名称'], r['日期'])] += r['差异']
    # Item rows intentionally contain only non-zero differences; zero-day totals are still valid.
    mismatches = []
    for key, value in item_check.items():
        if abs(value - daily_check.get(key, 0.0)) > 0.02:
            mismatches.append({'key': key, 'daily': round(daily_check.get(key, 0.0), 2), 'item': round(value, 2)})
    result = {'supplier': args.supplier, 'period': [args.start, args.end], 'daily': daily, 'item': item,
              'stats': {'delivery_rows': len(delivery), 'system_rows': len(system), 'stores': len({r['store'] for r in delivery}),
                        'daily_rows': len(daily), 'item_rows': len(item), 'item_daily_mismatches': mismatches,
                        'system_total': round(sum(r['amount'] for r in system if r['store'] in {x['store'] for x in delivery}), 2),
                        'delivery_total': round(sum(r['amount'] for r in delivery), 2)}}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result['stats'], ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--supplier', choices=['供应商甲', '供应商乙'], required=True)
    parser.add_argument('--delivery', type=Path, required=True)
    parser.add_argument('--payable', type=Path, required=True)
    parser.add_argument('--start', default='2026-08-17')
    parser.add_argument('--end', default='2026-08-23')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    run(args)
