"""Liquidation-cascade and price-impact estimation.

What is data, and what is a model - stated up front because it matters:

  * VOLUME is data. "How much long/short notional is liquidated by the time
    price reaches level P" comes straight from the sampled positions' real
    liquidation prices. (It is a *sample*, so it is a lower bound.)

  * PRICE IMPACT is a model. To turn forced selling/buying into a price move we
    walk the *current* order book. That book is a shallow snapshot that market
    makers refill in reality, so the simulation OVERstates impact, while the
    sampled positions UNDERstate liquidation volume. The two biases point in
    opposite directions. Treat the output as a stress scenario, never a forecast.

Long squeeze  = price falls -> longs liquidate -> forced SELLS hit bids ("down").
Short squeeze = price rises -> shorts liquidate -> forced BUYS hit asks ("up").
"""
from __future__ import annotations

DEFAULT_LEVELS = [1, 2, 3, 5, 7, 10, 15, 20]


def _valid(rows: list[dict], side: str, mark: float) -> list[dict]:
    """Positions on ``side`` with a usable liquidation price, each tagged with a
    ``notional`` recomputed at the supplied (render-time) mark so the volume and
    price axes are always consistent regardless of when the row was sampled."""
    out = []
    for r in rows:
        if r["side"] != side:
            continue
        liq = r["liq_px"]
        size = r.get("size") or 0.0
        if not liq or liq <= 0 or size == 0:
            continue
        out.append({**r, "notional": abs(size) * mark})
    return out


def liquidation_ladder(rows: list[dict], mark: float, direction: str, levels=DEFAULT_LEVELS) -> list[dict]:
    """Cumulative liquidation notional once price reaches each % level (DATA)."""
    side = "long" if direction == "down" else "short"
    pos = _valid(rows, side, mark)
    out = []
    for pct in levels:
        if direction == "down":
            target = mark * (1 - pct / 100)
            liq = sum(r["notional"] for r in pos if r["liq_px"] >= target)
        else:
            target = mark * (1 + pct / 100)
            liq = sum(r["notional"] for r in pos if r["liq_px"] <= target)
        out.append({"pct": pct, "price": target, "liquidated": liq})
    return out


def book_absorption(book: dict, mark: float, direction: str, levels=DEFAULT_LEVELS) -> list[dict]:
    """Notional the *visible* order book can absorb down/up to each level (DATA)."""
    out = []
    for pct in levels:
        if direction == "down":
            target = mark * (1 - pct / 100)
            absorbed = sum(b["px"] * b["sz"] for b in book["bids"] if b["px"] >= target)
        else:
            target = mark * (1 + pct / 100)
            absorbed = sum(a["px"] * a["sz"] for a in book["asks"] if a["px"] <= target)
        out.append({"pct": pct, "price": target, "book_notional": absorbed})
    return out


def book_depth_pct(book: dict, mark: float, direction: str) -> float:
    """How far (in %) from mark the visible book actually reaches."""
    side = book["bids"] if direction == "down" else book["asks"]
    if not side:
        return 0.0
    edge = min(l["px"] for l in side) if direction == "down" else max(l["px"] for l in side)
    return abs(mark - edge) / mark * 100


def simulate_cascade(
    rows: list[dict], book: dict, mark: float, direction: str, max_pct: float = 50.0, step: float = 0.25
) -> dict:
    """Cumulative equilibrium cascade (MODEL).

    Walk price away from the mark in ``step``%% increments. At each level compare
    the *cumulative* forced flow (liquidations triggered by reaching that price)
    against the *cumulative* book liquidity available to that price:

      - IGNITION: the first level where forced flow exceeds book liquidity. Below
        (above) it the book can't absorb the liquidations, so price is pushed on.
      - PEAK EXCURSION: the deepest level still ignited. We scan the whole range
        (we do NOT stop at the first equilibrium) so multi-cluster maps - distinct
        leverage cohorts separated by a book wall - are not truncated.
      - BOOK EXHAUSTED: forced flow outruns the entire visible book; the true move
        is beyond what on-book liquidity can tell us.
      - If forced flow never exceeds book liquidity, there is no self-sustaining
        cascade (move ~0%): the book absorbs the sampled liquidations.

    If there is no visible book at all (empty/transient L2 snapshot) we cannot
    estimate impact and return ``no_book=True`` rather than a false EXHAUSTED.
    """
    side = "long" if direction == "down" else "short"
    pos = _valid(rows, side, mark)
    levels = book["bids"] if direction == "down" else book["asks"]
    total_book = sum(l["px"] * l["sz"] for l in levels)

    if total_book <= 0 or not levels:
        return {
            "direction": direction, "start": mark, "no_book": True,
            "ignited": False, "ignition_pct": None, "settle_price": mark,
            "move_pct": 0.0, "liquidated": 0.0, "book_exhausted": False,
            "positions_considered": len(pos), "total_book": 0.0,
        }

    ignited = book_exhausted = False
    ignition_pct = None
    peak_pct = 0.0
    peak_price = mark
    liquidated = 0.0

    steps = int(max_pct / step)
    for i in range(1, steps + 1):
        pct = i * step
        if direction == "down":
            p = mark * (1 - pct / 100)
            cum_liq = sum(r["notional"] for r in pos if r["liq_px"] >= p)
            cum_book = sum(l["px"] * l["sz"] for l in levels if l["px"] >= p)
        else:
            p = mark * (1 + pct / 100)
            cum_liq = sum(r["notional"] for r in pos if r["liq_px"] <= p)
            cum_book = sum(l["px"] * l["sz"] for l in levels if l["px"] <= p)

        if cum_liq > cum_book:                       # forced flow outruns the book
            if not ignited:
                ignited = True
                ignition_pct = pct
            peak_pct = pct                            # track the deepest ignited level
            peak_price = p
            liquidated = cum_liq
            if cum_book >= total_book - 1e-9:         # consumed the whole visible book
                book_exhausted = True
                break
        # NOTE: we do not break when the book catches up - a deeper cluster may
        # re-ignite past a book wall. Keep scanning to max_pct.

    settle_pct = peak_pct
    settle_price = peak_price
    return {
        "no_book": False,
        "direction": direction,
        "start": mark,
        "ignited": ignited,
        "ignition_pct": ignition_pct,
        "settle_price": settle_price,
        "move_pct": (-settle_pct if direction == "down" else settle_pct),
        "liquidated": liquidated,
        "book_exhausted": book_exhausted,
        "positions_considered": len(pos),
        "total_book": total_book,
    }


def format_report(coin: str, direction: str, mark: float, ladder, absorb, cascade, book, testnet=False) -> str:
    """Human-readable text report combining the data and the model."""
    squeeze = "long squeeze (price ↓)" if direction == "down" else "short squeeze (price ↑)"
    depth = book_depth_pct(book, mark, direction)
    lines = [
        f"{coin} liquidation cascade — {squeeze}   [{'testnet' if testnet else 'mainnet'}]",
        f"  mark {mark:,.6g}   visible book reaches ~{depth:.2f}% from mark",
        "",
        "  price move │  liquidations (DATA)  │  book can absorb (DATA)  │  pressure",
        "  ──────────┼──────────────────────┼──────────────────────────┼──────────",
    ]
    for lad, ab in zip(ladder, absorb):
        liq, bk = lad["liquidated"], ab["book_notional"]
        ratio = (liq / bk) if bk > 0 else float("inf")
        ratio_s = "  n/a" if liq == 0 else (">>>>" if ratio == float("inf") else f"{ratio:5.1f}x")
        flag = "  ⚠ exceeds book" if (bk > 0 and ratio >= 1) or (liq > 0 and bk == 0) else ""
        sign = "-" if direction == "down" else "+"
        lines.append(
            f"   {sign}{lad['pct']:>4}%   │  ${liq/1e6:>9,.2f}M       │  ${bk/1e6:>9,.2f}M           │ {ratio_s}{flag}"
        )
    sign = "-" if direction == "down" else "+"
    flow_word = "sell" if direction == "down" else "buy"
    lines += [
        "",
        "  cascade model (cumulative forced flow vs visible book liquidity):",
    ]
    if cascade.get("no_book"):
        lines.append("    no visible order book in this snapshot - cannot estimate price impact")
        lines.append("    (illiquid coin or a transient/empty L2 snapshot; try again).")
    elif not cascade["ignited"]:
        lines.append(f"    no self-sustaining cascade within {sign}{ladder[-1]['pct']}%: the visible book")
        lines.append("    absorbs the sampled forced flow at every level (estimated move ~0%).")
    else:
        lines.append(
            f"    IGNITION at {sign}{cascade['ignition_pct']:.2f}%: forced {flow_word} flow exceeds the visible book."
        )
        if cascade["book_exhausted"]:
            lines.append(
                f"    visible book EXHAUSTED by {sign}{abs(cascade['move_pct']):.2f}% "
                f"(${cascade['liquidated']/1e6:,.2f}M liquidated) - true move extends beyond"
            )
            lines.append("    what on-book liquidity can tell us (the model's hard limit).")
        else:
            lines.append(
                f"    peak excursion ~{sign}{abs(cascade['move_pct']):.2f}% "
                f"({mark:,.6g} -> {cascade['settle_price']:,.6g}, "
                f"${cascade['liquidated']/1e6:,.2f}M liquidated by then) - deepest level"
            )
            lines.append("    where forced flow outruns the book before on-book liquidity absorbs it.")
    lines += [
        "",
        "  NOTE: liquidation volume is a SAMPLED lower bound; price impact uses a",
        "  shallow book snapshot that refills in reality. This is a stress scenario,",
        "  not a forecast.",
    ]
    return "\n".join(lines)


def render_ladder_png(coin, direction, mark, ladder, absorb, cascade, oi_notional=None, testnet=False, out=None):
    """Chart: cumulative liquidations vs book absorption across price moves."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import time

    plt.style.use("dark_background")
    pcts = [l["pct"] for l in ladder]
    liq_m = [l["liquidated"] / 1e6 for l in ladder]
    bk_m = [a["book_notional"] / 1e6 for a in absorb]
    x = [-p if direction == "down" else p for p in pcts]

    fig, ax = plt.subplots(figsize=(11, 7))
    color = "#16c784" if direction == "down" else "#ea3943"
    ax.fill_between(x, liq_m, color=color, alpha=0.35, label="cumulative liquidations (sampled)")
    ax.plot(x, liq_m, color=color, lw=2)
    ax.plot(x, bk_m, color="#f7c948", lw=2, ls="--", marker="o", ms=4, label="visible book can absorb")
    ax.axvline(0, color="#888", lw=0.8)
    ax.text(0, max(liq_m + bk_m + [1]) * 0.98, f" mark {mark:,.6g}", color="#ddd", fontsize=9, va="top")

    ax.set_xlabel("price move from mark (%)")
    ax.set_ylabel("notional ($M)")
    ax.grid(color="#2a2a2a", lw=0.5)
    ax.legend(loc="upper left" if direction == "down" else "upper right", framealpha=0.2)

    squeeze = "long squeeze" if direction == "down" else "short squeeze"
    fig.suptitle(f"{coin} liquidation cascade · {squeeze} · Hyperliquid", fontsize=15, fontweight="bold", y=0.97)
    sgn = "-" if direction == "down" else "+"
    if cascade.get("no_book"):
        est = "model: no visible book in snapshot - impact not estimable"
    elif not cascade["ignited"]:
        est = "model: no self-sustaining cascade (book absorbs sampled flow)"
    elif cascade["book_exhausted"]:
        est = f"model: ignites {sgn}{cascade['ignition_pct']:.1f}%, book exhausted by {sgn}{abs(cascade['move_pct']):.1f}% (impact beyond visible liquidity)"
    else:
        est = f"model: ignites {sgn}{cascade['ignition_pct']:.1f}%, peak excursion ~{sgn}{abs(cascade['move_pct']):.1f}%, ${cascade['liquidated']/1e6:,.1f}M liquidated"
    sub = "SAMPLED + STRESS SCENARIO, not a forecast.  " + est + f"  ·  {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}"
    ax.set_title(sub, fontsize=9, color="#b0b0b0", pad=10)
    fig.text(0.99, 0.01, "github.com/akagifreeez/hl-liqmap", ha="right", va="bottom", fontsize=8, color="#6a6a6a")

    fig.tight_layout(rect=(0, 0.02, 1, 0.95))
    out = out or f"liqmap_{coin}_{direction}_cascade.png"
    fig.savefig(out, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    return out
