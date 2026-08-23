# hl-liqmap

**A liquidation heatmap and cascade simulator for [Hyperliquid](https://hyperliquid.xyz), built from real public positions.**

On a centralized exchange a "liquidation heatmap" is an *estimate* — the exchange never reveals where stops sit. Hyperliquid is different: **every account's liquidation price is public on-chain.** `hl-liqmap` harvests active addresses from the trade tape, reads their positions, and bins the real liquidation prices into a density map — then stress-tests what a cascade through the live order book would look like.

Built on top of [`hl-read`](https://github.com/akagifreeez/hl-read), so it inherits the same guarantee: **read-only, no keys, cannot trade.**

> **Honesty first.** Coverage is always a *sampled subset* of addresses, never the whole book, so liquidation volume is a **lower bound**. Price-impact uses a shallow order-book snapshot that refills in reality, so it **overstates** impact. Every output says so. This is a stress scenario, not a forecast.

---

## Install

Neither package is on PyPI (yet) — install both from source:

```bash
git clone https://github.com/akagifreeez/hl-read.git     # dependency
git clone https://github.com/akagifreeez/hl-liqmap.git
pip install ./hl-read ./hl-liqmap
```

## Quick start

```bash
# 1. collect active addresses from the trade tape (public `users` on each trade)
liqmap harvest --coins BTC,ETH,SOL,HYPE --seconds 60

# 2. read those addresses' positions (liquidation prices), rate-limited
liqmap sample --limit 400

# 3a. render the heatmap
liqmap render ETH                      # -> liqmap_ETH.png

# 3b. simulate the cascade / price impact
liqmap simulate ETH --direction both --png

# or do everything at once:
liqmap run ETH --seconds 45 --limit 250 --png
```

The database (`liqmap.db`) accumulates across runs — the longer you harvest and sample, the higher your coverage.

## What you get

**Heatmap** (`render`): a divergent bar chart of liquidation notional by price — long liquidations (price ↓) in green below the mark, short liquidations (price ↑) in red above it — annotated with exactly how much of open interest the sample covers.

**Cascade simulation** (`simulate`): for a long squeeze (price falls) or short squeeze (price rises):

- **Liquidation ladder (data):** cumulative long/short notional liquidated by the time price reaches −1%, −2%, … −20%.
- **Book absorption (data):** how much of that forced flow the *visible* order book can actually absorb at each level.
- **Pressure ratio:** liquidations ÷ available liquidity — where this exceeds 1×, the book can't absorb the forced flow and a cascade is plausible.
- **Cascade model:** walks the forced flow through the live book, re-triggering liquidations as price moves, and reports the estimated move — flagging clearly when the visible book is exhausted (impact beyond what on-book liquidity can tell us).

Example (text):

```
ETH liquidation cascade — long squeeze (price ↓)   [mainnet]
  mark 1,794.45   visible book reaches ~0.45% from mark

  price move │  liquidations (DATA)  │  book can absorb (DATA)  │  pressure
  ──────────┼──────────────────────┼──────────────────────────┼──────────
    -1%   │  $  3.20M             │  $  0.80M                │   4.0x  ⚠ exceeds book
    -5%   │  $ 18.40M             │  $  0.80M                │  23.0x  ⚠ exceeds book
  ...
```

## How it works

| stage | source | guarantee |
|-------|--------|-----------|
| harvest | `trades` websocket, `users` field | public; WS only |
| sample | `clearinghouseState` per address | public; address only, no key |
| heatmap | real `liquidationPx` per position | sampled subset, stated |
| cascade | real positions + live `l2Book` | model; book-limited, flagged |

## Limitations (read these)

- **Sampled, not exhaustive.** You only see positions of addresses you've harvested. Run longer for more coverage; the annotation always shows the % of open interest covered.
- **Book is shallow & refills.** The on-book impact model overstates moves; real market makers replenish liquidity. When the visible book is exhausted the tool says so rather than inventing a number.
- **Liquidations aren't all instant market orders.** Hyperliquid uses backstop/partial liquidation mechanics; the cascade is an upper-bound stress test of pure market-order impact.

Not affiliated with Hyperliquid. Public market data only. Nothing here is financial advice.

## License

MIT © akagifreeez
