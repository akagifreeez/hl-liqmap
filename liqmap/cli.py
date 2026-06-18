"""hl-liqmap - liquidation heatmap & cascade simulator for Hyperliquid.

All data is public; nothing here can trade (it runs on hl-read).

    liqmap harvest --coins BTC,ETH,SOL,HYPE --seconds 60   # collect addresses
    liqmap sample  --limit 400                              # read their positions
    liqmap render  ETH                                      # heatmap PNG
    liqmap simulate ETH --direction both                   # cascade / price impact
    liqmap stats                                            # what's in the db
    liqmap run ETH --seconds 45 --limit 250                # do all of the above

Global flags: --db PATH (default liqmap.db), --testnet.
"""
from __future__ import annotations

import argparse
import sys

from hl_read import HLRead

from . import __version__
from .collect import harvest_addresses, sample_positions
from .heatmap import build_heat, render_png, top_clusters
from .simulate import (
    DEFAULT_LEVELS,
    book_absorption,
    format_report,
    liquidation_ladder,
    render_ladder_png,
    simulate_cascade,
)
from .store import Store


def _coins(s: str) -> list[str]:
    return [c.strip().upper() for c in s.split(",") if c.strip()]


def _mark_and_oi(hl: HLRead, coin: str) -> tuple[float, float | None]:
    """Current mark price and one-sided open-interest notional for a coin."""
    coin = coin.upper()
    for row in hl.funding():
        if row["coin"] == coin:
            mark = row["mark_px"] or row["mid_px"] or hl.mid(coin)
            if not mark:
                raise SystemExit(f"no price available for {coin} right now")
            oi = row["open_interest"]
            oi_notional = (oi * mark) if oi else None
            return float(mark), oi_notional
    mid = hl.mid(coin)
    if not mid:
        raise SystemExit(f"unknown coin or no price: {coin}")
    return float(mid), None


# -- commands ------------------------------------------------------------


def cmd_harvest(store, hl, args):
    coins = _coins(args.coins)
    harvest_addresses(store, hl, coins, args.seconds)
    st = store.stats()
    print(f"done. {st['addresses']} unique addresses in {store.path}")


def cmd_sample(store, hl, args):
    res = sample_positions(
        store, hl, limit=args.limit, delay=args.delay, resample_hours=args.resample_hours,
    )
    print(f"done. sampled {res['sampled']} ({res['with_positions']} with positions, {res['errors']} errors)")


def cmd_render(store, hl, args):
    if args.bins < 1:
        raise SystemExit("--bins must be >= 1")
    if args.span <= 0:
        raise SystemExit("--span must be > 0 (e.g. 0.30 for +/-30%)")
    coin = args.coin.upper()
    mark, oi_notional = _mark_and_oi(hl, coin)
    heat = build_heat(store, coin, mark, span=args.span, nbins=args.bins)
    if heat["stat"]["positions"] == 0:
        raise SystemExit(f"no sampled positions for {coin}. Run `liqmap harvest` then `liqmap sample` first.")
    out = args.out or f"liqmap_{coin}.png"
    st = store.stats()
    render_png(heat, out, oi_notional=oi_notional, n_addr=st["addresses"],
               sampled=st["sampled"], testnet=args.testnet)
    s = heat["stat"]
    print(f"wrote {out}")
    print(f"  {s['positions']} positions  ·  ${s['covered']/1e6:,.1f}M covered  "
          f"·  {s['no_liq']} without liq px  ·  {s['out_of_range']} outside ±{int(args.span*100)}%")
    print("  top liquidation clusters:")
    for c in top_clusters(heat):
        dom = "long" if c["long"] >= c["short"] else "short"
        print(f"    {c['price']:>12,.6g}   ${c['total']/1e6:>8,.2f}M  ({dom}-heavy)")


def cmd_simulate(store, hl, args):
    coin = args.coin.upper()
    mark, oi_notional = _mark_and_oi(hl, coin)
    rows = store.positions_for_coin(coin)
    if not rows:
        raise SystemExit(f"no sampled positions for {coin}. Run harvest + sample first.")
    book = hl.book(coin, depth=1000)
    dirs = ["down", "up"] if args.direction == "both" else [args.direction]
    for d in dirs:
        ladder = liquidation_ladder(rows, mark, d, DEFAULT_LEVELS)
        absorb = book_absorption(book, mark, d, DEFAULT_LEVELS)
        cascade = simulate_cascade(rows, book, mark, d)
        print(format_report(coin, d, mark, ladder, absorb, cascade, book, testnet=args.testnet))
        print()
        if args.png:
            out = render_ladder_png(coin, d, mark, ladder, absorb, cascade,
                                    oi_notional=oi_notional, testnet=args.testnet)
            print(f"  wrote {out}\n")


def cmd_stats(store, hl, args):
    st = store.stats()
    print(f"db: {store.path}")
    print(f"  addresses harvested : {st['addresses']}")
    print(f"  addresses sampled   : {st['sampled']}")
    print(f"  position snapshots  : {st['positions']}  across {st['coins']} coins")
    cc = store.coin_counts()
    if cc:
        print("  most-held coins:")
        for coin, n in cc[:12]:
            print(f"    {coin:<10} {n}")


def cmd_run(store, hl, args):
    coins = _coins(args.coins) if args.coins else [args.coin.upper()]
    if args.coin.upper() not in coins:
        coins.append(args.coin.upper())
    print("== harvest ==")
    harvest_addresses(store, hl, coins, args.seconds)
    print("== sample ==")
    sample_positions(store, hl, limit=args.limit, delay=args.delay)
    print("== render ==")
    cmd_render(store, hl, args)
    print("\n== simulate ==")
    cmd_simulate(store, hl, args)


# -- parser --------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="liqmap", description="Hyperliquid liquidation heatmap & cascade simulator (public data, no keys).")
    p.add_argument("--version", action="version", version=f"hl-liqmap {__version__}")
    p.add_argument("--db", default="liqmap.db", help="sqlite db path (default liqmap.db)")
    p.add_argument("--testnet", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("harvest", help="collect active addresses from the trade tape")
    sp.add_argument("--coins", default="BTC,ETH,SOL,HYPE")
    sp.add_argument("--seconds", type=float, default=60)
    sp.set_defaults(func=cmd_harvest)

    sp = sub.add_parser("sample", help="read positions for harvested addresses")
    sp.add_argument("--limit", type=int, default=300)
    sp.add_argument("--delay", type=float, default=0.12, help="seconds between calls (rate limit)")
    sp.add_argument("--resample-hours", type=float, default=None, dest="resample_hours")
    sp.set_defaults(func=cmd_sample)

    sp = sub.add_parser("render", help="render a liquidation heatmap PNG")
    sp.add_argument("coin")
    sp.add_argument("--out", default=None)
    sp.add_argument("--span", type=float, default=0.30, help="price window each side (0.30 = +/-30%%)")
    sp.add_argument("--bins", type=int, default=80)
    sp.set_defaults(func=cmd_render)

    sp = sub.add_parser("simulate", help="liquidation cascade / price-impact scenario")
    sp.add_argument("coin")
    sp.add_argument("--direction", choices=["down", "up", "both"], default="both")
    sp.add_argument("--png", action="store_true", help="also write ladder chart PNG(s)")
    sp.set_defaults(func=cmd_simulate)

    sp = sub.add_parser("stats", help="show what's in the db")
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser("run", help="harvest + sample + render + simulate in one go")
    sp.add_argument("coin")
    sp.add_argument("--coins", default="BTC,ETH,SOL,HYPE")
    sp.add_argument("--seconds", type=float, default=45)
    sp.add_argument("--limit", type=int, default=250)
    sp.add_argument("--delay", type=float, default=0.12)
    sp.add_argument("--out", default=None)
    sp.add_argument("--span", type=float, default=0.30)
    sp.add_argument("--bins", type=int, default=80)
    sp.add_argument("--direction", choices=["down", "up", "both"], default="both")
    sp.add_argument("--png", action="store_true")
    sp.set_defaults(func=cmd_run)

    return p


def main(argv=None) -> int:
    # Console output uses a few unicode glyphs; keep them from crashing on
    # legacy code pages (e.g. Windows cp932). Matplotlib handles its own text.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    store = Store(args.db)
    hl = HLRead(testnet=args.testnet)
    try:
        args.func(store, hl, args)
    except KeyboardInterrupt:
        return 130
    except SystemExit:
        raise
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
