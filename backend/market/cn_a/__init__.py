"""A 股（沪深主板）历史数据子域。

本包是 market 命名空间下的中国 A 股历史数据域，包含：
- share.py: 标的规格与 instrument_id 标准化
- gate.py: 数据门禁（交易日历、覆盖期校验）
- data.py: 历史日线加载与回测数据准备
- akshare_provider.py: AKShare 数据源适配（腾讯/东财双源）
- service.py: 参数校验 + 幂等入库服务层
- routes.py: /api/v1/market/cn-a 路由端点
"""
