---
title: Plugin System
description: Plugin lifecycle, event bus, CLI management, and the security boundary
---

# Plugin System

## Concepts

A QuantCell plugin is a Python package following the `PluginBase` protocol
that can subscribe to system events and extend capabilities. The plugin
foundation lives in `backend/plugins/` and includes the loader, event bus,
and exception guard.

## Plugin structure

```text
my-plugin/
└── plugin.py          # at least one PluginBase subclass
```

Minimal implementation:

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

## Event bus

Plugins and the system communicate through a unified event bus; typical
events include `strategy:created`. Subscription callbacks receive a
structured dict when the event fires.

## CLI management

```bash
quantcell plugin install --zip my-plugin.zip   # install a plugin package
quantcell plugin pack ./my-plugin        # pack into a zip
quantcell plugin list                    # list installed plugins
```

## Security boundary (read this)

- Plugins are imported into the backend process and share its privileges —
  there is no sandbox. The `permissions` list is validated for spelling at
  install time and never enforced at runtime (including `network:outbound`)
- `PluginSandbox` only catches exceptions so a failing plugin cannot take down
  the request loop; it does not isolate filesystem, database, or network access
- Rule of thumb: installing a third-party plugin means executing its code as
  the service account — review the source first

## Relationship with extensions

`backend/extensions/` are **system capability switches** (e.g. enabling the
Prometheus metrics endpoint) — built-in configuration. The plugin system
targets **external extensions**. The two are independent.
