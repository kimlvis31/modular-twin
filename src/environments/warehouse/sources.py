"""Read original warehouse exports without changing or redistributing them."""
from collections import Counter, defaultdict
import csv
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path

from common.protocol import check

PROJECT = Path(__file__).resolve().parents[3]
DEFAULT_DATA = Path(os.environ.get("MT_DATASETS", PROJECT.parent / "datasets")).resolve()


def fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def layout(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = [list(map(int, row[:-1] if row[-1] == "" else row)) for row in csv.reader(f)]
    check(rows and all(len(row) == len(rows[0]) and set(row) <= set(range(-5, 1))
                       for row in rows), "Invalid grid")
    return rows


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def cells(grid, code):
    return [(r, c) for r, row in enumerate(grid) for c, val in enumerate(row) if val == code]


def cross(root):
    folder = root / "A03_CROSSStacks"
    matrix, requests = folder / "1_layout.csv", folder / "2_orders.json"
    grid = layout(matrix)
    rows = read_json(requests)
    docks = cells(grid, -3) + cells(grid, -4)
    check((len(grid), len(grid[0]), len(cells(grid, -3)), len(docks), len(cells(grid, 0)))
          == (62, 89, 19, 40, 2142), "A03 layout revision")
    ins, outs = {}, {}
    for i, row in enumerate(rows):
        kind, cargo, t, dock = row[:4]
        check(kind in ("delivery", "retrieval"), "Order type")
        dest = ins if kind == "delivery" else outs
        check(cargo not in dest, "Duplicate order")
        dest[cargo] = (t, dock, i)
    check(ins.keys() == outs.keys() and len(ins) == 8401, "A03 order matching")
    for key, (t, dock, i) in ins.items():
        check(t <= outs[key][0] and rows[i][4] == outs[key][1], "A03 destination")
    return grid, docks, ins, outs, {p.name: fingerprint(p) for p in (matrix, requests)}


def picking(root):
    folder = root / "A05_Footwear_WMS"

    def read(name, sep=";"):
        with (folder / (name+".csv")).open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f, delimiter=sep)
            next(reader)
            for row in reader:
                yield [x.strip() for x in row]

    locations = {code: (int(x), int(y), int(z))
                 for code, _, x, y, z in read("Storage_Location", ",")}
    orders, picks = defaultdict(Counter), defaultdict(Counter)
    people, dates, stops = defaultdict(set), defaultdict(set), defaultdict(list)
    for _, _, _, ref, size, qty, date, wave, who in read("Customer_Order"):
        dates[wave].add(date.split()[0])
        people[wave].add(who)
        orders[wave][ref, Decimal(size) if size else None] += int(qty)
    for wave, ref, size, qty, loc, who in read("Picking_Wave"):
        people[wave].add(who)
        stops[wave].append(loc)
        picks[wave][ref, Decimal(size) if size else None] += int(qty)
    candidates = [w for w in picks if w in orders and len(dates[w]) == len(people[w]) == 1
                  and all(loc in locations and locations[loc][2] in (1,2) for loc in stops[w])]
    same = [w for w in candidates if orders[w] == picks[w]]
    example = stops["33187"]
    return dict(candidates=len(candidates), matched=len(same), lines=sum(len(stops[w]) for w in same),
                wave33187=len(example), unique_locations=len(set(example)),
                missing=sum(loc not in locations for loc in example))


def audit(root):
    grid, docks, ins, outs, hashes = cross(root)
    folder = root / "A02_WEPAStacks"
    paper = layout(folder / "1_layout.csv")
    initial = sum(read_json(folder / "3_initial_fill_lvl.json").values())
    counts, burst = Counter(), 0
    for kind, sku, time, *_ in read_json(folder / "2_orders.json"):
        counts[kind] += 1
        burst += kind == "retrieval" and time == 1555200
    return dict(A02=dict(storage=len(cells(paper, 0)), initial=initial, counts=counts,
                         balance=initial+counts["delivery"]-counts["retrieval"], burst=burst),
                A03=dict(storage=len(cells(grid, 0)), docks=len(docks), pairs=len(ins),
                         simultaneous=sum(ins[k][0] == outs[k][0] for k in ins), sources=hashes),
                A05=picking(root))
