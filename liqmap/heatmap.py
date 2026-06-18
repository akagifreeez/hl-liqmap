"""Turn stored position snapshots into a liquidation density map.

Semantics (this is the whole point, so it's spelled out):
  - A LONG is liquidated when price FALLS to its liquidation price, so long
    liquidations sit BELOW the current mark.
  - A SHORT is liquidated when price RISES to its liquidation price, so short
    liquidations sit ABOVE the mark.
We bin each position's liquidation price and sum the position notional in each
bin, split by side. The result is "how much notional would be force-closed if
price reached this level" - across the sampled population only.
"""
from __future__ import annotations

import time
from typing import Optional

from .store import Store


def build_heat(store: Store, coin: str, mark: float, span: float = 0.30, nbins: int = 80) -> dict:
    """Aggregate liquidation notional into ``nbins`` price buckets within
    ``mark * (1 ± span)``. Returns bin prices plus per-side notional arrays."""
    coin = coin.upper()
    rows = store.positions_for_coin(coin)
    lo, hi = mark * (1 - span), mark * (1 + span)
    width = (hi - lo) / nbins

    bins_long = [0.0] * nbins
    bins_short = [0.0] * nbins
    stat = {
        "positions": 0,
        "long_notional": 0.0,
        "short_notional": 0.0,
        "covered": 0.0,
        "no_liq": 0,
        "out_of_range": 0,
    }

    for r in rows:
        stat["positions"] += 1
        liq = r["liq_px"]
        # recompute notional at the render-time mark so volume matches the price
        # axis regardless of when the row was sampled (sampling spans minutes).
        notional = abs(r.get("size") or 0.0) * mark
        side = r["side"]
        if not liq or liq <= 0:
            stat["no_liq"] += 1
            continue
        stat["covered"] += notional
        if side == "long":
            stat["long_notional"] += notional
        else:
            stat["short_notional"] += notional
        if liq < lo or liq >= hi:
            stat["out_of_range"] += 1
            continue
        idx = min(nbins - 1, max(0, int((liq - lo) / width)))
        (bins_long if side == "long" else bins_short)[idx] += notional

    prices = [lo + (i + 0.5) * width for i in range(nbins)]
    return {
        "coin": coin,
        "mark": mark,
        "lo": lo,
        "hi": hi,
        "width": width,
        "nbins": nbins,
        "span": span,
        "prices": prices,
        "long": bins_long,
        "short": bins_short,
        "stat": stat,
    }


def top_clusters(heat: dict, n: int = 6) -> list[dict]:
    """The price levels with the most liquidation notional, biggest first."""
    rows = []
    for i, price in enumerate(heat["prices"]):
        lo_n, sh_n = heat["long"][i], heat["short"][i]
        total = lo_n + sh_n
        if total > 0:
            rows.append(
                {
                    "price": price,
                    "long": lo_n,
                    "short": sh_n,
                    "total": total,
                    "side": "long" if lo_n >= sh_n else "short",
                }
            )
    rows.sort(key=lambda r: r["total"], reverse=True)
    return rows[:n]


def render_png(
    heat: dict,
    path: str,
    oi_notional: Optional[float] = None,
    n_addr: Optional[int] = None,
    sampled: Optional[int] = None,
    testnet: bool = False,
) -> str:
    """Render a divergent liquidation heatmap to ``path`` (PNG). Returns path."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.style.use("dark_background")

    coin = heat["coin"]
    prices = heat["prices"]
    height = heat["width"] * 0.92
    longs_m = [v / 1e6 for v in heat["long"]]          # plotted to the right (+)
    shorts_m = [-v / 1e6 for v in heat["short"]]       # plotted to the left (-)
    stat = heat["stat"]

    fig, ax = plt.subplots(figsize=(11, 8.5))
    ax.barh(prices, longs_m, height=height, color="#16c784", label="long liquidations (price ↓)")
    ax.barh(prices, shorts_m, height=height, color="#ea3943", label="short liquidations (price ↑)")

    ax.axhline(heat["mark"], color="#e8e8e8", lw=1.1, ls="--")
    xspan = max([abs(v) for v in longs_m + shorts_m] + [1e-9])
    ax.text(
        xspan, heat["mark"], f" mark {heat['mark']:,.6g}",
        va="center", ha="left", color="#e8e8e8", fontsize=9,
    )
    ax.axvline(0, color="#555555", lw=0.8)

    ax.set_ylabel("price")
    ax.set_xlabel("← short liq          notional ($M)          long liq →")
    ax.set_xlim(-xspan * 1.15, xspan * 1.25)
    ax.set_ylim(heat["lo"], heat["hi"])
    ax.grid(axis="x", color="#2a2a2a", lw=0.5)
    ax.legend(loc="lower right", framealpha=0.2, fontsize=9)

    net = "testnet" if testnet else "mainnet"
    fig.suptitle(f"{coin} liquidation heatmap · Hyperliquid {net}", fontsize=16, fontweight="bold", y=0.97)

    covered = stat["covered"]
    cov_bits = [f"{stat['positions']} positions"]
    if n_addr is not None and sampled is not None:
        cov_bits.append(f"{n_addr} addrs harvested / {sampled} sampled")
    cov_bits.append(f"${covered / 1e6:,.1f}M covered")
    if oi_notional:
        # total market notional = longs + shorts = 2 x one-sided open interest
        cov_pct = covered / (2 * oi_notional) * 100 if oi_notional > 0 else 0
        cov_bits.append(f"~{cov_pct:.1f}% of open interest")
    subtitle = (
        "SAMPLED SUBSET — not the full book.  "
        + "  ·  ".join(cov_bits)
        + f"  ·  {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}"
    )
    ax.set_title(subtitle, fontsize=8, color="#b0b0b0", pad=10)

    fig.text(0.99, 0.01, "github.com/akagifreeez/hl-liqmap", ha="right", va="bottom",
             fontsize=8, color="#6a6a6a")

    fig.tight_layout(rect=(0, 0.02, 1, 0.95))
    fig.savefig(path, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path
