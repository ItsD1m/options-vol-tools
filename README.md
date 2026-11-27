# options-vol-tools

Four options tools built on one measured conclusion: **the expected value of a vertical
spread is zero by construction, so strike selection is theatre.**

On 2026-10-07, with SPY at 774.72 and 4h20m to expiry, I priced 12 put credit spreads
on SPY and QQQ. The EV of every one of them was *exactly* zero before commissions:

| Spread | Credit | Risk | P(loss) | EV before | EV after |
|---|---|---|---|---|---|
| 771/766 | $10 | $490 | 2.0% | 0.980(10) − 0.020(490) = **0** | −$1.30 |
| 772/767 | $19 | $481 | 3.8% | 0.962(19) − 0.038(481) = **0** | −$1.30 |
| 773/768 | $36 | $464 | 7.2% | 0.928(36) − 0.072(464) = **0** | −$1.30 |
| 774/769 | $63 | $437 | 12.6% | 0.874(63) − 0.126(437) = **0** | −$1.30 |

Credit ÷ width *is* the risk-neutral probability of loss. That is not a coincidence to
be arbitraged, it is the definition of correct pricing. So "which strike is best" has no
answer, and every 0DTE premium-selling strategy is a negative-EV machine whose output is
the commission.

The one thing that is **not** zero by construction is a no-arbitrage violation. These
are real, measurable and rare. That is what these tools look for.

---

## `odte_arb_scanner.py` — 354 lines

Scans SPY/QQQ 0DTE chains for three violations, at **real bid/ask, never mid**, with
commissions inside ($0.65/contract → $1.30 a vertical, $2.60 a butterfly, $2.60 a box):

| Check | Condition | Why it cannot lose |
|---|---|---|
| **Vertical** | credit > width | Sell K2 put at the bid, buy K1 at the ask, K2 > K1. Worst case is width; you were paid more. |
| **Butterfly** | P(K1) − 2·P(K2) + P(K3) < 0 | Convexity is mandatory. Sell 2× body at the bid, buy the wings at the ask; a net credit is free money, since the butterfly payoff is ≥ 0. |
| **Box** | cost < width − fees | Buy call K1 / sell call K2 / buy put K2 / sell put K1 pays exactly (K2 − K1) at expiry. |

### And why it almost certainly finds nothing

Stated in the file, before any result:

> Without an OPRA subscription the data is ~15 minutes stale. A genuine violation lives
> for seconds. So anything found **here** is almost certainly a ghost of the delay, not
> something executable. Hence `--min-edge` and a default of `--no-trade`: it records, it
> does not enter.
>
> Real arbitrage in SPY/QQQ 0DTE is eaten by market makers with microsecond
> connections. The probability that anything is left for us is ~0. We scan it because it
> is the **only** place something could exist — not because we expect to find anything.

The tool also respects IBKR pacing (max 60 historical requests per 10 minutes; a pass
uses ~14 per symbol and alternates SPY/QQQ).

## `earnings_vol_scanner.py` — 172 lines

Measures whether the implied move before earnings is expensive against **actual
historical reactions**, with real bid/ask and commissions. Run on 40 names for the week
of 2026-11-02. Three findings, all negative, and the third inverts the obvious trade:

**1. The "Highest Volatility" screen is untradeable.** Its implied move is computed off
*mid*, and in these names mid is fiction — ZVRA 135%, ARLO 128%, FTK 118%, CLNE 86%,
XPOF 84%, LZ 83%, GTM 81%. Sell at the bid instead of the mid and the edge vanishes or
goes negative.

**2. Its "Average Move" column does not verify.** n ≈ 8-12 and one tail dominates:

| Name | Shown | Actual mean | Actual median |
|---|---|---|---|
| AGL | 68.7% | 25.5% | **16.1%** (one +117.8% move) |
| FSLY | 33.4% | 26.1% | 23.6% |
| IOVA | 29.9% | 19.4% | 16.9% |
| MYGN | 29.2% | 19.3% | 16.5% |

**3. The tradeable premium is in the liquid names — the opposite screen.** Spreads of
4-14% instead of 80-135%:

| Name | Implied | Realised | Below implied |
|---|---|---|---|
| MCD | 3.5% | 2.2% | **12/12** (never above 4.8%) |
| QCOM | 9.1% | 6.7% | 11/12 |
| HUM | 8.6% | 6.2% | 9/12 |
| NET | 14.1% | 11.4% | 9/12 |
| MRNA | 9.7% | 7.3% | 9/12 |
| DDOG | 15.3% | 12.1% | 8/12 |

Smaller edge, and it survives contact with the spread. Exactly where the first screen
does not look.

## `natenberg_vol_trader.py` — 879 lines

Options valuation and execution against an IBKR paper account, built on Natenberg's
framework: theoretical value is not a price forecast, it is the conversion of a
*volatility* forecast into a price. You have an edge only if your forward realised-vol
forecast demonstrably differs from implied.

Three account constraints, found empirically rather than from documentation:

- The paper account has **no market data subscription**. `reqMktData` returns `nan` on
  live, delayed *and* delayed-frozen; `calculateImpliedVolatility` and
  `calculateOptionPrice` come back empty. Prices are therefore taken from **historical
  bid/ask bars**, which do work, and the Greeks are computed locally (`VolModel`).
- **Limit orders never fill** — the simulator has no quotes to match against. Only
  market orders execute, which costs the full spread per leg and is accounted for.
- Positions and account values are read from the connection, never hardcoded.

## `spy_0dte_manager.py` — 380 lines

Manages an open 0DTE put credit spread: monitors it, closes on profit target, stop or
time, and keeps honest books.

It exists because **SPY options are American-style with physical delivery**. A short put
left to expire ITM assigns 100 shares — roughly $77,000 of notional. A 0DTE position is
never left to expire, and that is enforced with a hard time exit before 16:00 ET rather
than trusted to attention.

---

## Scope, honestly

This is paper-account work. It has no live P&L and makes no claim to one. What it has is
correct accounting: real bid/ask rather than mid, commissions as a line item on every
leg, assignment risk treated as a hard constraint, and conclusions that are mostly
negative — including about the tools themselves.

Grounding: Sheldon Natenberg, *Option Volatility & Pricing Strategies* — p.299 on
implied vol being right across many events rather than the next one, p.196 on liquidity
(which invalidates three quarters of the earnings scan), p.148 on time spreads.

```bash
python odte_arb_scanner.py                        # scan, do not trade
python odte_arb_scanner.py --trade --min-edge 5   # enter only above $5 of edge
python earnings_vol_scanner.py
```

Requires `ib_insync` and a running IBKR TWS or Gateway on `127.0.0.1`.

---

MIT licensed. Detailed reasoning inside each file is in Greek.
