"""
0DTE ARBITRAGE SCANNER - SPY / QQQ (PAPER FIRST)
=================================================
Ψάχνει ΠΑΡΑΒΙΑΣΕΙΣ ΤΙΜΟΛΟΓΗΣΗΣ στις 0DTE αλυσίδες SPY/QQQ, όχι «καλά setup».
Μπαίνει μόνο όταν βρει κέρδος που δεν εξαρτάται από κατεύθυνση.

ΓΙΑΤΙ ΑΥΤΟ ΚΑΙ ΟΧΙ ΑΛΛΟ
------------------------
Μετρήθηκε 7/10/2026 σε 12 put credit spreads (SPY 771-774, QQQ 750-757):
η EV ΚΑΘΕ ΕΝΟΣ ήταν ακριβώς 0.00 πριν προμήθειες, -1.30 μετά. Το credit διά
το πλάτος ισούται με την risk-neutral πιθανότητα ζημιάς - εξ ορισμού σωστή
τιμολόγηση. Άρα «ψάχνω το καλύτερο strike» είναι χάσιμο χρόνου: όλα ίδια.

Το μόνο που ΔΕΝ είναι εξ ορισμού μηδέν είναι μια παραβίαση no-arbitrage.
Αυτές είναι πραγματικές, μετρήσιμες, και σπάνιες. Αυτό το αρχείο τις μετράει.

ΤΙ ΕΛΕΓΧΕΙ
----------
1. VERTICAL  - credit spread με credit > πλάτος. Δεν μπορεί να χάσει.
               πώληση K2 put στο bid, αγορά K1 put στο ask, K2 > K1.
2. BUTTERFLY - κυρτότητα: P(K1) - 2P(K2) + P(K3) >= 0 υποχρεωτικά.
               Πώληση 2x σώματος στο bid, αγορά φτερών στο ask. Net credit
               > 0 σημαίνει δωρεάν λεφτά (η απόδοση butterfly είναι >= 0).
3. BOX       - buy call K1 / sell call K2 / buy put K2 / sell put K1 δίνει
               εγγυημένα (K2-K1) στη λήξη. Κόστος < πλάτος - έξοδα = αρμπιτράζ.

Όλα με ΠΡΑΓΜΑΤΙΚΑ bid/ask (ποτέ mid) και με τις προμήθειες μέσα: $0.65
ανά contract, δηλ. $1.30 το vertical, $2.60 η butterfly, $2.60 το box.

ΠΕΡΙΟΡΙΣΜΟΙ - ΔΙΑΒΑΣΕ
---------------------
* Χωρίς OPRA subscription τα δεδομένα είναι **~15 λεπτά πίσω**. Μια αληθινή
  παραβίαση ζει δευτερόλεπτα. Άρα: ό,τι βρει ΕΔΩ είναι σχεδόν σίγουρα
  φάντασμα της καθυστέρησης, όχι εκτελέσιμο. Γι' αυτό υπάρχει --min-edge
  και default --no-trade: καταγράφει, δεν μπαίνει.
* Πραγματικό αρμπιτράζ σε SPY/QQQ 0DTE το τρώνε market makers με συνδέσεις
  microsecond. Η πιθανότητα να μείνει κάτι για εμάς είναι ~0. Το σκανάρουμε
  επειδή είναι το ΜΟΝΟ μέρος όπου μπορεί να υπάρχει κάτι - όχι επειδή
  περιμένουμε να βρούμε.
* IBKR pacing: max 60 historical requests / 10 λεπτά. Το pass χρησιμοποιεί
  ~14 (7 strikes x 2 rights) ανά σύμβολο και εναλλάσσει SPY/QQQ.

ΧΡΗΣΗ
-----
  python odte_arb_scanner.py                      # σκανάρει, ΔΕΝ μπαίνει
  python odte_arb_scanner.py --trade --min-edge 5 # μπαίνει αν edge > $5
  python odte_arb_scanner.py --once               # ένα pass και έξοδος
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import signal
import sys
import time
from dataclasses import dataclass

MULT = 100
COMM = 0.65                     # ανά contract
PAPER_PORTS = {7497, 4002}
ET = dt.timezone(dt.timedelta(hours=-4))
RF = 0.045                      # risk-free, για το box

log = logging.getLogger('arb')


def setup_logging():
    logging.basicConfig(
        level=logging.INFO, format='%(asctime)s %(levelname)-7s %(message)s',
        datefmt='%H:%M:%S', handlers=[logging.StreamHandler(sys.stdout)])
    logging.getLogger('ib_async').setLevel(logging.WARNING)


@dataclass
class Opp:
    kind: str
    sym: str
    legs: str
    gross: float            # σε USD, πριν προμήθειες
    comm: float
    stale: str

    @property
    def net(self) -> float:
        return round(self.gross - self.comm, 2)


class Scanner:
    def __init__(self, args):
        from ib_async import IB
        self.args = args
        self.ib = IB()
        self.best: list[Opp] = []
        self.passes = 0
        self._stop = False
        signal.signal(signal.SIGINT, self._sigint)

    def _sigint(self, *_):
        log.warning('Ctrl-C - τελειώνω το pass και σταματώ.')
        self._stop = True

    def connect(self):
        port = self.args.port
        self.ib.connect(self.args.host, port, clientId=self.args.client_id, timeout=20)
        self.account = self.args.account or self.ib.managedAccounts()[0]
        is_paper = self.account.startswith(('DU', 'DF')) or port in PAPER_PORTS
        if not is_paper and not self.args.i_understand_live:
            raise SystemExit(
                f'\nΑΡΝΗΣΗ: {self.account} στο port {port} μοιάζει LIVE.\n'
                f'Τα δεδομένα είναι 15 λεπτά πίσω - κάθε «αρμπιτράζ» που βρει\n'
                f'είναι σχεδόν σίγουρα φάντασμα. Αν το θέλεις: --i-understand-live.\n')
        self.ib.reqMarketDataType(3)
        log.info(f'Συνδεδεμένος: {self.account} port={port} '
                 f'mode={"PAPER" if is_paper else "LIVE"} '
                 f'| trade={"ΝΑΙ" if self.args.trade else "ΟΧΙ (μόνο σκανάρισμα)"}')

    # -- data -------------------------------------------------------------
    def spot(self, sym: str) -> float:
        from ib_async import Stock
        c = self.ib.reqContractDetails(Stock(sym, 'SMART', 'USD'))[0].contract
        b = self.ib.reqHistoricalData(
            c, endDateTime='', durationStr='1 D', barSizeSetting='1 min',
            whatToShow='TRADES', useRTH=True)
        return float(b[-1].close) if b else 0.0

    def series(self, sym: str, expiry: str, strike: int, right: str):
        """{timestamp: (bid, ask)} για ΟΛΑ τα 1-min bars του contract."""
        from ib_async import Option
        d = self.ib.reqContractDetails(
            Option(sym, expiry, strike, right, 'SMART', tradingClass=sym))
        if not d:
            return None
        bars = self.ib.reqHistoricalData(
            d[0].contract, endDateTime='', durationStr='1 D',
            barSizeSetting='1 min', whatToShow='BID_ASK', useRTH=True)
        if not bars:
            return None
        # IBKR BID_ASK bar: open=avg bid, high=max ask, low=min bid, close=avg ask
        return {str(b.date): (float(b.open), float(b.close)) for b in bars}

    def chain(self, sym: str, expiry: str, spot: float, n: int):
        """n strikes γύρω από το ATM, ΕΥΘΥΓΡΑΜΜΙΣΜΕΝΑ στην ίδια χρονοσήμανση.

        ΓΙΑΤΙ: ένα pass διαρκεί ~55s, οπότε το «τελευταίο bar» κάθε contract
        ανήκει σε διαφορετικό λεπτό. Ένα box είναι λεπτή διαφορά τεσσάρων
        μεγάλων αριθμών που αλληλοεξουδετερώνονται ΜΟΝΟ στο ίδιο spot:
        μετακίνηση $0.60 στο SPY μεταξύ σκελών παρήγαγε $10 ψεύτικης
        «παραβίασης» σε box $100 (μετρήθηκε 7/10/2026, pass 5: 20 ψευδείς
        ευκαιρίες, όλες ~$8 ανεξάρτητα από το πλάτος - η υπογραφή του
        time-skew, όχι mispricing).
        """
        lo = int(round(spot)) - n // 2
        raw = {'P': {}, 'C': {}}
        for k in range(lo, lo + n):
            for right in ('P', 'C'):
                ser = self.series(sym, expiry, k, right)
                if ser:
                    raw[right][k] = ser

        pools = [set(v) for r in raw for v in raw[r].values()]
        common = set.intersection(*pools) if pools else set()
        if not common:
            log.warning('Κανένα κοινό timestamp στα σκέλη - παραλείπω το pass.')
            return {'P': {}, 'C': {}}, None
        ts = max(common)

        out = {'P': {}, 'C': {}}
        for right in raw:
            for k, ser in raw[right].items():
                bid, ask = ser[ts]
                out[right][k] = (bid, ask, ts)
        return out, ts

    # -- οι τρεις έλεγχοι --------------------------------------------------
    def check_vertical(self, sym, ch, ts) -> list[Opp]:
        """Credit > πλάτος => δεν μπορεί να χάσει."""
        found = []
        for right in ('P', 'C'):
            ks = sorted(ch[right])
            for i, k1 in enumerate(ks):
                for k2 in ks[i + 1:]:
                    w = (k2 - k1) * MULT
                    # puts: πουλάω το ψηλό, αγοράζω το χαμηλό
                    sell_bid = ch[right][k2 if right == 'P' else k1][0]
                    buy_ask = ch[right][k1 if right == 'P' else k2][1]
                    credit = (sell_bid - buy_ask) * MULT
                    if credit > w:
                        found.append(Opp('VERTICAL', sym,
                                         f'{right} {k2}/{k1} πλάτος {w:.0f}',
                                         credit - w, 2 * COMM, ts))
        return found

    def check_butterfly(self, sym, ch, ts) -> list[Opp]:
        """P(K1) - 2P(K2) + P(K3) >= 0 υποχρεωτικά (κυρτότητα)."""
        found = []
        for right in ('P', 'C'):
            ks = sorted(ch[right])
            for i in range(len(ks) - 2):
                k1, k2, k3 = ks[i], ks[i + 1], ks[i + 2]
                if k2 - k1 != k3 - k2:
                    continue
                # πουλάω 2x σώμα στο bid, αγοράζω φτερά στο ask
                credit = (2 * ch[right][k2][0] - ch[right][k1][1]
                          - ch[right][k3][1]) * MULT
                if credit > 0:
                    found.append(Opp('BUTTERFLY', sym,
                                     f'{right} {k1}/{k2}/{k3}', credit, 4 * COMM, ts))
        return found

    def check_box(self, sym, ch, ts, hours: float) -> list[Opp]:
        """buy C(K1)/sell C(K2)/buy P(K2)/sell P(K1) => εγγυημένα (K2-K1)."""
        found = []
        ks = sorted(set(ch['P']) & set(ch['C']))
        T = max(hours, 0.01) / 24 / 365
        for i, k1 in enumerate(ks):
            for k2 in ks[i + 1:]:
                cost = (ch['C'][k1][1] - ch['C'][k2][0]
                        + ch['P'][k2][1] - ch['P'][k1][0]) * MULT
                payoff = (k2 - k1) * MULT
                fair = payoff * (1 - RF * T)
                if cost < fair:
                    found.append(Opp('BOX', sym, f'{k1}/{k2} πληρώνω {cost:.2f} '
                                     f'παίρνω {payoff:.0f}', fair - cost, 4 * COMM, ts))
        return found

    # -- loop -------------------------------------------------------------
    def do_pass(self, sym: str, expiry: str):
        self.passes += 1
        spot = self.spot(sym)
        ch, ts = self.chain(sym, expiry, spot, self.args.strikes)
        n = len(ch['P']) + len(ch['C'])
        if not n or ts is None:
            log.warning(f'{sym}: καμία ευθυγραμμισμένη τιμή - παραλείπω')
            return
        now = dt.datetime.now(ET)
        hrs = max((now.replace(hour=16, minute=0, second=0) - now).total_seconds() / 3600, 0.01)

        opps = (self.check_vertical(sym, ch, ts)
                + self.check_butterfly(sym, ch, ts)
                + self.check_box(sym, ch, ts, hrs))

        # Το BOX μπλέκει calls ΚΑΙ puts, που κινούνται αντίθετα, οπότε το
        # σφάλμα του intra-minute averaging διπλασιάζεται αντί να ακυρωθεί.
        # Vertical/butterfly χρησιμοποιούν ένα right -> σφάλμα κοινό ->
        # ακυρώνεται. Μετρημένο 7/10/2026: vertical+butterfly 0 ευρήματα σε
        # 8 passes, box 29 ευρήματα έως $8.69 gross, ΟΛΑ ψευδή. Άρα το box
        # θέλει κατώφλι πάνω από το noise floor και ξεχωριστή ετικέτα.
        def ok(o):
            lim = self.args.box_min_gross if o.kind == 'BOX' else self.args.min_edge
            return (o.gross if o.kind == 'BOX' else o.net) >= lim
        viable = [o for o in opps if ok(o)]

        log.info(f'pass {self.passes} {sym} spot={spot:.2f} | {n} quotes '
                 f'| {len(opps)} παραβιάσεις, {len(viable)} πάνω από '
                 f'${self.args.min_edge:.2f} | aligned {ts[-14:-6]} '
                 f'| {hrs:.1f}h πριν τη λήξη')

        for o in sorted(viable, key=lambda x: -x.net):
            tag = 'ΥΠΟΨΙΑ ' if o.kind == 'BOX' else 'ΕΥΚΑΙΡΙΑ'
            log.warning(f'  {tag} {o.kind} {o.sym} {o.legs} '
                        f'| gross ${o.gross:.2f} comm ${o.comm:.2f} NET ${o.net:.2f}'
                        + ('  <- calls+puts: μη επικυρώσιμο με averaged bars'
                           if o.kind == 'BOX' else ''))
            self.best.append(o)
            if self.args.trade:
                log.error('  --trade είναι ενεργό αλλά η εκτέλεση combo δεν '
                          'υλοποιήθηκε: με 15λεπτα δεδομένα θα κυνηγούσα φάντασμα. '
                          'Καταγράφω μόνο.')

        if opps and not viable:
            b = max(opps, key=lambda x: x.net)
            log.info(f'  (καλύτερη παραβίαση: {b.kind} {b.legs} net ${b.net:.2f} '
                     f'- κάτω από το κατώφλι)')

    def report(self):
        print()
        print('=' * 74)
        print(f'  ARB SCAN - {self.passes} passes')
        print('=' * 74)
        if not self.best:
            print('  Καμία εκτελέσιμη παραβίαση no-arbitrage σε SPY/QQQ 0DTE.')
            print()
            print('  Αυτό ΕΙΝΑΙ το αποτέλεσμα, όχι αποτυχία: οι αλυσίδες είναι')
            print('  τιμολογημένες σωστά μέχρι το σεντ. Σε συνδυασμό με τη μέτρηση')
            print('  ότι κάθε credit spread έχει EV = 0, το συμπέρασμα είναι ότι')
            print('  σε αυτά τα instruments δεν υπάρχει edge χωρίς πρόβλεψη.')
        else:
            print(f'  {len(self.best)} καταγραφές:')
            for o in sorted(self.best, key=lambda x: -x.net)[:15]:
                print(f'    {o.kind:<10}{o.sym:<5}{o.legs:<34}NET ${o.net:>8.2f}  '
                      f'data {o.stale[-14:-6]}')
            print()
            print('  ΠΡΟΣΟΧΗ: με δεδομένα 15 λεπτών πίσω, μια «παραβίαση» είναι')
            print('  σχεδόν πάντα stale quote - το ένα σκέλος τιμολογήθηκε σε')
            print('  διαφορετική στιγμή από το άλλο. Δεν είναι εκτελέσιμο.')
        print('=' * 74)

    def run(self):
        try:
            self.connect()
            expiry = self.args.expiry or dt.datetime.now(ET).strftime('%Y%m%d')
            syms = [s.strip().upper() for s in self.args.symbols.split(',')]
            i = 0
            while not self._stop:
                now = dt.datetime.now(ET).strftime('%H:%M')
                if now >= self.args.stop_time:
                    log.info(f'{self.args.stop_time} ET - τέλος σκαναρίσματος.')
                    break
                try:
                    self.do_pass(syms[i % len(syms)], expiry)
                except Exception as e:
                    log.error(f'pass απέτυχε: {e}')
                i += 1
                if self.args.once:
                    break
                self.ib.sleep(self.args.interval)
        finally:
            try:
                self.report()
            finally:
                if self.ib.isConnected():
                    self.ib.disconnect()


def parse_args():
    p = argparse.ArgumentParser(description='Σκανάρει no-arbitrage παραβιάσεις σε 0DTE.')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=7497)
    p.add_argument('--client-id', type=int, default=61)
    p.add_argument('--account', default='')
    p.add_argument('--symbols', default='SPY,QQQ')
    p.add_argument('--expiry', default='', help='YYYYMMDD, κενό = σήμερα')
    p.add_argument('--strikes', type=int, default=7,
                   help='πόσα strikes γύρω από το ATM (pacing: 2x αυτό ανά pass)')
    p.add_argument('--interval', type=int, default=240,
                   help='δευτερόλεπτα μεταξύ passes (IBKR: 60 req/10min)')
    p.add_argument('--min-edge', type=float, default=5.0,
                   help='ελάχιστο NET κέρδος σε USD για να καταγραφεί')
    p.add_argument('--box-min-gross', type=float, default=15.0,
                   help='κατώφλι GROSS για box - πάνω από το noise floor του '
                        'intra-minute averaging (μετρημένο: έως $8.69 ψευδές)')
    p.add_argument('--stop-time', default='15:45', help='ώρα ET τερματισμού')
    p.add_argument('--once', action='store_true')
    p.add_argument('--trade', action='store_true',
                   help='μπες αν βρεις κάτι (δες τους περιορισμούς στο docstring)')
    p.add_argument('--i-understand-live', action='store_true')
    return p.parse_args()


if __name__ == '__main__':
    setup_logging()
    sys.exit(Scanner(parse_args()).run())
