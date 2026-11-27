#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
natenberg_vol_trader.py
=======================

Αποτίμηση και διαπραγμάτευση options σε IBKR paper account, χτισμένο πάνω στο
πλαίσιο του Sheldon Natenberg, "Option Volatility & Pricing Strategies".

Η λογική του βιβλίου σε μία πρόταση (Κεφ. 4, 5, 14):
    Το theoretical value ΔΕΝ είναι πρόβλεψη τιμής. Είναι μετατροπή της δικής σου
    πρόβλεψης για τη ΜΕΤΑΒΛΗΤΟΤΗΤΑ σε τιμή. Έχεις edge μόνο αν η πρόβλεψή σου
    για το forward realized vol διαφέρει αποδεδειγμένα από το implied.

Γιατί αυτό το αρχείο υπάρχει - τρεις πραγματικοί περιορισμοί του λογαριασμού,
που διαπιστώθηκαν εμπειρικά και όχι από τεκμηρίωση:

  1. Το paper account ΔΕΝ έχει market data subscription.
     reqMktData -> nan σε live, delayed ΚΑΙ delayed-frozen.
     calculateImpliedVolatility / calculateOptionPrice -> επιστρέφουν κενά.
     => Οι τιμές παίρνονται από HISTORICAL BID/ASK bars, που δουλεύουν κανονικά.
     => Τα greeks υπολογίζονται τοπικά (δες VolModel).

  2. Τα LIMIT orders ΔΕΝ γεμίζουν (ο simulator δεν έχει quotes για matching).
     Μόνο MARKET orders εκτελούνται. Αυτό κοστίζει ολόκληρο το spread ανά leg,
     οπότε το μοντέλο κόστους εδώ το χρεώνει ρητά και πριν την απόφαση.

  3. Historical data pacing: ~60 αιτήματα ανά 10 λεπτά. Παραπάνω -> pacing
     violation και σιωπηλή άρνηση. Δες το RateLimiter.

Προϋποθέσεις:  TWS ή IB Gateway σε paper mode, API enabled, port 7497.
               pip install ib_insync

Χρήση:
    python natenberg_vol_trader.py analyze            # ανάλυση, καμία εντολή
    python natenberg_vol_trader.py analyze --symbol QQQ --dte 45
    python natenberg_vol_trader.py positions          # θέσεις + P&L
    python natenberg_vol_trader.py trade              # εκτέλεση ΜΟΝΟ αν υπάρχει edge
    python natenberg_vol_trader.py trade --force      # εκτέλεση αγνοώντας την πύλη edge
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import random
import statistics as st
import sys
import time
import zoneinfo
from dataclasses import dataclass, field
from math import exp, log, pi, sqrt
from typing import Iterable, Sequence

try:
    from ib_insync import IB, Option, Stock, MarketOrder, Contract
except ImportError:
    sys.exit("Λείπει το ib_insync.  Εγκατάσταση:\n"
             "    python -m pip install --use-feature=truststore ib_insync\n"
             "(το --use-feature=truststore παρακάμπτει το SSL που σπάει ο Avast)")

# Η ελληνική κονσόλα των Windows τρέχει σε cp1253, που δεν έχει ούτε τα βελάκια
# ούτε τα γραμμικά σύμβολα. Χωρίς αυτό το script σκάει σε UnicodeEncodeError.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ET = zoneinfo.ZoneInfo("US/Eastern")

# Παρατηρημένο στον λογαριασμό: $0.65 ανά συμβόλαιο.
COMMISSION_PER_CONTRACT = 0.65


# ════════════════════════════════════════════════════════════════════════════
#  1. ΤΟ ΜΟΝΤΕΛΟ  —  Natenberg, Παράρτημα Β "The Mathematics of Option Pricing"
# ════════════════════════════════════════════════════════════════════════════

def _N(x: float) -> float:
    """Αθροιστική τυπική κανονική."""
    return 0.5 * (1.0 + math.erf(x / sqrt(2.0)))


def _n(x: float) -> float:
    """Πυκνότητα τυπικής κανονικής."""
    return exp(-0.5 * x * x) / sqrt(2.0 * pi)


class VolModel:
    """Black-Scholes-Merton με συνεχές dividend yield q.

    Επαληθευμένο στις τιμές αναφοράς του βιβλίου:
        S=100 K=100 t=1 r=5% q=0 v=20%  ->  call 10.4506, put 5.5735
    και στο put-call parity.
    """

    @staticmethod
    def d1d2(S, K, t, r, q, v):
        if t <= 0 or v <= 0:
            return None, None
        a = v * sqrt(t)
        d1 = (log(S / K) + (r - q + 0.5 * v * v) * t) / a
        return d1, d1 - a

    @classmethod
    def price(cls, S, K, t, r, q, v, right) -> float:
        if t <= 0:
            return max(0.0, S - K) if right == "C" else max(0.0, K - S)
        d1, d2 = cls.d1d2(S, K, t, r, q, v)
        if right == "C":
            return S * exp(-q * t) * _N(d1) - K * exp(-r * t) * _N(d2)
        return K * exp(-r * t) * _N(-d2) - S * exp(-q * t) * _N(-d1)

    @classmethod
    def greeks(cls, S, K, t, r, q, v, right) -> dict:
        """delta, gamma, vega (ανά 1 vol point), theta (ανά ημέρα), rho (ανά 1%)."""
        d1, d2 = cls.d1d2(S, K, t, r, q, v)
        if d1 is None:
            return {}
        eqt, ert = exp(-q * t), exp(-r * t)
        delta = eqt * (_N(d1) if right == "C" else _N(d1) - 1.0)
        gamma = eqt * _n(d1) / (S * v * sqrt(t))
        vega = S * eqt * _n(d1) * sqrt(t) / 100.0
        common = -S * eqt * _n(d1) * v / (2 * sqrt(t))
        if right == "C":
            theta = (common - r * K * ert * _N(d2) + q * S * eqt * _N(d1)) / 365.0
            rho = K * t * ert * _N(d2) / 100.0
        else:
            theta = (common + r * K * ert * _N(-d2) - q * S * eqt * _N(-d1)) / 365.0
            rho = -K * t * ert * _N(-d2) / 100.0
        return dict(delta=delta, gamma=gamma, vega=vega, theta=theta, rho=rho)

    @classmethod
    def implied_vol(cls, mkt, S, K, t, r, q, right, lo=1e-4, hi=5.0, tol=1e-8):
        """Natenberg Κεφ. 4: "τι vol πρέπει να βάλω για να βγει η τιμή της αγοράς;"

        Διχοτόμηση και όχι Newton: η τιμή είναι γνησίως αύξουσα στο vol, οπότε η
        διχοτόμηση δεν αποκλίνει ποτέ. Το Newton σκάει στα βαθιά OTM όπου το vega
        τείνει στο μηδέν.
        """
        intrinsic = max(0.0, (S * exp(-q * t) - K * exp(-r * t)) if right == "C"
                        else (K * exp(-r * t) - S * exp(-q * t)))
        if mkt <= intrinsic + 1e-10:
            return None                       # κάτω από το intrinsic: άλυτο
        if cls.price(S, K, t, r, q, lo, right) - mkt > 0:
            return None
        if cls.price(S, K, t, r, q, hi, right) - mkt < 0:
            return None                       # πάνω από 500% vol: άρνηση
        for _ in range(200):
            mid = 0.5 * (lo + hi)
            f = cls.price(S, K, t, r, q, mid, right) - mkt
            if abs(f) < tol or hi - lo < 1e-10:
                return mid
            if f < 0:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)


# ════════════════════════════════════════════════════════════════════════════
#  2. ΕΚΤΙΜΗΤΕΣ ΜΕΤΑΒΛΗΤΟΤΗΤΑΣ  —  Natenberg Κεφ. 4 + Παράρτημα Β
# ════════════════════════════════════════════════════════════════════════════

def close_to_close_vol(closes: Sequence[float], periods: int = 252):
    """Ο τυπικός εκτιμητής. Πιάνει και τα overnight gaps."""
    if len(closes) < 3:
        return None
    rets = [log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    m = sum(rets) / len(rets)
    var = sum((x - m) ** 2 for x in rets) / (len(rets) - 1)
    return sqrt(var * periods)


def parkinson_vol(highs: Sequence[float], lows: Sequence[float], periods: int = 252):
    """Natenberg Παράρτημα Β, "The Extreme Value Method".

    Χρησιμοποιεί το ημερήσιο εύρος αντί για τα κλεισίματα, άρα ~5x πιο αποδοτικός
    στατιστικά. ΔΕΝ βλέπει όμως τα overnight gaps: αν βγει πολύ χαμηλότερος από
    τον close-to-close, η κίνηση γίνεται στα ανοίγματα και όχι μέσα στη συνεδρίαση.
    """
    if not highs:
        return None
    s = sum(log(h / l) ** 2 for h, l in zip(highs, lows) if h > 0 and l > 0)
    return sqrt(s / (4 * len(highs) * log(2)) * periods)


def garman_klass_vol(o, h, l, c, periods: int = 252):
    """Αξιοποιεί open/high/low/close μαζί."""
    if not o:
        return None
    s = sum(0.5 * log(hi / lo) ** 2 - (2 * log(2) - 1) * log(cl / op) ** 2
            for op, hi, lo, cl in zip(o, h, l, c))
    return sqrt(max(s, 0.0) / len(o) * periods)


# ════════════════════════════════════════════════════════════════════════════
#  3. ΠΡΟΣΒΑΣΗ ΣΤΑ ΔΕΔΟΜΕΝΑ  —  παρακάμπτοντας το μη-συνδρομητικό market data
# ════════════════════════════════════════════════════════════════════════════

class RateLimiter:
    """IBKR: ~60 historical αιτήματα ανά 10 λεπτά. Από πάνω, σιωπηλή άρνηση."""

    def __init__(self, max_calls: int = 55, window: float = 600.0):
        self.max_calls, self.window, self.calls = max_calls, window, []

    def acquire(self) -> None:
        now = time.time()
        self.calls = [t for t in self.calls if now - t < self.window]
        if len(self.calls) >= self.max_calls:
            wait = self.window - (now - self.calls[0]) + 1
            print(f"    [pacing] {wait:.0f}s αναμονή για το όριο historical data...")
            time.sleep(wait)
            self.calls = [t for t in self.calls if time.time() - t < self.window]
        self.calls.append(time.time())


@dataclass
class Quote:
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)

    @property
    def spread(self) -> float:
        return self.ask - self.bid

    @property
    def spread_pct(self) -> float:
        return self.spread / self.mid if self.mid > 0 else float("inf")


class MarketData:
    """Τιμές από historical bars, επειδή τα streaming quotes δεν είναι διαθέσιμα."""

    def __init__(self, ib: IB, limiter: RateLimiter | None = None):
        self.ib = ib
        self.lim = limiter or RateLimiter()

    def _bar_close(self, contract: Contract, what: str, dur="1 D", size="1 min"):
        self.lim.acquire()
        bars = self.ib.reqHistoricalData(contract, "", dur, size, what, useRTH=True)
        return bars[-1].close if bars else None

    def quote(self, contract: Contract) -> Quote | None:
        """Ανασύσταση bid/ask από χωριστά BID και ASK historical bars."""
        # Τα contracts που επιστρέφει το ib.positions() έρχονται ΧΩΡΙΣ exchange,
        # και το reqHistoricalData τα απορρίπτει με "Please enter exchange".
        if not contract.exchange:
            contract = Contract(**{**contract.dict(), "exchange": "SMART"})
        bid = self._bar_close(contract, "BID")
        ask = self._bar_close(contract, "ASK")
        if bid is None or ask is None or ask <= 0 or bid <= 0 or ask < bid:
            return None
        return Quote(bid, ask)

    def underlying_price(self, contract: Contract) -> float | None:
        return self._bar_close(contract, "TRADES", dur="1 D", size="5 mins")

    def daily_history(self, contract: Contract, years: str = "10 Y") -> dict:
        self.lim.acquire()
        bars = self.ib.reqHistoricalData(contract, "", years, "1 day", "TRADES", useRTH=True)
        return dict(
            dates=[str(b.date) for b in bars],
            o=[b.open for b in bars], h=[b.high for b in bars],
            l=[b.low for b in bars], c=[b.close for b in bars],
        )


# ════════════════════════════════════════════════════════════════════════════
#  4. Η ΕΠΙΦΑΝΕΙΑ  —  Natenberg Κεφ. 11 (synthetics) και Κεφ. 18 (skew)
# ════════════════════════════════════════════════════════════════════════════

@dataclass
class Surface:
    """Η επιφάνεια implied volatility για μία λήξη."""
    S: float
    T: float
    r: float
    F: float = 0.0            # forward από την αγορά, όχι από υπόθεση
    q: float = 0.0            # το dividend yield που ΥΠΟΝΟΕΙ η αγορά
    quotes: dict = field(default_factory=dict)   # (K, right) -> Quote
    ivs: dict = field(default_factory=dict)      # (K, right) -> float
    fit: tuple = (0.0, 0.0, 0.0)

    def recover_forward(self) -> None:
        """Το forward από put-call parity:  C - P = e^(-rT)(F - K).

        ΓΙΑΤΙ ΕΧΕΙ ΣΗΜΑΣΙΑ: αν βάλεις λάθος r ή q, το ίδιο strike βγάζει
        διαφορετικό IV σε put και call - που είναι αδύνατο, το απαγορεύει το
        arbitrage. Αντί να μαντεύεις το μέρισμα, το διαβάζεις από τις τιμές.
        Σε δοκιμή σε SPY αυτό διόρθωσε ασυμφωνία 0.85 vol points σε <0.1.
        """
        fs = []
        for K in sorted({k for k, _ in self.quotes}):
            c, p = self.quotes.get((K, "C")), self.quotes.get((K, "P"))
            if c and p:
                fs.append(K + (c.mid - p.mid) * exp(self.r * self.T))
        if not fs:
            self.F, self.q = self.S, 0.0
            return
        self.F = sum(fs) / len(fs)
        self.q = self.r - log(self.F / self.S) / self.T

    def solve_ivs(self) -> None:
        for (K, right), qt in self.quotes.items():
            iv = VolModel.implied_vol(qt.mid, self.S, K, self.T, self.r, self.q, right)
            if iv:
                self.ivs[(K, right)] = iv

    def otm_iv(self) -> dict:
        """Μόνο τα OTM: εκεί ζει η ρευστότητα και το skew."""
        out = {}
        for (K, right), iv in self.ivs.items():
            if (K < self.F and right == "P") or (K >= self.F and right == "C"):
                out[K] = iv
        return out

    def fit_skew(self) -> None:
        """Τετραγωνικό ταίριασμα IV(x), x = ln(K/F)/sqrt(T)."""
        pts = [(log(K / self.F) / sqrt(self.T), iv) for K, iv in self.otm_iv().items()]
        if len(pts) < 3:
            atm = self.iv_at(self.F) or 0.15
            self.fit = (atm, 0.0, 0.0)
            return
        X = [p[0] for p in pts]
        Y = [p[1] for p in pts]
        A = [[sum(x ** (i + j) for x in X) for j in range(3)] for i in range(3)]
        b = [sum(y * x ** i for x, y in zip(X, Y)) for i in range(3)]
        self.fit = tuple(_solve3(A, b))

    def iv_of(self, K: float) -> float:
        a0, a1, a2 = self.fit
        x = log(K / self.F) / sqrt(self.T)
        return max(0.04, a0 + a1 * x + a2 * x * x)

    def iv_at(self, K: float):
        best = min(self.otm_iv(), key=lambda k: abs(k - K), default=None)
        return self.otm_iv().get(best) if best else None

    @property
    def atm_iv(self) -> float:
        return self.iv_of(self.F)

    @property
    def sigma_T(self) -> float:
        """Το αναμενόμενο σ της περιόδου, σε ποσοστό της τιμής."""
        return self.atm_iv * sqrt(self.T)

    def skew_25d(self):
        """Put IV μείον call IV στα 25 delta. Θετικό = κλασικό equity skew."""
        pk = ck = None
        for K, iv in self.otm_iv().items():
            right = "P" if K < self.F else "C"
            g = VolModel.greeks(self.S, K, self.T, self.r, self.q, iv, right)
            if not g:
                continue
            d = g["delta"]
            if right == "P" and (pk is None or abs(d + 0.25) < abs(pk[1] + 0.25)):
                pk = (iv, d, K)
            if right == "C" and (ck is None or abs(d - 0.25) < abs(ck[1] - 0.25)):
                ck = (iv, d, K)
        if pk and ck:
            return pk[0] - ck[0], pk, ck
        return None, pk, ck


def _solve3(A, b):
    """Gauss με μερική οδήγηση, 3x3."""
    m = len(A)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for i in range(m):
        p = max(range(i, m), key=lambda k: abs(M[k][i]))
        M[i], M[p] = M[p], M[i]
        for k in range(i + 1, m):
            f = M[k][i] / M[i][i]
            for j in range(i, m + 1):
                M[k][j] -= f * M[i][j]
    x = [0.0] * m
    for i in reversed(range(m)):
        x[i] = (M[i][m] - sum(M[i][j] * x[j] for j in range(i + 1, m))) / M[i][i]
    return x


# ════════════════════════════════════════════════════════════════════════════
#  5. Η ΠΡΟΒΛΕΨΗ ΚΑΙ Η ΠΥΛΗ EDGE  —  Natenberg Κεφ. 14 "Volatility Revisited"
# ════════════════════════════════════════════════════════════════════════════

@dataclass
class VolEdge:
    current_rv: float
    implied: float
    forecast_mean: float
    forecast_median: float
    edge_points: float
    stderr_points: float
    t_stat: float
    ci: tuple
    n_eff: float
    pct_exceeding: float
    percentile_of_rv: float
    significant: bool


def volatility_edge(hist: dict, implied: float, horizon: int = 30,
                    lookback: int = 30, band: float = 0.025) -> VolEdge:
    """Το κεντρικό ερώτημα, απαντημένο με τη σωστή συνθήκη.

    ΤΟ ΛΑΘΟΣ ΠΟΥ ΑΠΟΦΕΥΓΕΙ: "IV 13.4% vs τρέχον realized 10.2%, άρα πούλα vol,
    τζάμπα 3.2 μονάδες". Λάθος. Το realized επιστρέφει στον μέσο όρο (Κεφ. 14).
    Αν είσαι σε καθεστώς χαμηλής μεταβλητότητας, το ΜΕΛΛΟΝΤΙΚΟ realized είναι
    συστηματικά υψηλότερο από το τρέχον.

    Η σωστή σύγκριση: implied σήμερα εναντίον του realized που ΑΚΟΛΟΥΘΗΣΕ σε
    ιστορικά παράθυρα που ΞΕΚΙΝΗΣΑΝ από παρόμοιο καθεστώς.
    """
    c = hist["c"]
    cur = close_to_close_vol(c[-lookback - 1:])
    lo, hi = max(0.01, cur - band), cur + band

    fwd_vols, all_rv = [], []
    for i in range(lookback + 1, len(c) - horizon):
        rv = close_to_close_vol(c[i - lookback - 1:i + 1])
        if not rv:
            continue
        all_rv.append(rv)
        if lo <= rv <= hi:
            f = close_to_close_vol(c[i:i + horizon + 1])
            if f:
                fwd_vols.append(f)

    if len(fwd_vols) < 50:                     # πολύ στενή ζώνη -> χαλάρωσέ την
        fwd_vols = [close_to_close_vol(c[i:i + horizon + 1])
                    for i in range(lookback + 1, len(c) - horizon)]
        fwd_vols = [x for x in fwd_vols if x]

    diffs = [implied - x for x in fwd_vols]
    mean_d = st.mean(diffs)
    # Επικαλυπτόμενα παράθυρα: το πραγματικό πλήθος ανεξάρτητων παρατηρήσεων
    # είναι n/horizon, όχι n. Χωρίς αυτό το t-stat είναι φουσκωμένο ~5x.
    n_eff = max(len(diffs) / horizon, 2.0)
    se = st.pstdev(diffs) / sqrt(n_eff)
    t = mean_d / se if se > 0 else 0.0
    ci = (mean_d - 1.96 * se, mean_d + 1.96 * se)

    return VolEdge(
        current_rv=cur,
        implied=implied,
        forecast_mean=st.mean(fwd_vols),
        forecast_median=st.median(fwd_vols),
        edge_points=mean_d * 100,
        stderr_points=se * 100,
        t_stat=t,
        ci=(ci[0] * 100, ci[1] * 100),
        n_eff=n_eff,
        pct_exceeding=sum(1 for x in fwd_vols if x > implied) / len(fwd_vols) * 100,
        percentile_of_rv=sum(1 for x in all_rv if x < cur) / max(len(all_rv), 1) * 100,
        significant=ci[0] > 0 or ci[1] < 0,
    )


# ════════════════════════════════════════════════════════════════════════════
#  6. ΔΟΜΕΣ ΚΑΙ ΚΟΣΤΟΣ  —  Natenberg Κεφ. 8, 9, 10
# ════════════════════════════════════════════════════════════════════════════

@dataclass
class Leg:
    K: float
    right: str
    qty: int                 # αρνητικό = short


@dataclass
class StructureResult:
    name: str
    legs: list
    net_credit: float
    ev: float
    median: float
    win_rate: float
    worst: float
    p5: float
    max_risk: float
    ci: tuple
    significant: bool

    @property
    def ev_on_risk(self) -> float:
        return self.ev / self.max_risk * 100 if self.max_risk else 0.0


def _fill_price(surface: Surface, K: float, right: str, qty: int,
                half_spread: float) -> float:
    """ΣΗΜΑΝΤΙΚΟ: εδώ χρεώνεται ρητά το ότι μόνο MARKET orders γεμίζουν.

    Πουλώντας χτυπάς το bid, αγοράζοντας σηκώνεις το ask. Κανένα mid.
    """
    theo = VolModel.price(surface.S, K, surface.T, surface.r, surface.q,
                          surface.iv_of(K), right)
    return theo * (1 - half_spread) if qty < 0 else theo * (1 + half_spread)


def evaluate_structure(name: str, legs: list, surface: Surface,
                       returns: Sequence[float], half_spread: float = 0.004,
                       n_boot: int = 2000, block: int = 30) -> StructureResult:
    """Αποτίμηση μιας δομής πάνω στην εμπειρική κατανομή, με πλήρη κόστη."""
    credit = sum(-lg.qty * _fill_price(surface, lg.K, lg.right, lg.qty, half_spread) * 100
                 for lg in legs)
    # Προμήθειες και στο άνοιγμα ΚΑΙ στο κλείσιμο. Αυτό ξεχνιέται και τρώει το EV.
    commission = sum(abs(lg.qty) for lg in legs) * COMMISSION_PER_CONTRACT * 2
    net = credit - commission

    def payoff(ST: float) -> float:
        v = sum(lg.qty * (max(0.0, ST - lg.K) if lg.right == "C" else max(0.0, lg.K - ST))
                for lg in legs)
        return v * 100 + net

    pnl = [payoff(surface.S * (1 + x)) for x in returns]

    blocks = [pnl[i:i + block] for i in range(0, max(len(pnl) - block, 1), block)]
    rng = random.Random(7)
    boots = sorted(st.mean([x for b in rng.choices(blocks, k=len(blocks)) for x in b])
                   for _ in range(n_boot)) if len(blocks) > 1 else [st.mean(pnl)]
    ci = (boots[int(0.025 * len(boots))], boots[int(0.975 * len(boots))])

    return StructureResult(
        name=name, legs=legs, net_credit=net,
        ev=st.mean(pnl), median=st.median(pnl),
        win_rate=sum(1 for p in pnl if p > 0) / len(pnl) * 100,
        worst=min(pnl), p5=sorted(pnl)[int(0.05 * len(pnl))],
        max_risk=max(-min(pnl), 1e-9), ci=ci,
        significant=ci[0] > 0,
    )


def candidate_structures(surface: Surface) -> list:
    """Natenberg Κεφ. 8 + Παράρτημα Δ "What's the Right Strategy?".

    Όλα τα strikes ορίζονται σε πολλαπλάσια του σ της περιόδου, όχι σε δολάρια,
    ώστε να είναι συγκρίσιμα σε κάθε καθεστώς μεταβλητότητας.
    """
    F, sig = surface.F, surface.sigma_T
    out = []
    for ms, ml in ((0.75, 1.25), (1.0, 1.5), (1.25, 1.75), (1.5, 2.0), (2.0, 2.5)):
        kps, kpl = round(F * (1 - ms * sig)), round(F * (1 - ml * sig))
        kcs, kcl = round(F * (1 + ms * sig)), round(F * (1 + ml * sig))
        out.append((f"iron condor {ms:.2f}σ/{ml:.2f}σ  [{kpl}/{kps} - {kcs}/{kcl}]",
                    [Leg(kps, "P", -1), Leg(kpl, "P", +1),
                     Leg(kcs, "C", -1), Leg(kcl, "C", +1)]))
    atm = round(F)
    w = max(round(sig * F), 1)
    out.append((f"long straddle {atm}", [Leg(atm, "P", +1), Leg(atm, "C", +1)]))
    out.append((f"short straddle {atm}  [ΑΠΕΡΙΟΡΙΣΤΟ ΡΙΣΚΟ]",
                [Leg(atm, "P", -1), Leg(atm, "C", -1)]))
    out.append((f"short butterfly {atm-w}/{atm}/{atm+w}",
                [Leg(atm - w, "C", -1), Leg(atm, "C", +2), Leg(atm + w, "C", -1)]))
    out.append((f"long butterfly {atm-w}/{atm}/{atm+w}",
                [Leg(atm - w, "C", +1), Leg(atm, "C", -2), Leg(atm + w, "C", +1)]))
    return out


# ════════════════════════════════════════════════════════════════════════════
#  7. ΣΥΝΔΕΣΗ ΚΑΙ ΡΟΗ
# ════════════════════════════════════════════════════════════════════════════

def connect(port: int = 7497, client_id: int = 90) -> IB:
    ib = IB()
    try:
        ib.connect("127.0.0.1", port, clientId=client_id, timeout=25)
    except Exception as e:
        sys.exit(f"Αποτυχία σύνδεσης στο 127.0.0.1:{port} -> {e}\n"
                 "Τρέχει το TWS/Gateway σε paper mode με ενεργό API;")
    acct = ib.managedAccounts()
    if acct and not acct[0].startswith(("DU", "DF")):
        ib.disconnect()
        sys.exit(f"ΔΙΑΚΟΠΗ: ο λογαριασμός {acct[0]} ΔΕΝ είναι paper. "
                 "Αυτό το script γράφτηκε μόνο για paper trading.")
    return ib


def pick_expiration(ib: IB, underlying: Contract, target_dte: int):
    chains = ib.reqSecDefOptParams(underlying.symbol, "", underlying.secType, underlying.conId)
    smart = [c for c in chains if c.exchange == "SMART" and c.tradingClass == underlying.symbol]
    if not smart:
        smart = sorted(chains, key=lambda c: -len(c.strikes))[:1]
    ch = max(smart, key=lambda c: len(c.strikes))
    today = dt.datetime.now(ET).date()
    best, best_d = None, 10 ** 9
    for e in sorted(ch.expirations):
        d = (dt.datetime.strptime(e, "%Y%m%d").date() - today).days
        if d >= 7 and abs(d - target_dte) < best_d:
            best, best_d = e, abs(d - target_dte)
    return best, ch, (dt.datetime.strptime(best, "%Y%m%d").date() - today).days


def build_surface(md: MarketData, symbol: str, S: float, exp: str, dte: int,
                  strikes_avail: Iterable[float], r: float, n_strikes: int = 7) -> Surface:
    T = dte / 365.0
    atm = min(strikes_avail, key=lambda k: abs(k - S))
    step = max(round(S * 0.0065), 1)
    wanted = sorted({min(strikes_avail, key=lambda k: abs(k - (atm + i * step)))
                     for i in range(-(n_strikes // 2), n_strikes // 2 + 1)})
    surf = Surface(S=S, T=T, r=r)
    print(f"  Άντληση {len(wanted)*2} τιμών από historical bars "
          f"(streaming quotes μη διαθέσιμα)...")
    for K in wanted:
        for right in ("P", "C"):
            c = Option(symbol, exp, K, right, "SMART", tradingClass=symbol)
            if not md.ib.qualifyContracts(c):
                continue
            qt = md.quote(c)
            if qt:
                surf.quotes[(K, right)] = qt
    surf.recover_forward()
    surf.solve_ivs()
    surf.fit_skew()
    return surf


# ════════════════════════════════════════════════════════════════════════════
#  8. ΕΝΤΟΛΕΣ
# ════════════════════════════════════════════════════════════════════════════

def cmd_analyze(args) -> tuple:
    ib = connect(args.port, args.client_id)
    md = MarketData(ib)
    try:
        und = Stock(args.symbol, "SMART", "USD")
        ib.qualifyContracts(und)

        print(f"\n{'='*78}\n  {args.symbol}  —  ανάλυση μεταβλητότητας κατά Natenberg\n{'='*78}")
        acct = ib.managedAccounts()[0]
        vals = {v.tag: v.value for v in ib.accountSummary(acct)}
        print(f"Λογαριασμός {acct} (paper)   NetLiq ${float(vals.get('NetLiquidation',0)):,.2f}")

        hist = md.daily_history(und, "10 Y")
        S = hist["c"][-1]
        print(f"{args.symbol} = {S}   ({len(hist['c'])} ημερήσια bars, "
              f"{hist['dates'][0][:10]} → {hist['dates'][-1][:10]})")

        print(f"\n── Realized volatility (Κεφ. 4) {'─'*44}")
        print(f"{'παράθυρο':>10} {'close-close':>12} {'Parkinson':>11} {'Garman-Klass':>13}")
        for w in (10, 20, 30, 60, 120, 252):
            cc = close_to_close_vol(hist["c"][-(w + 1):])
            pk = parkinson_vol(hist["h"][-w:], hist["l"][-w:])
            gk = garman_klass_vol(hist["o"][-w:], hist["h"][-w:], hist["l"][-w:], hist["c"][-w:])
            print(f"{w:>8}d {cc*100:11.2f}% {pk*100:10.2f}% {gk*100:12.2f}%")
        cc30 = close_to_close_vol(hist["c"][-31:])
        pk30 = parkinson_vol(hist["h"][-30:], hist["l"][-30:])
        if pk30 < cc30 * 0.85:
            print(f"  ! Parkinson πολύ κάτω από close-to-close: η κίνηση γίνεται στα "
                  f"ανοίγματα (gap risk), όχι ενδοσυνεδριακά.")

        exp, chain, dte = pick_expiration(ib, und, args.dte)
        print(f"\n── IV surface: λήξη {exp} ({dte} DTE) {'─'*36}")
        surf = build_surface(md, args.symbol, S, exp, dte, chain.strikes, args.rate)
        if len(surf.ivs) < 4:
            print("Δεν συγκεντρώθηκαν αρκετές τιμές. Έλεγξε ώρα αγοράς / pacing.")
            return None, None, None

        print(f"\n  Forward από put-call parity: F = {surf.F:.3f}  (spot {S})")
        print(f"  => implied carry r-q = {log(surf.F/S)/surf.T:+.3%}, "
              f"υπονοούμενο q = {surf.q:+.3%}")
        print(f"\n{'strike':>7} {'bid':>7} {'ask':>7} {'mid':>7} {'spr%':>6} "
              f"{'IV put':>8} {'IV call':>8} {'Δ(pt)':>7}")
        for K in sorted({k for k, _ in surf.quotes}):
            p, c = surf.quotes.get((K, "P")), surf.quotes.get((K, "C"))
            ivp, ivc = surf.ivs.get((K, "P")), surf.ivs.get((K, "C"))
            otm = p if K < surf.F else c
            if not otm:
                continue
            dd = abs(ivp - ivc) * 100 if ivp and ivc else float("nan")
            print(f"{K:7.0f} {otm.bid:7.2f} {otm.ask:7.2f} {otm.mid:7.2f} "
                  f"{otm.spread_pct*100:5.1f}% "
                  f"{(ivp*100 if ivp else float('nan')):7.2f}% "
                  f"{(ivc*100 if ivc else float('nan')):7.2f}% {dd:6.2f}")
        worst = max((abs(surf.ivs[(K,'P')] - surf.ivs[(K,'C')])
                     for K in {k for k,_ in surf.quotes}
                     if (K,'P') in surf.ivs and (K,'C') in surf.ivs), default=0)
        print(f"  μέγιστη ασυμφωνία put/call IV: {worst*100:.2f} μονάδες "
              f"({'εντάξει' if worst < 0.01 else 'προσοχή: έλεγξε r/q'})")

        a0, a1, a2 = surf.fit
        print(f"\n  skew fit: IV(x) = {a0:.4f} {a1:+.4f}·x {a2:+.4f}·x²   "
              f"(x = ln(K/F)/√T)")
        print(f"  ATM IV = {surf.atm_iv*100:.2f}%  →  σ_{dte}d = {surf.sigma_T*100:.2f}% "
              f"= {surf.sigma_T*surf.F:.1f} μονάδες")
        sk, pk_, ck_ = surf.skew_25d()
        if sk is not None:
            print(f"  25-delta skew = {sk*100:+.2f} vol points "
                  f"[{pk_[2]:.0f}P Δ={pk_[1]:+.2f} vs {ck_[2]:.0f}C Δ={ck_[1]:+.2f}]")

        print(f"\n── Η πύλη: υπάρχει edge; (Κεφ. 14) {'─'*39}")
        edge = volatility_edge(hist, surf.atm_iv, horizon=min(dte, 60))
        print(f"  τρέχον realized ({30}d)      : {edge.current_rv*100:6.2f}%  "
              f"(εκατοστημόριο {edge.percentile_of_rv:.0f} της 10ετίας)")
        print(f"  implied (ATM)                : {edge.implied*100:6.2f}%")
        print(f"  ΑΦΕΛΗΣ διαφορά               : {(edge.implied-edge.current_rv)*100:+6.2f} μονάδες  ← ΜΗΝ το εμπιστευτείς")
        print(f"  forward realized, σε όμοιο καθεστώς:")
        print(f"      μέσος {edge.forecast_mean*100:.2f}%   διάμεσος {edge.forecast_median*100:.2f}%")
        print(f"  ΠΡΑΓΜΑΤΙΚΟ edge              : {edge.edge_points:+6.2f} μονάδες "
              f"± {edge.stderr_points:.2f}  (t = {edge.t_stat:+.2f})")
        print(f"  95% CI                       : [{edge.ci[0]:+.2f} , {edge.ci[1]:+.2f}] μονάδες")
        print(f"  το realized ξεπέρασε το implied στο {edge.pct_exceeding:.1f}% των περιπτώσεων")
        print(f"  ανεξάρτητες παρατηρήσεις     : {edge.n_eff:.0f}")
        verdict = ("ΥΠΑΡΚΤΟ EDGE" if edge.significant else
                   "ΚΑΝΕΝΑ ΣΤΑΤΙΣΤΙΚΑ ΔΙΑΚΡΙΤΟ EDGE")
        print(f"\n  >>> {verdict} <<<")
        if not edge.significant:
            print("      Το implied είναι σωστά τιμολογημένο. Κάθε δομή εδώ είναι\n"
                  "      τζόγος μείον προμήθειες. Natenberg Κεφ. 9: αν δεν ξέρεις\n"
                  "      πού είναι το edge σου, δεν έχεις.")

        print(f"\n── Δομές, με πλήρη κόστη {'─'*50}")
        rets = _conditional_returns(hist, min(dte, 60))
        print(f"  δείγμα: {len(rets)} παράθυρα {min(dte,60)} ημερών από όμοιο καθεστώς, "
              f"χωρίς το drift")
        results = [evaluate_structure(n, lg, surf, rets) for n, lg in candidate_structures(surf)]
        results.sort(key=lambda x: -x.ev_on_risk)
        print(f"\n{'δομή':<42} {'credit':>8} {'EV':>8} {'win%':>6} {'p5':>8} "
              f"{'χειρότερο':>10} {'95% CI':>18}")
        for x in results:
            flag = " *" if x.significant else ""
            print(f"{x.name:<42} {x.net_credit:8.0f} {x.ev:+8.1f} {x.win_rate:5.1f}% "
                  f"{x.p5:+8.0f} {x.worst:+10.0f} "
                  f"[{x.ci[0]:+7.0f},{x.ci[1]:+7.0f}]{flag}")
        print("\n  * = το κάτω άκρο του 95% CI είναι θετικό (σπάνιο, και σωστά).")
        print("  Πρόσεξε πόσες δομές έχουν win rate >70% και ΑΡΝΗΤΙΚΟ EV. Αυτή είναι\n"
              "  η παγίδα του πουλητή volatility: συχνά κερδίζεις λίγα, σπάνια χάνεις πολλά.")
        return surf, edge, results
    finally:
        ib.disconnect()


def _conditional_returns(hist: dict, horizon: int, lookback: int = 30,
                         band: float = 0.025) -> list:
    """Αποδόσεις από παράθυρα που ξεκίνησαν σε όμοιο καθεστώς μεταβλητότητας,
    με το drift αφαιρεμένο (μην προεξοφλείς ότι η ανοδική αγορά επαναλαμβάνεται)."""
    c = hist["c"]
    cur = close_to_close_vol(c[-lookback - 1:])
    lo, hi = max(0.01, cur - band), cur + band
    out = []
    for i in range(lookback + 1, len(c) - horizon):
        rv = close_to_close_vol(c[i - lookback - 1:i + 1])
        if rv and lo <= rv <= hi:
            out.append(c[i + horizon] / c[i] - 1)
    if len(out) < 100:
        out = [c[i + horizon] / c[i] - 1 for i in range(len(c) - horizon)]
    mu = st.mean(out)
    return [x - mu for x in out]


def cmd_positions(args) -> None:
    ib = connect(args.port, args.client_id)
    md = MarketData(ib)
    try:
        acct = ib.managedAccounts()[0]
        vals = {v.tag: v.value for v in ib.accountSummary(acct)}
        print(f"\nΛογαριασμός {acct}")
        for k in ("NetLiquidation", "TotalCashValue", "AvailableFunds", "BuyingPower"):
            if k in vals:
                print(f"  {k:<18} ${float(vals[k]):>14,.2f}")

        pos = ib.positions()
        if not pos:
            print("\nΚαμία ανοιχτή θέση.")
            return
        print(f"\n{'σύμβαση':<26} {'ποσ.':>6} {'κόστος':>11} {'τιμή':>9} "
              f"{'αξία':>11} {'P&L':>11}")
        total = 0.0
        for p in pos:
            qt = md.quote(p.contract) if p.contract.secType == "OPT" else None
            mult = float(p.contract.multiplier or 1)
            if qt:
                val = qt.mid * p.position * mult
                pnl = val - p.avgCost * p.position
                total += pnl
                print(f"{p.contract.localSymbol:<26} {p.position:6.0f} "
                      f"{p.avgCost:11.2f} {qt.mid:9.2f} {val:11.2f} {pnl:+11.2f}")
            else:
                print(f"{p.contract.localSymbol:<26} {p.position:6.0f} "
                      f"{p.avgCost:11.2f} {'—':>9} {'—':>11} {'—':>11}")
        print(f"{'ΣΥΝΟΛΟ':<26} {'':>6} {'':>11} {'':>9} {'':>11} {total:+11.2f}")

        oo = ib.reqAllOpenOrders()
        if oo:
            print(f"\nΑνοιχτές εντολές ({len(oo)}):")
            for t in oo:
                print(f"  {t.contract.localSymbol:<26} {t.order.action} "
                      f"{t.order.totalQuantity} {t.order.orderType} "
                      f"{t.orderStatus.status}")
            print("  (τα LIMIT δεν γεμίζουν χωρίς market data — θα μείνουν εκεί)")
    finally:
        ib.disconnect()


def cmd_trade(args) -> None:
    """Εκτελεί ΜΟΝΟ αν η πύλη edge ανοίξει. Με --force παρακάμπτεται."""
    now = dt.datetime.now(ET)
    if not (now.weekday() < 5 and dt.time(9, 35) <= now.time() <= dt.time(15, 45)):
        print(f"Ώρα Νέας Υόρκης {now:%H:%M %a}. Εκτός παραθύρου διαπραγμάτευσης "
              f"(09:35–15:45 καθημερινές).")
        print("Market orders εκτός ωραρίου γεμίζουν στο άνοιγμα, όπου τα spreads "
              "είναι τα χειρότερα της ημέρας. Διακοπή.")
        return

    surf, edge, results = cmd_analyze(args)
    if surf is None:
        return
    if not edge.significant and not args.force:
        print("\nΔΕΝ ΜΠΑΙΝΕΙ ΘΕΣΗ: η πύλη edge είναι κλειστή.")
        print("Αν θέλεις να μπεις ούτως ή άλλως: --force (και ξέρεις ότι τζογάρεις).")
        return

    best = next((x for x in results if x.significant), None) or results[0]
    print(f"\nΕπιλογή: {best.name}")
    print(f"  EV {best.ev:+.1f}$  ρίσκο {best.max_risk:.0f}$  CI [{best.ci[0]:+.0f},{best.ci[1]:+.0f}]")

    ib = connect(args.port, args.client_id + 1)
    try:
        acct = ib.managedAccounts()[0]
        netliq = float({v.tag: v.value for v in ib.accountSummary(acct)}
                       .get("NetLiquidation", 0))
        qty = max(1, int(netliq * args.risk_pct / 100 / best.max_risk))
        qty = min(qty, args.max_contracts)
        print(f"  Μέγεθος: {qty} × (ρίσκο {args.risk_pct}% του NetLiq "
              f"${netliq:,.0f} = ${netliq*args.risk_pct/100:,.0f})")

        und = Stock(args.symbol, "SMART", "USD")
        ib.qualifyContracts(und)
        exp, _, _ = pick_expiration(ib, und, args.dte)
        if input("\nΕκτέλεση με MARKET orders; (yes/no) ").strip().lower() != "yes":
            print("Ακυρώθηκε.")
            return
        for lg in best.legs:
            c = Option(args.symbol, exp, lg.K, lg.right, "SMART", tradingClass=args.symbol)
            if not ib.qualifyContracts(c):
                print(f"  ! δεν αναγνωρίστηκε {lg.K}{lg.right}")
                continue
            action = "BUY" if lg.qty > 0 else "SELL"
            tr = ib.placeOrder(c, MarketOrder(action, abs(lg.qty) * qty))
            ib.sleep(3)
            print(f"  {action:<4} {abs(lg.qty)*qty} {c.localSymbol}  "
                  f"→ {tr.orderStatus.status} @ {tr.orderStatus.avgFillPrice or '—'}")
        ib.sleep(2)
        print("\nΘέσεις μετά:")
        for p in ib.positions():
            print(f"  {p.contract.localSymbol:<26} {p.position:6.0f} @ {p.avgCost:.2f}")
    finally:
        ib.disconnect()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["analyze", "positions", "trade"])
    ap.add_argument("--symbol", default="SPY")
    ap.add_argument("--dte", type=int, default=30, help="στόχος ημερών ως τη λήξη")
    ap.add_argument("--rate", type=float, default=0.041, help="επιτόκιο άνευ κινδύνου")
    ap.add_argument("--port", type=int, default=7497, help="7497 paper, 7496 live")
    ap.add_argument("--client-id", type=int, default=90)
    ap.add_argument("--risk-pct", type=float, default=0.5,
                    help="%% του NetLiq σε κίνδυνο ανά θέση")
    ap.add_argument("--max-contracts", type=int, default=5)
    ap.add_argument("--force", action="store_true",
                    help="εκτέλεση ακόμη κι αν δεν υπάρχει στατιστικό edge")
    args = ap.parse_args()

    {"analyze": cmd_analyze, "positions": cmd_positions, "trade": cmd_trade}[args.command](args)


if __name__ == "__main__":
    main()
