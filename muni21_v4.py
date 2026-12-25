"""Version 4. For Balanced longs only, reduce the normal target by half
the relative shortfall in the volatility multiplier below one. No increase
in risk limits. Entry signals and exit times match version 3. Earlier flat-account prefetch and guarded exit recovery. Balanced adds a half-size Thursday long after a rising Wednesday
and no qualifying Tuesday after-close event. --core keeps the original signals.
Run without flags to test offline. Keep the original ZIP in Downloads.

muniQuant synthetic qualifier, session 1 of 21 December 2026 only.

Default: offline replay, no API calls. Use --live for the simulated competition,
a fresh bot key, and exclusive use of team capital. See --help.
The original ZIP provides the official client, previous prices and replay inputs.
"""

from __future__ import annotations
import argparse
import csv
import getpass
import hashlib
import io
import json
import math
import os
import queue
import statistics
import sys
import threading
import time
import zipfile
import zipimport
from collections import defaultdict, deque
from datetime import date, timedelta, datetime
from pathlib import Path

SERVER = "https://qualifier.muniquant.org"
ARCHIVE = "muniquant_qualifier_history_2026-12-21_s01.zip"
SHA = "4da502f1366b8395eaf8db81e694b38638fa8fc05ab1ee4bf6f8707dcc557a4e"
FOLDER = "muniquant_qualifier_history"
START = date(2026, 12, 21)
FEE = 0.00025
BARS = 2040
USE_EXAMPLES = False
THRESHOLD = 0.60
BASE = 0.50
CAP = 12


class BotCheck(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise BotCheck(reason)


def verify(path):
    check(path.is_file(), f"Archive not found: {path}. Use --archive PATH.")
    check(
        hashlib.sha256(path.read_bytes()).hexdigest() == SHA,
        "Wrong archive. Use the original 21 December s01 ZIP.",
    )


def official(path):
    # The reviewed organizer client is imported directly from the exact archive.
    verify(path)
    import httpx, websockets.sync.client
    import importlib.util

    imp = zipimport.zipimporter(str(path.resolve()) + "/" + FOLDER)
    spec = imp.find_spec("muniquant_client")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read(path):
    verify(path)
    with zipfile.ZipFile(path) as z:

        def rows(name):
            return csv.DictReader(
                io.StringIO(z.read(FOLDER + "/" + name + ".csv").decode("utf-8-sig"))
            )

        prices = list(rows("prices_hourly"))
        news = defaultdict(list)
        for item in rows("news"):
            news[item["tradable_from_bar"]].append(item)
    check(
        len(prices) == 15660 and prices[-1]["timestamp"] == "2026-12-18 19:00",
        "Bad session",
    )
    return prices, news


def stamp(dt, hour):
    return f"{dt} {hour:02d}:00"


def day(start, i):
    return start + timedelta(days=i // 5 * 7 + i % 5)


def bar(start, step):
    return stamp(day(start, step // 12), step % 12 + 8)


def norm(v):
    if not isinstance(v, str):
        return ""
    v = v.replace("T", " ")
    return v[:16] if len(v) == 16 or v[16:] == ":00" else ""


def num(v):
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (ValueError, TypeError):
        return None
    return f if math.isfinite(f) else None


def strength(batch, source, first):
    """Only the full boundary tick may establish absence. Duplicate events are idempotent."""
    if not isinstance(batch, list) or not batch:
        return None
    top = 0.0
    for n in batch:
        if not isinstance(n, dict) or norm(n.get("tradable_from_bar")) != first:
            return None
        cat = n.get("category")
        window = n.get("window")
        if not cat or window not in ("pre_open", "after_close"):
            return None
        if cat != "TRADE_POLICY" or window != "after_close":
            continue
        if n.get("sentiment") not in ("negative", "positive"):
            return None
        if n["sentiment"] == "positive":
            continue
        value = num(n.get("strength"))
        ts = norm(n.get("timestamp"))
        if (
            ts[:10] != str(source)
            or ts[11:13] not in ("20", "21", "22", "23")
            or value is None
            or not 0 <= value <= 1
        ):
            return None
        top = max(top, value)
    return top


def strategy_name(style):
    return "Balanced V4" if style == "balanced" else "Extended" if style else "Core"


def signal(weekday, score, move, vols, base, extended):
    if score is None or len(vols) != 5:
        return 0.0
    side = -1 if score >= THRESHOLD else 1
    if weekday == 2:
        weight = 1.0
    elif extended == "balanced" and weekday == 3 and side == 1 and move > 0:
        weight = 0.50
    elif extended is True and weekday in (3, 4) and move * side > 0:
        weight = 0.75 if weekday == 3 else 0.5
    elif extended is not True and weekday == 3 and side == -1 and move < 0:
        weight = 1.0
    else:
        return 0.0
    risk = statistics.mean(vols) * math.sqrt(12)
    if not risk > 0:
        return 0.0
    multiplier = min(1.5, max(0.5, 130 / risk))
    # A long is inferred from the absence of an event. Shrink this indirect
    # signal in volatile weeks. Never enlarge a V3 target.
    if extended == "balanced" and side > 0 and multiplier < 1:
        multiplier *= (1 + multiplier) / 2
    return side * base * weight * multiplier


class Strategy:
    def __init__(self, history, start, base=BASE, extended=False):
        self.start = start
        self.base = base
        self.extended = extended
        self.last = -1
        self.close = {i - 61: float(b["close"]) for i, b in enumerate(history[-61:])}
        self.news = {}
        self.verified = False
        self.invalid = False

    def decision(self, msg):
        """Emit at most one new target at a day boundary. None means no change."""
        s = msg.get("step")
        if type(s) != int or not 0 <= s < BARS or s <= self.last:
            return None
        self.last = s
        rec = msg.get("recovered") is True
        clock = msg.get("qualifier")
        clock = clock if isinstance(clock, dict) else {}
        actual = norm(clock.get("bar"))
        expected = bar(self.start, s)
        if actual and actual != expected:
            self.invalid = True
            raise BotCheck(
                "Wrong challenge or clock. Check the 21 December session and positions."
            )
        if not rec and actual != expected:
            return (0.0, "missing clock", None)
        if not rec:
            self.verified = True
        mid = num(msg.get("mid"))
        if mid is None or mid <= 0:
            return (0.0, "missing price", None)
        self.close[s] = mid
        if s % 12 != 11:
            return None
        d = s // 12
        if s == BARS - 1:
            return (0.0, "end", None)
        first = bar(self.start, s + 1)
        if not rec and norm(clock.get("next_bar")) != first:
            return (0.0, "unknown next clock", None)
        # News sent after Monday's final tick is first tradable Tuesday.
        # Tuesday's final tick uses that saved batch to trade Wednesday.
        self.news[d] = strength(msg.get("news"), day(self.start, d), first)
        score = self.news.get(d - 1)
        wd = (d + 1) % 5
        if wd not in ((2, 3, 4) if self.extended is True else (2, 3)):
            return (0.0, "flat day", score)
        if score is None:
            return (0.0, "unknown news coverage", None)
        if not all(i in self.close for i in range(s - 60, s + 1)):
            return (0.0, "incomplete volatility history", score)
        vols = []
        for j in range(s - 59, s + 1, 12):
            vols.append(
                statistics.stdev(
                    10000 * (self.close[t] / self.close[t - 1] - 1)
                    for t in range(j, j + 12)
                )
            )
        frac = signal(
            wd, score, mid - self.close[s - 12], vols, self.base, self.extended
        )
        return (frac, "long" if frac > 0 else "short" if frac < 0 else "flat", score)


def holdings(a):
    bot = a.get("bot") if isinstance(a, dict) else None
    check(
        isinstance(bot, dict),
        "Use a dedicated My bots key. Personal keys are not supported.",
    )
    own, team = bot.get("position"), a.get("position")
    check(type(own) == int and abs(own) <= 20, "Missing or invalid bot position")
    return own, team


def size(fraction, mid, a, cap, fee=FEE):
    eq = num(a.get("equity"))
    limit = a.get("position_limit", 20)
    if (
        mid <= 0
        or not fraction
        or not eq
        or eq <= 0
        or type(limit) != int
        or limit <= 0
    ):
        return 0
    quote = mid * (1 + math.copysign(fee, fraction))
    return int(
        math.copysign(
            min(limit, cap, math.floor(abs(fraction) * eq / (25 * quote))), fraction
        )
    )


def quiet(*a, **k):
    pass


class Execution:
    """Use bot-specific holdings. Never use an account-wide close endpoint."""

    def __init__(self, client, cap=CAP, log=quiet, now=time.monotonic, fee=FEE):
        self.fee = fee
        self.slow_mark = False
        self.c, self.cap, self.log, self.now = client, cap, log, now
        self.actions = deque()
        self.wait_until = 0.0
        self.goal = 0
        self.fraction = 0.0
        self.pending = False
        self.until = -1
        self.emergency = False
        self.last_pos = 0
        self.uncertain = False
        self.audit_left = 0
        self.prepared = None

    def warm_due(self, s):
        # When flat the account is unaffected by a price change. Give a slow
        # account read two bars. Use a fresher mark for open positions.
        if self.pending or self.uncertain:
            return False
        if s % 12 == 9:
            return self.last_pos == 0
        if s % 12 == 10:
            return not self.prepared or self.prepared[0] != s - 1
        return False

    def warm(self, s, mid):
        # Exclusive account. Pre-fetch one tick before the boundary to avoid losing a bar.
        self.prepared = None
        if self.pending or self.uncertain or not mid or mid <= 0:
            return
        at = self.now()
        try:
            a = self.c.account()
            actual, net = holdings(a)
            if actual != self.last_pos:
                self.log("position_changed", actual=actual, expected=self.last_pos)
                self.flatten()
            elif (
                actual == net
                and num(a.get("equity"))
                and self.now() - at < (1.22 if s % 12 == 9 and actual == 0 else 0.86)
            ):
                # A slow account read can cross the close. If there is a position
                # the equity mark may already be current. Use the lower estimate.
                self.slow_mark = self.now() - at >= 0.45
                self.prepared = (s, mid, at, a)
        except Exception as exc:
            self.log("warmup_error", error=type(exc).__name__)

    def plan(self, s, frac, reason, score):
        if self.emergency or self.uncertain:
            frac = 0.0
        self.fraction = frac
        self.goal = None if frac else 0
        self.pending = True
        self.until = s + 1
        self.log("plan", step=s, reason=reason, score=score, fraction=round(frac, 6))

    def flatten(self):
        self.goal = 0
        self.fraction = 0.0
        self.prepared = None
        self.pending = True

    def sync(self, s, mid, fresh, can_exit=None, next_fresh=None):
        if not self.pending or self.now() < self.wait_until or not fresh():
            return
        try:
            prev, self.prepared = self.prepared, None
            if (
                prev
                and (
                    (prev[0] + 1 == s and self.now() - prev[2] < 0.92)
                    or (
                        prev[0] % 12 == 9
                        and prev[0] + 2 == s
                        and self.now() - prev[2] < 1.32
                        and holdings(prev[3]) == (0, 0)
                        and self.last_pos == 0
                    )
                )
                and mid > 0
                and not self.emergency
                and not self.uncertain
            ):
                a = prev[3].copy()
                mark_change = 25 * holdings(a)[0] * (mid - prev[1])
                a["equity"] = float(a["equity"]) + (
                    min(0.0, mark_change) if self.slow_mark else mark_change
                )
            else:
                a = self.c.account()
            pos, team = holdings(a)
            self.last_pos = pos
            if (
                self.uncertain
                or self.emergency
                or type(team) != int
                or pos != team
                or a["bot"].get("active") is False
            ):
                if self.fraction:
                    self.log(
                        "skip_entry",
                        reason="uncertain fill or shared exposure",
                        own=pos,
                        team=team,
                    )
                self.flatten()
            if self.fraction and s > self.until:
                # Never chase late entries. Keep only confirmed, correctly directed partial fills.
                self.log("expired_entry", step=s, confirmed=pos, wanted=self.goal)
                self.goal = (
                    int(math.copysign(min(abs(pos), abs(self.goal or 0)), pos))
                    if pos * self.fraction > 0
                    else 0
                )
                self.fraction = 0.0
            if self.goal is None:
                self.goal = size(self.fraction, mid, a, self.cap, self.fee)
            clip = a.get("max_clip", 5)
            if type(clip) != int or clip < 1:
                clip = 1
            clip = min(5, clip)
            sent = False
            while pos != self.goal:
                # Do not chase stale entries. A delayed account read may still allow
                # a bot-only reduction to zero if the same session is connected.
                if not fresh():
                    exiting = self.goal == 0 and can_exit and can_exit()
                    # An order may finish on the very next live bar only. Never
                    # start an entry on a stale tick, using a gap or after a reset.
                    follow = (
                        sent
                        and s < self.until
                        and self.goal
                        and next_fresh
                        and next_fresh()
                    )
                    if not exiting and not follow:
                        # A large reversal might have left the previous side
                        # open. Once its entry window is stale only reduce to zero.
                        if pos * self.goal < 0 and can_exit and can_exit():
                            self.log("reduce_only", step=s, own=pos)
                            self.flatten()
                        else:
                            break
                now = self.now()
                while self.actions and now - self.actions[0] >= 1.02:
                    self.actions.popleft()
                if len(self.actions) >= 5:
                    break
                delta = self.goal - pos
                qty = min(clip, abs(delta))
                side = "buy" if delta > 0 else "sell"
                self.actions.append(now)
                self.log("order", step=s, side=side, qty=qty, own=pos, target=self.goal)
                try:
                    self.uncertain = True
                    response = self.c.order(side, qty)
                except Exception as e:
                    status = getattr(e, "status", 0)
                    if status == 429:
                        self.uncertain = False
                        self.wait_until = self.now() + max(
                            1.02, num(getattr(e, "retry_after", None)) or 0.0
                        )
                    elif status in (400, 401, 403, 404, 409, 422):
                        self.uncertain = False
                        self.wait_until = self.now() + 1.02
                        self.flatten()
                    else:
                        self.audit_left = 3
                        self.flatten()
                    self.log(
                        "order_error",
                        step=s,
                        status=status,
                        error=type(e).__name__,
                        uncertain=self.uncertain,
                    )
                    return
                sent = True
                filled = response.get("filled") if isinstance(response, dict) else None
                self.uncertain = False
                if type(filled) != int or not 0 < filled <= qty:
                    break
                pos += filled if delta > 0 else -filled
                if filled != qty:
                    break
            if sent:
                pos, _ = holdings(self.c.account())
                self.last_pos = pos
                self.log("verified", step=s, position=pos, target=self.goal)
            self.pending = pos != self.goal
            if self.uncertain:
                self.audit_left -= 1
                if self.audit_left <= 0 and pos == 0:
                    self.uncertain = False
                self.pending = True
        except Exception as exc:
            self.pending = True
            self.wait_until = self.now() + max(
                0.4, num(getattr(exc, "retry_after", None)) or 0.0
            )
            self.log("account_error", step=s, error=type(exc).__name__)


class Paper:
    """Independent cash ledger. Positions close on zero or a change of sign."""

    def __init__(self, fee=FEE):
        self.mid = 0.0
        self.cash = 1_000_000.0
        self.pos = 0
        self.fee = fee
        self.baseline = self.cash
        self.trades = []
        self.clips = 0
        self.cost = 0.0
        self.orders = []

    def equity(self):
        return self.cash + self.pos * 25 * self.mid

    def account(self):
        return {
            "equity": self.equity(),
            "position": self.pos,
            "bot": {"position": self.pos},
            "max_clip": 5,
            "position_limit": 20,
        }

    def order(self, side, qty):
        delta = qty if side == "buy" else -qty
        assert 1 <= qty <= 5 and abs(self.pos + delta) <= 20
        self.clips += 1
        self.orders.append((side, qty))
        charge = 25 * self.mid * self.fee
        if self.pos and self.pos * (self.pos + delta) <= 0:
            closed = self.equity() - abs(self.pos) * charge
            self.trades.append(closed - self.baseline)
            self.baseline = closed
        self.cost += charge * qty
        self.cash -= delta * 25 * self.mid + qty * charge
        self.pos += delta
        return {"filled": qty}


def offline(prices, news, start, base, extended, cap, lag=0, fee=FEE):
    off = start * 12
    first = date.fromisoformat(prices[off]["timestamp"][:10])
    state = Strategy(prices[off - 61 : off], first, base, extended)
    exchange = Paper(fee)
    execution = Execution(exchange, cap, now=lambda: s * 0.5, fee=fee)
    path = [exchange.cash]
    for s in range(BARS):
        row = prices[off + s]
        exchange.mid = float(row["close"])
        next_bar = bar(first, s + 1)
        tick = {
            "type": "tick",
            "step": s,
            "mid": exchange.mid,
            "news": news.get(next_bar, []),
            "qualifier": {"bar": row["timestamp"], "next_bar": next_bar},
        }
        decision = state.decision(tick)
        if execution.warm_due(s):
            execution.warm(s, exchange.mid)
        if decision is not None:
            execution.plan(s, *decision)
        if not lag or s % 12 != 11 or s == BARS - 1:
            execution.sync(s, exchange.mid, lambda: True)
        path.append(exchange.equity())
    check(
        exchange.pos == 0
        and abs(sum(exchange.trades) - (exchange.cash - 1e6)) < 0.0001,
        "Ledger mismatch",
    )
    rr = [b / a - 1 for a, b in zip(path, path[1:])]
    high = path[0]
    dd = 0
    for eq in path:
        high = max(high, eq)
        dd = max(dd, 1 - eq / high)
    sd = statistics.pstdev(rr)
    trades = exchange.trades
    return dict(
        start=str(first),
        end=row["timestamp"][:10],
        net=100 * (path[-1] / path[0] - 1),
        proxy=statistics.mean(rr) / sd * math.sqrt(BARS) if sd else 0.0,
        dd=100 * dd,
        trades=len(trades),
        wins=sum(x > 0 for x in trades),
        fees=exchange.cost,
    )


def replay(prices, news, base, ext, cap):
    print(
        "OFFLINE |",
        strategy_name(ext),
        f"| base {base:.0%} | cap {cap} | 2.5 bps per side",
    )
    print(
        "From        Through          Net   S2040   Max DD   Closed    Wins   Hit rate"
    )
    results = []
    for start in range(115, 1136, 170):
        x = offline(prices, news, start, base, ext, cap)
        results.append(x)
        print(
            "{start}  {end}   {net:6.2f}%   {proxy:5.2f}   {dd:5.2f}%   {trades:5d}   {wins:5d}".format(
                **x
            ),
            f"  {x['wins']/max(1,x['trades']):6.1%}",
        )
    med = lambda xx, k: statistics.median(x[k] for x in xx)
    print(
        f"Median return {med(results,'net'):.2f}%, median session proxy {med(results,'proxy'):.2f}."
    )
    stress = [
        offline(prices, news, i, base, ext, cap, 1, 2 * FEE)
        for i in range(115, 1136, 170)
    ]
    print(
        f"One bar late + double fees: median {med(stress,'net'):.2f}%, proxy {med(stress,'proxy'):.2f}."
    )
    print(
        "S2040 = mean hourly equity return / population SD x sqrt(2040). Official scaling unverified."
    )
    print(
        "Retrospective, selected on this history. No server connection or real orders."
    )


class Journal:
    def __init__(self):
        self.path = Path.home() / (
            "muniquant21-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".jsonl"
        )
        self.f = os.fdopen(
            os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
            "w",
            buffering=1,
        )

    def __call__(self, event, **data):
        line = json.dumps(
            dict(
                time=datetime.now().isoformat(timespec="milliseconds"),
                event=event,
                **data,
            )
        )
        if self.f:
            try:
                self.f.write(line + "\n")
            except OSError:
                self.f = None
                print("Log unavailable. Monitor My bots.", flush=True)
        if event != "tick":
            print(event, " ".join(f"{k}={v}" for k, v in data.items()), flush=True)


class Feed:
    """Keep reading while REST calls run. Older ticks update state only."""

    def __init__(self, c):
        self.c = c
        self.q = queue.Queue()
        self.last = -1
        self.alive = False
        self.final = False
        self.latest = None
        self.epoch = 0
        self.arrived = threading.Event()

    def disconnected(self, info):
        self.alive = False
        self.epoch += 1
        self.q.put(
            (time.monotonic(), {"type": "reconnecting", "attempt": info.get("attempt")})
        )

    def read(self):
        try:
            for msg in self.c.stream(
                on_reconnect=self.disconnected, idle_timeout=20, give_up_after=60
            ):
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("type")
                if (
                    kind == "tick"
                    and not msg.get("recovered")
                    and type(msg.get("step")) == int
                ):
                    if msg["step"] > self.last:
                        self.latest = (msg, time.monotonic(), self.epoch)
                    self.last = max(self.last, msg["step"])
                    self.alive = True
                    self.arrived.set()
                if kind in ("snapshot", "hello"):
                    self.epoch += 1
                    self.alive = False
                if msg.get("state") == "paused":
                    self.epoch += 1
                    self.alive = False
                if kind == "finished" or (
                    kind in ("snapshot", "hello") and msg.get("state") == "finished"
                ):
                    self.final = True
                    self.alive = False
                    self.q.put((time.monotonic(), {"type": "finished"}))
                    return
                self.q.put((time.monotonic(), msg))
        except Exception as exc:
            self.q.put(
                (time.monotonic(), {"type": "feed_error", "error": type(exc).__name__})
            )
        finally:
            self.alive = False
            self.q.put((time.monotonic(), {"type": "end"}))

    def follow(self, s, received, epoch):
        # A response near 450 ms sometimes lands in the guard interval just
        # before the next quote. Wait briefly for proof of the next bar.
        if self.last == s and self.alive and not self.final and epoch == self.epoch:
            self.arrived.clear()
            if self.last == s:
                self.arrived.wait(0.09)
        if self.latest is None or self.last != s + 1 or not self.alive or self.final:
            return False
        m, at, generation = self.latest
        q = m.get("qualifier")
        return (
            generation == epoch == self.epoch
            and m.get("step") == s + 1
            and isinstance(q, dict)
            and norm(q.get("bar")) == bar(START, s + 1)
            and (num(m.get("mid")) or 0) > 0
            and m.get("state") not in ("ready", "paused", "finished")
            and time.monotonic() - at < 0.44
            and time.monotonic() - received < 0.94
        )

    def current(self, s, received):
        return (
            self.alive
            and not self.final
            and self.last == s
            and time.monotonic() - received < 0.45
        )


def backfill(state, c, msg, log=quiet):
    """Read this team's own recent bars after joining late. No trading here."""
    step = msg.get("step")
    rd = msg.get("round")
    q = msg.get("qualifier")
    if (
        not rd
        or not isinstance(q, dict)
        or msg.get("recovered")
        or norm(q.get("bar")) != bar(state.start, step)
    ):
        return False
    begin = max(0, step - 61, state.last + 1)
    try:
        data = c.ticks(-1, rd)
        if data.get("reset") or data.get("round") != rd:
            return False
        recent = {}
        for row in data.get("ticks", []):
            k = row.get("step")
            if type(k) != int or not begin <= k < step:
                continue
            if (
                k in recent
                or row.get("round", rd) != rd
                or (num(row.get("mid")) or 0) <= 0
            ):
                return False
            recent[k] = row
        if len(recent) != step - begin:
            return False
        for k in range(begin, step):
            row = recent[k]
            state.decision(
                dict(step=k, mid=row["mid"], news=row.get("news"), recovered=True)
            )
        log("restored", count=len(recent), through=step - 1)
        return True
    except Exception as error:
        log("restore_skipped", error=type(error).__name__)
        return False


def consume(c, history, base, ext, cap, log):
    state = Strategy(history, START, base, ext)
    broker = Execution(c, cap, log)
    feed = Feed(c)
    initial = c.account()
    own, team = holdings(initial)
    check(
        own == 0 and team == 0,
        "Use a fresh bot and flat team account. Inspect open lots in My bots.",
    )
    check(initial["bot"].get("active") is not False, "Bot is inactive. Check My bots.")
    check((num(initial.get("equity")) or 0) > 0, "Missing account equity.")
    log("preflight_ok", own=own, net=team, team_equity=initial["equity"])
    worker = threading.Thread(target=feed.read, daemon=True)
    worker.start()
    done = False
    allow_restore = True
    recovered_target = None
    try:
        while True:
            received, msg = feed.q.get()
            kind = msg.get("type")
            if kind == "finished":
                done = True
                a = c.account()
                log("finished", equity=a.get("equity"), own=holdings(a)[0])
                break
            if kind in ("end", "feed_error"):
                log("feed_stopped", error=msg.get("error"))
                raise RuntimeError("Feed stopped")
            if kind in ("hello", "snapshot", "reconnecting"):
                log(kind, state=msg.get("state"), attempt=msg.get("attempt"))
                broker.prepared = None
                recovered_target = None
                if kind == "snapshot":
                    allow_restore = True
                    print("connected, waiting for the session ...", flush=True)
                    if state.last >= 0:
                        state.news.clear()
                        broker.flatten()
                if kind == "hello":
                    broker.pending = True
                continue
            if kind != "tick":
                continue
            s = msg.get("step")
            if type(s) != int or s <= state.last:
                continue
            if not 0 <= s < BARS:
                raise BotCheck("Unexpected qualifier step")
            gap = s > state.last + 1
            if (
                gap
                and allow_restore
                and not broker.pending
                and broker.last_pos == 0
                and not broker.uncertain
            ):
                if backfill(state, c, msg, log):
                    gap = False
            allow_restore = False
            if gap:
                log("gap", after=state.last, before=s)
                broker.flatten()
            result = state.decision(msg)
            rec = bool(msg.get("recovered"))
            batch = msg.get("news")
            log(
                "tick",
                step=s,
                bar=bar(START, s),
                recovered=rec,
                mid=num(msg.get("mid")),
                headlines=len(batch) if isinstance(batch, list) else None,
                boundary_score=state.news.get(s // 12) if s % 12 == 11 else None,
            )
            if s % 12 == 11 and s // 12 % 5 in (0, 1, 2) and not rec:
                today = state.news.get(s // 12)
                log(
                    "news_check",
                    source=bar(START, s)[:10],
                    max_negative_policy=today,
                    status=(
                        "missing, affected trade skipped"
                        if today is None
                        else "event" if today >= THRESHOLD else "below threshold"
                    ),
                )
            if s == 0 or s % 120 == 119:
                log(
                    "progress",
                    step=s,
                    bar=bar(START, s),
                    own_last_verified=broker.last_pos,
                )
            previous, recovered_target = recovered_target, None
            if result is not None:
                if rec or gap:
                    broker.flatten()
                    # Recovered ticks never send orders. Only an uninterrupted
                    # close immediately followed by the live opening tick can
                    # be eligible, and only for an already flat bot.
                    if (
                        rec
                        and not gap
                        and state.verified
                        and result[0]
                        and broker.last_pos == 0
                        and not broker.uncertain
                        and s % 12 == 11
                        and msg.get("round")
                    ):
                        recovered_target = (s, msg["round"], result)
                elif msg.get("state") in ("paused", "finished", "ready"):
                    broker.flatten()
                else:
                    broker.plan(s, *result)
            elif (
                previous
                and not gap
                and not rec
                and s == previous[0] + 1
                and s % 12 == 0
                and msg.get("round") == previous[1]
                and msg.get("state", "running") == "running"
                and feed.current(s, received)
            ):
                broker.plan(previous[0], *previous[2])
                log("one_bar_recovery", step=s)
            if (
                rec
                or not state.verified
                or msg.get("state") in ("paused", "finished", "ready")
            ):
                continue

            epoch = feed.epoch

            def fresh():
                return epoch == feed.epoch and feed.current(s, received)

            # Warm the HTTP connection before each close. A failed warmup cannot block an exit.
            if broker.warm_due(s) and fresh():
                broker.warm(s, num(msg.get("mid")))
            if s < BARS - 1:
                broker.sync(
                    s,
                    num(msg.get("mid")) or 0.0,
                    fresh,
                    lambda: feed.alive
                    and not feed.final
                    and feed.last <= s + 3
                    and time.monotonic() - received < 2.0
                    and epoch == feed.epoch,
                    lambda: feed.follow(s, received, epoch),
                )
    finally:
        if not done and state.verified and not state.invalid and not feed.final:
            log("stopping", action="attempting bot-only exit")
            broker.emergency = True
            broker.flatten()
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and broker.pending and not feed.final:
                broker.sync(
                    state.last,
                    0.0,
                    lambda: time.monotonic() < deadline and not feed.final,
                )
                if broker.pending:
                    time.sleep(0.25)
            log(
                "exit_check",
                confirmed_flat=not broker.pending,
                last_known=broker.last_pos,
            )
        if not done:
            print(
                "Check your own remaining position in My bots immediately.", flush=True
            )


def live(client, prices, base, extended, cap):
    check(sys.stdin.isatty(), "Run in an interactive terminal for private key input.")
    print(
        "LIVE SIMULATION | 21 Dec 2026 only |",
        strategy_name(extended),
        f"| {base:.0%} base | up to {base*1.5:.0%} of team equity | {cap} lots max",
    )
    print(
        "Use one dedicated bot with no other active traders. Ctrl+C attempts a bot-only exit."
    )
    print(
        "First normal entry is Wednesday at 08:00 market time, after Tuesday step 23."
    )
    print(
        "If you see expired_entry or missing coverage, the bot is limiting delayed orders."
    )
    key = getpass.getpass("Paste My bots key (hidden): ").strip()
    check(bool(key) and not any(x.isspace() for x in key), "Paste only the bot key.")
    log = Journal()
    print("Private log:", log.path, flush=True)
    try:
        with client(SERVER, key, timeout=2.0, retries=0) as c:
            consume(c, prices, base, extended, cap, log)
    finally:
        if log.f:
            log.f.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument(
        "--live",
        action="store_true",
        help="Place orders in the synthetic qualifier. The default is offline.",
    )
    styles = ap.add_mutually_exclusive_group()
    styles.add_argument(
        "--core", action="store_true", help="Use original Core, without Thursday longs."
    )
    styles.add_argument(
        "--extended",
        action="store_true",
        help="Enable confirmed Thursday and Friday trades.",
    )
    ap.add_argument(
        "--base", type=float, default=BASE, help="Base fraction, 0.10 to 0.50"
    )
    ap.add_argument("--cap", type=int, default=CAP, help="Absolute lot cap, 1 to 12")
    ap.add_argument("--archive", type=Path, default=Path.home() / "Downloads" / ARCHIVE)
    opts = ap.parse_args()
    check(
        0.1 <= opts.base <= 0.5 and 1 <= opts.cap <= 12,
        "Base 0.10 to 0.50 and lot cap 1 to 12.",
    )
    style = True if opts.extended else (False if opts.core else "balanced")
    prices, news = read(opts.archive)
    if opts.live:
        # Avoid starting two processes from the same script on this Mac.
        with open(__file__, "rb") as handle:
            if sys.platform == "darwin":
                import fcntl

                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    # Also guard against the earlier version running beside this one.
                    guards = []
                    for name in ("my_bot.py", "muni21_v2.py", "muni21_v3.py"):
                        old_path = Path(__file__).with_name(name)
                        if old_path.is_file() and not old_path.samefile(__file__):
                            guards.append(open(old_path, "rb"))
                            fcntl.flock(guards[-1], fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise BotCheck("This bot is already running.")
            live(
                official(opts.archive).Client,
                prices,
                opts.base,
                style,
                opts.cap,
            )
    else:
        replay(prices, news, opts.base, style, opts.cap)
        try:
            official(opts.archive)
        except ImportError:
            print(
                "For live mode use a Python environment with httpx and websockets >= 13."
            )
        else:
            print("Official client and dependencies loaded offline.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Stopped. If live, verify your position in My bots.")
    except BotCheck as exc:
        sys.exit(str(exc))
    except ImportError:
        sys.exit("Use /opt/anaconda3/bin/python with httpx and websockets >=13.")
    except Exception as exc:
        sys.exit(
            "Stopped: " + type(exc).__name__ + ". If live, check My bots and positions."
        )
