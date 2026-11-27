# -*- coding: utf-8 -*-
"""
earnings_vol_scanner.py
=======================

Μετράει αν το implied move πριν από earnings είναι ακριβό ή φτηνό σε σχέση με
τις ΠΡΑΓΜΑΤΙΚΕΣ ιστορικές αντιδράσεις, με πραγματικά bid/ask και προμήθειες μέσα.

Natenberg, "Option Volatility & Pricing":
  σ.299  «there is no guarantee that the marketplace will have the correct
         implied volatility» — ΑΛΛΑ στην ίδια παράγραφο: οι αγορές τα βρίσκουν
         σωστά πάνω σε ΠΟΛΛΑ γεγονότα, όχι σε ΕΝΑ. Το earnings είναι ένα
         γεγονός. Άρα το edge υπάρχει μόνο στο σύνολο N trades, ποτέ στο επόμενο.
  σ.196  (Liquidity) — το υποκεφάλαιο που ακυρώνει τα 3/4 αυτού του scan.
  σ.148  (Time Spread) — η εναλλακτική δομή όταν δεν θες γυμνό short straddle.

ΤΙ ΒΡΕΘΗΚΕ  (τρέξιμο 2026-11-02, 40 ονόματα, εβδομάδα 2-6/11/2026)
------------------------------------------------------------------
1. Η λίστα "Highest Volatility" της Earnings Whispers ΔΕΝ είναι τοποθετήσιμη.
   Το "Options Implied Move" της βγαίνει από MID. Σε αυτά τα ονόματα η αγορά
   είναι μη-ποσοτήσιμη και το mid είναι φαντασία:
       ZVRA 135%  ARLO 128%  FTK 118%  CLNE 86%  XPOF 84%  LZ 83%  GTM 81%
   Μόλις πουλήσεις στο bid αντί στο mid, το edge εξαφανίζεται ή γυρίζει αρνητικό.

2. Το "Average Move" της ίδιας λίστας ΔΕΝ επαληθεύεται. Είναι μέσος όρος με
   n~8-12 και τον κυριαρχεί μία ουρά:
       AGL   εικόνα 68.7%  ->  πραγματικό mean 25.5%, MEDIAN 16.1%  (ένα +117.8%)
       FSLY  εικόνα 33.4%  ->  26.1% / 23.6%
       IOVA  εικόνα 29.9%  ->  19.4% / 16.9%
       MYGN  εικόνα 29.2%  ->  19.3% / 16.5%
   Πάντα υπολόγισέ το μόνος. Πάντα δες και τη διάμεσο δίπλα στον μέσο.

3. Το πραγματικό, τοποθετήσιμο premium είναι στα ΡΕΥΣΤΑ ονόματα της λίστας
   "Most Anticipated" — μικρότερο edge, αλλά spreads 4-14% αντί 80-135%:
       HUM   πουλάς 8.6%  vs πραγματικό move 6.2%   (9/12 κάτω)
       NET   πουλάς 14.1% vs 11.4%                  (9/12)
       DDOG  πουλάς 15.3% vs 12.1%                  (8/12)
       MRNA  πουλάς  9.7% vs  7.3%                  (9/12)
       QCOM  πουλάς  9.1% vs  6.7%                  (11/12)
       MCD   πουλάς  3.5% vs  2.2%                  (12/12 — ποτέ πάνω από 4.8%)
   Δηλαδή ακριβώς το αντίστροφο από εκεί που κοιτάει η πρώτη εικόνα.

4. Μοναδικό καθαρό LONG: FSLY. Κόστος αγοράς 20.1% του spot, πραγματικό
   mean 26.1% ΚΑΙ median 23.6% — περνάει και με τα δύο μέτρα, 7/12 ιστορικά
   κερδοφόρο, ζημιά φραγμένη στο premium.

ΠΑΓΙΔΑ ΠΟΥ ΚΟΣΤΙΣΕ (μη την ξαναπατήσεις)
-----------------------------------------
Το AGL έδειχνε EV_long +338 και ήταν ΑΚΥΡΟ: δεν έχει weekly, η πρώτη λήξη μετά
τα earnings (4/11) είναι 20/11. Το straddle περιείχε 18 μέρες diffusive vol,
και το συνέκρινα με μονοήμερο event move. Έλεγχος λήξης ΠΡΙΝ από το EV.
Ομοίως το SHOP κόπηκε: Τρίτη BMO, η market order θα γέμιζε ΜΕΤΑ την ανακοίνωση.

ΘΕΣΕΙΣ ΠΟΥ ΑΝΟΙΧΤΗΚΑΝ  (paper DUR232901, 2026-11-02 23:2x, λήξη όλα 20261106)
-----------------------------------------------------------------------------
  SHORT straddle x2:  MCD 265 | QCOM 162.5 | HUM 410 | MRNA 220
                      NET 265 | UBER 67    | DDOG 215
  LONG  straddle x3:  FSLY 20.5
  Αναμενόμενο συνολικό EV ~ +$8.0k. Χειρότερη ιστορική ταυτόχρονη έκβαση
  (κάθε όνομα στο max move του) ~ -$23k, δηλ. -2.3% του NetLiq.
  MARKET orders (το paper δεν γεμίζει limit) -> πληρώνεται όλο το spread,
  και αυτό είναι ήδη μέσα στους παραπάνω υπολογισμούς.

ΠΕΡΙΟΡΙΣΜΟΙ
-----------
* n=12 earnings ανά όνομα. Η ουρά ΔΕΝ είναι εκτιμημένη - το γυμνό short straddle
  έχει θεωρητικά απεριόριστη ζημιά (Natenberg σ.148). Μικρό size, πολλά ονόματα.
* Σκανάρισα 40 ονόματα και κράτησα τα καλύτερα. Family-wise σφάλμα ΔΕΝ έχει
  υπολογιστεί. Το αποτέλεσμα μιας εβδομάδας δεν αποδεικνύει τίποτα.
* Paper χωρίς market data: όλες οι τιμές από historical 1-min BID/ASK bars.

Χρήση:  python earnings_vol_scanner.py      (χρειάζεται TWS paper στο 7497)
"""
import os, json, math, datetime as dt, statistics as st
os.environ.setdefault('CURL_CA_BUNDLE', os.path.abspath('win_ca.pem'))
os.environ.setdefault('SSL_CERT_FILE', os.path.abspath('win_ca.pem'))
import yfinance as yf
from ib_insync import IB, Stock, Option

COMM = 0.65                       # $/contract/leg
TODAY = dt.date(2026, 11, 2)

# εικόνα 1 (high-vol, μικρά) + εικόνα 2 (most anticipated, ρευστά) — ό,τι βγάζει Τρίτη ή μετά
SMALL = "ANGI LMB FTK ZVRA AGL ZVIA LZ EOLS FSLY GTM LMAT MYGN RRGB MNTN HNST XPOF CCOI ASPN IOVA AMN QNT BLND CLNE VYX ARLO GOGO".split()
LIQ   = "AMD SHOP QCOM ARM APP UBER DDOG CVS MCD ABNB NET TEAM CELH CAVA ANET BKNG AMGN MRNA CHTR HUM".split()
UNIV  = [(t,'small') for t in SMALL] + [(t,'liq') for t in LIQ]

def earnings_profile(tkr):
    """επιστρέφει (next_earnings_date, is_amc, [ιστορικά |moves|])"""
    y = yf.Ticker(tkr)
    ed = y.get_earnings_dates(limit=40)
    if ed is None or ed.empty: return None
    px = y.history(period='6y', auto_adjust=False)
    if px.empty: return None
    px.index = px.index.tz_localize(None).normalize()
    closes = px['Close']
    dates  = list(closes.index)

    nxt, nxt_amc = None, True
    moves = []
    for ts in ed.index:
        d   = ts.tz_convert('America/New_York')
        day = d.date(); amc = d.hour >= 12
        if day > TODAY:
            if nxt is None or day < nxt: nxt, nxt_amc = day, amc
            continue
        # move = close πριν -> close μετά την αντίδραση
        ad = dt.datetime(day.year, day.month, day.day)
        idx = [i for i,x in enumerate(dates) if x >= ad]
        if not idx: continue
        i = idx[0]
        a, b = (i, i+1) if amc else (i-1, i)
        if a < 0 or b >= len(dates): continue
        try: moves.append(abs(closes.iloc[b]/closes.iloc[a] - 1))
        except Exception: pass
    return nxt, nxt_amc, closes.iloc[-1], moves[:12]

def atm_straddle(ib, tkr, spot, earn_day):
    s = Stock(tkr,'SMART','USD')
    if not ib.qualifyContracts(s): return None
    ps = ib.reqSecDefOptParams(s.symbol,'',s.secType,s.conId)
    row = next((r for r in ps if r.exchange=='SMART' and r.strikes and r.expirations), None)
    if not row: return None
    exps = sorted(e for e in row.expirations if dt.datetime.strptime(e,'%Y%m%d').date() >= earn_day)
    if not exps: return None
    exp = exps[0]
    K = min(row.strikes, key=lambda k: abs(k-spot))
    legs = {}
    for right in ('C','P'):
        o = Option(tkr, exp, K, right, 'SMART', currency='USD')
        if not ib.qualifyContracts(o): return None
        q = {}
        for what in ('BID','ASK'):
            try:
                b = ib.reqHistoricalData(o,'','1 D','1 min',what,True)
                q[what] = b[-1].close if b else None
            except Exception: q[what] = None
        if not q['BID'] or not q['ASK'] or q['ASK'] < q['BID']: return None
        legs[right] = (q['BID'], q['ASK'], o)
    return dict(exp=exp, K=K,
                bid=legs['C'][0]+legs['P'][0], ask=legs['C'][1]+legs['P'][1],
                call=legs['C'][2], put=legs['P'][2])

ib = IB(); ib.connect('127.0.0.1',7497,clientId=81,timeout=20)
out = []
for tkr, grp in UNIV:
    try:
        pr = earnings_profile(tkr)
        if not pr: print(f'{tkr:6} no earnings data'); continue
        nxt, amc, spot, moves = pr
        if nxt is None or nxt > TODAY + dt.timedelta(days=5) or len(moves) < 6:
            print(f'{tkr:6} skip (next={nxt} n={len(moves)})'); continue
        s = atm_straddle(ib, tkr, spot, nxt)
        if not s: print(f'{tkr:6} no straddle quote'); continue
        mu   = st.mean(moves); med = st.median(moves)
        mid  = (s['bid']+s['ask'])/2
        imp  = mid/spot
        cost_buy  = s['ask']/spot
        cred_sell = s['bid']/spot
        ev_long  = 100*(spot*mu - s['ask']) - 2*COMM
        ev_short = 100*(s['bid'] - spot*mu) - 2*COMM
        out.append(dict(tkr=tkr,grp=grp,earn=str(nxt),amc=amc,spot=round(spot,2),exp=s['exp'],K=s['K'],
            bid=s['bid'],ask=s['ask'],sprd_pct=round(100*(s['ask']-s['bid'])/mid,1),
            imp=round(100*imp,1),cost_buy=round(100*cost_buy,1),cred_sell=round(100*cred_sell,1),
            avg=round(100*mu,1),med=round(100*med,1),n=len(moves),
            ev_long=round(ev_long,1),ev_short=round(ev_short,1),
            moves=[round(100*m,1) for m in moves]))
        print(f"{tkr:6} {grp:5} {str(nxt)} K={s['K']:<8} bid/ask {s['bid']:.2f}/{s['ask']:.2f}  imp {100*imp:5.1f}%  avg {100*mu:5.1f}% (n={len(moves)})  EVl {ev_long:8.1f}  EVs {ev_short:8.1f}")
    except Exception as e:
        print(f'{tkr:6} ERR {type(e).__name__}: {e}')
json.dump(out, open('scan.json','w'), indent=1)
ib.disconnect(); print('\nsaved', len(out))
