# 币安美股（TradFi）支持 · 测试与分析记录

> 日期：2026-11-28（第二轮同日增补：vnpy 网关规范审计 §10、修改计划 §11、实施记录 §12）
> 目标：让本项目 fork 的 `vnpy_binance` 网关支持币安最新的 TradFi 类合约（美股/港股/韩股/A股/商品/外汇等永续），且改动必须符合 vnpy BaseGateway 网关规范
> 范围：§1-§9 为只读分析与实测；§10-§12 为规范审计与代码实施（改动仅落在 `vnpy_binance/linear_gateway.py`，**不改 `veighna_studio_43` 下任何 vnpy 文件**）

---

## 1. 背景与改动意图

币安 U 本位合约在原有 `contractType` 之外新增了 `TRADIFI_PERPETUAL`，用来承载非加密货币标的（美股、港股、商品、外汇、PREMARKET 等）的永续合约。官方 `vnpy_binance` 的产品映射表不认识这个类型，因此这批合约在网关里**完全不会出现**。

本项目对 `vnpy_binance/linear_gateway.py` 的本地改动就是为此（`git diff` 可见）：

- `PRODUCT_BINANCE2VT` 新增 `"TRADIFI_PERPETUAL": Product.SWAP`
- 新增 `PERPETUAL_CONTRACT_TYPES` frozenset，把「是否永续」的判定从 product 里拆出来，避免将来 product 改动影响 symbol 命名
- `on_query_contract` 里先 `if not product: continue`，再用 `contractType in PERPETUAL_CONTRACT_TYPES` 决定 `_SWAP_BINANCE` 后缀
- 日志增强：`Contract data received (total N, TRADIFI: M)`

---

## 2. 环境准备与启动验证

### 2.1 启动方式（关键：必须在项目根启动）

```bash
cd d:/Code/Python/Trading/vnpy_binance_project
E:/veighna_studio_43/python.exe script/run.py
```

原因：vnpy 在 `veighna_studio_43/Lib/site-packages/vnpy/trader/utility.py:42` 的 `_get_trader_dir()` 是按 `Path.cwd()` 找 `.vntrader`；只有项目根存在该目录才用它，否则回落到 `C:\Users\mechanic\.vntrader`，会读不到本项目的币安配置。

`script/run_keeper.py` 不可用：它依赖本项目不存在的 `tools.tiger_tools`、`ui.shedule_run_window`、`vnpy_ctp` 等模块。

### 2.2 连接实测日志（`.vntrader/log/vt_20261128.log`）

```
23:39:46 连接登录 -> BINANCE_LINEAR
23:39:47 MarketData API connected
23:39:47 PublicData API connected
23:39:48 Trade API connected
23:39:49 Contract data received (total 958, TRADIFI: 249)
23:39:51 Order data received
23:39:52 Account data received
23:39:53 Position data received
23:39:56 [RECONNECT_DEBUG] User API connected, reconnect_count reset to 0
```

三路 WS（行情 / 公共数据 / 交易）+ user stream 全部连上，委托/账户/持仓推送齐全，无 ERROR/WARN。

对比 2026-07-30 那次调试：**850 合约 / TRADIFI 150 → 958 合约 / TRADIFI 249**，说明币安这半年把 TradFi 标的扩了近一倍。

### 2.3 网络要点

- 网关配置 `.vntrader/connect_binance_linear.json`：`Server = REAL`（实盘）、代理 `127.0.0.1:10808`
- 命令行里 `HTTPS_PROXY` 环境变量指向 `127.0.0.1:60812`，该端口对该请求返回 `502 Bad Gateway`；显式改用 `10808` 才通
- 本机 `python`（PATH 里的）是 Windows Store 存根，无输出；必须用完整解释器路径

---

## 3. 测试一：exchangeInfo 结构分析（958 合约快照）

快照文件：`tests/_exchangeInfo.json`（经 10808 代理拉取 `GET /fapi/v1/exchangeInfo`）

### 3.1 contractType 分布

| contractType | 数量 |
|---|---|
| PERPETUAL | 705 |
| TRADIFI_PERPETUAL | 249 |
| CURRENT_QUARTER | 2 |
| NEXT_QUARTER | 2 |

（注：`PERPETUAL_DELIVERING`、`CURRENT_MONTH`、`NEXT_MONTH` 当前为 0，但代码映射里保留）

### 3.2 underlyingType 分布（全所）

| underlyingType | 数量 |
|---|---|
| COIN | 705 |
| EQUITY | 209 |
| HK_EQUITY | 17 |
| COMMODITY | 8 |
| KR_EQUITY | 8 |
| PREMARKET | 5 |
| INDEX | 3 |
| CN_EQUITY | 2 |
| FX | 1 |

### 3.3 249 个 TRADIFI_PERPETUAL 的类别构成

| underlyingType | 数量 | 代表标的 |
|---|---|---|
| EQUITY | 209 | TSLAUSDT, AAPLUSDT, NVDAUSDT, MSTRUSDT, COINUSDT, PLTRUSDT, METAUSDT, AMZNUSDT, HOODUSDT, QQQUSDT, EWYUSDT |
| HK_EQUITY | 17 | TENCENTUSDT, XIAOMIUSDT, MEITUANUSDT, POPMARTUSDT, KUAISHOUUSDT, HK0700USDT, BYDUSDT |
| COMMODITY | 8 | XAUUSDT, XAGUSDT 等 |
| KR_EQUITY | 8 | SAMSUNGUSDT, SKHYNIXUSDT, HYUNDAIUSDT, NAVERUSDT, KODEX200USDT |
| PREMARKET | 4 | OPENAIUSDT, MOONSHOTUSDT, OURAUSDT, PREDICTUSDT |
| CN_EQUITY | 2 | CXMTUSDT, UNITREEUSDT |
| FX | 1 | USDBRLUSDT |

另有 1 个 `PREMARKET`（PREDICTUSDT）走的是老的 `contractType = PERPETUAL`，不属于 TRADIFI 分支。

### 3.4 TradFi 样本字段（TSLAUSDT）

```json
{
  "symbol": "TSLAUSDT",
  "contractType": "TRADIFI_PERPETUAL",
  "underlyingType": "EQUITY",
  "underlyingSubType": ["TradFi"],
  "status": "TRADING",
  "baseAsset": "TSLA", "quoteAsset": "USDT", "marginAsset": "USDT",
  "quantityPrecision": 2, "pricePrecision": 5,
  "deliveryDate": 4133404800000,          // = 2100-12-25，即纯永续
  "onboardDate": 1769610600000,            // = 2026-01-28
  "filters": [
    {"filterType": "PRICE_FILTER",    "tickSize": "0.01000", "minPrice": "0.01000", "maxPrice": "100000"},
    {"filterType": "LOT_SIZE",        "minQty": "0.01",  "maxQty": "20000", "stepSize": "0.01"},
    {"filterType": "MARKET_LOT_SIZE", "minQty": "0.01",  "maxQty": "2000",  "stepSize": "0.01"},
    {"filterType": "MIN_NOTIONAL",    "notional": "5"},
    {"filterType": "MAX_NUM_ORDERS",  "limit": 200},
    {"filterType": "PERCENT_PRICE",   "multiplierUp": "1.0300", "multiplierDown": "0.9700"},
    {"filterType": "POSITION_RISK_CONTROL", "positionControlSide": "NONE"}
  ],
  "orderTypes":   ["LIMIT","MARKET","STOP","STOP_MARKET","TAKE_PROFIT","TAKE_PROFIT_MARKET","TRAILING_STOP_MARKET"],
  "timeInForce":  ["GTC","IOC","FOK","GTX","GTD"],
  "permissionSets": ["GRID","COPY","RPI","DCA","PSB"]
}
```

TradFi 相对老合约多出的顶层字段：`orderTypes`、`timeInForce`、`permissionSets`。代码目前都没读。

### 3.5 上线时间（说明这是新业务）

| 合约 | onboardDate | underlyingType |
|---|---|---|
| XAUUSDT | 2025-12-11 | COMMODITY |
| TSLAUSDT | 2026-01-28 | EQUITY |
| MSTRUSDT | 2026-02-09 | EQUITY |
| AAPLUSDT | 2026-04-06 | EQUITY |
| OPENAIUSDT | 2026-05-26 | PREMARKET |

### 3.6 其它核对项

- **无重复 symbol**：TradFi 与币币之间不存在同名冲突（`name_contract_map` 不会互相覆盖）
- **marginAsset**：248 个 USDT + 1 个 USD1
- **status**：248 个 TRADING + 1 个 SETTLING（ANTHROPICUSDT）
- **MIN_NOTIONAL**：249 个 TradFi 全部是 `5`

### 3.7 filter 类型对比：TradFi 与币币完全同构

| filterType | TRADIFI (249) | PERPETUAL (705) |
|---|---|---|
| PRICE_FILTER | 249 | 705 |
| LOT_SIZE | 249 | 705 |
| MARKET_LOT_SIZE | 249 | 705 |
| MAX_NUM_ORDERS | 249 | 705 |
| MIN_NOTIONAL | 249 | 705 |
| PERCENT_PRICE | 249 | 705 |
| POSITION_RISK_CONTROL | 247 | 705 |

→ **TradFi 没有任何新增的 filter 类型**，参数语义与币币一致，只是数值不同。这意味着网关现有那套 `PRICE_FILTER` + `LOT_SIZE` 提取逻辑「结构上」够用，问题出在取错了字段（见 §7 P0-2）。

`PERCENT_PRICE`（限价单偏离保护）实测：TradFi 245 个是 ±3%，与 BTCUSDT 相同（XAUUSDT 等 1 个是 ±2%，2 个是 ±5%）；`POSITION_RISK_CONTROL.positionControlSide` 247 个全是 `NONE`。这两项网关都没读，但 TradFi 与币币取值无差异，属既有行为，**不是 TradFi 特有问题**。

---

## 4. 测试二：实时行情 WS 通道实测

脚本：`tests/_ws_tradfi_probe.py`（用网关同款 `vnpy_websocket.WebsocketClient`，代理 10808）

对照实验：同时订阅 BTCUSDT（对照组）与 TSLAUSDT（TradFi 实验组），走网关真实用的两个端点。

### 4.1 `wss://fstream.binance.com/market/stream`（= `MarketDataApi`）

```
connected, subscribed 4 channels
SUBSCRIBE_ACK -> None
btcusdt@ticker     -> {'e': '24hrTicker', 's': 'BTCUSDT', ...}
tslausdt@ticker    -> {'e': '24hrTicker', 's': 'TSLAUSDT', 'p': '-1.31000', 'w': '399.536...'}
tslausdt@kline_1m  -> {'e': 'kline', 'k': {'t': 1795880820000, 'i': ...}}
tslausdt@markPrice -> {'e': 'markPriceUpdate', 'p': '398.68000000', 'ap': '398.68000000', ...}
```

### 4.2 `wss://fstream.binance.com/stream`（= `PublicDataApi`）

```
connected, subscribed 2 channels
btcusdt@depth10  -> {'e': 'depthUpdate', 's': 'BTCUSDT', ...}
tslausdt@depth10 -> {'e': 'depthUpdate', 's': 'TSLAUSDT', 'U': 12267826841961, ...}
```

**结论：TradFi 的四类通道（ticker / kline_1m / markPrice / depth10）全部正常推送，与币币合约行为一致。**

### 4.3 payload 字段完整性校验（防 KeyError）

脚本：`tests/_ws_tradfi_fields.py`

网关 `on_packet` 是硬编码取字段名的（`data["v"]`、`data["r"]`、`k["x"]`、`data["b"]`…），TradFi 若缺任一字段就会抛 KeyError。逐事件核对结果：

| 事件 | 网关读取字段（代码位置） | TradFi 实测 |
|---|---|---|
| `24hrTicker` | `v q o h l c E`（`:1391-1397`） | ✅ 字段齐全 |
| `markPriceUpdate` | `r T`（`:1401-1402`） | ✅ 字段齐全 |
| `kline` | `k` 内 `t T v q o h l c x`（`:1404-1424`） | ✅ 字段齐全 |
| `depthUpdate` | `b a`（`:1527-1537`） | ✅ 字段齐全 |

```
=== TSLAUSDT (TradFi) @ market/stream ===
  24hrTicker      -> OK 字段齐全
  kline           -> OK 字段齐全
  markPriceUpdate -> OK 字段齐全
=== TSLAUSDT (TradFi) @ /stream depth10 ===
  depthUpdate     -> OK 字段齐全
```

→ TradFi 的事件 payload 与币币结构完全相同，网关现有解析代码无需任何改动。

> 踩坑记录：第一版探针用裸 socket 手搓 WS 帧，`len(payload)=130 > 125` 时漏了 `126 + 2字节扩展长度`，币安回 `Invalid JSON: EOF while parsing a string`；补上扩展长度后又因为缺 ping/pong 处理，连 BTC 对照组都收不到数据。**结论是要验证就用 `vnpy_websocket`，别手搓协议。**

---

## 5. 测试三：REST 接口与账户权限实测（全部只读）

经 10808 代理，均成功：

| 接口 | TSLAUSDT 结果 |
|---|---|
| `GET /fapi/v1/klines` | 返回 1m K线（398.75/398.76…） |
| `GET /fapi/v1/depth` | 10 档盘口正常，买一 398.62 / 卖一 398.63 |
| `GET /fapi/v1/ticker/bookTicker` | bid 398.62000 × 0.95 / ask 398.63000 × 13.40 |
| `GET /fapi/v1/premiumIndex` | markPrice 398.63，indexPrice 398.917，nextFundingTime 有值 |
| `GET /fapi/v2/account`（签名） | totalWalletBalance 1.75480325，positions 958 条 |
| `GET /fapi/v1/leverageBracket`（签名） | 见下表 |

### 杠杆档位实测（代码 docstring 写的 "1-125" 是错的）

| 合约 | 最高档 initialLeverage | 该档 notionalCap |
|---|---|---|
| **TSLAUSDT** | **25x** | 150,000 |
| XAUUSDT | 100x | 50,000 |
| BTCUSDT | 150x | 300,000 |

→ TradFi 杠杆上限远低于币币，且标的之间不统一。

### 订单类型权限对比

249 个 TRADIFI 的 `(orderTypes, timeInForce)` 组合**完全一致**，且与 BTCUSDT 相同：
7 种订单类型（含 STOP / TAKE_PROFIT / TRAILING_STOP_MARKET）+ 5 种 TIF（GTC/IOC/FOK/GTX/GTD）。
→ 交易能力层面 TradFi 与币币无差异，网关现有下单代码可直接用。

**注意：本轮未下任何单**（`Server = REAL` 实盘账户，仅签名只读查询）。

---

## 6. 代码路径逐项判定（linear_gateway.py）

| 环节 | 代码位置 | TradFi 是否工作 | 判定依据 |
|---|---|---|---|
| 合约注册 | `:88` `:97-101` `:854-866` | ✅ | 249 个注册为 `TSLAUSDT_SWAP_BINANCE` / `Product.SWAP` |
| 订阅入口 | `:187-207` | ✅ | `get_contract_by_symbol` 能命中，创建 tick 并转发两个 API |
| 断线重连补订阅（行情） | `:1318-1343` | ✅ | 按 `contract.name.lower()` 重建通道，TradFi 同样适用 |
| 断线重连补订阅（盘口） | `:1468-1486` | ✅ | 同上，重建 `@depth10` 通道 |
| ticker 写回 | `:1390-1397` | ✅ | 字段结构与币币一致（见 §4.3） |
| markPrice 写回 | `:1398-1402` | ✅ | 有 funding_rate / funding_time |
| kline 写回 | `:1403-1425` | ✅ | 推 1m BarData 到 `tick.extra["bar"]` |
| depth10 写回 | `:1526-1537` | ✅ | 10 档 bid/ask 写进 tick，tick 推送由 ticker 驱动 |
| 历史K线 | `:945-980` | ✅ | 走 `/fapi/v1/klines`，TradFi 有数据 |
| 下单 | `:1664-1712` | ✅ | `:1683` 用 `contract.name`，无 product 分支；交易所侧权限已确认 |
| 撤单 | `:1714-1728` | ✅ | 同上 |
| 持仓查询 | `:766-787` | ✅ | `get_contract_by_name(name)` 命中 TradFi |
| 账户资产 | `:743-747` `:1143-1151` | ✅ | 按 `asset` 字段映射，与标的类型无关 |

> **注意区分**：上表的 ✅ 说的是「请求能发到交易所、payload 能正确解析」这一层，即 TradFi 不需要新的协议分支。§7 的 P0 是另一层——`ContractData` 里 `max_volume` / `min_volume` 的**数值**取自错误的 filter，导致 vnpy 侧的下单前校验形同虚设、真正拒单的是交易所。两者不矛盾：链路通 ≠ 参数合规。

---

## 7. 已发现的问题（按严重性排序）

### P0-1 `portfolio_gateway.py` 完全不支持 TradFi

`portfolio_gateway.py:106-109` 的 `PRODUCT_BINANCE2VT` 只有 `PERPETUAL` / `PERPETUAL_DELIVERING` / 季度合约，**没有 `TRADIFI_PERPETUAL`**，且 `:1043-1050` 仍是老的 `if product == Product.SWAP` 判定。

影响：切到组合保证金网关（`BinancePortfolioGateway`）时，美股标的在合约表里根本不存在，无法订阅也无法下单。

### P0-2 市价单数量上限取错 filter → 实盘会被拒单

`:850-852` 只读 `LOT_SIZE`：

```python
elif f["filterType"] == "LOT_SIZE":
    min_volume = float(f["minQty"])
    max_volume = float(f["maxQty"])
```

但市价单的真实数量上限是 `MARKET_LOT_SIZE.maxQty`。代码把 `LOT_SIZE.maxQty` 填进 `ContractData.max_volume`，UI 手动下单和策略下单都按它校验，一旦用市价单且数量落在 `(MARKET_LOT_SIZE.maxQty, LOT_SIZE.maxQty]` 区间，交易所直接拒单。

实测 `LOT_SIZE.maxQty / MARKET_LOT_SIZE.maxQty` 的比例分布：

| 类别 | 比例范围 | 众数 |
|---|---|---|
| TRADIFI (249) | 2x ~ 95x | **15x（62 个）、10x（48 个）** |
| PERPETUAL (705) | 1.25x ~ 5000x | **10x（346 个）** |

具体样本：

| 合约 | LOT_SIZE.maxQty | MARKET_LOT_SIZE.maxQty | 倍数 |
|---|---|---|---|
| TSLAUSDT | 20000 | 2000 | 10x |
| AAPLUSDT | 20000 | 2000 | 10x |
| NVDAUSDT | 30000 | 3000 | 10x |
| XAUUSDT | 10000 | 1000 | 10x |
| BTCUSDT | 1000 | 120 | 8.3x |

**注意：这是官方 `vnpy_binance` 的既有缺陷，不是 TradFi 特有的**（BTCUSDT 同样中招）。之所以对美股更致命，是因为 TradFi 的 `min_volume` 极小（0.01 股），单笔下单量很容易冲上千股，落进被拒区间的概率远高于币币。

### P0-3 `MIN_NOTIONAL` 完全没读 → 按「最小手」下单即被拒

代码只提取了 `PRICE_FILTER` 和 `LOT_SIZE`（`:847-852`），**从不读 `MIN_NOTIONAL`**，`ContractData` 也没有承载名义价值下限的字段。

249 个 TradFi 的 `MIN_NOTIONAL.notional` 全部是 `5`（USDT）。

按 2026-11-28 实时价格逐条核算（248 个有价）：

| 指标 | 结果 |
|---|---|
| 按 vnpy `min_volume` 下单会低于 MIN_NOTIONAL 的 | **230 / 248 = 93%** |
| 真实最小量 / vnpy `min_volume` | 最小 2x，最大 **930x**，中位 **9x** |

样本（vnpy 认为能下，实际会被拒）：

| 合约 | vnpy min_volume | 名义值 | MIN_NOTIONAL | 真实最小量 | 倍数 |
|---|---|---|---|---|---|
| TSLAUSDT | 0.01 | 3.99 | 5 | 0.02 | 2x |
| XAGUSDT | 0.001 | 0.04 | 5 | 0.115 | 115x |
| INTCUSDT | 0.01 | 0.57 | 5 | 0.09 | 9x |
| MSTRUSDT | 0.01 | 0.81 | 5 | 0.07 | 7x |
| CRCLUSDT | 0.01 | 0.49 | 5 | 0.11 | 11x |
| XAUUSDT | 0.001 | 3.66 | 5 | 0.002 | 2x |

**同样是既有缺陷，不是 TradFi 特有**：对照 `ETHUSDT`（`minQty=0.001` × 价 1649 = 1.65 USDT < `MIN_NOTIONAL=20`）也一样踩线；`BTCUSDT`（0.001 × 59455 = 59.45 > 50）刚好不踩。

之所以对美股是 P0：美股/贵金属价格几百元而 `minQty` 只有 0.01，所以「vnpy 认定的最小下单量」几乎必然低于 5 USDT 门槛 —— 93% 的标的都中招，而币币里只有高价币种刚好在线附近。

> 顺带确认的一个好消息：**所有 249 个 TradFi 的 `LOT_SIZE.minQty` 与 `stepSize` 完全相等**（minQty 分布：0.01 × 243、0.001 × 4、0.1 × 2）。所以 `vnpy_ctastrategy/engine.py:486` 的 `round_to(volume, contract.min_volume)` 取整逻辑是安全的，不会产生非法数量步长。

### P1-4 杠杆范围对 TradFi 不成立

`:618-640` `set_leverage` 的 docstring 写 `leverage: Leverage value (1-125)`。实测 TSLA 最高 25x、XAU 100x、BTC 150x。传超限值会被交易所拒（代码不做上限校验）。

### P1-5 `stop_supported=False`：服务端支持但 vnpy 只用本地停止单

`:880` 硬编码 `stop_supported=False`，而 TradFi 的 `orderTypes` 明确包含 `STOP` / `STOP_MARKET` / `TAKE_PROFIT` / `TRAILING_STOP_MARKET`。

`vnpy_ctastrategy/engine.py:489` 的逻辑是：

```python
if stop:
    if contract.stop_supported:
        return self.send_server_stop_order(...)
    else:
        return self.send_local_stop_order(...)   # ← 实际走这里
```

影响：CTA 策略里的止损单全是本地单，**进程/网络一挂保护就消失**。对隔夜持仓（美股有明确交易时段、周末休市）风险尤其大。

注：这是全局既有行为，不是 TradFi 特有问题。另外 `:1691-1693` 里 `OrderType.STOP → STOP_MARKET` 这条 UI 手动下单路径**从代码看是通的、交易所 `orderTypes` 也授权了，但本轮未实盘下单验证**（见 §8 未做事项）。

### P1-6 无交易时段概念

`deliveryDate = 2100-12-25`（纯永续），代码里没有任何交易时段/休市判断。实测周六 TSLA 仍在推 K线，但单根成交量只有 1.38 / 84.46 / 22.27 股，点差与滑点显著恶化。策略无法区分「美股已休市」和「流动性枯竭」。

### P2-7 `underlyingType` / `underlyingSubType` 未被读取，无法区分资产类别

TradFi 的 `underlyingType`（EQUITY / HK_EQUITY / KR_EQUITY / CN_EQUITY / COMMODITY / FX / PREMARKET）和 `underlyingSubType`（`["TradFi"]`）代码完全没读。

`ContractData`（`vnpy/trader/object.py:235-257`）没有可放这类信息的字段（只有 `option_*` 系列可勉强挪用），所以 TradFi 和币币在 vnpy 合约表里都是 `Product.SWAP + Exchange.GLOBAL + _SWAP_BINANCE`，策略侧无法按资产类别筛选、分组风控或分类回测。

### P2-8 不看 `status`，SETTLING 合约照样注册

`:842` 的循环不检查 `d["status"]`。ANTHROPICUSDT 当前是 `SETTLING` 也会被注册（币币侧 OMGUSDT / WAVESUSDT 等一大批下架中的合约同样如此，属既有行为）。

### P2-9 `contractType` 与 `underlyingType` 分类不一致（筛选标的时的陷阱）

实测「走老 `PERPETUAL` 但 `underlyingType != COIN`」的有 4 个：

| 合约 | underlyingType | underlyingSubType | contractType | status |
|---|---|---|---|---|
| DEFIUSDT | INDEX | `["Index"]` | PERPETUAL | SETTLING |
| BTCDOMUSDT | INDEX | `["Index","Crypto"]` | PERPETUAL | TRADING |
| ALLUSDT | INDEX | `["Index","Crypto"]` | PERPETUAL | TRADING |
| **PREDICTUSDT** | **PREMARKET** | `["Pre-Market"]` | **PERPETUAL** | TRADING |

前三个是加密指数（sub 里带 Crypto），不算非加密标的。关键是 **PREDICTUSDT**：

- 同为 `underlyingType = PREMARKET` 的 5 个标的里，OPENAIUSDT / MOONSHOTUSDT / OURAUSDT 走 `TRADIFI_PERPETUAL`，而 **PREDICTUSDT 走老的 `PERPETUAL`**。
- 反过来，走 `TRADIFI_PERPETUAL` 但 `underlyingType == COIN` 的：0 个。

→ 现有代码按 `contractType` 注册是正确的（PREDICTUSDT 走 `PERPETUAL` 分支照样注册，不漏）。**但如果将来要按 `underlyingType` 把「非加密标的」筛出来做分类风控/回测，两个维度都会漏**：按 `contractType == TRADIFI_PERPETUAL` 筛会漏 PREDICTUSDT，按 `underlyingType in (EQUITY, ...)` 筛也需要额外处理 INDEX/PREMARKET 的归属。这是后续做 P2-7 时必须注意的点。

### P2-10 一个 TradFi 用 USD1 而非 USDT

249 个里 1 个 `marginAsset = USD1`。账户按 `asset` 字段映射不会崩，但盈亏/保证金核算需注意多币种。

### 第二轮代码审计新增发现（对照 vnpy BaseGateway 规范，见 §10）

| # | 位置 | 问题 | 影响 |
|---|---|---|---|
| C1 | `:808` | `on_query_order` 用 `get_contract_by_symbol(d["symbol"])` 查 REST 返回的**交易所格式** symbol（`TSLAUSDT`），而该 map 的 key 是 vnpy 格式（`TSLAUSDT_SWAP_BINANCE`）。同文件 `:768/:1163/:1198` 都正确用 `get_contract_by_name` | 重启后活动委托永远不恢复（`connect` 契约 `gateway.py:172` 要求 orders→on_order）。美股要挂隔夜单，命中概率高 |
| C2 | `:1674-1678-1704-1805` | 同一个 `OrderData` 对象：先 `on_order` 推给事件引擎，再存进 `reqid_order_map`，拒单时 `:1805` 原地改 `status=REJECTED` 再推。**违反 `gateway.py:63-66` 数据不可变契约**（"should not be modified after passing to on_xxxx"） | 已入队的第一个事件对象被追溯篡改 |
| C3 | `:1666-1667` | symbol 查不到时只 write_log 返回 `""`，不推 REJECTED 的 OrderData。**违反 `send_order` 契约 `gateway.py:205-206`**（"failed to sent → Status.REJECTED → response on_order"） | CTA 引擎拿到 `""` 不登记委托，拒单只在日志里，策略状态机不闭环 |
| C4 | `:1155` | `if pos_data["ps"] == "BOTH"`：账户若处于双向持仓模式，所有持仓 WS 更新被**静默丢弃**（REST `:766` 路径则不受影响，口径还不一致） | 界面持仓不动、策略读不到仓位；且无任何日志说明丢弃 |
| C5 | `:75` + `:1192` | `ORDERTYPE_BINANCE2VT` 只有 LIMIT/MARKET/FAK/FOK 4 键。UI 用 `OrderType.STOP` 下单（`:1691` 发 `STOP_MARKET/GTC`）后，交易所回推的 `(STOP_MARKET, GTC)` 在 `:1192` 与 `:804` 都查不到映射被丢弃 | 服务端 STOP 单在 vnpy 里是**孤儿单**：状态卡 SUBMITTING、不生成 TradeData、重启也找不回 |
| C6 | `:1414` | kline 通道构造 `BarData(symbol=name.upper())`（交易所格式），与 tick 的 vnpy symbol 不一致 | `tick.extra["bar"]` 录库后 vt_symbol 对不上，成幽灵数据。不违反 BaseGateway 契约（不走 on_xxx），但破坏 vt_symbol 体系 |
| C7 | `:234-248` | `query_account/query_position` 是空 `pass`，但 `RestApi` 里对应方法已存在（`:557/:572`） | 规范允许（WS 推送兜底），但接回去更符合 `query_*` 的接口语义 |

> C5 直接推翻「把 `stop_supported` 直接改 True 就能用服务端止损单」的天真做法：必须先扩 `ORDERTYPE_BINANCE2VT`，否则 CTA 通过 `send_server_stop_order`（`vnpy_ctastrategy/base.py` → `OrderType.STOP`）发出的单子成交了也收不到。

---

## 8. 总体结论

**`linear_gateway.py`（U 本位合约网关）：功能上已经支持币安美股。**

合约注册（249 个 TradFi 全部进合约表）、四路实时行情（ticker / kline / markPrice / depth）、payload 字段完整性、历史K线 REST、下单/撤单通道、账户与持仓推送 —— 全部实测通过；交易所侧的订单类型（7 种）/ TIF（5 种）权限与币币合约完全一致。本地那几处改动（`TRADIFI_PERPETUAL` 映射 + `PERPETUAL_CONTRACT_TYPES` 后缀判定 + 调试日志）是这次支持的关键，方向正确，**且不需要为 TradFi 新增任何 payload 解析分支**（见 §4.3、§3.7）。

**但下单参数校验层面还差最后一公里，P0 三项不修就会在实盘被拒：**

| # | 问题 | 实测严重度 |
|---|---|---|
| P0-1 | `portfolio_gateway.py:106` 缺 `TRADIFI_PERPETUAL` 映射 | 美股在组合保证金网关里完全不可见 |
| P0-2 | `max_volume` 取 `LOT_SIZE.maxQty`，市价单真实上限是 `MARKET_LOT_SIZE.maxQty` | TradFi 差距 2x~95x，众数 15x/10x |
| P0-3 | 完全不读 `MIN_NOTIONAL = 5` | **230/248 = 93% 的 TradFi 按 vnpy 最小量下单会被拒**，中位需 9 倍量 |

P0-2 / P0-3 都是官方 `vnpy_binance` 的既有缺陷（BTCUSDT、ETHUSDT 同样中招），但对美股打击面大得多：TradFi 价格几百元而 `minQty` 只有 0.01，几乎必然落进被拒区间。

**待确认 / 本轮未做的事：**

- 未实盘下单验证（`Server = REAL`，账户权益仅 1.75 USDT；本轮全部是只读查询）
- 未验证 TradFi 的 `positionSide` / 逐仓全仓 / 组合保证金下的行为
- 未验证历史K线在美股 `onboardDate` 前后的边界返回
- 未验证 TradFi 在美股休市时段的下单拒绝码表现

---

## 9. 本次产出的文件

| 文件 | 说明 |
|---|---|
| `Task-币安美股.md` | 本文档 |
| `tests/_ws_tradfi_probe.py` | TradFi WS 通道实测（`vnpy_websocket`，含 BTCUSDT 对照组，两个端点，代理 10808） |
| `tests/_ws_tradfi_fields.py` | TradFi payload 字段完整性校验，对齐网关 `on_packet` 硬编码字段名 |
| `tests/_exchangeInfo.json` | `GET /fapi/v1/exchangeInfo` 快照（958 合约，含全部 TradFi 字段与 filters） |

复用验证命令：

```bash
cd d:/Code/Python/Trading/vnpy_binance_project

# 通道连通性实测（含 BTC 对照组）
E:/veighna_studio_43/python.exe tests/_ws_tradfi_probe.py

# payload 字段完整性校验
E:/veighna_studio_43/python.exe tests/_ws_tradfi_fields.py

# 重新拉 exchangeInfo 快照
E:/veighna_studio_43/python.exe script/debug_tradfi.py
E:/veighna_studio_43/python.exe script/test_tradfi.py
```

（`script/debug_tradfi.py` 用 `urllib` 直连，会吃 shell 里的 `HTTPS_PROXY=127.0.0.1:60812` 导致 502；需要显式改成 10808 代理。）

---

## 10. vnpy 网关规范对照（第二轮审计基准）

规范本体 = `veighna_studio_43/Lib/site-packages/vnpy/trader/gateway.py` 的 `BaseGateway` docstring（vnpy 源码禁改，以下引用即契约原文）：

### 10.1 四条硬约束

| 条款 | 位置 | 内容 |
|---|---|---|
| 基本契约 | `:43-48` | 所有方法**线程安全**、**非阻塞**、严格满足各方法 docstring 约定、**断线自动重连** |
| 数据不可变 | `:63-66` | "All the XxxData passed to callback should be constant... should not be modified after passing to on_xxxx" —— 推给 `on_xxx` 的对象之后不可再修改，缓存引用必须 `copy.copy` |
| `connect` 义务 | `:165-174` | 必须完成 5 项查询并走对应回调：contracts→on_contract、assets→on_account、holding→on_position、orders→on_order、trades→on_trade；失败要 write_log |
| `send_order` 义务 | `:201-211` | `create_order_data` → 网关内唯一 orderid → 发送；**发出则 SUBMITTING，发送失败则 REJECTED 并 on_order**；返回 `vt_orderid` |

必须实现的 7 个抽象方法：`connect / close / subscribe / send_order / cancel_order / query_account / query_position`（本网关全部实现，✅ 满足实例化条件）。

### 10.2 `ContractData` 字段语义（`vnpy/trader/object.py:242-247`，禁改）

```python
min_volume: float = 1        # minimum order volume   ← 同时被当取整步长用（见 10.3）
max_volume: float | None     # maximum order volume   ← 一套字段装不下「限价上限/市价上限」两套值
stop_supported: bool = False # whether server supports stop order
```

### 10.3 vnpy 内部对 `ContractData` 的消费点（决定兼容性红线）

| 消费点 | 位置 | 用法 |
|---|---|---|
| CTA 下单取整 | `vnpy_ctastrategy/engine.py:485-486` | `round_to(price, pricetick)`、`round_to(volume, min_volume)` |
| CTA 停止单分流 | `engine.py:488-495` | `stop_supported` 真 → `send_server_stop_order`（type=OrderType.STOP）；假 → `send_local_stop_order` |
| 网关成交取整 | `linear_gateway.py:1221` | `round_to(trade_volume, contract.min_volume)` |

→ **`min_volume` 身兼「最小下单量」与「数量步长」两职**。实测 249 个 TradFi 的 `LOT_SIZE.minQty == stepSize` 全等（见 §7 P0-3 注），现状侥幸正确；**任何修复都不得改动 `min_volume` 的取值**（例如为修 MIN_NOTIONAL 把 TSLA 的 0.01 上调到 0.02，会让 0.015 的成交被取整成 0.02，持仓失真）。

### 10.4 断线重连条款的适用方式

`vnpy_websocket/websocket_client.py:230` 用 `reconnect=1`（自研退避重连），底层自动重连 → 满足 `:48`。网关在 `on_disconnected` 里主动 `stop()+start_user_stream()`（`:1265-1269`）是 user stream 的必要补充，合规。但 `MarketDataApi/PublicDataApi.on_disconnected`（`:1431/:1542`）只 write_log——重连由底层做，重连后补订阅由各自 `on_connected` 重建（`:1318-1343/:1468-1486`，已实测对 TradFi 适用），此模式合规。

### 10.5 对照结论：现有网关的违规清单 = §7 的 C1-C7

C1 违反 `connect` 义务；C2 违反数据不可变契约；C3 违反 `send_order` 义务；C4 违反 `connect` 义务持仓部分（静默丢弃且不 write_log）；C5/C6 属 vt_symbol 与订单映射体系不自洽（规范 "satisfies all requirements written in docstring for every method" 的延伸）；C7 属接口语义不完整。

---

## 11. 修改计划（已确认方案，全部落在 `linear_gateway.py`）

### 11.1 兼容性红线（币币 + 美股两侧都不能坏）

1. **不改 `Product`**：TradFi 保持 `Product.SWAP`。改成 `Product.EQUITY` 会让 `:1334/:1359` 的 `product == Product.SWAP` 门控失效（markPrice 资金费率订阅丢失），且 TradFi 本质仍是永续互换。
2. **不改 `Exchange` / vt_symbol 体系**：`Exchange.GLOBAL + _SWAP_BINANCE` 后缀是币币与美股共存、以及已有数据库记录的根基。
3. **`min_volume` 维持 `LOT_SIZE.minQty`**（=stepSize，10.3 已论证）。
4. **`max_volume` 维持 `LOT_SIZE.maxQty`**（限价语义，币币 BTC=1000 不变）；市价上限另存内部字典，**不挤占 vnpy 字段**。
5. **vnpy 框架文件禁改**（AGENTS.md）。
6. 网关特有方法仿 CTP 网关 `extra_api` 先例（`get_leverage/set_leverage` 已是同类先例），不侵入 BaseGateway。

### 11.2 Phase 1 · 契约合规修复（与 TradFi 无关，先行）

| 改动 | 位置 | 内容 |
|---|---|---|
| P1-a | `:808` | `get_contract_by_symbol(d["symbol"])` → `get_contract_by_name(d["symbol"])` |
| P1-b | `:1674-1704` | `on_order(copy(order))` 首推；`reqid_order_map[reqid] = order` 存自有副本（`create_order_data` 返回的就是新对象，可直接持有，但**推送一律用副本**）；`:1805-1806` 改副本后 `on_order(order)` 再推副本 |
| P1-c | `:1666-1667` | symbol 查不到 → 仍 `create_order_data` 生成 orderid、置 `Status.REJECTED`、`on_order`、返回 `vt_orderid`（规范 `:205-206`） |
| P1-d | `:1414` | `symbol=name.upper()` → `contract.symbol` |
| P1-e | `:1155` | `ps in ("BOTH","LONG","SHORT")`：BOTH→`Direction.NET`，LONG/SHORT→同名 Direction；意外值 write_log |
| P1-f | `:75` 映射表 | `ORDERTYPE_BINANCE2VT` 补 `("STOP_MARKET","GTC") → OrderType.STOP`（`OrderType.STOP` 在 vnpy 枚举 `constant.py:67` 存在）。注：这是单向补全回包方向；`ORDERTYPE_VT2BINANCE` 不加 `STOP` 键以免反向覆盖（UI 的 STOP 走 `:1691` 专用分支）。补全后 `:1192/:804` 能认回服务端 STOP，`:1221` 之后可生成 TradeData |
| P1-g | `:234-248` | `query_account/query_position` 接回 `rest_api.query_*`（异步非阻塞，合规） |

### 11.3 Phase 2 · TradFi 参数支持（网关内部字典，不污染 vnpy 字段）

- `on_query_contract` 同时填充三张内部字典（key = 交易所 symbol 名，仿 `symbol_leverage_map` 模式）：
  - `symbol_market_max_volume: dict[str, float]` ← `MARKET_LOT_SIZE.maxQty`
  - `symbol_min_notional: dict[str, float]` ← `MIN_NOTIONAL.notional`
  - `symbol_underlying_type: dict[str, str]` ← `underlyingType`（Phase 3）
- `TradeApi.send_order` 发送前做**纯内存**前置校验（线程安全 ✓ 非阻塞 ✓）：
  1. `req.type in (MARKET, STOP)` 且 `volume > market_max` → REJECTED 路径，日志说明「市价单数量超 MARKET_LOT_SIZE 上限」
  2. `price×volume < min_notional`（市价/止损用最近 tick last_price 估算，无 tick 则跳过该校验只依赖交易所） → REJECTED 路径
  3. 校验数据缺失 → 放行（交易所兜底），不新增误杀
- `set_leverage` docstring 修正（"1-125" → 按 leverageBracket，实测 TSLA=25x）；杠杆档位字典本轮仍不做（需签名接口，放待办）

### 11.4 Phase 3 · 资产类别可辨识

- 网关公开方法：`get_underlying_type(vn_symbol_or_name) -> str | None`
- 用途：策略/风控按 EQUITY/HK_EQUITY/COMMODITY/... 分类。注意 §7 P2-9 的双维度陷阱：筛「非加密」时 `contractType` 与 `underlyingType` 各有漏（PREDICTUSDT），字典里存 `underlyingType` 原始值，由调用方组合判断。

### 11.5 Phase 4 · `stop_supported`（**单独提交，等用户确认**）

前置条件 = P1-f 完成且验证 STOP 回包可认回。翻转后所有 CTA 策略的止损从本地单变为服务端 `STOP_MARKET`，行为变化面大（美股隔夜场景受益最大），因此不并入 Phase 1-3。本轮未做。

### 11.6 `portfolio_gateway.py`（P0-1）本轮不动，另起一轮。

---

## 12. 实施记录（2026-11-29 00:17）

### 12.1 已实施（Phase 1 + 2 + 3，全部在 `vnpy_binance/linear_gateway.py`，+192/-35 行）

| 计划项 | 落点（改后位置） | 内容 |
|---|---|---|
| P1-a | `RestApi.on_query_order`（`:848-851`） | `get_contract_by_symbol(d["symbol"])` → `get_contract_by_name(d["symbol"])`，重启后活动委托可恢复 |
| P1-b | `TradeApi.send_order`（`:1837`）/ `on_send_order`（`:1957-1963`） | 推给 `on_order` 的一律 `copy()`；`reqid_order_map` 里的对象只作网关内部状态 |
| P1-c | `TradeApi.send_order`（`:1792-1803`） | symbol 查不到 → 推 `Status.REJECTED` 的 OrderData 副本并返回 `vt_orderid`（不再返回 `""`） |
| P1-d | `MarketDataApi.on_packet`（`:1494-1497`） | `tick.extra["bar"]` 的 `symbol` 用 `contract.symbol`（vnpy 格式），vt_symbol 一致 |
| P1-e | `UserApi.on_account`（`:1219-1257`） | `ps` 支持 BOTH→NET / LONG→LONG / SHORT→SHORT，意外值 write_log 不再静默丢弃 |
| P1-f | `ORDERTYPE_BINANCE2VT`（`:76-82`） | 补 `("STOP_MARKET","GTC") → OrderType.STOP`（只补回包方向，正向表保持 4 键） |
| P1-g | `query_account/query_position`（`:250-266`） | 空 `pass` 接回 `rest_api.query_*`（异步非阻塞） |
| Phase 2 | `on_query_contract`（`:932-951`）+ `__init__`（`:166-173`） | 新增三张网关内部字典：`symbol_market_max_volume` / `symbol_min_notional` / `symbol_underlying_type`（key=交易所 symbol 名） |
| Phase 2 | `TradeApi.pre_trade_check`（`:1732-1774`）+ `send_order` 前置调用（`:1805-1817`） | 市价/止损单量超 MARKET_LOT_SIZE、名义价值低于 MIN_NOTIONAL → 本地 REJECTED（含原因日志）；规则缺失或市价单无 tick 价时放行，交易所兜底 |
| Phase 3 | `get_underlying_type()`（`:410-429`） | 网关特有方法返回 underlyingType；docstring 注明 PREDICTUSDT 双维度陷阱 |
| 附带 | `set_leverage` docstring（`:370-377`、`:665-668`） | 删除错误的 "1-125"，注明 leverageBracket 差异（实测 BTC 150x / XAU 100x / TSLA 25x） |

**明确未做**：`stop_supported` 仍为 `False`（Phase 4，等确认）；杠杆档位字典（需签名接口）；`portfolio_gateway.py`（P0-1）；`status != TRADING` 过滤（会静默改变合约集合，另议）。

**兼容性红线全部遵守**：`Product.SWAP`、`Exchange.GLOBAL`、`_SWAP_BINANCE`、`min_volume`/`max_volume` 取值、vnpy 框架文件——全部未动。

### 12.2 验证

**离线断言**（`tests/_test_pretrade.py`，注入 `tests/_exchangeInfo.json` 快照，不联网不下单）—— **22/22 通过**：

- 合约语义不受损：TSLA `min_volume=0.01 / max_volume=20000`，BTC `max_volume=1000 / min_volume=0.001` 原样
- 字典正确：TSLA market_max=2000、BTC=120；min_notional TSLA=5、BTC=50；underlying TSLA=EQUITY、BTC=COIN（非 COIN 共 253 个）
- 拒单行为：TSLA 市价 0.01 股（名义 3.99<5）拒；0.02 股放行；3000 股市价（>2000）拒；3000 股限价不受 MARKET_LOT_SIZE 约束放行
- **币币不受损**：BTC 限价 0.001@59000（名义 59>50）放行；BTC 市价 200（>120）拒；BTC 市价 100 放行
- P1-a：REST 格式 `TSLAUSDT` 的 openOrder 能恢复成委托事件；P1-f：`STOP_MARKET/GTC` 回包不再被丢弃

**真实环境**（重启 GUI，`.vntrader/log/vt_20261129.log`）：

```
00:17:29 Contract data received (total 958, TRADIFI: 249)   ← 与改动前完全一致
00:17:30 Order / Account / Position data received
00:17:35 User API connected
00:18:01 订阅行情 TSLAUSDT_SWAP_BINANCE                      ← 订阅成功，无 symbol not found
全日志 error/exception/traceback 计数 = 0
```

**未做实盘下单验证**：账户权益仅 1.75 USDT，且 PREMARKET 休市。前置校验生效后，此前「93% 被交易所拒」的场景会在 vnpy 侧以 `rejected locally: ... below MIN_NOTIONAL 5` 形式即时可见——下次你在 UI 下 TSLA 单时即可观察（0.01 股会被本地拒，0.02 股以上应放行到交易所）。

### 12.3 本轮新增文件

| 文件 | 说明 |
|---|---|
| `tests/_test_pretrade.py` | 离线断言套件（22 项），可重复执行，不触网不下单 |

（GUI 当前由后台任务 `w726y3` 运行中，改动版。）

---

## 13. 实施记录 · 方案A：markPrice 驱动持仓浮动盈亏（2026-11-29 17:20）

### 13.1 根因（实测，非推测）

`tests/_user_stream_probe.py` 持 listenKey 监听 user stream **90 秒 → 收到 0 条事件**，同期 `TSLAUSDT@markPrice` 持续波动。结论：币安只在**已实现事件**（成交、资金费结算、保证金/杠杆变更）推 `ACCOUNT_UPDATE`，**从不因 markPrice 漂移推持仓事件**。所以 GUI 持仓「盈亏」列会冻结在上次持仓事件时刻（实测显示 `0.00051371`，反推 markPrice 398.2757 = 00:32 开仓时刻；而当时真实 markPrice 398.65 → 真实 uPnL 应为 `0.008`）。这是「币安不推 + 网关不本地重算」的设计缺口。

（附带排除的错误假设：`walletBalance` 按会计定义只随已实现事件变化，本来就不该随价格变；随价变的是权益/可用保证金，而 vnpy `AccountData` 没有「权益」字段。本轮**不动**账户余额。）

### 13.2 已实施（`vnpy_binance/linear_gateway.py`，+118/-2 行）

| 落点（改后位置） | 内容 |
|---|---|
| `PNL_PRECISION = 8`（`:46-50`） | 浮动盈亏保留的小数位（见 §13.5） |
| `__init__`（`:186-194`） | 新增网关内部缓存 `position_cache: dict[tuple[str, Direction], PositionData]`（key = 交易所 symbol 名 + vnpy 方向）+ `position_mark_map`（去抖） |
| `update_position_cache`（`:431-454`） | 记录交易所上报的最新持仓快照（entry/volume/direction/pnl）；`volume == 0` 清条目并清去抖状态；新快照到达时清去抖，强制下一个 markPrice 重算 |
| `clear_position_cache`（`:456-466`） | 清空全部缓存，供 REST 全量快照前调用 |
| `refresh_position_pnl`（`:468-511`） | 遍历该 symbol 的所有方向条目：`pnl = round((mark_price - entry_price) * 符号化 volume, PNL_PRECISION)`，与币安 `unRealizedProfit` 定义一致；NET 保留 `positionAmt` 原符号，LONG/SHORT 按 `direction` 归一化符号（防 hedge 模式上报约定翻符号）；纯内存算术，WS 回调内非阻塞 |
| `RestApi.on_query_position`（`:914` 清缓存 + `:928` 限精度 + `:933` 进缓存） | 先清再填：`positionRisk` 是账户全量视图，快照里没有的条目（已平、或账户模式切换后消失）不能留在缓存里被持续重推 |
| `UserApi.on_account`（`:1364` 限精度 + `:1368` 进缓存） | 快照进缓存（真实 `up` 覆盖本地重算值，权威值优先） |
| `MarketDataApi.on_packet` markPrice 分支（`:1599`） | 取 `data["p"]`（标记价，与之前只读 `r`/`T` 同一 payload）→ 调 `refresh_position_pnl` |

**为何 key 里带 Direction**：初版按 `name` 单键，审计时发现 dual-side（对冲）模式下同一合约的 LONG/SHORT 两条持仓会互相覆盖（后到的腿把前一条踢掉，导致一条腿盈亏冻结）。改为复合键后两条腿独立缓存、一次 markPrice 各推一条（测试第 8 组覆盖）。

**为何 REST 快照要清空**：`positionRisk` 是全量视图，若只增量更新，账户从 dual-side 切回 one-way（或持仓被外部平掉）后旧条目会成为幽灵持仓，被 markPrice 反复重推回 OMS。测试第 9 组覆盖。

**契约合规**：重推的对象是 `dataclasses.replace(cached, pnl=pnl)` 产生的**新实例**，绝不推缓存对象本身——`OmsEngine.positions` 持事件对象的引用（`vnpy/trader/engine.py:408`），若复用会被后续 mutation 污染，违反 `BaseGateway` 「推给 `on_xxx` 的对象不可再修改」。相同 markPrice 不重复推（避免冗余事件）。

**红线全部遵守**：`Product.SWAP`、`Exchange.GLOBAL`、`_SWAP_BINANCE`、`min_volume`/`max_volume`、`AccountData` 口径、vnpy 框架文件——本轮一行未动。

### 13.3 验证

`py_compile` 通过；ReadLints（severity=error）无诊断。

`tests/_test_pretrade.py` 扩到 **45/45 通过**（原 22 项 + 新增 23 项，全程离线注入 `tests/_exchangeInfo.json` 快照，不联网不下单）。新增断言覆盖：

- REST `positionRisk` 快照进缓存（entry 398.25）
- `(398.65 - 398.25) * 0.02 == 0.008` 精确命中，且缓存内原始 pnl 未被改（`0.00051371` 仍在）
- 重推对象 `is not` 缓存对象；`volume/direction/price` 保持
- 相同 markPrice 二次推送**不**产生冗余 PositionData
- dual-side 上报格式（`volume > 0` + `direction = SHORT`）跌价得正盈亏：`(3990-4000)*(-0.5) == +5`
- 平仓（`volume = 0`）清缓存；此后 markPrice 不再推持仓
- `ACCOUNT_UPDATE` 后按新快照（0.03 @ 398.10）重算得 `(399-398.10)*0.03 == 0.027`
- **币币侧不受损**：BTC `-0.002 @ 59000`，`(58000-59000)*(-0.002) == +2`
- **对冲模式**：NVDA 同时 LONG `0.05 @ 180` 与 SHORT `0.02 @ 182`，markPrice 185 一次推两条，LONG 腿 `+0.25`、SHORT 腿 `-0.06`
- **快照重置**：AMDUSDT 在缓存中 → 喂一条不含 AMD 的 `positionRisk` → AMD 条目消失且后续 markPrice 不再推

测试本身修了两个缺陷：① 事件计数竞态（`on_query_position`/`on_account` 自身也推 POSITION，采样必须在排空后，改为 `flush()`）；② `EventEngine` 线程非 daemon（`vnpy/event/engine.py:51-52` 无 `daemon=True`），断言失败或异常后进程挂死 5 分钟不退出——`check` 失败路径补 `stop()`，`__main__` 加 `try/finally` 兜底。

**真实环境（本轮已跑起来）**：GUI 用 `E:/veighna_studio_43/python.exe script/run.py` 启动（必须在项目根启动，vnpy 按 `Path.cwd()` 找 `.vntrader`；shell 里的 `HTTPS_PROXY=127.0.0.1:60812` 会 502，须先 `unset` 再走配置里的 `127.0.0.1:10808`）。日志 `.vntrader/log/vt_20261129.log`：

```
01:22:39 REST/Trade/MarketData/PublicData 全部 connected
01:22:41 Contract data received (total 958, TRADIFI: 249)   ← 与改动前一致
01:22:45 Position data received
01:22:46 User API connected, reconnect_count reset to 0
```

### 13.4 持仓「盈亏」列显示过长（跟进修复）

现象：GUI 持仓表盈亏列出现 `0.00233132780000054`。根因两层：

1. vnpy 持仓表用 `PnlCell` + `str()` **原样直出** `PositionData.pnl`（`vnpy/trader/ui/widget.py:570-593` 的 `PositionMonitor.headers`），没有任何格式化，所以浮点尾巴直接上屏。框架文件禁改，只能在网关侧控制数值。
2. `float()` 转换 `unRealizedProfit` / `up` 字符串 + 方案A 的 `(mark - entry) * vol` 二元浮点减法，都会产生 17 位有效数字的噪声。

修法：新增 `PNL_PRECISION = 8`（`:46-50`），在三处 `round(...)`——REST 直报 `unRealizedProfit`（`:928`）、WS 直报 `up`（`:1364`）、本地重算结果（`:509`）。8 位是币安自身 `unRealizedProfit` 的字符串精度，因此不会改变与交易所对账的数值，只是去掉二进制噪声。测试第 10、11 组断言：`str(pnl)` 为 `0.00233133`（长度 ≤ 12）。

### 13.5 仍未做

`stop_supported=True`（Phase 4，单独等确认）；`portfolio_gateway.py` 缺 `TRADIFI_PERPETUAL` 映射（P0-1）；杠杆档位字典（需签名 `/fapi/v1/leverageBracket`）；REST 与 WS 两路径 `AccountData.frozen` 口径不一致（`maintMargin` vs `wallet - cw`）。

---

## 14. 行情流量实测 与 depth 降频（2026-11-29 01:55）

### 14.1 订阅拓扑：WS 是合并复用的，与合约数无关

一个常见误解要先破掉：**本网关不是「每合约 2 条 WS」**。`BinanceLinearGateway` 只有 4 个 `WebsocketClient` 实例（`:157-161`），启动时各连一次，订阅新合约只是往既有连接上追加 stream：

| 客户端 | 端点 | 说明 |
|---|---|---|
| `MarketDataApi` | `wss://fstream.binance.com/market/stream` | combined 流：ticker / kline_1m / markPrice |
| `PublicDataApi` | `wss://fstream.binance.com/stream` | combined 流：depth |
| `UserApi` | `/private/ws/` | 账户私有流，按账户 1 条 |
| `TradeApi` | `ws-fapi.binance.com/ws-fapi/v1` | 交易下单通道 |

`subscribe()` 把 stream 名塞进 `new_channels`，由 timer 打包成**一条** `SUBSCRIBE` 消息发在既有连接上；断线重连时 `on_connected` 把已有 channel 整体重发，仍是同一连接。回包形如 `{"stream": ..., "data": ...}` 就是 combined stream 的封装格式。两条行情连接分开只是因为**端点不同**，不是按合约拆连接。

币安 U-M 文档的真实上限：**单条连接最多 1024 个 streams**；WS 服务器每秒最多接受 10 条消息（含 SUBSCRIBE / ping / pong），超了断连、反复超会封 IP；连接有效期 24 小时（网关 `BackoffDispatcher` 已处理重连）。按本网关每合约 4 个 stream 算：`MarketDataApi` 每合约占 3 个 → 单连接约容 **341 个合约**；`PublicDataApi` 每合约占 1 个 → 容 **1024 个**。订阅几十个美股远碰不到边。

### 14.2 单品种流量实测（`tests/_ws_traffic_probe.py`，60s 窗口，REAL + 同代理）

| stream | 服务端节奏 | TSLAUSDT | BTCUSDT |
|---|---|---|---|
| `@depth10` | 默认 250ms | 1.40 帧/s · 625 B/帧 · 52.6 KB/60s | 3.88 帧/s（打满上限）· 617 B/帧 · 143.8 KB/60s |
| `@kline_1m` | 每笔成交实时推 | 0.32 帧/s · 6.4 KB | 1.72 帧/s · 35.3 KB |
| `@ticker` | 1000ms 节流 | 0.30 帧/s · 6.1 KB | 0.48 帧/s · 9.7 KB |
| `@markPrice` | 固定 3s | 0.33 帧/s · 4.3 KB | 0.33 帧/s · 4.4 KB |

单合约全开：**TSLA ≈ 1.16 KB/s ≈ 4 MB/h ≈ 95 MB/天**；**BTC ≈ 3.2 KB/s ≈ 11 MB/h ≈ 265 MB/天**。量级可忽略（订阅 50 个合约也就 50–150 KB/s）。真正的成本是字节与帧率，不是连接数。

附带浪费点：`@kline_1m` 每笔成交都推未完成 K 线，而 `MarketDataApi.on_packet` 对 `x == False` 直接 `return`，实测 60s 里 TSLA 19 帧只有 1 帧被用（**38% 的 market 通道流量被丢弃**）；不需要分钟线时把 `"Kline Stream": "False"` 即可省掉（BTC 侧省约 18% 总流量）。

### 14.3 depth 降频实测（`tests/_ws_depth_probe.py`，同一连接同一 60s 窗口对照）

| 档位 | TSLA | BTC | 说明 |
|---|---|---|---|
| `depth10`（原状，默认 250ms） | 1.68 帧/s · 1053 B/s | 3.90 帧/s · 2409 B/s | 基线 |
| `depth5` | 1.45 · 593 B/s（−44%） | 3.88 · 1579 B/s（−34%） | **只减帧大小**（617→406 B），帧率不变 |
| `depth10@500ms` | 1.12 · 705 B/s（−33%） | 1.95 · 1216 B/s（−50%） | **只减帧率** |
| `depth5@500ms` | 1.05 · 436 B/s（**−59%**） | 1.95 · 805 B/s（**−67%**） | 两者叠加 |

**坑（实测）**：partial depth 只接受 `100ms` 与 `500ms` 两个后缀。写 `@250ms` 或 `@1000ms` 时币安**订阅不报错但一帧都不推**——想要默认 250ms 只能不写后缀。`@100ms` 反向对照：BTC 8.63 帧/s、5381 B/s（+128%）。跨轮次的绝对值随成交活跃度浮动，只比同轮内相对值。

### 14.4 已实施：`DEPTH_LEVELS` / `DEPTH_CHANNEL`（`linear_gateway.py:134-154`）

改为 `depth5@500ms`，四处一起动（漏一处就会静默失效）：

| 落点 | 内容 |
|---|---|
| `DEPTH_LEVELS = 5` / `DEPTH_CHANNEL = f"depth{...}@500ms"`（`:153-154`） | 单一真源，注释含实测数据与「只认 100/500ms」的坑 |
| `PublicDataApi.on_connected`（`:1697`） | 重连后补订阅用 `f"{name}@{DEPTH_CHANNEL}"` |
| `PublicDataApi.subscribe`（`:1715`） | 新合约订阅同上 |
| `PublicDataApi.on_packet`（`:1740`、`:1748`、`:1749`/`:1755`） | **`stream.split("@")` 必须改成 `split("@", 1)`**——channel 自带第二个 `@` 时，原写法会抛 `too many values to unpack`，被 vnpy_websocket 吞成 `on_error`，盘口全部静默丢失；匹配条件与循环上界改用常量 |

**为什么减到 5 档没有代价**（此前一条回答里我说过「6..10 档会留 0」，那是错的）：vnpy `TickData` 只声明 `bid_price_1..5` / `ask_price_1..5`（`vnpy/trader/object.py:56-77`），**根本没有 6..10 档字段**。原代码 `min(10, len)` 靠 `__setattr__` 动态造出 `bid_price_6..10`，而全 vnpy 框架与 GUI（`TickMonitor` 只显示买1/卖1）没有任何地方读它们。`DEPTH_LEVELS` 高于 5 只会写出没人能看见的属性。

另外 `PublicDataApi` **只填盘口、不推 tick**（`:1761-1762` 注释），tick 推送由 `MarketDataApi` 的 ticker（1000ms 节流）驱动——所以 depth 每秒最多约 1 次更新会被消费，250ms 的 4 倍推送本来就是过剩的，降到 500ms 对现有行为近乎无损。

### 14.5 验证

- 离线：`tests/_test_pretrade.py` 扩到 **55/55 通过**，新增 depth 组断言：常量取值、`subscribe` 产出 `tslausdt@depth5@500ms`、喂 10 档 payload 后 `bid_price_1..5` / `ask_price_1..5` / `bid_volume_5` 全填、`hasattr(tick, "bid_price_6")` 为假、旧 `depth10` channel 不再写入。
- 真实端到端（`tests/_verify_depth5.py`，网关对象直连 REAL、无 API Key、不下单）：订阅 `TSLAUSDT_SWAP_BINANCE` 后 25s，5 档买卖全有真实值（买 398.31/398.30/…/398.27，卖 398.32/…/398.36），`tick.last_price` 由 ticker 驱动正常，**无 PublicData/MarketData 异常**——证明第二个 `@` 未引发解包错误。结论 PASS。
- GUI 重启（后台任务 `SgzCo0`）：`01:50:34` 四路连接全通、`958 / TRADIFI 249` 不变、`ETHUSDT`（带 `.GLOBAL` 的那条被网关正确拒绝）与 `TSLAUSDT` 订阅成功，全天日志 exception/error 计数 **0**。
- 其它网关（`inverse_gateway.py:1190/1236/1294`、`spot_gateway.py`）各自仍用 `depth10`，本轮未动。

（GUI 里订阅时输入框要填 vnpy symbol `TSLAUSDT_SWAP_BINANCE`，带 `.GLOBAL` 会走 `Failed to subscribe data, symbol not found`。）

---
