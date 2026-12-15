# 登录注册（/login）

## 前置
- 环境见 `../README.md` 第一节。**本页是守卫外的唯一页面**：不要先注入 token（注入了也能直达，但那样验的不是登录页）
- 组件：`frontend/src/pages/login/LoginPage.tsx`；接口：`POST /api/v1/auth/login`、`POST /api/v1/auth/register`
- 打包验证默认走免登录注入（`../README.md` 第一节），本页 L1 只验「未登录时表单可渲染」；真实登录为 L2
- L2 项（A3/A4/A5）需要账号：`preview-packaged.sh` 默认数据目录 `$TMPDIR/quantcell-preview-data`，若沿用旧数据目录则 qa 账号仍在；全新数据目录（脚本默认每次重建）需先注册（见 A3）或直接跳过并记录原因

## 验证项

| # | 操作 | 预期（可观测信号） | 层级 |
|---|---|---|---|
| A1 | 未注入任何 token，直接打开 `/login` | 页面渲染登录卡片：品牌名 `QuantCell`、副标题`量化交易平台`、两个页签`登录`/`注册`、字段标签`用户名`/`密码`、主按钮`登录`；URL 保持 `/login` | L1 |
| A2 | 在登录页点击`注册`页签 | 表单切换为注册态：按钮文案变为`立即注册`，底部提示变为`创建账号后即可使用完整功能`；无网络请求（纯前端切换） | L1 |
| A3 | 在`注册`页签填写新用户名 + 密码（≥6 位），点`立即注册` | `POST /api/v1/auth/register` 返回 HTTP 200 且响应体 `code=0`；页面提示`注册成功，请使用新账号登录`，自动切回`登录`页签并回填用户名、密码清空（**不自动登录**） | L2（写操作，测试账号用 `zz_doc_<时间戳>`） |
| A4 | 在`登录`页签用已有账号（qa 账号或 A3 新建账号）填写正确的用户名/密码，点`登录` | `POST /api/v1/auth/login` 返回 HTTP 200 且响应体 `code=0`；提示`登录成功`并跳转 `/home`；浏览器 localStorage 同时写入 `access_token` 与 `quantcell_jwt_token`（两个 key 都在） | L2 |
| A5 | 用错误密码登录 | `POST /api/v1/auth/login` 仍是 **HTTP 200**，响应体 `code=401`、`message=用户名或密码错误`；页面弹出可读中文错误提示，停留 `/login`，不出现 `[object Object]` | L2（回归哨：状态码 ≠ 业务码） |
| A6 | 空表单直接点`登录` | 前端校验拦截：用户名/密码处出现`请输入用户名`/`请输入密码`；不发 `/auth/login` 请求 | L2 |
| A7 | 视觉收口：卡片规格 | 登录卡挂 `.qc-card`：`getComputedStyle` 断言 `background-color` = `--qc-surface` 实际值、`border-color` = `--qc-border` 实际值、`border-radius: 10px`；页面底 = `--qc-canvas` 实际值 | L1 |
| A8 | 视觉收口：控件档位 | `getComputedStyle` 断言：用户名/密码输入框 `height: 32px`、主按钮（登录/立即注册）`height: 32px` 且底色 = primary token；前缀图标钮与输入框同高对齐 | L1 |
| A9 | 视觉收口：亮暗可用 | 暗色主题下直开 `/login`：卡面/输入框/网格底纹全部随 token 换挡（无刺眼白块、网格线为弱 tint 而非恒定灰色）；表单可正常输入与提交（A4 链路不变） | L1 |
| A10 | web 部署模式（无 `QUANTCELL_DESKTOP_LOCAL`、非 DEBUG）直接访问受保护接口，如 `GET /api/v1/models/unified`，不带 Authorization | 返回 HTTP 401，响应体 `detail` 含 `未提供认证令牌`，响应头带 `WWW-Authenticate: Bearer` 与 `X-Request-ID`（全局 AuthMiddleware 兜底，路由层未挂依赖也拦） | L2（须在真实 web 部署环境验，打包 sidecar 默认豁免，见雷区） |
| A11 | 匿名访问白名单：`GET /health`、`GET /api/v1/capabilities`、`GET /api/v1/vocab`、`POST /api/v1/auth/login`（错误凭据） | 四者均匿名可达（200）；登录接口错误凭据仍是 HTTP 200 + body `code=401`（与 A5 口径一致，不被中间件拦成 HTTP 401）；`OPTIONS` 预检请求放行（CORS 不被认证破坏） | L2 |
| A12 | 桌面 sidecar 模式回归：`QUANTCELL_DESKTOP_LOCAL=1` 运行后端，未带 token 访问任意 `/api/v1` 接口 | 全部 200（桌面豁免链放行）——免登录注入链路（`../README.md` 第一节）行为不变，A1-A9 不受中间件影响 | L2 |
| A13 | config.toml `[security] allow_register=false` 后，匿名 `POST /api/v1/auth/register` | 返回 HTTP 403，`detail.reason=自助注册已关闭，请联系管理员开通账号`；配置删除/改回 true 后注册恢复开放（开关实时读取，热生效） | L2 |
| A14 | `APP_ENV=production` 且带 `QUANTCELL_DESKTOP_LOCAL=1`，未带 token 访问受保护接口 | 仍返回 401：生产环境豁免一律失效（fail-closed），桌面开关救不回来 | L2 |

## 历史雷区
- **校验文案曾显示成 i18n key**：`message: t('username_required') || '请输入用户名'` 里的键在 `i18n/*.json` 根本不存在，而 `t()` 缺键时返回**键名本身**（truthy），`||` 兜底永远不生效 → 空表单提交会看到 `username_required`。已改用既有键 `enter_username` / `enter_password`；新增校验文案时必须先确认键存在
- **两个 token key 缺一不可**：`AuthGuard` 只读 `access_token`，请求头取 `quantcell_jwt_token` 对象。只注入其一会表现为"页面进得去、接口全 401"；免登录注入必须按 `../README.md` 第一节整段执行
- **登录/注册失败也是 HTTP 200**：后端把业务失败放在响应体 `code`（400/401/409），前端按 `data.code` 判定。拿状态码断言会把登录失败误判为成功
- **注册成功 ≠ 已登录**：注册接口不返回 token，页面切回登录页签并清空密码；断言"注册后直接进首页"必然失败
- **`redirect_after_login` 残留**：`AuthGuard` 会把被拦截的路径写进 sessionStorage，登录成功优先回跳该路径。自动化脚本若先访问过受保护页，A4 的落地页可能不是 `/home`，断言前清 sessionStorage 或先开 `/login`
- **local 模式不校验 token 值**：打包 sidecar 以 `QUANTCELL_DESKTOP_LOCAL=1` 运行，任何非空 token 都能过后端；A4 的"能进首页"不能证明账号密码校验链路正常，必须同时断言 `/auth/login` 的 `code=0`
- **（2026-12-05）全局认证中间件与桌面豁免语义相反**：`backend/core/auth_middleware.py` 对白名单外一切请求默认 401，但豁免判定复用 `utils.auth.is_auth_exempt`（config 开关 / DEBUG / `QUANTCELL_DESKTOP_LOCAL=1` 三条通道，`APP_ENV=production` 全部失效）。在打包 sidecar / 本机 DEBUG 环境里验证 A10 的 401 **必然测不通**——那是桌面豁免在放行，不是中间件失效
- **（2026-12-05）pytest 里中间件默认被豁免**：`backend/tests/conftest.py` 有 autouse fixture 把 `core.auth_middleware.is_auth_exempt` patch 成 True（保既有约 140 条匿名端点测试语义）。专项验中间件 401/白名单行为必须在用例里显式 patch 为 False（参照 `tests/integration/api/test_auth_middleware.py` 的 `_enforce_auth`）；别把「测试全绿」误读为「中间件已拦截」
- **（2026-12-15）pytest 基线固定为「Web 部署强制 JWT」**：`tests/conftest.py::_auth_check_enabled_by_default` 现在把 `DEBUG` / `IS_DEBUG_MODE` / `_is_debug_mode` / `QUANTCELL_DESKTOP_LOCAL` / `config.toml security.auth_enabled` 全部钉成「未豁免」。原因：本机 `DEBUG=true` 会让 33 条 401 断言整体变红、且隐藏 59 条未带 token 的端点用例。**给端点写单测时用 `fixtures.mocks.auth_mock.auth_headers()` 给 TestClient 带真 token，不要用 `setenv("DEBUG","true")` 直通**；要验桌面放行 / config 开关的用例按 `tests/unit/test_desktop_auth.py` 自己 `setenv` + patch（monkeypatch 会恢复）
