import asyncio
import ccxt
from typing import Any, Dict, Optional


def _norm_order(o: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": o.get("id"),
        "status": o.get("status"),
        "filled": float(o.get("filled", 0) or 0),
        "remaining": float(o.get("remaining", 0) or 0),
        "avg_price": float(o.get("average", 0) or 0),
        "price": float(o.get("price", 0) or 0),
        "side": o.get("side"),
        "type": o.get("type"),
        "reduce_only": o.get("reduceOnly") or o.get("reduce_only") or False,
    }


class BinanceCcxtAdapter:
    def __init__(self, ex_cfg: Dict[str, Any], fut_cfg: Optional[Dict[str, Any]] = None):
        name = str(ex_cfg.get("name", "binance")).lower()
        market = str(ex_cfg.get("market", "futures_usdtm")).lower()
        testnet = bool(ex_cfg.get("testnet", False))
        recv_window = int(ex_cfg.get("recv_window", 5000))
        api_key = ex_cfg.get("api_key") or ex_cfg.get("apiKey") or ""
        api_secret = ex_cfg.get("api_secret") or ex_cfg.get("secret") or ""

        if name not in {"binance", "binanceusdm"}:
            raise ValueError("BinanceCcxtAdapter supports only binance")

        cls = ccxt.binanceusdm if "futures" in market or "usdm" in market else ccxt.binance
        urls_cfg = None
        try:
            api_urls = cls.urls.get("api") if hasattr(cls, "urls") else None
            if api_urls and isinstance(api_urls, dict):
                urls_cfg = {"api": {}}
                if api_urls.get("public"):
                    urls_cfg["api"]["public"] = api_urls.get("public")
                if api_urls.get("private"):
                    urls_cfg["api"]["private"] = api_urls.get("private")
        except Exception:
            urls_cfg = None
        client_cfg = {
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
            "options": {
                "defaultType": "future" if "futures" in market or "usdm" in market else "spot",
                "recvWindow": recv_window,
            },
        }
        if urls_cfg:
            client_cfg["urls"] = urls_cfg
        self.client = cls(client_cfg)
        if testnet:
            try:
                self.client.set_sandbox_mode(True)
            except Exception:
                pass
            # Explicit futures testnet endpoints if needed
            if hasattr(self.client, "urls"):
                urls = self.client.urls
                if "test" in urls.get("api", {}):
                    urls["api"]["public"] = urls["test"]
                    urls["api"]["private"] = urls["test"]
                self.client.urls = urls

        self.fut_cfg = fut_cfg or {}

    async def create_order(
        self,
        symbol: str,
        side: str,
        amount: float,
        order_type: str = "market",
        price: float = None,
        reduce_only: bool = False,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        params = params or {}
        if reduce_only:
            params = {**params, "reduceOnly": True}
        def _create():
            return self.client.create_order(
                symbol=symbol,
                type=order_type,
                side=side,
                amount=amount,
                price=price,
                params=params,
            )
        o = await asyncio.to_thread(_create)
        return _norm_order(o)

    async def cancel_order(self, order_id: str, symbol: str) -> Dict[str, Any]:
        def _cancel():
            return self.client.cancel_order(order_id, symbol)
        o = await asyncio.to_thread(_cancel)
        return _norm_order(o)

    async def fetch_order(self, order_id: str, symbol: str) -> Dict[str, Any]:
        def _fetch():
            return self.client.fetch_order(order_id, symbol)
        o = await asyncio.to_thread(_fetch)
        return _norm_order(o)

    async def fetch_open_orders(self, symbol: str) -> list[Dict[str, Any]]:
        def _fetch():
            return self.client.fetch_open_orders(symbol)
        orders = await asyncio.to_thread(_fetch)
        return [_norm_order(o) for o in orders]

    async def fetch_position(self, symbol: str) -> Dict[str, Any]:
        def _positions():
            return self.client.fetch_positions([symbol])
        try:
            positions = await asyncio.to_thread(_positions)
        except Exception:
            return {}
        if not positions:
            return {}
        p = positions[0]
        return {
            "symbol": p.get("symbol"),
            "side": p.get("side"),
            "contracts": float(p.get("contracts") or 0),
            "entry_price": float(p.get("entryPrice") or 0),
            "unrealized_pnl": float(p.get("unrealizedPnl") or 0),
        }

    async def fetch_price(self, symbol: str, source: str = "mark") -> float:
        src = (source or "mark").lower()
        def _ticker():
            return self.client.fetch_ticker(symbol)
        t = await asyncio.to_thread(_ticker)
        if src == "mark":
            info = t.get("info") or {}
            mp = info.get("markPrice") or info.get("mark_price")
            if mp:
                return float(mp)
            # fallback to last if mark missing
            if t.get("last") is not None:
                return float(t["last"])
            raise ValueError("MARK_PRICE_UNAVAILABLE")
        if t.get("last") is None:
            raise ValueError("LAST_PRICE_UNAVAILABLE")
        return float(t["last"])

    async def set_leverage(self, symbol: str, leverage: int) -> None:
        if not leverage:
            return
        def _set():
            return self.client.set_leverage(leverage, symbol)
        try:
            await asyncio.to_thread(_set)
        except Exception:
            pass

    async def set_margin_mode(self, symbol: str, mode: str = "isolated") -> None:
        if not mode:
            return
        m = mode.lower()
        if m not in {"isolated", "cross"}:
            return
        def _set():
            return self.client.set_margin_mode(m, symbol)
        try:
            await asyncio.to_thread(_set)
        except Exception:
            pass
