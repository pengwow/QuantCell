"""QuantCell 市场数据命名空间（顶层入口）。

本包是系统内唯一市场数据域的统一命名空间，按市场分子包：
- market.crypto:   加密交易所实时行情回源（币安现货+永续，无状态，不落库）
- market.cn_a:      A 股（沪深主板）历史数据域（AKShare 门禁，幂等入库）

为什么 marketdata 合入此包：两模块职责正交但顶层命名相似造成混淆，
合并后以 crypto / cn_a 子包清晰区分市场与数据形态。本 __init__.py
仅写定位，不 import 任何子包——子包 import 是懒加载，顶层 import 不
触发 pandas/sqlalchemy/akshare 等重依赖。
"""
