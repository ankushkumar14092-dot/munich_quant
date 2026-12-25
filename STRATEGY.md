# Strategy and evaluation

## Signal

Balanced V4 uses the previous trading day's after-close negative `TRADE_POLICY` news. On Wednesday, it targets a short position when the strongest eligible event reaches 0.60 and otherwise targets a long position. On Thursday, it follows a qualifying negative event with a short only when Wednesday fell. When there is no qualifying event and Wednesday rose, it takes a half-sized long. Other days are flat. A missing or malformed news batch causes the affected signal to be skipped.

The initial target is 50% of current team equity before volatility scaling. Volatility uses the last five complete days of hourly returns. The multiplier is clipped between 0.5 and 1.5. Balanced long positions receive an additional reduction when the volatility multiplier is below one. The absolute position cap is 12 lots, with orders split into clips of at most five lots.

The bot evaluates at the prior day's final tick. The intended order fills at the next day's open. Actual processing delays can move fills to a later bar. On a reversal, closing and opening may require multiple orders.

## Execution controls

- Checks the archive digest, challenge clock, team and bot positions, and account equity before trading.
- Uses a dedicated bot key, reconciles confirmed positions and avoids new exposure after uncertain fills.
- Limits stale entries and attempts to reduce risk on interrupted reversals.
- Prefetches account information around decision times and applies the platform's order-action limit.
- Recovers recent ticks after a reconnect where available, subject to freshness and session checks.

These controls cannot guarantee that orders fill at intended prices or that an attempted exit succeeds during disconnection. The user must monitor the competition account.

## Historical testing

The offline replay runs seven separate 170-day blocks, each reset to $1 million, with 2.5 basis points per side. A stress run delays orders by one bar and doubles that fee. Sharpe in the replay is a local proxy, not the official metric. Historical data was explored repeatedly while selecting this strategy and is subject to selection bias. The live market may behave differently.

| V4 historical block | Return | S2040 proxy | Maximum drawdown | Completed trades |
| --- | ---: | ---: | ---: | ---: |
| 1 | 11.86% | 2.95 | 1.95% | 39 |
| 2 | 5.99% | 1.39 | 3.24% | 40 |
| 3 | 12.66% | 2.92 | 3.25% | 41 |
| 4 | 15.83% | 3.65 | 1.85% | 36 |
| 5 | 5.68% | 1.39 | 2.59% | 38 |
| 6 | 12.99% | 3.13 | 2.02% | 38 |
| 7 | 15.98% | 3.61 | 1.35% | 40 |

The strategy relies on an observed news relationship and assumes complete, correctly timed event batches. A silent partial feed can be mistaken for a complete batch. The original data and live results are simulated, and none of the historical metrics guarantee performance in another session.

## Post-session reconstruction

V4 connected at simulated step 152 with the team flat. The log has 1,888 of 2,040 hourly prices and records 130 order requests and 74 confirmed position checks. The estimated fill model allocates these into 37 closed trades, consistent with the official count. The 156 ms timing assumption was assessed after seeing the official result. Estimated order timing and individual trade P&L therefore remain uncertain.
