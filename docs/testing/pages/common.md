# 全站通用 chrome（toast / notification / 字体栈 · 行内展开面板）

## 前置
- 本验证项挂在任意已登录页（不必单独路由），建议在首页或设置页做触发
- 规范：`docs/design-spec.md` §6.12；实现：`frontend/src/global.css` §6.12 段
- 词条：`message`（antd）= toast（右下角）；`notification` = 通知中心条目（右上角，另一原语）

## 验证项

| # | 操作 | 预期（可观测信号） | 层级 |
|---|---|---|---|
| C1 | 任一页触发一条 message 提示（如设置页保存、操作成功反馈） | 提示条出现在**视口右下角**（距右/距下各约 18px），不是 antd 默认的顶部居中；浏览器窗口缩放时位置跟随视口右下 | L1 |
| C2 | 观察 toast 条目形制 | 卡片底（亮色白/暗色深灰，跟主题 token）+ 1px 边框 + **左缘 3px 状态色竖条** + 9px 圆角 + 等宽字体小字（11.5px 级）+ 阴影；最长约 340px，过长文本换行不撑破 | L1 |
| C3 | 快速连续触发 3 条 message（如重复保存） | 3 条**纵向堆叠、间距约 8px、不重叠**，后发的在最下；入场自下升入（约 0.2s），消失时淡出下坠，剩余条目平滑上收 | L1 |
| C4 | 对照 4 种类型（success/error/warning/info，遇场景就地取证） | 左缘竖条与图标颜色分别对应成功/失败/警告/提示语义色；**不得残留 antd 默认绿/红**；亮暗两轮均跟随主题 token | L1 |
| C5 | 触发 notification（产品入口：更新提示、后台任务推送等） | 条目仍出现在**右上角**；面板为卡片底+1px 边+10px 圆角+卡片阴影，标题语义色图标在左；与 toast 右缘对齐（18px 网格）；无现成入口时如实记录「未触发」 | L1（条件式） |
| C6 | 亮/暗主题切换走查 | toast 底色/文字/边框、notification 面板全部随 token 切换，暗色下**不得白底黑底错乱**；切换无布局跳动 | L1 |
| C7 | 任一列表页点行展开（回测中心/策略管理/因子分析/策略任务/模型中心/数据管理任务行） | 面板四周留白与 demo 同口径：展开行 td `9px 12px` + 面板 `margin:8px 10px 10px` + `padding:12px 14px`（视觉上 17 / 下 20 / 侧 22）；面板底 = 卡片面 token（`--qc-surface`），与 td 淡底（`2.5% text`）**不同层不双卡**；面板内指标卡 `10px 12px` / 8px 圆角 / 无投影 | L2 |
| C8 | 对照 demo 检查全局字体 | `html/body` 与 Portal（Modal/Drawer/下拉）字体族 = demo 同款系统栈（`-apple-system, BlinkMacSystemFont, "PingFang SC", "Segoe UI", "Microsoft YaHei", sans-serif`）；侧栏菜单 13px、分组标题 10.5px/.16em、品牌 14px/700、面包屑 13px 与 demo 一致；**不得出现未加载的 webfont 首选（如 Inter）** | L2 |
| C9 | 顶栏主题胶囊依次点「浅色 / 暗黑 / 自动」，再刷新页面；并在「自动」态下改系统外观（macOS 外观/DevTools `prefers-color-scheme`） | 三个选项都**当场生效**且胶囊自身同步：图标（太阳/月亮/桌面）与文案（浅色/暗黑/自动）随选择立即变化；浅色下 `html.dark` 消失、`data-theme=light`、`quantcell-ui-theme=light`，暗黑反之，「自动」跟随系统偏好（改系统外观后页面即时切换）；刷新后保持上次显式选择（`quantcell-ui-theme-mode` 记忆，浅色不因系统是浅色而被判回「自动」）；显式浅色时系统切暗**不得**被带走 | L2 |
| C10 | 在模型中心等页面分别悬浮显式提示（刷新钮、截断模型名）、旧 antd Tooltip（行内操作按钮）与 antd 内置 title（分页/表头） | 不再等浏览器默认的约 0.5–1s：`QcTooltip` 与全局兜底约 50ms 内弹出，移出即收起；显式按钮 title 不再落成 DOM 属性；全站旧 antd Tooltip 与新提示统一为主题表面色，亮暗切换后底色、文字、边框随 `--qc-*` 立即切换；全局兜底移出后原生 title 属性还原，后续悬停仍生效 | L1 |
| C11 | 改完任一页面文案或词条后，运行 `cd frontend && bun run i18n:keys`；再把界面切到中文、英文分别抽查改动处 | 命令通过（缺失 key、单语缺失、空文案、占位符不一致、静态 `t()`、`i18nKey`/`labelKey` 等载体字段或 `*_I18N_KEYS` 映射引用了不存在的 key 都会非零退出）；中文与英文页面都不把 `indicator.*`、`chart.*` 这类内部 key 当文案显示；带 `defaultValue` 的调用在英文下也不得回退成后端中文 | L2 |

## 历史雷区
- （§6.12 初版）antd message 的 top/left/transform 来自 rc-notification **内联样式**，任何仅靠提高类特异性的覆盖都压不过——历史教训：看到 toast 仍在顶部居中先查 `!important` 是否在位
- antd 原生 move-up 入场关键帧带 padding 动画（间距动画），与「wrapper 无 padding + 容器 gap」的间距方案冲突，曾会被误判为「间距 16px」——实现已整体替换动画，回归时注意 C3 的 8px 间距
- 主题色不在 CSS 里写死：success/error 图标若出现 antd 默认绿/红，说明 token 钉链被绕过（先查 global.css §6.12 段是否被改动）
- **行内展开面板「四周比 demo 宽」的两个真凶**（2026-11-23 修复，C7）：① antd 给展开行套 `.ant-table-expanded-row-fixed`（内联 `padding:16/margin:-8`，净 +8px），必须清零；② global.css 里展开行 `padding:0` 的规则特异性低于 tbody 密度规则（`tr > td` 的 `10px 12px` 会赢），实际从未生效——现按 demo **实测渲染值**对齐为 td `9px 12px`（demo 源码同样存在这条特异性事故，写 `padding:0` 却渲染 9/12）。别再改回 `padding:0`
- **字体栈不要写未加载的 webfont**（2026-11-23，C8）：`index.css` 的 `:root` 曾首选 `Inter` 但项目从未加载该字体，只在 `html/body` 与 Portal 上暴露回退差异（antd 树内被 ConfigProvider 兜住，看起来「没问题」）。字体族唯一真相 = demo body 规则
- **主题胶囊点「浅色」像没反应**（2026-11-24，C9）：旧 `useBrowserTheme` 把 ahooks `useTheme` 的 `themeMode` 当状态，却绕过它的 setter 直接写 `localStorage`/`html.class`，React 侧 mode 永远停在挂载时的值（通常是 `system`）——于是胶囊文案/图标不更新（一直显示「自动」），浅色系统下点「浅色」又本来无视觉变化，被当成按钮坏了；系统偏好变化还会按 system 重算主题、把显式浅色覆盖掉。现模式状态自持（`quantcell-ui-theme-mode`），生效主题由「模式 + 系统偏好」派生，仍写 `quantcell-ui-theme`（首帧脚本只认 light/dark，别往里写 system/auto）
- **原生 title 悬浮慢，且主题对不上**（2026-12-18，C10）：浏览器默认 title 延迟约 0.5–1s，颜色也不吃亮暗主题。显式文案改用 `QcTooltip`（50ms、`--qc-surface-raised` / `--qc-text` / `--qc-border`）；`global.css` 同时把旧 antd Tooltip 气泡统一到同一主题表面色（antd cssinjs 运行时注入，覆盖样式需 `!important`）；antd 的表头省略、分页、Select 等内部仍会生成 `title` 属性，由根部 `GlobalTitleTip` 在悬停时临时摘掉原生属性并弹同主题提示、移出还原。不要把按钮上的 `title` 当普通组件参数保留（antd Button 会透传成原生属性）；禁用按钮需用 span 包住再传给 QcTooltip

- **页面直接显示国际化 key（2026-12-18，C11）**：i18next 缺 key 时返回 key 本身（truthy），所以 `t('k', '中文兜底')` 和 `t('k') || '中文兜底'` 都会直接显示 `k`，有默认值的调用还会换成中文把英文页面缺口藏起来。原 `i18n:audit` 只查硬编码中文基线，不查 key 是否存在；现在 `frontend/scripts/i18n-keys-audit.mjs`（`bun run i18n:keys`，已接入 pre-commit 与 Frontend Tests；CI 触发路径同时包含 `i18n/**`）递归扁平化嵌套词条、合并 `src/i18n/cffexIf.ts` 局部词条，校验中英词条 key 对齐/非空、`{{placeholder}}` 一致，以及静态 `t()`/模板前缀的覆盖。动态拼接的任意运行时值无法穷举，新增后端内置指标或动态 key 时仍须同步补两语词条；硬编码中文仍由 `i18n:audit` 单独管理
 - **模板 key 只查「前缀有覆盖」仍会漏单个枚举值（2026-12-18，C11 补漏）**：`t(`market_reason_${code}`)` 的前缀匹配到部分 `market_reason_*` 就通过，但后端 capability 矩阵的 `stock_backtest_not_ready` / `crypto_*` / `stock_collection_not_ready` / `crypto_collection_not_ready` 没有词条，页面直接显示机器码。修复：原因码收敛为 `MARKET_REASON_I18N_KEYS` 显式映射（未知码回落 `market_not_ready`，绝不上屏 code/key），补四组中英文；审计同时逐字校验 `*_I18N_KEYS` 与 `i18nKey`/`labelKey` 等载体字段。后端 `test_disabled_reason_codes_have_bilingual_i18n_keys` 覆盖矩阵与 `_default_reason` 的所有分支；新增动态 key 域不要再用「前缀有覆盖即可」的模板拼接。

- **可见 label 翻译了 != 原生 title 也翻译了（2026-12-18，C11 再补漏）**：`MarketSelectionFields` 把置灰交易所的可见文案改为 `labelFor.reason` 后，选项 `title` 仍直接绑 `option.reason` 机器码，悬停又露出 `stock_backtest_not_ready`；class Select 的 `title` 有同类写法。现所有禁用项的 `title` 与可见 label 统一走 `labelFor.reason`（未知码落 `market_not_ready`），组件回归测试同时断言 `text` 与 `title` 属性。审计只能静态看 key 引用，原生 `title`/tooltip 这类悬停属性靠组件测试守护——改提示时不要只改可见文本。
