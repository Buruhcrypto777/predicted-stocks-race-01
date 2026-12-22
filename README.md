# Muara Quality Momentum

[![make.fun bounty](https://make.fun/badge/predicted-stocks-race-01.svg)](https://make.fun/bounty/predicted-stocks-race-01)
[![entry rank](https://make.fun/badge/predicted-stocks-race-01/Buruhcrypto777/predicted-stocks-race-01/rank.svg)](https://make.fun/bounty/predicted-stocks-race-01)
[![entry reward](https://make.fun/badge/predicted-stocks-race-01/Buruhcrypto777/predicted-stocks-race-01/reward.svg)](https://make.fun/bounty/predicted-stocks-race-01)

A risk-managed US equities paper-trading bot for the
[predicted-stocks-race-01](https://make.fun/bounty/predicted-stocks-race-01)
race on predicted.gg. Paper money only — no real funds, no fees, no deposits.

## The idea

The race scores annualized MPPM at gamma 10, which punishes variance far
more than it rewards raw return. So this entry is built around position
sizing rather than prediction:

- **Basket**: SPY 25%, NVDA 15%, AAPL 15%, MSFT 10% of equity — about
  two-thirds invested, one-third cash held back as a drawdown buffer.
- **Tranching**: every name is bought in three equal tagged orders, so no
  single print decides the average cost and the fill count clears the
  race minimum without concentrating risk.
- **Downtrend brake**: if the basket's weighted 20-day momentum is
  sharply negative (below -4%), target exposure is halved before entry.
- **Exits**: an hourly tick enforces a 3% stop-loss from average cost, a
  2.5% trailing stop from the highest tick mark, and a momentum exit if
  20-day momentum falls below -8%.
- **Off-hours handling**: the venue rejects equity orders outside NYSE
  regular hours (`session_closed`), so entry waits for the regular
  session (21:30-04:00 WIB in December) and then buys at market.

Reference prices come from an external daily-bar feed because the venue
serves no quotes; the momentum and trend checks read the same feed.

## Layout

- `main.py` — offline sandbox entrypoint; copies the bind receipt
  `PREDICTED.json` from `/bot` to `/output` byte for byte.
- `PREDICTED.json` — bind-by-receipt for the fresh predicted.gg agent:
  one far-below-touch resting BTC-USD limit buy that never fills, so the
  entry's fills stay stock-only.
- `python/quality_momentum.py` — the live strategy: plan, enter, hourly
  risk tick, and status. Pure Python standard library.
- `.makefun/owner.json` — wallet proving this repository is the entrant's.

## Run it

```sh
python3 python/quality_momentum.py plan
CT_API_KEY=... python3 python/quality_momentum.py enter --commit8 <commit8>
CT_API_KEY=... python3 python/quality_momentum.py tick --commit8 <commit8>
CT_API_KEY=... python3 python/quality_momentum.py status
```

The API key comes from the `CT_API_KEY` environment variable or a
`--key-file` JSON file kept outside this repository; it is never
committed. The hourly `tick` command is the one to put on cron until the
race deadline: it only sells when a stop rule actually triggers, and
otherwise just reports the book. Every race order carries `client_order_id` of the form
`mf1.<commit8>.<n>` with a monotonic counter persisted in the state file,
which also remembers entry peaks for the trailing stop between ticks.

## License

MIT — see `LICENSE`.
