---
title: 插件系统
description: 插件生命周期、事件总线、CLI 管理与安全边界
---

# 插件系统

## 概念

QuantCell 插件是遵循 `PluginBase` 协议的 Python 包，可订阅系统事件、扩展能力。
插件基座位于 `backend/plugins/`，包含插件加载器、事件总线与异常兜底。

## 插件结构

```text
my-plugin/
└── plugin.py          # 至少一个 PluginBase 子类
```

最小实现：

```python
from plugins.plugin_base import PluginBase

class MyPlugin(PluginBase):
    name = "my-plugin"
    version = "1.0.0"

    def on_load(self):
        self.event_bus.subscribe("strategy:created", self.handle_strategy_created)

    def handle_strategy_created(self, event):
        ...
```

## 事件总线

插件间与系统内通过统一事件总线通信，常见事件如
`strategy:created`。订阅回调在事件发生时被调用，事件体为结构化 dict。

## CLI 管理

```bash
quantcell plugin install --zip my-plugin.zip   # 安装插件包
quantcell plugin pack ./my-plugin        # 打包为 zip
quantcell plugin list                    # 查看已安装插件
```

## 安全边界（必读）

- 插件被加载进后端进程、与宿主同权限，**不存在沙箱**；`permissions` 仅在安装时
  校验枚举合法性，运行期不强制（含 `network:outbound`）
- `PluginSandbox` 只捕获异常，保证单个插件出错不中断请求循环；它不隔离文件系统、
  数据库或网络
- 方向性建议：安装第三方插件等同于以服务进程身份执行其代码，安装前必须审阅源码

## 与 extensions 的关系

`backend/extensions/` 是**系统能力开关**（如 Prometheus 指标端点的启用），
属于内置功能配置；插件系统面向**外部扩展**。两者互不依赖。
