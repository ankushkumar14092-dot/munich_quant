"""Offline diagnostic for the 21 Dec 2026 synthetic qualifier. Python 3.10+.
Run: python3 muniquant_replay.py [path/to/muniquant_qualifier_history_2026-12-21_s01.zip]
Optional: --csv NEW_DIRECTORY to save detailed folds, rolling results and positions.
No API key, third-party packages, network, or order placement.
"""

from pathlib import Path
import sys, hashlib, csv, statistics as st, math, io, zipfile, argparse, json
from datetime import date
from collections import defaultdict

ZIP = "muniquant_qualifier_history_2026-12-21_s01.zip"
SHA = "4da502f1366b8395eaf8db81e694b38638fa8fc05ab1ee4bf6f8707dcc557a4e"
HORIZON = 170
INITIAL = 1_000_000
FOLDS = list(range(115, 1136, 170))
DEFAULT = "Core"


def check(test, message):
    if not test:
        raise ValueError(message)


def read(path):
    check(
        hashlib.sha256(path.read_bytes()).hexdigest() == SHA,
        "Use the exact December 21 archive. The strategy is challenge-specific.",
    )
    with zipfile.ZipFile(path) as archive:

        def rows(name):
            return list(
                csv.DictReader(
                    io.StringIO(
                        archive.read(
                            "muniquant_qualifier_history/" + name + ".csv"
                        ).decode("utf-8-sig")
                    )
                )
            )

        bars, news, days = map(rows, ["prices_hourly", "news", "prices_daily"])
    dates = [r["date"] for r in days]
    idx = {v: i for i, v in enumerate(dates)}
    n = len(days)
    check(
        n == 1305 and len(bars) == 12 * n and len(news) == 21894 and len(idx) == n,
        "Row count",
    )
    prices = []
    vols = []
    for t, day in enumerate(days):
        b = bars[t * 12 : t * 12 + 12]
        check(date.fromisoformat(dates[t]).weekday() == t % 5, "Day calendar")
        check(
            all(x["timestamp"] == f"{dates[t]} {k+8:02d}:00" for k, x in enumerate(b)),
            "Bar calendar",
        )
        px = [float(day["open"])] + [float(x["close"]) for x in b]
        check(
            all(float(x["open"]) == px[k] for k, x in enumerate(b))
            and float(day["close"]) == px[-1],
            "Price continuity",
        )
        check(not t or px[0] == prices[-1][-1], "Overnight price gap")
        check(
            max(float(x["high"]) for x in b) == float(day["high"])
            and min(float(x["low"]) for x in b) == float(day["low"])
            and sum(int(x["volume_lots"]) for x in b) == int(day["volume_lots"]),
            "Daily aggregation",
        )
        prices.append(px)
        vols.append(st.stdev(10000 * (q / p - 1) for p, q in zip(px, px[1:])))
    scores = [0.0] * n
    seen = set()
    for x in news:
        check(
            x["news_id"] not in seen and x["timestamp"] <= x["tradable_from_bar"],
            "Bad news row",
        )
        seen.add(x["news_id"])
        if (x["category"], x["window"], x["sentiment"]) != (
            "TRADE_POLICY",
            "after_close",
            "negative",
        ):
            continue
        first = idx.get(x["tradable_from_bar"][:10], n)
        check(
            first == idx[x["timestamp"][:10]] + 1
            and x["tradable_from_bar"].endswith("08:00"),
            "Headline alignment",
        )
        if first < n:
            scores[first] = max(scores[first], float(x["strength"]))
    scale = [1.0] * 5 + [
        min(1.5, max(0.5, 130 / (st.mean(vols[t - 5 : t]) * math.sqrt(12))))
        for t in range(5, n)
    ]
    return dates, prices, scores, scale


def target(
    t, prices, scores, scale, model="Core", base=0.5, threshold=0.60, lag=1, missing=()
):
    # Only prior completed days enter the decision. Day t opens at the previous close.
    if t < 11:
        return 0.0
    if model == "Momentum":
        fast = prices[t - 1][-1] - prices[t - 3][-1]
        slow = prices[t - 3][-1] - prices[t - 11][-1]
        return math.copysign(base, fast) if fast * slow < 0 else 0.0
    if t - lag in missing:
        return 0.0  # unknown coverage means skip, never an automatic long
    side = -1 if scores[t - lag] >= threshold else 1
    wd = t % 5
    agree = (prices[t - 1][-1] - prices[t - 1][0]) * side > 0
    if wd == 2:
        weight = 1
    elif model == "Core" and wd == 3 and side < 0 and agree:
        weight = 1
    elif model == "Extended" and wd in (3, 4) and agree:
        weight = 0.75 if wd == 3 else 0.5
    else:
        weight = 0
    return base * weight * scale[t] * side


def run(
    data,
    start,
    model=DEFAULT,
    base=0.50,
    threshold=0.60,
    lag=1,
    fee=2.5,
    delay=0,
    missing=(),
    audit=None,
    cap=20,
):
    dates, prices, scores, scale = data
    stop = start + HORIZON
    check(
        0 <= lag <= 5
        and delay in (0, 1)
        and start % 5 == 0
        and start >= 11
        and stop <= len(dates),
        "Replay configuration",
    )
    eq = INITIAL
    path = [eq]
    lots = 0
    cost = 0.0
    trades = 0
    maxclip = 0
    peaklots = 0
    for t in range(start, stop):
        frac = target(t, prices, scores, scale, model, base, threshold, lag, missing)
        # A new session cannot trade before its first completed bar.
        k = max(delay, int(t == start))
        p = prices[t]
        for j in range(k):
            eq += lots * 25 * (p[j + 1] - p[j])
            path.append(eq)
        quoted = p[k] * (1 + math.copysign(fee / 10000, frac))
        new = int(
            math.copysign(min(cap, math.floor(abs(frac) * eq / (25 * quoted))), frac)
        )
        if lots and new * lots <= 0:
            trades += 1
        clips = (abs(new - lots) + 4) // 5
        maxclip = max(maxclip, clips)
        peaklots = max(peaklots, abs(new))
        paid = abs(new - lots) * p[k] * 25 * fee / 10000
        eq -= paid
        cost += paid
        path[-1] = eq
        check(abs(new) * 25 * p[k] <= eq and clips <= 5, "Capital or action limit")
        if audit is not None and (new or lots):
            audit.append(
                dict(
                    block=dates[start],
                    date=dates[t],
                    strategy=model,
                    first_tradable_day=dates[t - lag],
                    source_after_close=dates[t - lag - 1],
                    max_strength=scores[t - lag],
                    prior_close=prices[t - 1][-1],
                    target_fraction=round(frac, 6),
                    start_hour=8 + k,
                    price=p[k],
                    old_lots=lots,
                    new_lots=new,
                    clips=clips,
                    cost=round(paid, 4),
                    post_order_equity=round(eq, 4),
                )
            )
        lots = new
        for j in range(k, 12):
            eq += lots * 25 * (p[j + 1] - p[j])
            path.append(eq)
    if lots:
        final = abs(lots) * 25 * prices[stop - 1][-1] * fee / 10000
        eq -= final
        cost += final
        path[-1] = eq
        trades += 1
    check(len(path) == 2041 and path[0] == INITIAL, "Incorrect equity marks")
    ret = [q / p - 1 for p, q in zip(path, path[1:])]
    std = stdev_fast(ret)
    raw = sum(ret) / len(ret) / std if std else 0.0
    high = INITIAL
    dd = 0
    for wealth in path:
        high = max(high, wealth)
        dd = max(dd, 1 - wealth / high)
    return dict(
        model=model,
        start=dates[start],
        end=dates[stop - 1],
        trades=trades,
        return_pct=100 * (eq / INITIAL - 1),
        dd_pct=100 * dd,
        raw_hourly=raw,
        session_proxy=raw * math.sqrt(2040),
        annual_proxy=raw * math.sqrt(3024),
        cost_usd=cost,
        max_lots=peaklots,
        max_clips=maxclip,
    )


def stdev_fast(vals):
    avg = sum(vals) / len(vals)
    return math.sqrt(sum((x - avg) ** 2 for x in vals) / len(vals))


def summarize(rows):
    both = sum(x["session_proxy"] > 1.36 and x["return_pct"] > 11.77 for x in rows)
    return dict(
        n=len(rows),
        positive=sum(x["return_pct"] > 0 for x in rows),
        above_sharpe=sum(x["session_proxy"] > 1.36 for x in rows),
        above_return=sum(x["return_pct"] > 11.77 for x in rows),
        both=both,
        median_ret=st.median(x["return_pct"] for x in rows),
        median_sharpe=st.median(x["session_proxy"] for x in rows),
        worst_ret=min(x["return_pct"] for x in rows),
        worst_dd=max(x["dd_pct"] for x in rows),
    )


def export(folder, name, rows):
    with (folder / (name + ".csv")).open("x", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def screen(archive, data, stop=625):
    """Retrospective ranking. Only the first stop days inform screen correlations."""
    dates, px, _, _ = data
    idx = {dt: t for t, dt in enumerate(dates)}
    feats = defaultdict(dict)
    with zipfile.ZipFile(archive) as z:
        for x in csv.DictReader(
            io.StringIO(z.read("muniquant_qualifier_history/news.csv").decode())
        ):
            first = idx.get(x["tradable_from_bar"][:10], len(dates))
            if first >= stop:
                continue
            key = (x["category"], x["window"], x["sentiment"])
            feats[key][first] = max(float(x["strength"]), feats[key].get(first, 0))
    vol = [st.stdev(10000 * (b / a - 1) for a, b in zip(p, p[1:])) for p in px]
    y = [10000 * (p[-1] / p[0] - 1) for p in px]
    scaled = [
        y[t] / (math.sqrt(12) * st.mean(vol[t - 5 : t])) if t >= 5 else 0
        for t in range(len(px))
    ]
    rows = []
    for (cat, window, sign), events in feats.items():
        for lag in range(int(window == "intraday"), 4):
            for th in (0, 0.6):
                for weekday in range(5):
                    days = list(range(5 + weekday, stop, 5))
                    flags = [int(events.get(t - lag, -1) >= th) for t in days]
                    if min(sum(flags), len(days) - sum(flags)) < 15:
                        continue
                    corr = st.correlation(flags, [scaled[t] for t in days])
                    rows.append(
                        dict(
                            category=cat,
                            window=window,
                            sign=sign,
                            lag=lag,
                            threshold=th,
                            weekday=["Mon", "Tue", "Wed", "Thu", "Fri"][weekday],
                            correlation=corr,
                        )
                    )
    rows.sort(key=lambda x: -abs(x["correlation"]))
    best = next(x for x in rows if x["lag"] > 0)
    print(
        "Prefix screen",
        stop,
        "days",
        len(rows),
        "eligible tests. Strongest delayed signal",
        best,
    )
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "archive", type=Path, nargs="?", default=Path.home() / "Downloads" / ZIP
    )
    ap.add_argument("--csv", type=Path, help="New output directory")
    args = ap.parse_args()
    data = read(args.archive)
    dates, px, s, scale = data
    ranking = screen(args.archive, data)
    for split in [795, 965, 1135]:
        screen(args.archive, data, split)
    for a, b in [(0, 625), (625, 1305), (0, 1305)]:
        wed = [t for t in range(a, b) if t % 5 == 2]
        print("Wednesday", a, b)
        for hit in [True, False]:
            subset = [
                100 * (px[t][-1] / px[t][0] - 1)
                for t in wed
                if (s[t - 1] >= 0.6) == hit
            ]
            print(
                "  Event",
                hit,
                "count",
                len(subset),
                "mean (%)",
                round(st.mean(subset), 4),
            )
    rows = []
    roll = []
    stress = []
    log = []
    for model in ["Core", "Extended", "Wed", "Momentum"]:
        runs = [
            run(data, i, model, audit=log if model in ("Core", "Extended") else None)
            for i in FOLDS
        ]
        rows += runs
        print(model, " | start        end       return     max DD    S2040   trades")
        for x in runs:
            print(
                f"  {x['start']}  {x['end']}   {x['return_pct']:6.2f}%   {x['dd_pct']:5.2f}%   {x['session_proxy']:5.2f}   {x['trades']:3d}"
            )
        print("Non-overlapping", json.dumps(summarize(runs)))
        rolling = [run(data, i, model) for i in range(15, 1136, 5)]
        print("Overlapping", json.dumps(summarize(rolling)))
        roll += rolling
    for model in ("Core", "Extended"):
        for name, params in [
            ("base", {}),
            ("25 percent", dict(base=0.25)),
            ("5-lot cap", dict(cap=5)),
            ("double fee", dict(fee=5)),
            ("1 bar late", dict(delay=1)),
            ("both stresses", dict(delay=1, fee=5)),
            (
                "missing one in ten weeks",
                dict(missing={t for t in range(len(dates)) if (t // 5) % 10 == 0}),
            ),
            ("0.55", dict(threshold=0.55)),
            ("0.65", dict(threshold=0.65)),
            ("0.70", dict(threshold=0.7)),
            ("no lag", dict(lag=0)),
            ("two day lag", dict(lag=2)),
        ]:
            runs = [run(data, i, model, **params) for i in FOLDS]
            stress.append(
                dict(
                    model=model,
                    test=name,
                    **summarize(runs),
                    penultimate=runs[-2]["return_pct"],
                    latest=runs[-1]["return_pct"],
                )
            )
    if args.csv:
        args.csv.mkdir(exist_ok=False)
        for name, items in [
            ("blocks", rows),
            ("rolling", roll),
            ("stress", stress),
            ("positions", log),
            ("screen", ranking),
        ]:
            export(args.csv, name, items)
    print("Retrospective analysis only. S2040 is a proxy, not a verified server score.")


if __name__ == "__main__":
    main()
