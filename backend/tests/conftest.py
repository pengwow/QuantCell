"""
pytest配置文件

配置测试环境，解决模块导入问题
"""

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

# 将backend目录添加到Python路径（必须排在tests之前）
backend_dir = Path(__file__).parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

# 将tests目录添加到Python路径（用于导入fixtures模块）
# 注意：必须排在backend之后，避免tests/utils/覆盖backend/utils/
tests_dir = Path(__file__).parent
if str(tests_dir) not in sys.path:
    sys.path.append(str(tests_dir))  # 使用append而不是insert，确保排在backend之后

# 打印路径信息（调试用）

from pathlib import Path

import pandas as pd
import pytest

# =============================================================================
# 测试存储隔离（防止集成测试向真实数据目录写垃圾数据）
#

# 1) SQLite 重定向：collector.db.database 在 import 时读取 DB_FILE 环境变量，
#    本文件是最顶层 conftest（先于所有测试模块加载），在此设置即可生效。
#    不隔离的话，TestClient 调用 POST /backtest/run 会向 backend/data/quantcell_sqlite.db
#    写入真实的 pending 任务行（已产生数千行 SmaCross 垃圾记录）。
#    注意：部分单测模块在 import 时就读真实库的 seed 数据（如 factor_catalog），
#    所以不能指向空库——先做一致性快照复制到临时测试库，再指向该副本；
#    测试产生的所有写操作（含垃圾行）都落在副本上，真实库零污染，每次 pytest 重新复制。
_TEST_DB_DIR = tempfile.mkdtemp(prefix="quantcell_test_db_")
_TEST_DB_FILE = os.path.join(_TEST_DB_DIR, "quantcell_test.db")
_real_db = backend_dir / "data" / "quantcell_sqlite.db"
if _real_db.exists():
    _src = sqlite3.connect(str(_real_db))
    _dst = sqlite3.connect(_TEST_DB_FILE)
    _src.backup(_dst)  # SQLite backup API：一致性快照，不受运行中服务并发写影响
    _src.close()
    _dst.close()
# xdist worker 会继承主进程已 setdefault 的 DB_FILE，setdefault 不再生效，导致全部
# worker 共享主进程同一副本库；而 xdist 默认按测试项级分发，同一文件内有
# delete→set 顺序依赖的测试（如 test_config_schema）被拆到不同 worker 并发执行时
# 会对同一行读写竞态，产生随机失败。worker 改用本进程刚复制的独立副本消除竞态。
# 注意：xdist 分支是**有意**无条件覆盖外部 DB_FILE——worker 必须用本进程副本才有效，
# 尊重外部值会重新引入共享竞态；非 xdist 路径仍用 setdefault 尊重外部显式配置。
if "PYTEST_XDIST_WORKER" in os.environ:
    os.environ["DB_FILE"] = _TEST_DB_FILE
else:
    os.environ.setdefault("DB_FILE", _TEST_DB_FILE)


@pytest.fixture(autouse=True)
def _auth_check_enabled_by_default(monkeypatch):
    """测试基线 = 服务端 Web 部署：强制 JWT 校验，不随本机配置/环境变量漂移。

    既有测试按「校验开启」语义编写（401/403 断言），而 utils.auth._auth_disabled
    的四个豁免输入在开发机上任意一个为真就会让它们全部失效：
    - config.toml security.auth_enabled=false（开发调试开关）
    - DEBUG=1 / APP_ENV=dev|debug（debug 模式豁免，且 IS_DEBUG_MODE 在 import
      期就固化了，光清环境变量不够）
    - QUANTCELL_DESKTOP_LOCAL=1（桌面 sidecar local 豁免）
    不隔离会让 60+ 条 401 断言随本机环境随机红/绿（实测 DEBUG=true 时全绿变全红）。
    此处把前三类统一钉死为「未豁免」；APP_ENV=production 的 fail-closed 不做覆盖，
    因为它只会更严。桌面放行 / 生产强制 / config 开关三态语义由
    tests/unit/test_desktop_auth.py 与 test_auth.py、test_rbac.py 专项用例自行
    setenv/patch 覆盖（monkeypatch 会恢复，互不干扰）。
    """
    monkeypatch.delenv("DEBUG", raising=False)
    monkeypatch.delenv("QUANTCELL_DESKTOP_LOCAL", raising=False)
    monkeypatch.setattr("utils.auth.IS_DEBUG_MODE", False)
    monkeypatch.setattr("utils.auth._is_debug_mode", lambda: False)
    monkeypatch.setattr("utils.auth.is_auth_check_disabled", lambda: False)
    monkeypatch.setattr("utils.rbac.is_auth_check_disabled", lambda: False)


@pytest.fixture(autouse=True)
def _auth_middleware_exempt_by_default(monkeypatch):
    """测试环境下全局认证中间件默认豁免放行。

    既有约 140 条匿名可达端点的测试按「无中间件」语义编写；中间件开启
    fail-closed 后它们会全部 401。豁免判定 patch 在 core.auth_middleware
    命名空间，路由级 Depends(get_current_user) 的 _auth_disabled 链路不受
    影响——test_auth.py / test_rbac.py 的 401/403 断言语义保持完整。
    中间件自身的白名单 / 401 / 豁免行为在
    tests/integration/api/test_auth_middleware.py 专项覆盖（显式解除本豁免）。
    """
    monkeypatch.setattr("core.auth_middleware.is_auth_exempt", lambda: True)


@pytest.fixture(autouse=True)
def _isolate_backtest_task_storage(monkeypatch, tmp_path):
    """隔离回测任务的文件落盘到 pytest 临时目录。

    backtest/routes.py 的 /run 在后台线程里 create_task() 写 task_*.json，
    测试只 mock run_backtest 拦不住这个副作用，残留文件永远停在 pending——
    这是回测记录页出现大量 SmaCross pending 垃圾的根因，因此统一重定向。
    只 patch routes 单例实例属性；task 目录由 results_dir 推导，一并被隔离。
    """
    from backtest.routes import backtest_service

    results_dir = tmp_path / "backtest_results"
    results_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(backtest_service, "results_dir", results_dir)


@pytest.fixture(autouse=True)
def _isolate_worker_log_files(monkeypatch, tmp_path):
    """隔离 per-worker 日志文件到 pytest 临时目录。

    worker/log_utils.py 把 worker_{id}.log 路径按 __file__ 写死在 backend/logs/worker/，
    而 pytest 与 uvicorn 同根运行：凡走驱动线程起停的测试（如 test_rule_live_driver
    以 worker_id=7 起线程），都会把「testnet tick 循环启动 / snapshot 推送失败 /
    策略已停止」等假记录追加进生产日志——2026-10-28 起在 worker_7.log 累积了上千行
    测试噪音，前端日志面板看起来像 worker 一直在启动失败，还曾把 FakeLiveDriver
    报错误判成线上故障。monkeypatch 路径函数统一重定向根治；驱动线程若在测试结束后
    仍写日志，目录已删，sink 内 OSError 吞掉不影响断言。
    """
    log_dir = tmp_path / "worker_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "worker.log_utils._worker_log_file_path",
        lambda worker_id: str(log_dir / f"worker_{worker_id}.log"),
    )


@pytest.fixture
def trending_kline() -> pd.DataFrame:
    """200 根小时 K 线,稳定上涨(供 dual_ma / 趋势型回测断言)。

    复用既有测试中的合成数据模式:index = DatetimeIndex(1h 频率)。
    """
    dates = pd.date_range("2024-07-01", periods=200, freq="1h")
    closes = [100.0 + i * 0.5 for i in range(200)]
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c * 1.01 for c in closes],
            "low": [c * 0.99 for c in closes],
            "close": closes,
            "volume": [1000.0] * 200,
        },
        index=dates,
    )


@pytest.fixture
def flat_kline() -> pd.DataFrame:
    """180 根小时 K 线,价格恒定 —— 用于验证 funding/费用/不变量等与方向无关的断言。"""
    dates = pd.date_range("2024-07-01", periods=180, freq="1h")
    closes = [100.0] * 180
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c * 1.01 for c in closes],
            "low": [c * 0.99 for c in closes],
            "close": closes,
            "volume": [1000.0] * 180,
        },
        index=dates,
    )


@pytest.fixture
def sample_btcusdt_1h() -> pd.DataFrame:
    """消费仓库内闲置的真实样本 `tests/data/sample_btcusdt_1h.csv`(100 根 1h K 线)。

    让真实数据资产进入测试流水线(报告 5.1 建议),同时覆盖 CSV 加载路径。
    """
    csv_path = Path(__file__).parent / "data" / "sample_btcusdt_1h.csv"
    df = pd.read_csv(csv_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df.set_index("timestamp")
