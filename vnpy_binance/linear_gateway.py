import hashlib
import hmac
import time
import urllib.parse
from copy import copy
from dataclasses import replace
from typing import Any
from collections.abc import Callable
from time import sleep
from datetime import datetime, timedelta

from numpy import format_float_positional

from vnpy.event import Event, EventEngine
from vnpy.trader.constant import (
    Direction,
    Exchange,
    Product,
    Status,
    OrderType,
    Interval
)
from vnpy.trader.gateway import BaseGateway
from vnpy.trader.object import (
    TickData,
    OrderData,
    TradeData,
    AccountData,
    ContractData,
    PositionData,
    BarData,
    OrderRequest,
    CancelRequest,
    SubscribeRequest,
    HistoryRequest
)
from vnpy.trader.event import EVENT_TIMER
from vnpy.trader.utility import round_to, ZoneInfo
from vnpy_rest import Request, RestClient, Response
from vnpy_websocket import WebsocketClient


# Timezone constant
UTC_TZ = ZoneInfo("UTC")

# Decimal places kept for unrealized PnL. Binance reports unrealizedProfit at
# up to 8 decimals, so rounding to that precision preserves the exchange-side
# value while stripping the binary-float tail vnpy's position table renders
# verbatim (0.00233132780000054 instead of 0.00233133).
PNL_PRECISION: int = 8

# Real server hosts
REAL_REST_HOST: str = "https://fapi.binance.com"
REAL_TRADE_HOST: str = "wss://ws-fapi.binance.com/ws-fapi/v1"
REAL_USER_HOST: str = "wss://fstream.binance.com/private/ws/"
REAL_DATA_HOST: str = "wss://fstream.binance.com/market/stream"
REAL_PUBLIC_HOST: str = "wss://fstream.binance.com/stream"

# Testnet server hosts
TESTNET_REST_HOST: str = "https://testnet.binancefuture.com"
TESTNET_TRADE_HOST: str = "wss://testnet.binancefuture.com/ws-fapi/v1"
TESTNET_USER_HOST: str = "wss://stream.binancefuture.com/ws/"
TESTNET_DATA_HOST: str = "wss://stream.binancefuture.com/stream"

# Order status map
STATUS_BINANCE2VT: dict[str, Status] = {
    "NEW": Status.NOTTRADED,
    "PARTIALLY_FILLED": Status.PARTTRADED,
    "FILLED": Status.ALLTRADED,
    "CANCELED": Status.CANCELLED,
    "REJECTED": Status.REJECTED,
    "EXPIRED": Status.CANCELLED
}

# Order type map
ORDERTYPE_VT2BINANCE: dict[OrderType, tuple[str, str]] = {
    OrderType.LIMIT: ("LIMIT", "GTC"),
    OrderType.MARKET: ("MARKET", "GTC"),
    OrderType.FAK: ("LIMIT", "IOC"),
    OrderType.FOK: ("LIMIT", "FOK"),
}
ORDERTYPE_BINANCE2VT: dict[tuple[str, str], OrderType] = {v: k for k, v in ORDERTYPE_VT2BINANCE.items()}
# Reverse mapping for server-side stop orders: UI/CTA send OrderType.STOP as
# STOP_MARKET/GTC (see TradeApi.send_order). Without these keys the exchange
# push-backs are dropped in UserApi.on_order / RestApi.on_query_order and the
# orders stay stuck in SUBMITTING as orphans.
ORDERTYPE_BINANCE2VT.update({
    ("STOP_MARKET", "GTC"): OrderType.STOP,
})

# Direction map
DIRECTION_VT2BINANCE: dict[Direction, str] = {
    Direction.LONG: "BUY",
    Direction.SHORT: "SELL"
}
DIRECTION_BINANCE2VT: dict[str, Direction] = {v: k for k, v in DIRECTION_VT2BINANCE.items()}

# Product map
PRODUCT_BINANCE2VT: dict[str, Product] = {
    "PERPETUAL": Product.SWAP,
    "PERPETUAL_DELIVERING": Product.SWAP,
    "TRADIFI_PERPETUAL": Product.SWAP,
    "CURRENT_MONTH": Product.FUTURES,
    "NEXT_MONTH": Product.FUTURES,
    "CURRENT_QUARTER": Product.FUTURES,
    "NEXT_QUARTER": Product.FUTURES,
}

# Contract types that are perpetual (永续), used for symbol suffix logic
# Separated from product mapping so future product changes don't break naming
PERPETUAL_CONTRACT_TYPES: frozenset[str] = frozenset({
    "PERPETUAL",
    "PERPETUAL_DELIVERING",
    "TRADIFI_PERPETUAL",
})

# Kline interval map
INTERVAL_VT2BINANCE: dict[Interval, str] = {
    Interval.MINUTE: "1m",
    Interval.HOUR: "1h",
    Interval.DAILY: "1d",
}

# Timedelta map
TIMEDELTA_MAP: dict[Interval, timedelta] = {
    Interval.MINUTE: timedelta(minutes=1),
    Interval.HOUR: timedelta(hours=1),
    Interval.DAILY: timedelta(days=1),
}

# Set weboscket timeout to 24 hour
WEBSOCKET_TIMEOUT = 24 * 60 * 60

# Book depth stream for PublicDataApi.
#
# Measured on REAL (60s window, same connection, side by side):
#   depth10 (default 250ms)  TSLA 1.68 帧/s 1053 B/s | BTC 3.90 帧/s 2409 B/s
#   depth5                   TSLA 1.45 帧/s  593 B/s | BTC 3.88 帧/s 1579 B/s
#   depth10@500ms            TSLA 1.12 帧/s  705 B/s | BTC 1.95 帧/s 1216 B/s
#   depth5@500ms             TSLA 1.05 帧/s  436 B/s | BTC 1.95 帧/s  805 B/s
# @500ms halves the frame rate while depth5 only shrinks each frame (617 ->
# 406 B), so combining them cuts depth traffic by ~60-67%. Binance accepts
# only the 100ms and 500ms suffixes here - writing @250ms or @1000ms returns
# no error but also sends no data, so the bare name (default 250ms) is the
# only way to get that speed.
#
# DEPTH_LEVELS = 5 costs nothing: vnpy TickData only declares bid_price_1..5 /
# ask_price_1..5 (vnpy/trader/object.py:56-77), so levels 6-10 had nowhere to
# go - the previous min(10, ...) loop invented bid_price_6..10 through
# __setattr__ and no consumer in vnpy or the GUI (TickMonitor shows the best
# bid/ask only) ever read them. Keep DEPTH_LEVELS at 5; raising it above 5
# would silently write attributes nothing can see.
DEPTH_LEVELS: int = 5
DEPTH_CHANNEL: str = f"depth{DEPTH_LEVELS}@500ms"


class BinanceLinearGateway(BaseGateway):
    """
    The Binance linear trading gateway for VeighNa.

    This gateway provides trading functionality for Binance USDT perpetual contracts
    and delivery futures through their API.

    Features:
    1. Only support crossed position
    2. Only support one-way mode
    3. Provides market data, trading, and account management capabilities
    """

    default_name: str = "BINANCE_LINEAR"

    default_setting: dict = {
        "API Key": "",
        "API Secret": "",
        "Server": ["REAL", "TESTNET"],
        "Kline Stream": ["False", "True"],
        "Proxy Host": "",
        "Proxy Port": 0
    }

    exchanges: list[Exchange] = [Exchange.GLOBAL]

    def __init__(self, event_engine: EventEngine, gateway_name: str) -> None:
        super().__init__(event_engine, gateway_name)

        self.trade_api: TradeApi = TradeApi(self)
        self.user_api: UserApi = UserApi(self)
        self.market_data_api: MarketDataApi = MarketDataApi(self)
        self.public_data_api: PublicDataApi = PublicDataApi(self)
        self.rest_api: RestApi = RestApi(self)

        self.ticks: dict[str, TickData] = {}
        self.orders: dict[str, OrderData] = {}
        self.symbol_contract_map: dict[str, ContractData] = {}
        self.name_contract_map: dict[str, ContractData] = {}
        self.symbol_leverage_map: dict[str, int] = {}

        # Exchange-side trading rules that vnpy ContractData cannot express.
        # Keyed by exchange symbol name (e.g. "TSLAUSDT"), same convention as
        # symbol_leverage_map. Used for pre-trade checks only - vnpy field
        # semantics (min_volume/max_volume) are kept untouched.
        self.symbol_market_max_volume: dict[str, float] = {}
        self.symbol_min_notional: dict[str, float] = {}
        self.symbol_underlying_type: dict[str, str] = {}

        # Last position snapshots as reported by Binance, keyed by
        # (exchange symbol name, vnpy direction) - e.g. ("TSLAUSDT", NET) -
        # because dual-side (hedge) mode reports LONG and SHORT separately for
        # one contract and they must not overwrite each other. Binance pushes
        # position events - and therefore unrealized PnL - only on realized
        # events (fill, funding, margin change), never when markPrice drifts,
        # so the gateway derives the PnL drift locally from these snapshots.
        # See refresh_position_pnl.
        self.position_cache: dict[tuple[str, Direction], PositionData] = {}
        # Mark price already used for a recompute, used to skip no-op pushes.
        self.position_mark_map: dict[tuple[str, Direction], float] = {}

    def connect(self, setting: dict) -> None:
        """
        Start server connections.

        This method establishes connections to Binance servers
        using the provided settings.

        Parameters:
            setting: A dictionary containing connection parameters including
                    API credentials, server selection, and proxy configuration
        """
        key: str = setting["API Key"]
        secret: str = setting["API Secret"]
        server: str = setting["Server"]
        kline_stream: bool = setting["Kline Stream"] == "True"
        proxy_host: str = setting["Proxy Host"]
        proxy_port: int = setting["Proxy Port"]

        self.rest_api.connect(key, secret, server, proxy_host, proxy_port)
        self.trade_api.connect(key, secret, server, proxy_host, proxy_port)
        self.market_data_api.connect(server, kline_stream, proxy_host, proxy_port)
        self.public_data_api.connect(server, proxy_host, proxy_port)

        self.event_engine.register(EVENT_TIMER, self.process_timer_event)

    def subscribe(self, req: SubscribeRequest) -> None:
        if req.symbol in self.ticks:
            return

        contract: ContractData | None = self.get_contract_by_symbol(req.symbol)
        if not contract:
            self.write_log(f"Failed to subscribe data, symbol not found: {req.symbol}")
            return

        tick: TickData = TickData(
            symbol=req.symbol,
            name=contract.name,
            exchange=Exchange.GLOBAL,
            datetime=datetime.now(UTC_TZ),
            gateway_name=self.gateway_name,
        )
        tick.extra = {}
        self.ticks[req.symbol] = tick

        self.market_data_api.subscribe(req)
        self.public_data_api.subscribe(req)

    def send_order(self, req: OrderRequest) -> str:
        """
        Send new order.

        This method forwards the order request to the trading API.

        Parameters:
            req: Order request object containing order details

        Returns:
            str: The VeighNa order ID if successful, empty string if failed
        """
        return self.trade_api.send_order(req)

    def cancel_order(self, req: CancelRequest) -> None:
        """
        Cancel existing order.

        This method forwards the cancellation request to the trading API.

        Parameters:
            req: Cancel request object containing order details
        """
        self.trade_api.cancel_order(req)

    def query_account(self) -> None:
        """
        Query account balance.

        Binance also pushes balance updates via the user data stream,
        but the REST query is wired through so that explicit queries
        behave as the BaseGateway interface expects.
        """
        self.rest_api.query_account()

    def query_position(self) -> None:
        """
        Query current positions.

        Binance also pushes position updates via the user data stream,
        but the REST query is wired through so that explicit queries
        behave as the BaseGateway interface expects.
        """
        self.rest_api.query_position()

    def query_history(self, req: HistoryRequest) -> list[BarData]:
        """
        Query historical kline data.

        This method forwards the history request to the REST API.

        Parameters:
            req: History request object containing query parameters

        Returns:
            list[BarData]: List of historical kline data bars
        """
        return self.rest_api.query_history(req)

    def close(self) -> None:
        """
        Close server connections.

        This method stops all API connections and releases resources.
        """
        self.rest_api.stop()
        self.user_api.stop()
        self.market_data_api.stop()
        self.public_data_api.stop()
        self.trade_api.stop()

    def process_timer_event(self, event: Event) -> None:
        """
        Process timer task.

        This function is called regularly by the event engine to perform scheduled tasks,
        such as keeping the user stream alive.

        Parameters:
            event: Timer event object
        """
        self.rest_api.keep_user_stream()

        self.market_data_api.subscribe_new_channels()
        self.public_data_api.subscribe_new_channels()

    def on_order(self, order: OrderData) -> None:
        """
        Save a copy of order and then push to event engine.

        Parameters:
            order: Order data object
        """
        self.orders[order.orderid] = copy(order)
        super().on_order(order)

    def get_order(self, orderid: str) -> OrderData | None:
        """
        Get previously saved order by order id.

        Parameters:
            orderid: The ID of the order to retrieve

        Returns:
            Order data object if found, None otherwise
        """
        return self.orders.get(orderid, None)

    def on_contract(self, contract: ContractData) -> None:
        """
        Save contract data in mappings and push to event engine.

        Parameters:
            contract: Contract data object
        """
        self.symbol_contract_map[contract.symbol] = contract
        self.name_contract_map[contract.name] = contract
        super().on_contract(contract)

    def get_contract_by_symbol(self, symbol: str) -> ContractData | None:
        """
        Get contract data by VeighNa symbol.

        Parameters:
            symbol: VeighNa symbol (e.g. "BTC_SWAP_BINANCE")

        Returns:
            Contract data object if found, None otherwise
        """
        return self.symbol_contract_map.get(symbol, None)

    def get_contract_by_name(self, name: str) -> ContractData | None:
        """
        Get contract data by exchange symbol name.

        Parameters:
            name: Exchange symbol name (e.g. "BTCUSDT")

        Returns:
            Contract data object if found, None otherwise
        """
        return self.name_contract_map.get(name, None)

    def set_leverage(self, symbol: str, leverage: int) -> None:
        """
        Set leverage for a specific symbol.

        Parameters:
            symbol: Exchange symbol name (e.g. "BTCUSDT")
            leverage: Leverage value. The per-symbol maximum is defined by
                    the exchange leverageBracket tiers and differs per asset
                    class (measured: BTCUSDT up to 150x, TSLAUSDT up to 25x,
                    XAUUSDT up to 100x) - values above the bracket are
                    rejected by the exchange.
        """
        self.rest_api.set_leverage(symbol, leverage)

    def get_leverage(self, symbol: str) -> int | None:
        """
        Get current leverage for a specific symbol.

        Parameters:
            symbol: Exchange symbol name (e.g. "BTCUSDT")

        Returns:
            Current leverage value if available, None otherwise
        """
        return self.symbol_leverage_map.get(symbol, None)

    def get_underlying_type(self, symbol: str) -> str | None:
        """
        Get the asset class of a contract (gateway-specific helper).

        Returns the raw exchange-side underlyingType: COIN for crypto,
        EQUITY / HK_EQUITY / KR_EQUITY / CN_EQUITY / COMMODITY / FX /
        PREMARKET / INDEX for TradFi-side contracts. Note the known
        classification inconsistency (e.g. PREDICTUSDT is PREMARKET but
        carries contractType PERPETUAL), so filtering by this value and
        by contractType are not strictly equivalent.

        Parameters:
            symbol: Exchange symbol name (e.g. "TSLAUSDT")

        Returns:
            underlyingType string if known, None otherwise
        """
        return self.symbol_underlying_type.get(symbol, None)

    def update_position_cache(self, name: str, position: PositionData) -> None:
        """
        Remember the latest exchange-reported position snapshot.

        Called by every path that receives PositionData from Binance (REST
        positionRisk and the user stream ACCOUNT_UPDATE) so that markPrice
        updates have an entry price / volume / direction to work from.
        Keyed by direction as well, because dual-side (hedge) mode reports
        LONG and SHORT separately for one contract and they must not
        overwrite each other. A flat position drops the entry.

        Parameters:
            name: Exchange symbol name (e.g. "TSLAUSDT")
            position: Position data as reported by Binance
        """
        key: tuple[str, Direction] = (name, position.direction)
        if position.volume:
            self.position_cache[key] = copy(position)
            # Force a recompute on the next mark price even if it equals the
            # last one used: the position itself has just changed.
            self.position_mark_map.pop(key, None)
        else:
            self.position_cache.pop(key, None)
            self.position_mark_map.pop(key, None)

    def clear_position_cache(self) -> None:
        """
        Drop every cached position.

        Called before a REST positionRisk snapshot is applied: that response
        is a full account view, so an entry it does not contain (a closed
        position, or one that disappeared when the account switched to
        one-way mode) must not keep being re-pushed from a stale snapshot.
        """
        self.position_cache.clear()
        self.position_mark_map.clear()

    def refresh_position_pnl(self, name: str, mark_price: float) -> None:
        """
        Recompute unrealized PnL from the current mark price and re-push.

        Binance emits position events only on realized events (fill, funding
        settlement, margin change) - never when markPrice drifts - so the pnl
        field of PositionData would otherwise stay frozen at the value the
        last position event carried. Deriving (mark price - entry price) *
        position volume reproduces the exchange-side unrealizedProfit formula
        and keeps pnl live. Pure in-memory arithmetic, so calling it from a
        websocket callback is non-blocking.

        The re-pushed object is a new dataclass instance, never the cached
        one, per the BaseGateway rule that objects handed to on_position must
        not be mutated afterwards.

        Parameters:
            name: Exchange symbol name (e.g. "TSLAUSDT")
            mark_price: Mark price from the markPrice stream
        """
        if not mark_price:
            return

        for key, cached in list(self.position_cache.items()):
            if key[0] != name:
                continue

            # Skip identical marks so a stream that repeats a value cannot
            # generate redundant pushes.
            if self.position_mark_map.get(key, None) == mark_price:
                continue

            # Normalize the sign to vnpy direction semantics: NET keeps the
            # Binance positionAmt sign, LONG/SHORT derive it from direction
            # so hedge-mode reporting conventions cannot flip the PnL sign.
            volume: float = cached.volume
            if cached.direction == Direction.LONG:
                volume = abs(volume)
            elif cached.direction == Direction.SHORT:
                volume = -abs(volume)

            pnl: float = round((mark_price - cached.price) * volume, PNL_PRECISION)

            self.position_mark_map[key] = mark_price
            self.on_position(replace(cached, pnl=pnl))


class RestApi(RestClient):
    """
    The REST API of BinanceLinearGateway.

    This class handles HTTP requests to Binance API endpoints, including:
    - Authentication and signature generation
    - Contract information queries
    - Account and position queries
    - Order management
    - Historical data queries
    - User data stream management
    """

    def __init__(self, gateway: BinanceLinearGateway) -> None:
        """
        The init method of the API.

        This method initializes the REST API with a reference to the parent gateway.

        Parameters:
            gateway: the parent gateway object for pushing callback data
        """
        super().__init__()

        self.gateway: BinanceLinearGateway = gateway
        self.gateway_name: str = gateway.gateway_name

        self.user_api: UserApi = self.gateway.user_api

        self.key: str = ""
        self.secret: bytes = b""

        self.user_stream_key: str = ""
        self.keep_alive_count: int = 0
        self.time_offset: int = 0
        self.last_time_sync: float = 0  # 上次时间校准时间戳
        self.request_count: int = 0  # 请求计数器
        self.sync_interval: int = 50  # 每 50 个请求同步一次时间

        self.order_count: int = 1_000_000
        self.order_prefix: str = ""

    def sign(self, request: Request) -> Request:
        """
        Standard callback for signing a request.

        This method adds the necessary authentication parameters and signature
        to requests that require API key authentication.

        It handles:
        1. Path construction with query parameters
        2. Timestamp generation with server time offset adjustment
        3. HMAC-SHA256 signature generation
        4. Required authentication headers

        Parameters:
            request: Request object to be signed

        Returns:
            Request: Modified request with authentication parameters
        """
        # Construct path with query parameters if they exist
        if request.params:
            path: str = request.path + "?" + urllib.parse.urlencode(request.params)
        else:
            request.params = {}
            path = request.path

        # Get current UTC timestamp in milliseconds
        timestamp: int = int(datetime.now(UTC_TZ).timestamp() * 1000)

        # Adjust timestamp based on time offset with server (if available)
        if self.time_offset != 0:
            timestamp += self.time_offset

        # Add timestamp to request parameters
        request.params["timestamp"] = timestamp
        request.params["recvWindow"] = 10000  # 增大 recvWindow 减少偶发错误

        # 请求计数器，每 50 个请求触发一次时间同步
        self.request_count += 1
        if self.request_count >= self.sync_interval:
            self.request_count = 0
            # 使用定时器异步执行，避免递归
            import threading
            threading.Timer(1.0, self._delayed_time_sync).start()

        # Generate signature using HMAC SHA256
        query: str = urllib.parse.urlencode(sorted(request.params.items()))
        signature: str = hmac.new(
            self.secret,
            query.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()

        # Append signature to query string
        query += f"&signature={signature}"
        path = request.path + "?" + query

        # Update request with signed path and clear params/data
        request.path = path
        request.params = {}
        request.data = {}

        # Add required headers for API authentication
        request.headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "X-MBX-APIKEY": self.key,
            "Connection": "close"
        }

        return request

    def on_failed(
        self,
        status_code: int,
        request: Request
    ) -> None:
        """
        Callback when request failed with non-2xx status.
        """

        msg: str = (
            f"REST request failed\n"
            f"status: {status_code}\n"
            f"method: {request.method}\n"
            f"path: {request.path}\n"
        )

        if request.response:
            msg += f"Binance RestApi Response Error: {request.response.text}"

        self.gateway.write_log(msg)

    def connect(
        self,
        key: str,
        secret: str,
        server: str,
        proxy_host: str,
        proxy_port: int
    ) -> None:
        """Start server connection"""
        self.key = key
        self.secret = secret.encode()
        self.proxy_port = proxy_port
        self.proxy_host = proxy_host
        self.server = server

        self.order_prefix = datetime.now().strftime("%y%m%d%H%M%S")

        if self.server == "REAL":
            self.init(REAL_REST_HOST, proxy_host, proxy_port)
        else:
            self.init(TESTNET_REST_HOST, proxy_host, proxy_port)

        self.start()

        self.gateway.write_log("REST API started")

        self.query_time()

    def _delayed_time_sync(self) -> None:
        """延迟时间同步（避免递归）"""
        import time
        # 双重检查，避免并发
        if time.time() - self.last_time_sync > 60:  # 至少 60 秒间隔
            self.gateway.write_log("[TIME_SYNC] 定时触发时间同步")
            self.query_time()

    def query_time(self) -> None:
        """
        Query server time to calculate local time offset.

        This function sends a request to get the exchange server time,
        which is used to calculate the local time offset for timestamp synchronization.
        """
        path: str = "/fapi/v1/time"

        self.add_request(
            "GET",
            path,
            callback=self.on_query_time
        )

    def query_account(self) -> None:
        """
        Query account balance.

        This function sends a request to get the account balance information,
        including wallet balance, available balance, and margin.
        """
        path: str = "/fapi/v3/account"

        self.add_request(
            method="GET",
            path=path,
            callback=self.on_query_account,
        )

    def query_position(self) -> None:
        """
        Query holding positions.

        This function sends a request to get current position data,
        including position amount, entry price, and unrealized profit/loss.
        """
        path: str = "/fapi/v3/positionRisk"

        self.add_request(
            method="GET",
            path=path,
            callback=self.on_query_position,
        )

    def query_order(self) -> None:
        """
        Query open orders.

        This function sends a request to get all active orders
        that have not been fully filled or cancelled.
        """
        path: str = "/fapi/v1/openOrders"

        self.add_request(
            method="GET",
            path=path,
            callback=self.on_query_order,
        )

    def query_contract(self) -> None:
        """
        Query available contracts.

        This function sends a request to get exchange information,
        including all available trading instruments, their precision,
        and trading rules.
        """
        path: str = "/fapi/v1/exchangeInfo"

        self.add_request(
            method="GET",
            path=path,
            callback=self.on_query_contract,
        )

    def set_leverage(self, symbol: str, leverage: int) -> None:
        """
        Set leverage for a specific symbol.

        This function sends a request to set the leverage for a trading pair.

        Parameters:
            symbol: Exchange symbol name (e.g. "BTCUSDT")
            leverage: Leverage value, must stay within the symbol's
                    leverageBracket tiers (see BinanceLinearGateway.set_leverage)
        """
        path: str = "/fapi/v1/leverage"

        params: dict = {
            "symbol": symbol,
            "leverage": leverage
        }

        self.add_request(
            method="POST",
            path=path,
            callback=self.on_set_leverage,
            params=params
        )

    def on_set_leverage(self, data: dict, request: Request) -> None:
        """
        Callback of set leverage.

        This function processes the set leverage response and updates
        the local leverage map.

        Parameters:
            data: Response data from the server containing symbol and leverage
            request: Original request object
        """
        symbol: str = data.get("symbol", "")
        leverage: int = data.get("leverage", 0)

        if symbol:
            self.gateway.symbol_leverage_map[symbol] = leverage
            self.gateway.write_log(f"Leverage set: {symbol} = {leverage}x")

    def start_user_stream(self) -> None:
        """
        Create listen key for user stream.

        This function sends a request to create a listen key which is
        required to establish a user data websocket connection.
        """
        self.gateway.write_log(
            f"[RECONNECT_DEBUG] start_user_stream called, "
            f"existing_key: {bool(self.user_stream_key)}"
        )
        if self.user_stream_key:  # 已有 key 时先清理 防重入（防止极端情况下重复调用）
            self.gateway.write_log(f"[RECONNECT_DEBUG] Stopping existing user_api")
            self.gateway.user_api.stop()

        path: str = "/fapi/v1/listenKey"

        self.add_request(
            method="POST",
            path=path,
            callback=self.on_start_user_stream,
        )

    def keep_user_stream(self) -> None:
        """
        Extend listen key validity.

        This function sends a request to keep the listen key active,
        which is required to maintain the user data websocket connection.
        The listen key will expire after 60 minutes if not refreshed.
        """
        if not self.user_stream_key:
            return

        self.keep_alive_count += 1
        if self.keep_alive_count < 600:
            return
        self.keep_alive_count = 0

        params: dict = {"listenKey": self.user_stream_key}

        path: str = "/fapi/v1/listenKey"

        self.add_request(
            method="PUT",
            path=path,
            callback=self.on_keep_user_stream,
            params=params,
            on_error=self.on_keep_user_stream_error
        )

    def on_query_time(self, data: dict, request: Request) -> None:
        """
        Callback of server time query.

        This function processes the server time response and calculates
        the time offset between local and server time, which is used for
        request timestamp synchronization.

        Parameters:
            data: Response data from the server
            request: Original request object
        """
        local_time: int = int(datetime.now(UTC_TZ).timestamp() * 1000)
        server_time: int = int(data["serverTime"])
        self.time_offset = server_time - local_time
        self.last_time_sync = time.time()  # 更新上次校准时间

        # self.gateway.write_log(f"[TIME_SYNC] Server time updated, local offset: {self.time_offset}ms")

        self.query_contract()

    def on_query_account(self, data: dict, request: Request) -> None:
        """
        Callback of account balance query.

        This function processes the account balance response and
        creates AccountData objects for each asset in the account.

        Parameters:
            data: Response data from the server
            request: Original request object
        """
        for asset in data["assets"]:
            account: AccountData = AccountData(
                accountid=asset["asset"],
                balance=float(asset["walletBalance"]),
                frozen=float(asset["maintMargin"]),
                gateway_name=self.gateway_name
            )

            self.gateway.on_account(account)

        self.gateway.write_log("Account data received")

    def on_query_position(self, data: list, request: Request) -> None:
        """
        Callback of holding positions query.

        This function processes the position data response and
        creates PositionData objects for each position held.

        Parameters:
            data: Response data from the server
            request: Original request object
        """
        # positionRisk is a full account view: reset the cache first so that a
        # position this response does not report (closed, or gone after an
        # account-mode switch) cannot keep being re-pushed from a stale entry.
        self.gateway.clear_position_cache()

        for d in data:
            name: str = d["symbol"]
            contract: ContractData | None = self.gateway.get_contract_by_name(name)
            if not contract:
                continue

            position: PositionData = PositionData(
                symbol=contract.symbol,
                exchange=Exchange.GLOBAL,
                direction=Direction.NET,
                volume=float(d["positionAmt"]),
                price=float(d["entryPrice"]),
                pnl=round(float(d["unRealizedProfit"]), PNL_PRECISION),
                gateway_name=self.gateway_name,
            )

            self.gateway.on_position(position)
            self.gateway.update_position_cache(name, position)

            # Update leverage info from position data
            leverage: int = int(d.get("leverage", 0))
            if leverage:
                self.gateway.symbol_leverage_map[name] = leverage

        self.gateway.write_log("Position data received")

    def on_query_order(self, data: list, request: Request) -> None:
        """
        Callback of open orders query.

        This function processes the open orders response and
        creates OrderData objects for each active order.

        Parameters:
            data: Response data from the server
            request: Original request object
        """
        for d in data:
            key: tuple[str, str] = (d["type"], d["timeInForce"])
            order_type: OrderType | None = ORDERTYPE_BINANCE2VT.get(key, None)
            if not order_type:
                continue

            # REST openOrders returns the exchange-side symbol (e.g.
            # "TSLAUSDT"), so it must be looked up via name_contract_map.
            contract: ContractData | None = self.gateway.get_contract_by_name(d["symbol"])
            if not contract:
                continue

            order: OrderData = OrderData(
                orderid=d["clientOrderId"],
                symbol=contract.symbol,
                exchange=Exchange.GLOBAL,
                price=float(d["price"]),
                volume=float(d["origQty"]),
                type=order_type,
                direction=DIRECTION_BINANCE2VT[d["side"]],
                traded=float(d["executedQty"]),
                status=STATUS_BINANCE2VT[d["status"]],
                datetime=generate_datetime(d["time"]),
                gateway_name=self.gateway_name,
            )
            self.gateway.on_order(order)

        self.gateway.write_log("Order data received")

    def on_query_contract(self, data: dict, request: Request) -> None:
        """
        Callback of available contracts query.

        This function processes the exchange info response and
        creates ContractData objects for each trading instrument.
        It handles different contract types and extracts trading rules
        like price tick, minimum/maximum volumes from filters.

        Parameters:
            data: Response data from the server
            request: Original request object
        """
        for d in data["symbols"]:
            pricetick: float = 1
            min_volume: float = 1
            max_volume: float = 1
            market_max_volume: float | None = None
            min_notional: float | None = None

            for f in d["filters"]:
                if f["filterType"] == "PRICE_FILTER":
                    pricetick = float(f["tickSize"])
                elif f["filterType"] == "LOT_SIZE":
                    min_volume = float(f["minQty"])
                    max_volume = float(f["maxQty"])
                elif f["filterType"] == "MARKET_LOT_SIZE":
                    market_max_volume = float(f["maxQty"])
                elif f["filterType"] == "MIN_NOTIONAL":
                    min_notional = float(f["notional"])

            product: Product | None = PRODUCT_BINANCE2VT.get(d["contractType"], None)
            if not product:
                continue

            # Use contractType (not product) for symbol suffix decision,
            # so that future product mapping changes (e.g. EQUITY) keep correct naming
            contract_type: str = d["contractType"]
            if contract_type in PERPETUAL_CONTRACT_TYPES:
                symbol: str = d["symbol"] + "_SWAP_BINANCE"
            elif product == Product.FUTURES:
                symbol = d["symbol"] + "_BINANCE"
            else:
                continue

            contract: ContractData = ContractData(
                symbol=symbol,
                exchange=Exchange.GLOBAL,
                name=d["symbol"],
                pricetick=pricetick,
                size=1,
                min_volume=min_volume,
                max_volume=max_volume,
                product=product,
                net_position=True,
                history_data=True,
                gateway_name=self.gateway_name,
                stop_supported=False
            )
            self.gateway.on_contract(contract)

            # Exchange-side rules that vnpy ContractData cannot express.
            # Kept in gateway-internal dicts so that min_volume/max_volume
            # semantics (LOT_SIZE based, used as round_to step by vnpy)
            # remain untouched for both crypto and TradFi contracts.
            if market_max_volume is not None:
                self.gateway.symbol_market_max_volume[d["symbol"]] = market_max_volume
            if min_notional is not None:
                self.gateway.symbol_min_notional[d["symbol"]] = min_notional

            # Asset class for TradFi awareness (EQUITY / HK_EQUITY /
            # COMMODITY / FX / PREMARKET / COIN ...), queryable via
            # gateway.get_underlying_type().
            underlying_type: str | None = d.get("underlyingType", None)
            if underlying_type:
                self.gateway.symbol_underlying_type[d["symbol"]] = underlying_type

        # 调试：输出 TRADIFI 合约数量
        tradfi_count = sum(1 for d in data["symbols"] if d.get("contractType") == "TRADIFI_PERPETUAL")
        self.gateway.write_log(f"Contract data received (total {len(data['symbols'])}, TRADIFI: {tradfi_count})")

        # Query private data after time offset is calculated
        if self.key and self.secret:
            self.query_order()
            self.query_account()
            self.query_position()
            self.start_user_stream()

    def on_start_user_stream(self, data: dict, request: Request) -> None:
        """
        Successful callback of start_user_stream.

        This function processes the listen key response and initializes
        the user data websocket connection with the provided key.

        Parameters:
            data: Response data from the server containing the listen key
            request: Original request object
        """
        self.user_stream_key = data["listenKey"]
        self.keep_alive_count = 0

        if self.server == "REAL":
            url = REAL_USER_HOST + self.user_stream_key
        else:
            url = TESTNET_USER_HOST + self.user_stream_key

        self.user_api.connect(url, self.proxy_host, self.proxy_port)

    def on_keep_user_stream(self, data: dict, request: Request) -> None:
        """
        Successful callback of keep_user_stream.

        This function handles the successful response of the listen key
        refresh request. No action is needed on success.

        Parameters:
            data: Response data from the server
            request: Original request object
        """
        pass

    def on_keep_user_stream_error(self, exception_type: type, exception_value: Exception, tb: Any, request: Request) -> None:
        """
        Error callback of keep_user_stream.

        This function handles errors from the listen key refresh request.
        Timeout exceptions are ignored as they are common and non-critical.

        Parameters:
            exception_type: Type of the exception
            exception_value: Exception instance
            tb: Traceback object
            request: Original request object
        """
        if not issubclass(exception_type, TimeoutError):        # Ignore timeout exception
            self.on_error(exception_type, exception_value, tb, request)

    def query_history(self, req: HistoryRequest) -> list[BarData]:
        """Query kline history data"""
        # Check if the contract and interval exist
        contract: ContractData | None = self.gateway.get_contract_by_symbol(req.symbol)
        if not contract:
            return []

        if not req.interval:
            return []

        # Prepare history list
        history: list[BarData] = []
        limit: int = 1500

        # Convert start time to milliseconds
        start_time: int = int(datetime.timestamp(req.start))

        while True:
            # Create query parameters
            params: dict = {
                "symbol": contract.name,
                "interval": INTERVAL_VT2BINANCE[req.interval],
                "limit": limit
            }

            params["startTime"] = start_time * 1000
            path: str = "/fapi/v1/klines"
            if req.end:
                end_time = int(datetime.timestamp(req.end))
                params["endTime"] = end_time * 1000     # Convert to milliseconds

            resp: Response = self.request(
                "GET",
                path=path,
                params=params
            )

            # Break the loop if request failed
            if resp.status_code // 100 != 2:
                msg: str = f"Query kline history failed, status code: {resp.status_code}, message: {resp.text}"
                self.gateway.write_log(msg)
                break
            else:
                data: dict = resp.json()
                if not data:
                    msg = f"No kline history data is received, start time: {start_time}"
                    self.gateway.write_log(msg)
                    break

                buf: list[BarData] = []

                for row in data:
                    bar: BarData = BarData(
                        symbol=req.symbol,
                        exchange=req.exchange,
                        datetime=generate_datetime(row[0]),
                        interval=req.interval,
                        volume=float(row[5]),
                        turnover=float(row[7]),
                        open_price=float(row[1]),
                        high_price=float(row[2]),
                        low_price=float(row[3]),
                        close_price=float(row[4]),
                        gateway_name=self.gateway_name
                    )
                    bar.extra = {
                        "trade_count": int(row[8]),
                        "active_volume": float(row[9]),
                        "active_turnover": float(row[10]),
                    }
                    buf.append(bar)

                begin: datetime = buf[0].datetime
                end: datetime = buf[-1].datetime

                history.extend(buf)
                msg = f"Query kline history finished, {req.symbol} - {req.interval.value}, {begin} - {end}"
                self.gateway.write_log(msg)

                # Break the loop if the latest data received
                if (
                    len(data) < limit
                    or (req.end and end >= req.end)
                ):
                    break

                # Update query start time
                start_dt = bar.datetime + TIMEDELTA_MAP[req.interval]
                start_time = int(datetime.timestamp(start_dt))

            # Wait to meet request flow limit
            sleep(0.5)

        # Remove the unclosed kline
        if history:
            history.pop(-1)

        return history


class UserApi(WebsocketClient):
    """
    The user data websocket API of BinanceLinearGateway.

    This class handles user data events from Binance through websocket connection.
    It processes real-time updates for:
    - Account balance changes
    - Position updates
    - Order status changes
    - Trade executions
    """

    def __init__(self, gateway: BinanceLinearGateway) -> None:
        """
        The init method of the API.

        This method initializes the websocket client with a reference to the parent gateway.

        Parameters:
            gateway: the parent gateway object for pushing callback data
        """
        super().__init__()

        self.gateway: BinanceLinearGateway = gateway
        self.gateway_name: str = gateway.gateway_name

    def connect(self, url: str, proxy_host: str, proxy_port: int) -> None:
        """
        Start server connection.

        This method establishes a websocket connection to Binance user data stream.

        Parameters:
            url: Websocket endpoint URL with listen key
            proxy_host: Proxy server hostname or IP
            proxy_port: Proxy server port
        """
        self.init(url, proxy_host, proxy_port, receive_timeout=WEBSOCKET_TIMEOUT)
        self.start()

    def on_connected(self) -> None:
        """
        Callback when server is connected.

        This function is called when the websocket connection to the server
        is successfully established. It logs the connection status.
        """
        self._reconnect_count = 0  # 重置重连计数器
        self.gateway.write_log(
            f"[RECONNECT_DEBUG] User API connected, "
            f"reconnect_count reset to 0"
        )

    def on_packet(self, packet: dict) -> None:
        """
        Callback of data update.

        This function processes websocket messages from the user data stream.
        It handles different event types including account updates, order updates,
        and listen key expiration.

        Parameters:
            packet: JSON data received from websocket
        """
        match packet["e"]:
            case "ACCOUNT_UPDATE":
                self.on_account(packet)
            case "ORDER_TRADE_UPDATE":
                self.on_order(packet)
            case "listenKeyExpired":
                self.on_listen_key_expired()

    def on_listen_key_expired(self) -> None:
        """
        Callback of listen key expired.

        This function is called when the exchange notifies that the listen key
        has expired. It will log a message and disconnect the websocket connection.
        """
        self._expired_count = getattr(self, '_expired_count', 0) + 1
        self.gateway.write_log(
            f"[RECONNECT_DEBUG] Listen key expired, "
            f"expired_count: {self._expired_count}, "
            f"time: {time.strftime('%Y-%m-%d %H:%M:%S')}"
        )
        self.stop()                    # 清理旧连接
        self.gateway.rest_api.start_user_stream()

    def on_account(self, packet: dict) -> None:
        """
        Callback of account balance and holding position update.

        This function processes the account update event from the user data stream,
        including balance changes and position updates.

        Parameters:
            packet: JSON data received from websocket
        """
        for acc_data in packet["a"]["B"]:
            account: AccountData = AccountData(
                accountid=acc_data["a"],
                balance=float(acc_data["wb"]),
                frozen=float(acc_data["wb"]) - float(acc_data["cw"]),
                gateway_name=self.gateway_name
            )

            if account.balance:
                self.gateway.on_account(account)

        for pos_data in packet["a"]["P"]:
            # Gateway declares one-way mode (ps == BOTH). Accept LONG/SHORT as
            # well so that positions are never silently dropped when the
            # account happens to be in dual-side mode; unexpected values are
            # logged instead of discarded without a trace.
            position_side: str = pos_data["ps"]
            if position_side == "BOTH":
                direction: Direction = Direction.NET
            elif position_side == "LONG":
                direction = Direction.LONG
            elif position_side == "SHORT":
                direction = Direction.SHORT
            else:
                self.gateway.write_log(
                    f"Unknown position side {position_side} for {pos_data['s']}, position update skipped"
                )
                continue

            volume = pos_data["pa"]
            if "." in volume:
                volume = float(volume)
            else:
                volume = int(volume)

            name: str = pos_data["s"]
            contract: ContractData | None = self.gateway.get_contract_by_name(name)
            if not contract:
                continue

            position: PositionData = PositionData(
                symbol=contract.symbol,
                exchange=Exchange.GLOBAL,
                direction=direction,
                volume=volume,
                price=float(pos_data["ep"]),
                pnl=round(float(pos_data["up"]), PNL_PRECISION),
                gateway_name=self.gateway_name,
            )
            self.gateway.on_position(position)
            self.gateway.update_position_cache(name, position)

    def on_order(self, packet: dict) -> None:
        """
        Callback of order and trade update.

        This function processes the order update event from the user data stream,
        including order status changes and trade executions.

        Parameters:
            packet: JSON data received from websocket
        """
        ord_data: dict = packet["o"]

        # Filter unsupported order type
        key: tuple[str, str] = (ord_data["o"], ord_data["f"])
        order_type: OrderType | None = ORDERTYPE_BINANCE2VT.get(key, None)
        if not order_type:
            return

        # Filter unsupported symbol
        name: str = ord_data["s"]
        contract: ContractData | None = self.gateway.get_contract_by_name(name)
        if not contract:
            return

        # Create and push order
        order: OrderData = OrderData(
            symbol=contract.symbol,
            exchange=Exchange.GLOBAL,
            orderid=str(ord_data["c"]),
            type=order_type,
            direction=DIRECTION_BINANCE2VT[ord_data["S"]],
            price=float(ord_data["p"]),
            volume=float(ord_data["q"]),
            traded=float(ord_data["z"]),
            status=STATUS_BINANCE2VT[ord_data["X"]],
            datetime=generate_datetime(packet["E"]),
            gateway_name=self.gateway_name,
        )

        self.gateway.on_order(order)

        # Round trade volume to meet step size
        trade_volume: float = float(ord_data["l"])
        trade_volume = round_to(trade_volume, contract.min_volume)
        if not trade_volume:
            return

        # Create and push trade
        trade: TradeData = TradeData(
            symbol=order.symbol,
            exchange=order.exchange,
            orderid=order.orderid,
            tradeid=ord_data["t"],
            direction=order.direction,
            price=float(ord_data["L"]),
            volume=trade_volume,
            datetime=generate_datetime(ord_data["T"]),
            gateway_name=self.gateway_name,
        )
        self.gateway.on_trade(trade)

    def on_disconnected(self, status_code: int, msg: str) -> None:
        """
        Callback when server is disconnected.

        This function is called when the websocket connection is closed.
        It logs the disconnection details and attempts to restart the user stream.

        Parameters:
            status_code: HTTP status code for the disconnection
            msg: Disconnection message
        """
        self._reconnect_count = getattr(self, '_reconnect_count', 0) + 1
        self._last_disconnect_time = getattr(self, '_last_disconnect_time', 0)
        current_time = time.time()
        time_diff = current_time - self._last_disconnect_time
        self._last_disconnect_time = current_time

        # 转义花括号避免 loguru 格式化错误
        safe_msg = str(msg).replace("{", "{{").replace("}", "}}")
        self.gateway.write_log(
            f"[RECONNECT_DEBUG] User API disconnected, "
            f"code: {status_code}, msg: {safe_msg}, "
            f"reconnect_count: {self._reconnect_count}, "
            f"time_since_last: {time_diff:.2f}s"
        )
        # 先停止当前连接（防止旧线程继续用过期 key 重连）
        self.gateway.write_log(f"[RECONNECT_DEBUG] Calling self.stop()")
        self.stop()
        # 重新创建 listenKey 并连接（RestApi 会处理新 key）
        self.gateway.write_log(f"[RECONNECT_DEBUG] Calling start_user_stream()")
        self.gateway.rest_api.start_user_stream()

    def on_error(self, e: Exception) -> None:
        """
        Callback when exception raised.

        This function is called when an exception occurs in the user data
        websocket connection. It logs the exception details for troubleshooting.

        Parameters:
            e: The exception that was raised
        """
        # 转义花括号避免 loguru 格式化错误
        msg = str(e).replace("{", "{{").replace("}", "}}")
        self.gateway.write_log(f"User API exception: {msg}")


class MarketDataApi(WebsocketClient):
    """
    行情数据 API - 连接 /market/stream
    负责订阅：ticker / miniTicker / markPrice / kline
    """

    def __init__(self, gateway: BinanceLinearGateway) -> None:
        super().__init__()

        self.gateway: BinanceLinearGateway = gateway
        self.gateway_name: str = gateway.gateway_name

        self.reqid: int = 0
        self.kline_stream: bool = False
        self.new_channels: list[str] = []

    def connect(
        self,
        server: str,
        kline_stream: bool,
        proxy_host: str,
        proxy_port: int,
    ) -> None:
        self.kline_stream = kline_stream

        if server == "REAL":
            self.init(REAL_DATA_HOST, proxy_host, proxy_port, receive_timeout=WEBSOCKET_TIMEOUT)
        else:
            self.init(TESTNET_DATA_HOST, proxy_host, proxy_port, receive_timeout=WEBSOCKET_TIMEOUT)

        self.start()

    def on_connected(self) -> None:
        self.gateway.write_log("MarketData API connected")

        if self.gateway.ticks:
            channels = []
            for vn_symbol in self.gateway.ticks.keys():
                contract: ContractData | None = self.gateway.get_contract_by_symbol(vn_symbol)
                if not contract:
                    continue
                name = contract.name.lower()

                channels.append(f"{name}@ticker")

                if self.kline_stream:
                    channels.append(f"{name}@kline_1m")

                if contract.product == Product.SWAP:
                    channels.append(f"{name}@markPrice")

            if channels:
                packet: dict = {
                    "method": "SUBSCRIBE",
                    "params": channels,
                    "id": self.reqid
                }
                self.send_packet(packet)

    def subscribe(self, req: SubscribeRequest) -> None:
        contract: ContractData | None = self.gateway.get_contract_by_symbol(req.symbol)
        if not contract:
            return

        self.reqid += 1

        channels: list[str] = [
            f"{contract.name.lower()}@ticker",
        ]

        if self.kline_stream:
            channels.append(f"{contract.name.lower()}@kline_1m")

        if contract.product == Product.SWAP:
            channels.append(f"{contract.name.lower()}@markPrice")

        self.new_channels.extend(channels)

    def subscribe_new_channels(self) -> None:
        if not self.new_channels:
            return

        packet: dict = {
            "method": "SUBSCRIBE",
            "params": self.new_channels,
            "id": self.reqid
        }
        self.send_packet(packet)
        self.new_channels = []

    def on_packet(self, packet: dict) -> None:
        stream: str | None = packet.get("stream", None)
        if not stream:
            return

        data: dict = packet["data"]
        name, channel = stream.split("@")
        contract: ContractData | None = self.gateway.get_contract_by_name(name.upper())
        if not contract:
            return
        tick: TickData | None = self.gateway.ticks.get(contract.symbol)
        if not tick:
            return

        if channel == "ticker":
            tick.volume = float(data["v"])
            tick.turnover = float(data["q"])
            tick.open_price = float(data["o"])
            tick.high_price = float(data["h"])
            tick.low_price = float(data["l"])
            tick.last_price = float(data["c"])
            tick.datetime = generate_datetime(float(data["E"]))
        elif channel == "markPrice":
            if tick.extra is None:
                tick.extra = {}
            tick.extra["funding_rate"] = float(data["r"])
            tick.extra["funding_time"] = int(data["T"])

            # Mark price is the price basis Binance itself uses for the
            # unrealized PnL it reports, so reuse it to keep the pnl field of
            # any open position on this contract live (see refresh_position_pnl).
            self.gateway.refresh_position_pnl(contract.name, float(data["p"]))
        else:
            kline_data: dict = data["k"]
            bar_ready: bool = kline_data.get("x", False)
            if not bar_ready:
                return

            if tick.extra is None:
                tick.extra = {}

            dt: datetime = generate_datetime(float(kline_data["t"]))
            tick.extra["bar"] = BarData(
                symbol=contract.symbol,
                exchange=Exchange.GLOBAL,
                datetime=dt.replace(second=0, microsecond=0),
                interval=Interval.MINUTE,
                volume=float(kline_data["v"]),
                turnover=float(kline_data["q"]),
                open_price=float(kline_data["o"]),
                high_price=float(kline_data["h"]),
                low_price=float(kline_data["l"]),
                close_price=float(kline_data["c"]),
                gateway_name=self.gateway_name
            )

        if tick.last_price:
            tick.localtime = datetime.now()
            self.gateway.on_tick(copy(tick))

    def on_disconnected(self, status_code: int, msg: str) -> None:
        self.gateway.write_log(f"MarketData API disconnected, code: {status_code}, msg: {msg}")

    def on_error(self, e: Exception) -> None:
        # 转义花括号避免 loguru 格式化错误
        msg = str(e).replace("{", "{{").replace("}", "}}")
        self.gateway.write_log(f"MarketData API exception: {msg}")


class PublicDataApi(WebsocketClient):
    """
    公共数据 API - 连接 /stream (REAL_PUBLIC_HOST)
    负责订阅：DEPTH_CHANNEL（默认 depth5@500ms）
    """

    def __init__(self, gateway: BinanceLinearGateway) -> None:
        super().__init__()

        self.gateway: BinanceLinearGateway = gateway
        self.gateway_name: str = gateway.gateway_name

        self.reqid: int = 0
        self.new_channels: list[str] = []

    def connect(
        self,
        server: str,
        proxy_host: str,
        proxy_port: int,
    ) -> None:
        if server == "REAL":
            self.init(REAL_PUBLIC_HOST, proxy_host, proxy_port, receive_timeout=WEBSOCKET_TIMEOUT)
        else:
            self.init(TESTNET_DATA_HOST, proxy_host, proxy_port, receive_timeout=WEBSOCKET_TIMEOUT)

        self.start()

    def on_connected(self) -> None:
        self.gateway.write_log("PublicData API connected")

        if self.gateway.ticks:
            channels = []
            for vn_symbol in self.gateway.ticks.keys():
                contract: ContractData | None = self.gateway.get_contract_by_symbol(vn_symbol)
                if not contract:
                    continue
                name = contract.name.lower()
                channels.append(f"{name}@{DEPTH_CHANNEL}")

            if channels:
                packet: dict = {
                    "method": "SUBSCRIBE",
                    "params": channels,
                    "id": self.reqid
                }
                self.send_packet(packet)

    def subscribe(self, req: SubscribeRequest) -> None:
        contract: ContractData | None = self.gateway.get_contract_by_symbol(req.symbol)
        if not contract:
            return

        self.reqid += 1

        channels: list[str] = [
            f"{contract.name.lower()}@{DEPTH_CHANNEL}",
        ]
        self.new_channels.extend(channels)

    def subscribe_new_channels(self) -> None:
        if not self.new_channels:
            return

        packet: dict = {
            "method": "SUBSCRIBE",
            "params": self.new_channels,
            "id": self.reqid
        }
        self.send_packet(packet)
        self.new_channels = []

    def on_packet(self, packet: dict) -> None:
        stream: str | None = packet.get("stream", None)
        if not stream:
            return

        data: dict = packet["data"]
        # maxsplit is required: the channel part of a combined stream can hold
        # its own @ (tslausdt@depth5@500ms), and a bare split("@") would raise
        # "too many values to unpack" and silently drop every book update.
        name, channel = stream.split("@", 1)
        contract: ContractData | None = self.gateway.get_contract_by_name(name.upper())
        if not contract:
            return
        tick: TickData | None = self.gateway.ticks.get(contract.symbol)
        if not tick:
            return

        if channel == DEPTH_CHANNEL:
            bids: list = data["b"]
            for n in range(min(DEPTH_LEVELS, len(bids))):
                price, volume = bids[n]
                tick.__setattr__("bid_price_" + str(n + 1), float(price))
                tick.__setattr__("bid_volume_" + str(n + 1), float(volume))

            asks: list = data["a"]
            for n in range(min(DEPTH_LEVELS, len(asks))):
                price, volume = asks[n]
                tick.__setattr__("ask_price_" + str(n + 1), float(price))
                tick.__setattr__("ask_volume_" + str(n + 1), float(volume))

        # 注意：PublicDataApi 只更新盘口数据，不推送 tick
        # tick 推送由 MarketDataApi (ticker) 驱动

    def on_disconnected(self, status_code: int, msg: str) -> None:
        self.gateway.write_log(f"PublicData API disconnected, code: {status_code}, msg: {msg}")

    def on_error(self, e: Exception) -> None:
        # 转义花括号避免 loguru 格式化错误
        msg = str(e).replace("{", "{{").replace("}", "}}")
        self.gateway.write_log(f"PublicData API exception: {msg}")


class TradeApi(WebsocketClient):
    """
    The trading websocket API of BinanceLinearGateway.

    This class handles trading operations with Binance through websocket connection.
    It provides functionality for:
    - Order placement
    - Order cancellation
    - Request authentication and signature generation
    """

    def __init__(self, gateway: BinanceLinearGateway) -> None:
        """
        The init method of the API.

        This method initializes the websocket client with a reference to the parent gateway.

        Parameters:
            gateway: the parent gateway object for pushing callback data
        """
        super().__init__()

        self.gateway: BinanceLinearGateway = gateway
        self.gateway_name: str = gateway.gateway_name

        self.key: str = ""
        self.secret: bytes = b""
        self.proxy_port: int = 0
        self.proxy_host: str = ""
        self.server: str = ""

        self.reqid: int = 0
        self.order_count: int = 0
        self.order_prefix: str = ""

        self.reqid_callback_map: dict[int, Callable] = {}
        self.reqid_order_map: dict[int, OrderData] = {}

    def connect(
        self,
        key: str,
        secret: str,
        server: str,
        proxy_host: str,
        proxy_port: int
    ) -> None:
        """
        Start server connection.

        This method initializes the API credentials and establishes
        a websocket connection to Binance trading API.

        Parameters:
            key: API Key for authentication
            secret: API Secret for request signing
            server: Server type ("REAL" or "TESTNET")
            proxy_host: Proxy server hostname or IP
            proxy_port: Proxy server port
        """
        self.key = key
        self.secret = secret.encode()
        self.proxy_port = proxy_port
        self.proxy_host = proxy_host
        self.server = server

        self.order_prefix = datetime.now().strftime("%y%m%d%H%M%S")

        if self.server == "REAL":
            self.init(REAL_TRADE_HOST, proxy_host, proxy_port)
        else:
            self.init(TESTNET_TRADE_HOST, proxy_host, proxy_port)

        self.start()

    def sign(self, params: dict) -> None:
        """
        Generate the signature for the request.

        This function creates an HMAC-SHA256 signature required for
        authenticated API requests to Binance.

        Parameters:
            params: Dictionary containing the parameters to be signed
        """
        timestamp: int = int(time.time() * 1000)
        timestamp += self.gateway.rest_api.time_offset  # 添加 time_offset
        
        params["timestamp"] = timestamp
        params["recvWindow"] = 5000  # 添加 recvWindow（与 RestApi 一致）

        payload: str = "&".join([f"{k}={v}" for k, v in sorted(params.items())])
        signature: str = hmac.new(
            self.secret,
            payload.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()
        params["signature"] = signature

    def pre_trade_check(self, contract: ContractData, req: OrderRequest) -> str:
        """
        Check order against exchange-side filters that vnpy ContractData
        cannot express (MARKET_LOT_SIZE upper bound, MIN_NOTIONAL lower bound).

        Returns an explanation string when the order must be rejected
        locally, or an empty string to let it pass. Missing rule entries
        never reject - the exchange remains the final authority.
        """
        name: str = contract.name

        # Market-type orders (MARKET / STOP -> STOP_MARKET) are bounded by
        # MARKET_LOT_SIZE.maxQty, which is commonly far below LOT_SIZE.maxQty
        # (TSLAUSDT: 2,000 vs 20,000; BTCUSDT: 120 vs 1,000).
        market_max: float | None = self.gateway.symbol_market_max_volume.get(name, None)
        if (
            market_max is not None
            and req.type in {OrderType.MARKET, OrderType.STOP}
            and req.volume > market_max
        ):
            return (
                f"{req.symbol}: order volume {req.volume} exceeds "
                f"MARKET_LOT_SIZE max {market_max} for market-type orders"
            )

        # MIN_NOTIONAL lower bound. vnpy's min_volume is the LOT_SIZE step and
        # stays untouched; the notional floor is checked here instead.
        min_notional: float | None = self.gateway.symbol_min_notional.get(name, None)
        if min_notional is not None:
            price: float = req.price
            if req.type in {OrderType.MARKET, OrderType.STOP}:
                tick: TickData | None = self.gateway.ticks.get(req.symbol)
                price = tick.last_price if tick else 0.0

            if price:
                notional: float = price * req.volume
                if notional < min_notional:
                    return (
                        f"{req.symbol}: order notional {notional:.2f} is below "
                        f"MIN_NOTIONAL {min_notional} (price estimate {price})"
                    )

        return ""

    def send_order(self, req: OrderRequest) -> str:
        """
        Send new order to Binance.

        This function creates and sends a new order request to the exchange.
        It handles different order types including market, limit, and stop orders.

        Parameters:
            req: Order request object containing order details

        Returns:
            vt_orderid: The VeighNa order ID (gateway_name.orderid). On local
                       rejection (unknown symbol or pre-trade rule violation)
                       a REJECTED OrderData is pushed via on_order and its
                       vt_orderid is still returned, per BaseGateway contract.
        """
        # Get contract
        contract: ContractData | None = self.gateway.get_contract_by_symbol(req.symbol)
        if not contract:
            self.gateway.write_log(f"Failed to send order, symbol not found: {req.symbol}")

            # Per BaseGateway.send_order contract: when the request cannot be
            # sent, push a REJECTED OrderData and still return vt_orderid,
            # so strategy-side state machines stay closed-loop.
            self.order_count += 1
            rejectid: str = self.order_prefix + str(self.order_count)
            rejected: OrderData = req.create_order_data(rejectid, self.gateway_name)
            rejected.status = Status.REJECTED
            self.gateway.on_order(copy(rejected))
            return rejected.vt_orderid

        # Pre-trade rule checks against exchange filters that vnpy ContractData
        # cannot express (MARKET_LOT_SIZE max / MIN_NOTIONAL floor).
        # Pure in-memory dict lookups: thread-safe and non-blocking.
        reject_msg: str = self.pre_trade_check(contract, req)
        if reject_msg:
            self.gateway.write_log(f"Failed to send order, rejected locally: {reject_msg}")

            self.order_count += 1
            rejectid = self.order_prefix + str(self.order_count)
            rejected = req.create_order_data(rejectid, self.gateway_name)
            rejected.status = Status.REJECTED
            self.gateway.on_order(copy(rejected))
            return rejected.vt_orderid

        # Generate new order id
        self.order_count += 1
        orderid: str = self.order_prefix + str(self.order_count)

        # Push a submitting order event.
        # The order object kept in reqid_order_map stays as gateway-internal
        # state; every object passed to on_order must be a copy, per the
        # BaseGateway immutability contract (gateway.py:63-66).
        order: OrderData = req.create_order_data(
            orderid,
            self.gateway_name
        )
        self.gateway.on_order(copy(order))

        # Create order parameters
        params: dict = {
            "apiKey": self.key,
            "symbol": contract.name,
            "side": DIRECTION_VT2BINANCE[req.direction],
            "quantity": format_float(req.volume),
            "newClientOrderId": orderid,
        }

        if req.type == OrderType.MARKET:
            params["type"] = "MARKET"
        elif req.type == OrderType.STOP:
            params["type"] = "STOP_MARKET"
            params["stopPrice"] = format_float(req.price)
        else:
            order_type, time_condition = ORDERTYPE_VT2BINANCE[req.type]
            params["type"] = order_type
            params["timeInForce"] = time_condition
            params["price"] = format_float(req.price)

        self.sign(params)

        self.reqid += 1
        self.reqid_callback_map[self.reqid] = self.on_send_order
        self.reqid_order_map[self.reqid] = order

        packet: dict = {
            "id": self.reqid,
            "method": "order.place",
            "params": params,
        }
        self.send_packet(packet)
        return order.vt_orderid

    def cancel_order(self, req: CancelRequest) -> None:
        """
        Cancel existing order on Binance.

        This function sends a request to cancel an existing order on the exchange.

        Parameters:
            req: Cancel request object containing order details
        """
        contract: ContractData | None = self.gateway.get_contract_by_symbol(req.symbol)
        if not contract:
            self.gateway.write_log(f"Failed to cancel order, symbol not found: {req.symbol}")
            return

        params: dict = {
            "apiKey": self.key,
            "symbol": contract.name,
            "origClientOrderId": req.orderid
        }
        self.sign(params)

        self.reqid += 1
        self.reqid_callback_map[self.reqid] = self.on_cancel_order

        packet: dict = {
            "id": self.reqid,
            "method": "order.cancel",
            "params": params,
        }
        self.send_packet(packet)

    def on_connected(self) -> None:
        """
        Callback when server is connected.

        This function is called when the trading websocket connection
        is successfully established. It logs the connection status.
        """
        self.gateway.write_log("Trade API connected")

    def on_disconnected(self, status_code: int, msg: str) -> None:
        """
        Callback when server is disconnected.

        This function is called when the trading websocket connection
        is closed. It logs the disconnection details.

        Parameters:
            status_code: HTTP status code for the disconnection
            msg: Disconnection message
        """
        self.gateway.write_log(f"Trade API disconnected, code: {status_code}, msg: {msg}")

    def on_packet(self, packet: dict) -> None:
        """
        Callback of data update.

        This function processes responses from the trading websocket API.
        It routes the response to the appropriate callback function based
        on the request ID.

        Parameters:
            packet: JSON data received from websocket
        """
        reqid: int = packet.get("id", 0)
        callback: Callable | None = self.reqid_callback_map.get(reqid, None)
        if callback:
            callback(packet)

    def on_send_order(self, packet: dict) -> None:
        """
        Callback of send order.

        This function processes the response to an order placement request.
        It handles errors by logging the details and updating the order status.

        Parameters:
            packet: JSON data received from websocket
        """
        error: dict | None = packet.get("error", None)
        if not error:
            return

        error_code: str = error["code"]
        error_msg: str = error["msg"]
        msg: str = f"Order rejected, code: {error_code}, message: {error_msg}"
        self.gateway.write_log(msg)

        reqid: int = packet.get("id", 0)
        order: OrderData | None = self.reqid_order_map.get(reqid, None)
        if order:
            # Keep the map entry as internal state, push a fresh copy so that
            # previously dispatched OrderData objects are never mutated.
            order.status = Status.REJECTED
            self.gateway.on_order(copy(order))

    def on_cancel_order(self, packet: dict) -> None:
        """
        Callback of cancel order.

        This function processes the response to an order cancellation request.
        It handles errors by logging the details.

        Parameters:
            packet: JSON data received from websocket
        """
        error: dict | None = packet.get("error", None)
        if not error:
            return

        error_code: str = error["code"]
        error_msg: str = error["msg"]
        msg: str = f"Cancel rejected, code: {error_code}, message: {error_msg}"
        self.gateway.write_log(msg)

    def on_error(self, e: Exception) -> None:
        """
        Callback when exception raised.

        This function is called when an exception occurs in the trading
        websocket connection. It logs the exception details for troubleshooting.

        Parameters:
            e: The exception that was raised
        """
        # 转义花括号避免 loguru 格式化错误
        msg = str(e).replace("{", "{{").replace("}", "}}")
        self.gateway.write_log(f"Trade API exception: {msg}")


def generate_datetime(timestamp: float) -> datetime:
    """
    Generate datetime object from Binance timestamp.

    This function converts a Binance millisecond timestamp to a datetime object
    with UTC timezone.

    Parameters:
        timestamp: Binance timestamp in milliseconds

    Returns:
        Datetime object with UTC timezone
    """
    dt: datetime = datetime.fromtimestamp(timestamp / 1000, tz=UTC_TZ)
    return dt


def format_float(f: float) -> str:
    """
    Convert float number to string with correct precision.

    This function formats floating point numbers to avoid precision errors
    when sending requests to Binance.

    Parameters:
        f: The floating point number to format

    Returns:
        Formatted string representation of the number

    Note:
        Fixes potential error -1111: Parameter "quantity" has too much precision
    """
    return format_float_positional(f, trim="-")
