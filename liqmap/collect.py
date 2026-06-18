"""Collect the two ingredients for a liquidation map, both public data:

1. harvest_addresses - subscribe to the trade tape and skim the buyer/seller
   addresses off each trade (Hyperliquid puts them in ``users``). This is how
   we discover *who* is trading without an address list.
2. sample_positions - for each harvested address, read its current positions
   (``clearinghouseState``) to get each position's liquidation price, throttled
   to stay inside the public rate limit.

Both go through ``hl_read.HLRead`` - this tool is a consumer of the read-only
toolkit, so it inherits the same "no keys, cannot trade" guarantee.
"""
from __future__ import annotations

import threading
import time

from hl_read import HLRead

from .store import Store

ZERO_ADDR = "0x0000000000000000000000000000000000000000"


def _now_ms() -> int:
    return int(time.time() * 1000)


def harvest_addresses(
    store: Store,
    hl: HLRead,
    coins: list[str],
    seconds: float,
    verbose: bool = True,
) -> dict:
    """Subscribe to each coin's trade tape for ``seconds`` and store addresses.

    All coins share ONE websocket. The callback runs on a background thread, so
    it only appends to a lock-guarded in-memory buffer; the main loop flushes
    that buffer to SQLite once a second (sqlite connections are single-thread).
    """
    buffer: dict[str, int] = {}
    lock = threading.Lock()

    def on_trades(msg) -> None:
        data = msg.get("data")
        if not isinstance(data, list):
            return
        with lock:
            for trade in data:
                for u in trade.get("users") or []:
                    if u and u != ZERO_ADDR:
                        a = u.lower()
                        buffer[a] = buffer.get(a, 0) + 1

    def flush() -> None:
        with lock:
            drained = dict(buffer)
            buffer.clear()
        if drained:
            store.record_address_counts(drained, _now_ms())

    live = hl.open_stream()
    try:
        subscribed = 0
        for c in coins:
            try:
                live.subscribe({"type": "trades", "coin": c}, on_trades)
                subscribed += 1
            except Exception as e:  # unknown coin, etc.
                if verbose:
                    print(f"  ! could not subscribe to {c}: {e}")
        if subscribed == 0:
            raise SystemExit("no trade subscriptions could be opened")

        if verbose:
            net = "testnet" if hl.testnet else "mainnet"
            print(f"harvesting addresses from {subscribed} markets for {int(seconds)}s "
                  f"({net})... Ctrl+C to stop early")

        deadline = time.time() + seconds
        try:
            while time.time() < deadline:
                time.sleep(1)
                flush()
                if verbose:
                    st = store.stats()
                    left = max(0, int(deadline - time.time()))
                    print(f"  {st['addresses']:>6} unique addresses   ({left:>3}s left)", end="\r")
        except KeyboardInterrupt:
            if verbose:
                print("\n  stopped early.")
    finally:
        # flush whatever is left, but never let a flush error skip the close
        try:
            flush()
        except Exception as e:
            if verbose:
                print(f"\n  ! final flush failed: {e}")
        try:
            live.disconnect_websocket()
        except Exception:
            pass

    if verbose:
        print()
    return store.stats()


def sample_positions(
    store: Store,
    hl: HLRead,
    limit: int = 200,
    delay: float = 0.12,
    resample_hours: float | None = None,
    verbose: bool = True,
    max_consecutive_errors: int = 8,
) -> dict:
    """Read current positions for up to ``limit`` harvested addresses.

    ``delay`` seconds between calls keeps us under Hyperliquid's public info
    rate limit (~1200 weight/min; clearinghouseState is light). Default 0.12s
    is ~8 req/s. On consecutive errors we back off exponentially and abort after
    ``max_consecutive_errors`` in a row (likely rate-limited or offline). The
    mark prices used for notional are refreshed periodically so a long sampling
    run doesn't size positions off a stale snapshot.
    """
    resample_ms = int(resample_hours * 3600 * 1000) if resample_hours else None
    addrs = store.addresses_to_sample(limit=limit, resample_after_ms=resample_ms, now=_now_ms())
    mids = hl.mids()  # current marks for notional sizing (refreshed below)

    sampled = with_positions = errors = consecutive = 0
    for i, addr in enumerate(addrs):
        if i and i % 100 == 0:  # refresh marks so long runs don't drift
            try:
                mids = hl.mids()
            except Exception:
                pass
        try:
            p = hl.positions(addr)
            consecutive = 0
        except Exception:
            errors += 1
            consecutive += 1
            if consecutive >= max_consecutive_errors:
                if verbose:
                    print(f"\n  ! aborting: {consecutive} consecutive errors (rate-limited or offline?)")
                break
            time.sleep(delay * min(2 ** consecutive, 32))  # exponential backoff
            continue

        rows = []
        for pos in p["positions"]:
            size = pos["size"] or 0.0
            if size == 0:
                continue
            coin = pos["coin"]
            mark = mids.get(coin) or pos["entry_px"] or 0.0
            rows.append(
                {
                    "coin": coin,
                    "size": size,
                    "side": "long" if size > 0 else "short",
                    "liq_px": pos["liquidation_px"],
                    "entry_px": pos["entry_px"],
                    "notional": abs(size) * (mark or 0.0),
                }
            )
        store.save_positions(addr, rows, p["account_value"], _now_ms())
        sampled += 1
        if rows:
            with_positions += 1
        if verbose and (i % 10 == 0 or i == len(addrs) - 1):
            print(
                f"  sampled {sampled:>5}/{len(addrs)}   "
                f"{with_positions} with positions   {errors} errors",
                end="\r",
            )
        time.sleep(delay)

    if verbose:
        print()
    return {"sampled": sampled, "with_positions": with_positions, "errors": errors}
