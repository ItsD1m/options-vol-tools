"""
SPY 0DTE PUT CREDIT SPREAD - MANAGER (PAPER FIRST)
===================================================
Διαχειρίζεται μια ανοιχτή 0DTE put credit spread θέση στο SPY: παρακολουθεί,
κλείνει σε profit target / stop / χρόνο, και κάνει έντιμη λογιστική.

ΓΙΑΤΙ ΥΠΑΡΧΕΙ
-------------
Τα SPY options είναι **American-style με φυσική παράδοση**. Αν η short put
λήξει ITM, παίρνεις assignment 100 μετοχών SPY (~$77.000 notional). Μια θέση
0DTE ΔΕΝ αφήνεται να λήξει - κλείνει πριν τις 16:00 ET. Αυτό το αρχείο το
εγγυάται με hard time exit.

Η ΑΝΑΜΕΝΟΜΕΝΗ ΑΠΟΔΟΣΗ ΕΙΝΑΙ ΜΗΔΕΝ ΠΡΙΝ ΤΑ ΚΟΣΤΗ
-------------------------------------------------
Μετρήθηκε στις 7/10/2026, SPY @ 774.72, 4h20m πριν τη λήξη. Το credit διά
το πλάτος δίνει τη risk-neutral πιθανότητα ζημιάς, και κάθε spread βγάζει
ακριβώς 0:

  spread    credit  risk   P(ζημιάς)  EV πριν προμήθεια   EV μετά
  771/766   $10     $490   2.0%       0.98(10)-0.02(490)=0   -$1.30
  772/767   $19     $481   3.8%       0.962(19)-0.038(481)=0 -$1.30
  773/768   $36     $464   7.2%       0.928(36)-0.072(464)=0 -$1.30
  774/769   $63     $437   12.6%      0.874(63)-0.126(437)=0 -$1.30

Η αγορά τιμολογεί τα SPY 0DTE σωστά. Ό,τι περισσεύει είναι η προμήθεια.
Δες [[project-trading-costs]] - ίδιο συμπέρασμα με ORB και NVDA flip.

ΠΕΡΙΟΡΙΣΜΟΣ ΔΕΔΟΜΕΝΩΝ
---------------------
Χωρίς OPRA subscription το `reqMktData` γυρίζει `nan`. Οι τιμές έρχονται από
`reqHistoricalData(BID_ASK)` με **~15 λεπτά καθυστέρηση**. Σε 0DTE αυτό σημαίνει
ότι τα stops ενεργοποιούνται ΑΡΓΑ. Είναι πραγματικό μειονέκτημα, όχι λεπτομέρεια:
κίνηση 0.2% στο SPY μετακινεί ένα ATM 0DTE option 15-25%.

ΧΡΗΣΗ
-----
  python spy_0dte_manager.py --short 773 --long 768 --credit 0.34
  python spy_0dte_manager.py --short 773 --long 768 --credit 0.34 --dry-run
  python spy_0dte_manager.py --close-now        # κλείσε αμέσως και βγες

Default: PAPER only (port 7497). Για live θέλει ρητά --i-understand-live.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import signal
import sys
import time

DEFAULT_SYMBOL = 'SPY'
MULT = 100
PAPER_PORTS = {7497, 4002}
ET = dt.timezone(dt.timedelta(hours=-4))        # EDT

log = logging.getLogger('0dte')


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)-7s %(message)s',
        datefmt='%H:%M:%S',
        handlers=[logging.StreamHandler(sys.stdout)])
    logging.getLogger('ib_async').setLevel(logging.WARNING)


class Manager:
    def __init__(self, args):
        from ib_async import IB
        self.args = args
        self.sym = args.symbol
        self.ib = IB()
        self.cl = None          # long put contract
        self.cs = None          # short put contract
        self.exit_comm = 0.0
        self._stop = False
        signal.signal(signal.SIGINT, self._sigint)

    def _sigint(self, *_):
        log.warning('Ctrl-C - κλείνω τη θέση και σταματώ.')
        self._stop = True

    # -- infra ------------------------------------------------------------
    def connect(self):
        from ib_async import Option
        port = self.args.port
        self.ib.connect(self.args.host, port, clientId=self.args.client_id, timeout=20)
        self.account = self.args.account or self.ib.managedAccounts()[0]

        is_paper = self.account.startswith(('DU', 'DF')) or port in PAPER_PORTS
        if not is_paper and not self.args.i_understand_live:
            raise SystemExit(
                f'\nΑΡΝΗΣΗ: ο λογαριασμός {self.account} στο port {port} μοιάζει LIVE.\n'
                f'Η αναμενόμενη απόδοση αυτής της δομής είναι 0 πριν τα κόστη και\n'
                f'-$1.30 μετά. Αν παρ\' όλα αυτά το θέλεις: --i-understand-live.\n')
        self.ib.reqMarketDataType(3)
        log.info(f'Συνδεδεμένος: {self.account} port={port} '
                 f'mode={"PAPER" if is_paper else "LIVE"}')

        exp = self.args.expiry or dt.datetime.now(ET).strftime('%Y%m%d')
        self.cl = self._qualify(exp, self.args.long)
        self.cs = self._qualify(exp, self.args.short)
        log.info(f'Spread {self.args.short}P / {self.args.long}P λήξη {exp} '
                 f'| credit εισόδου ${self.args.credit * MULT:.2f}')

    def _qualify(self, expiry: str, strike: int):
        from ib_async import Option
        d = self.ib.reqContractDetails(
            Option(self.sym, expiry, strike, 'P', 'SMART', tradingClass=self.sym))
        if not d:
            raise SystemExit(f'{self.sym} {expiry} {strike}P δεν βρέθηκε.')
        return d[0].contract

    def verify(self) -> bool:
        """Η αλήθεια είναι ο broker, όχι τα arguments."""
        want = {self.args.short: -1, self.args.long: +1}
        got = {int(p.contract.strike): int(p.position)
               for p in self.ib.positions(self.account)
               if p.contract.secType == 'OPT' and p.contract.symbol == self.sym
               and p.position != 0}
        if got != want:
            log.error(f'Η θέση στον broker δεν ταιριάζει. Περίμενα {want}, βρήκα {got}.')
            return False
        log.info('Θέση επιβεβαιωμένη στον broker.')
        return True

    # -- data -------------------------------------------------------------
    def bidask(self, contract) -> tuple[float, float, str]:
        """(bid, ask, timestamp). Από historical BID_ASK - ~15' καθυστέρηση."""
        bars = self.ib.reqHistoricalData(
            contract, endDateTime='', durationStr='1 D',
            barSizeSetting='1 min', whatToShow='BID_ASK', useRTH=True)
        if not bars:
            return 0.0, 0.0, 'ΚΕΝΟ'
        b = bars[-1]
        return float(b.open), float(b.close), str(b.date)

    def spot(self) -> float:
        bars = self.ib.reqHistoricalData(
            self._stk(), endDateTime='', durationStr='1 D',
            barSizeSetting='1 min', whatToShow='TRADES', useRTH=True)
        return float(bars[-1].close) if bars else 0.0

    def _stk(self):
        from ib_async import Stock
        if not hasattr(self, '_stk_c'):
            self._stk_c = self.ib.reqContractDetails(
                Stock(self.sym, 'SMART', 'USD'))[0].contract
        return self._stk_c

    def cost_to_close(self) -> tuple[float, str]:
        """Τι κοστίζει να κλείσω τώρα: αγοράζω short στο ask, πουλάω long στο bid."""
        _, s_ask, ts = self.bidask(self.cs)
        l_bid, _, _ = self.bidask(self.cl)
        return round(s_ask - l_bid, 2), ts

    # -- orders -----------------------------------------------------------
    def leg(self, contract, action: str, limit: float, label: str):
        from ib_async import LimitOrder
        if self.args.dry_run:
            log.info(f'[DRY-RUN] {label}: {action} {contract.strike:.0f}P @ {limit:.2f}')
            return limit, 0.65

        o = LimitOrder(action, 1, round(limit, 2), account=self.account,
                       tif='DAY', outsideRth=False)
        t = self.ib.placeOrder(contract, o)
        dl = time.time() + self.args.fill_timeout
        while not t.isDone() and time.time() < dl:
            self.ib.waitOnUpdate(timeout=1)

        if t.orderStatus.status != 'Filled':
            log.error(f'{label}: {t.orderStatus.status} - ακυρώνω')
            self.ib.cancelOrder(o)
            self.ib.sleep(2)
            return None, 0.0

        px = float(t.orderStatus.avgFillPrice)
        comm = self._commission(t)
        log.info(f'{label}: {action} {contract.strike:.0f}P @ {px:.2f} | comm {comm:.2f}')
        return px, comm

    def _commission(self, trade) -> float:
        """Τα commissionReport έρχονται ασύγχρονα σε πολλά partial fills."""
        def total():
            return sum(f.commissionReport.commission for f in trade.fills
                       if f.commissionReport and f.commissionReport.commission)
        prev, stable = -1.0, 0
        dl = time.time() + 8
        while time.time() < dl:
            self.ib.waitOnUpdate(timeout=0.5)
            cur = total()
            if cur > 0 and abs(cur - prev) < 1e-9:
                stable += 1
                if stable >= 3:
                    break
            else:
                stable = 0
            prev = cur
        return round(total() or 0.65, 2)

    def open_legs(self) -> dict[int, int]:
        """Τι κρατάει ΟΝΤΩΣ ο broker τώρα σε SPY options."""
        return {int(p.contract.strike): int(p.position)
                for p in self.ib.positions(self.account)
                if p.contract.secType == 'OPT' and p.contract.symbol == self.sym
                and p.position != 0}

    def close(self, why: str) -> bool:
        """Κλείνει πρώτα το short (αφαιρεί το ρίσκο), μετά πουλάει το long.

        Επαναελέγχει τη θέση ΠΡΙΝ στείλει εντολές. Χωρίς αυτό, αν η θέση έχει
        κλείσει αλλιώς (χειροκίνητα, ή από δεύτερο instance), τα closing orders
        θα ΑΝΟΙΓΑΝ ανάποδο spread. Συνέβη στις 7/10/2026: δύο managers έτρεχαν
        ταυτόχρονα με διαφορετικό clientId.
        """
        log.warning(f'ΚΛΕΙΣΙΜΟ: {why}')
        live = self.open_legs()
        if not live:
            log.warning('Η θέση είναι ΗΔΗ flat - δεν στέλνω εντολές.')
            self.exit_debit, self.exit_comm = 0.0, 0.0
            return False
        want = {self.args.short: -1, self.args.long: +1}
        if live != want:
            log.error(f'Η θέση άλλαξε (περίμενα {want}, βρήκα {live}). '
                      f'ΔΕΝ στέλνω αυτόματα - χειροκίνητη επέμβαση.')
            return False

        _, s_ask, _ = self.bidask(self.cs)
        l_bid, _, _ = self.bidask(self.cl)

        px_s, c1 = self.leg(self.cs, 'BUY', max(s_ask + 0.03, 0.01), '1/2 short buyback')
        if px_s is None:
            log.error('Το short leg ΔΕΝ έκλεισε. ΧΕΙΡΟΚΙΝΗΤΗ ΕΠΕΜΒΑΣΗ ΤΩΡΑ.')
            return False
        px_l, c2 = self.leg(self.cl, 'SELL', max(l_bid - 0.02, 0.01), '2/2 long sell')
        if px_l is None:
            log.warning('Το long leg δεν πουλήθηκε - μένει long put (ακίνδυνο, '
                        'λήγει άχρηστο). Το short έκλεισε, το ρίσκο έφυγε.')
            px_l = 0.0
        self.exit_comm = c1 + c2
        self.exit_debit = px_s - px_l
        return True

    # -- loop -------------------------------------------------------------
    def report(self, exited: bool):
        credit = self.args.credit * MULT
        entry_comm = self.args.entry_comm
        print()
        print('=' * 70)
        print(f'  {self.sym} 0DTE {self.args.short}/{self.args.long} PUT CREDIT SPREAD')
        print('=' * 70)
        print(f'  Credit εισόδου          : {credit:>+10.2f} USD')
        if exited:
            debit = self.exit_debit * MULT
            comm = entry_comm + self.exit_comm
            print(f'  Debit εξόδου            : {-debit:>+10.2f} USD')
            print(f'  Προμήθειες (είσ.+έξ.)   : {-comm:>+10.2f} USD')
            print(f'  {"-" * 40}')
            print(f'  NET P&L                 : {credit - debit - comm:>+10.2f} USD')
        else:
            print(f'  Προμήθειες εισόδου      : {-entry_comm:>+10.2f} USD')
            print('  Η ΘΕΣΗ ΕΙΝΑΙ ΑΚΟΜΑ ΑΝΟΙΧΤΗ - δεν υπάρχει τελικό P&L.')
        print('=' * 70)
        print('  EV αυτής της δομής ήταν 0 πριν τα κόστη. Το αποτέλεσμα είναι')
        print('  ένα δείγμα από κατανομή με μέσο όρο -1.30 USD, όχι edge.')
        print('=' * 70)

    def run(self):
        exited = False
        try:
            self.connect()
            if not self.verify():
                return
            if self.args.close_now:
                exited = self.close('--close-now')
                return

            credit = self.args.credit
            target = round(credit * self.args.target_pct, 2)
            stop = round(credit * self.args.stop_mult, 2)
            be = self.args.short - credit
            log.info(f'Breakeven {self.sym} {be:.2f} | profit target debit <= {target:.2f} '
                     f'| stop debit >= {stop:.2f} | hard exit {self.args.exit_time} ET')

            while not self._stop:
                now = dt.datetime.now(ET)
                if now.strftime('%H:%M') >= self.args.exit_time:
                    exited = self.close(f'hard time exit {self.args.exit_time} ET '
                                        f'- αποφυγή assignment')
                    break

                ctc, ts = self.cost_to_close()
                spot = self.spot()
                pnl = (credit - ctc) * MULT - self.args.entry_comm
                log.info(f'{self.sym} {spot:.2f} (be {be:.2f}, {100 * (spot / be - 1):+.2f}%) '
                         f'| debit κλεισίματος {ctc:.2f} | ανοιχτό P&L {pnl:+.2f} '
                         f'| data {ts[-14:-6]}')

                if ctc <= target:
                    exited = self.close(f'profit target - debit {ctc:.2f} <= {target:.2f}')
                    break
                if ctc >= stop:
                    exited = self.close(f'STOP - debit {ctc:.2f} >= {stop:.2f}')
                    break
                self.ib.sleep(self.args.poll)

            if self._stop and not exited:
                exited = self.close('Ctrl-C')
        finally:
            try:
                self.report(exited)
            finally:
                if self.ib.isConnected():
                    self.ib.disconnect()


def parse_args():
    p = argparse.ArgumentParser(description='Διαχείριση SPY 0DTE put credit spread.')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=7497)
    p.add_argument('--client-id', type=int, default=31)
    p.add_argument('--account', default='')

    p.add_argument('--symbol', default=DEFAULT_SYMBOL, help='SPY ή QQQ')
    p.add_argument('--short', type=int, required=True, help='strike της short put')
    p.add_argument('--long', type=int, required=True, help='strike της long put')
    p.add_argument('--credit', type=float, required=True,
                   help='credit εισόδου ΑΝΑ ΜΕΤΟΧΗ (π.χ. 0.34 = $34)')
    p.add_argument('--entry-comm', type=float, default=1.13,
                   help='προμήθειες που πληρώθηκαν στην είσοδο')
    p.add_argument('--expiry', default='', help='YYYYMMDD, κενό = σήμερα')

    p.add_argument('--target-pct', type=float, default=0.25,
                   help='κλείσε όταν το debit πέσει σε αυτό το %% του credit')
    p.add_argument('--stop-mult', type=float, default=2.0,
                   help='κλείσε όταν το debit φτάσει Ν x το credit')
    p.add_argument('--exit-time', default='15:50', help='hard exit ώρα ET')
    p.add_argument('--poll', type=int, default=60, help='δευτερόλεπτα μεταξύ ελέγχων')
    p.add_argument('--fill-timeout', type=int, default=45)

    p.add_argument('--close-now', action='store_true', help='κλείσε αμέσως')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--i-understand-live', action='store_true')
    return p.parse_args()


def acquire_lock(tag: str):
    """Ένα instance ανά θέση. Δύο managers στην ίδια θέση στέλνουν διπλά
    closing orders - το δεύτερο ανοίγει ανάποδο spread."""
    import atexit
    import os
    import tempfile
    path = os.path.join(tempfile.gettempdir(), f'0dte_{tag}.lock')
    if os.path.exists(path):
        try:
            with open(path) as f:
                pid = int(f.read().strip())
            os.kill(pid, 0)                      # υπάρχει ο process;
        except (ValueError, OSError, ProcessLookupError):
            os.unlink(path)                      # stale lock
        else:
            raise SystemExit(
                f'\nΑΡΝΗΣΗ: τρέχει ήδη manager (pid {pid}).\n'
                f'Δύο instances στην ίδια θέση στέλνουν διπλά closing orders.\n'
                f'Σκότωσέ τον πρώτα, ή σβήσε το {path} αν είναι ορφανό.\n')
    with open(path, 'w') as f:
        f.write(str(os.getpid()))
    atexit.register(lambda: os.path.exists(path) and os.unlink(path))


if __name__ == '__main__':
    setup_logging()
    args = parse_args()
    if not args.dry_run:
        acquire_lock(f'{args.symbol}_{args.short}_{args.long}')
    sys.exit(Manager(args).run())
