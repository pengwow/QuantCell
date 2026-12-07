# 商品列表工厂类，实现基于工厂模式的统一商品列表获取接口

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

from utils.logger import LogType, get_logger

# 获取模块日志器
logger = get_logger(__name__, LogType.APPLICATION)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class ProductListFetcher(ABC):
    """商品列表获取器抽象基类

    定义了获取商品列表的统一接口，不同市场类型的获取器需要实现此接口
    """

    @abstractmethod
    def fetch_products(
        self,
        db: Session | None = None,
        exchange: str | None = None,
        filter: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """获取商品列表

        Args:
            db: 数据库会话
            exchange: 交易商名称
            filter: 过滤条件
            limit: 返回数量限制
            offset: 返回偏移量

        Returns:
            Dict[str, Any]: 包含商品列表的字典，格式如下：
                {
                    "success": bool,
                    "message": str,
                    "products": List[Dict[str, Any]]
                }
        """


class BaseProductListFetcher(ProductListFetcher):
    """商品列表获取器基类。

    目录查询已按资产拆表，子类各自查 `*_instruments`；不再保留
    “table_name 猜表、非 crypto 返回空”的通用分支。
    """

    def _get_product_icon(self, product: Any) -> str:
        return "S"


class StockProductListFetcher(BaseProductListFetcher):
    """股票市场商品列表获取器"""

    def fetch_products(
        self,
        db: Session | None = None,
        exchange: str | None = None,
        filter: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """获取股票商品列表（stock_instruments）。"""
        logger.info(f"获取股票商品列表: exchange={exchange}, filter={filter}, limit={limit}, offset={offset}")

        if not db:
            return {"success": False, "message": "数据库会话未初始化", "products": [], "total": 0}

        from sqlalchemy import or_

        from ..db.models import StockInstrument

        query = db.query(StockInstrument)
        if exchange:
            query = query.filter(StockInstrument.venue == exchange.strip().upper())
        if filter:
            query = query.filter(
                or_(
                    StockInstrument.raw_symbol.contains(filter),
                    StockInstrument.name.contains(filter),
                )
            )

        total = query.count()
        products = query.offset(offset).limit(limit).all()
        product_list = [
            {
                "instrument_id": product.instrument_id,
                "symbol": product.raw_symbol,
                "name": product.name or product.raw_symbol,
                "exchange": product.venue.lower(),
                "icon": "S",
                "base": None,
                "quote": product.currency,
                "board": product.board,
            }
            for product in products
        ]
        return {
            "success": True,
            "message": "查询商品列表成功",
            "products": product_list,
            "total": total,
        }


class FuturesProductListFetcher(BaseProductListFetcher):
    """期货市场商品列表获取器"""

    def fetch_products(
        self,
        db: Session | None = None,
        exchange: str | None = None,
        filter: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """获取期货商品列表（futures_instruments）。"""
        logger.info(f"获取期货商品列表: exchange={exchange}, filter={filter}, limit={limit}, offset={offset}")

        if not db:
            return {"success": False, "message": "数据库会话未初始化", "products": [], "total": 0}

        from sqlalchemy import or_

        from ..db.models import FuturesInstrument

        query = db.query(FuturesInstrument)
        if exchange:
            query = query.filter(FuturesInstrument.venue == exchange.strip().upper())
        if filter:
            query = query.filter(
                or_(
                    FuturesInstrument.raw_symbol.contains(filter),
                    FuturesInstrument.name.contains(filter),
                    FuturesInstrument.underlying.contains(filter),
                )
            )

        total = query.count()
        products = query.offset(offset).limit(limit).all()
        product_list = [
            {
                "instrument_id": product.instrument_id,
                "symbol": product.raw_symbol,
                "name": product.name or product.raw_symbol,
                "exchange": product.venue.lower(),
                "icon": "F",
                "base": product.underlying,
                "quote": None,
                "underlying": product.underlying,
            }
            for product in products
        ]
        return {
            "success": True,
            "message": "查询商品列表成功",
            "products": product_list,
            "total": total,
        }

class CryptoSpotProductListFetcher(BaseProductListFetcher):
    """加密货币现货商品列表获取器"""

    def fetch_products(
        self,
        db: Session | None = None,
        exchange: str | None = None,
        filter: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """获取加密货币现货商品列表

        从系统配置中获取计价货币，并使用数据库 quote 字段进行过滤。
        同时支持通过 filter 参数进行 symbol 过滤。
        """
        logger.info(f"获取加密货币现货商品列表: exchange={exchange}, filter={filter}, limit={limit}, offset={offset}")

        if not db:
            return {"success": False, "message": "数据库会话未初始化", "products": []}

        # 从系统配置获取计价货币
        from config import get_config

        from ..db.models import CryptoInstrument

        quote_currency = get_config("quote", "USDT")
        logger.info(f"系统配置计价货币: quote={quote_currency}")

        # 构建查询
        query = db.query(CryptoInstrument)

        query = query.filter(CryptoInstrument.instrument_class == "spot")

        # 应用交易商过滤
        if exchange:
            query = query.filter(CryptoInstrument.venue == exchange.strip().upper())

        # 应用计价货币过滤（使用数据库 quote 字段）
        if quote_currency:
            query = query.filter(CryptoInstrument.quote == quote_currency)

        # 应用 symbol 过滤
        if filter:
            query = query.filter(CryptoInstrument.raw_symbol.contains(filter))

        # 计算总数量
        total = query.count()

        # 应用分页
        products = query.offset(offset).limit(limit).all()

        # 转换为指定格式
        product_list = []
        for product in products:
            product_list.append(
                {
                    "instrument_id": product.instrument_id,
                    "symbol": product.raw_symbol,
                    "name": product.name or product.raw_symbol,
                    "exchange": product.venue.lower(),
                    "icon": self._get_product_icon(product),
                    "base": product.base,
                    "quote": product.quote,
                }
            )

        return {
            "success": True,
            "message": "查询商品列表成功",
            "products": product_list,
            "total": total,
        }

    def _get_product_icon(self, product: Any) -> str:
        """获取加密货币现货商品图标"""
        return "C"  # 加密货币现货图标


class CryptoFutureProductListFetcher(BaseProductListFetcher):
    """加密货币合约商品列表获取器"""

    def fetch_products(
        self,
        db: Session | None = None,
        exchange: str | None = None,
        filter: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """获取加密货币合约商品列表"""
        logger.info(f"获取加密货币合约商品列表: exchange={exchange}, filter={filter}, limit={limit}, offset={offset}")

        if not db:
            return {"success": False, "message": "数据库会话未初始化", "products": []}

        # 实现加密货币合约的商品列表获取逻辑
        # 这里复用现有的数据库查询逻辑，但添加合约类型过滤
        from ..db.models import CryptoInstrument as ProductModel

        # 构建查询
        query = db.query(ProductModel).filter(ProductModel.instrument_class == "swap")

        # 应用交易商过滤
        if exchange:
            query = query.filter(ProductModel.venue == exchange.strip().upper())

        # 应用通用过滤
        if filter:
            query = query.filter(ProductModel.raw_symbol.contains(filter))

        # 计算总数量
        total = query.count()

        # 应用分页
        products = query.offset(offset).limit(limit).all()

        # 转换为指定格式
        product_list = []
        for product in products:
            product_list.append(
                {
                    "instrument_id": product.instrument_id,
                    "symbol": product.raw_symbol,
                    "name": product.name or product.raw_symbol,
                    "exchange": product.venue.lower(),
                    "base": product.base,
                    "icon": "CF",  # 加密货币合约图标
                }
            )

        return {
            "success": True,
            "message": "查询商品列表成功",
            "products": product_list,
            "total": total,
        }


class ProductListFactory:
    """商品列表工厂类，用于创建不同市场类型的商品列表获取器"""

    @staticmethod
    def create_fetcher(market_type: str, crypto_type: str | None = None) -> ProductListFetcher:
        """创建商品列表获取器

        Args:
            market_type: 市场类型，可选值：stock（股票）、futures（期货）、crypto（加密货币）
            crypto_type: 加密货币类型，当market_type为crypto时必填，可选值：spot（现货）、future（合约）

        Returns:
            ProductListFetcher: 对应市场类型的商品列表获取器

        Raises:
            ValueError: 当market_type或crypto_type无效时抛出
        """
        if market_type == "stock":
            return StockProductListFetcher()
        elif market_type == "futures":
            return FuturesProductListFetcher()
        elif market_type == "crypto":
            if crypto_type == "spot":
                return CryptoSpotProductListFetcher()
            elif crypto_type == "future":
                return CryptoFutureProductListFetcher()
            else:
                msg = f"无效的加密货币类型: {crypto_type}，可选值：spot、future"
                raise ValueError(msg)
        else:
            msg = f"无效的市场类型: {market_type}，可选值：stock、futures、crypto"
            raise ValueError(msg)
