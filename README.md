# muniQuant qualifier — 21 December 2026

Research, a simulated trading bot and a post-session review for the muniQuant 21 December qualifier. This project targets that specific synthetic market and its historical archive. It is not designed for real-money trading or other challenge dates.

## Result

The competition dashboard reported **+6.11% return, Sharpe 1.89 and 37 completed trades** for this challenge. The ranking uses full-path hourly Sharpe, including flat hours. Results are historical and do not establish future performance.

| Item | Contents |
| --- | --- |
| `muni21_v4.py` | Balanced V4 bot, offline replay and simulated live execution |
| `muni21_v3.py` | Previous version, used for regression tests |
| `muniquant_replay.py` | Independent historical replay used by tests |
| `test_v4.py` | Offline execution, replay and risk checks |
| `STRATEGY.md` | Signal rules, evaluation and limitations |

## Run the offline replay

Python 3.10 or later is recommended. The default mode makes no trading API requests. It requires the original organizer-supplied 21 December history ZIP, which is deliberately excluded from this repository. Obtain it through the competition platform under the applicable terms.

```bash
python3 muni21_v4.py --archive /path/to/muniquant_qualifier_history_2026-12-21_s01.zip
```

The script checks the ZIP's SHA-256 and expects 15,660 hourly bars ending on 18 December. Its offline replay covers seven 170-day historical windows. `S2040` is a proxy, calculated with a square-root-of-2040 factor. It is not the official score and the windows were used during research, so these results are not a clean final holdout.

For the tests and the simulated live client, install `httpx` and `websockets` 13 or later in your Python environment. Tests currently expect the ZIP in `~/Downloads`.

```bash
python3 -m pip install httpx 'websockets>=13'
python3 -m unittest -v test_v4
```

The tests use a mock HTTP transport and synthetic data for execution checks. Replay tests also use the organizer archive and its client. No API key is required.

## Simulated live operation

`--live` connects to the competition server and can place simulated orders. It is restricted to the 21 December challenge by the archive and clock checks. It prompts privately for a dedicated **My bots** key. Never commit a key or paste it into a public issue. Use a flat account and a single dedicated bot. The bot stops opening positions if it detects shared exposure or uncertain execution.

```bash
python3 muni21_v4.py --archive /path/to/muniquant_qualifier_history_2026-12-21_s01.zip --live
```

The competition session starts on the organizer's schedule. `Ctrl+C` attempts to close the bot's position but a network failure can prevent it. Verify positions on the platform. Deactivating a bot alone does not close a position. Per-run logs are written to the user's home directory and may contain session data.

## Post-session analysis

The bot connected at step 152, leaving the first 152 hourly prices unavailable. Official return, Sharpe and completed trade count came from the dashboard. Individual fills, trade P&L, drawdown and timing effects are **reconstructions** based on logged orders, prices, assumed timing and costs. Matching the rounded official return does not prove individual fills were exact. See `STRATEGY.md` for assumptions.

## Data and credentials

The organizer archive, live prices and headlines, detailed workbook, raw private logs and credentials are not included. The organizer's guide prohibits sharing live prices and headlines with other teams.
