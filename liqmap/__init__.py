"""hl-liqmap - a liquidation heatmap for Hyperliquid, built from public data.

Hyperliquid is the rare venue where every account's liquidation price is public,
so the map is built from *real* positions instead of the estimates a CEX heatmap
relies on. Coverage is always a sampled subset and the tool says so.

Built on top of hl-read (read-only, no keys).
"""
from .store import Store

__version__ = "0.1.0"
__all__ = ["Store", "__version__"]
