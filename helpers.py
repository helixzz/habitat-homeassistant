"""共享辅助：设备属性读取、五合一面板主面板判定、协调器推送订阅与防抖刷新。"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from .const import FADE_GATEWAY_MAX_HZ, PANEL_5IN1_MAIN_ATTRS

# 统一物理设备在不同平台上的 DeviceInfo.model，避免同一台五合一面板在
# climate/sensor/switch 间互相覆盖型号名。
_MODEL_DISPLAY_NAMES: dict[str, str] = {
    "ZBW4CGJ": "色温灯",
    "SHC-6D01-SW": "色温灯",
    "ZT21LGJ": "电动窗帘",
    "EC02000001": "电动窗帘",
    "ZSW5HGJ": "五合一面板",
    "SHC-8W01-SW": "五合一面板",
    "SHC-4J01-SW": "五合一面板",
    "ZSW5GGJ": "双键开关",
    "SHC-8Q03-SW": "双键开关",
    "ZSW5BGJ": "单键开关",
    "SHC-8Q02-SW": "单键开关",
    "ZWN04GJ": "1+4面板",
    "SHC-8Q04-SW": "1+4面板",
    "CUN01GJ": "4键情景开关",
    "SHC-8W02-SW": "4键情景开关",
    "JT-HS8CG": "燃气报警器",
    "SHC-GA01-SW": "燃气报警器",
    "8DO": "地暖控制器",
    "XF-430": "新风机",
}


def friendly_model_name(raw_model: str, fallback: str) -> str:
    """将网关型号码映射为统一中文型号名。"""
    return _MODEL_DISPLAY_NAMES.get(raw_model or "", fallback)


def get_attr_value(dev_attrs: list, attr_name: str):
    """从 dev_attrs 中取第一个匹配 name 的 value。"""
    for a in dev_attrs:
        if a.get("name") == attr_name:
            return a.get("value")
    return None


def is_main_panel(dev_attrs: list) -> bool:
    """五合一面板主面板：滤芯或加湿器使用小时任一项存在且非零。"""
    for name in PANEL_5IN1_MAIN_ATTRS:
        v = get_attr_value(dev_attrs, name)
        if v is not None:
            try:
                if int(v) != 0:
                    return True
            except (TypeError, ValueError):
                pass
    return False


class DebouncedRefresher:
    """合并多个实体在短时间内触发的网关全量刷新请求，避免并发轰炸网关 85KB 接口。"""

    def __init__(self, hass: Any, coordinator: Any, default_delay: float = 2.5) -> None:
        self._hass = hass
        self._coordinator = coordinator
        self._default_delay = default_delay
        self._task: asyncio.Task | None = None

    def schedule(self, delay: float | None = None) -> None:
        """预约一次防抖刷新：若此前已有待执行的刷新任务，取消并顺延。"""
        wait = self._default_delay if delay is None else delay
        if self._task is not None and not self._task.done():
            self._task.cancel()

        async def _run() -> None:
            try:
                await asyncio.sleep(wait)
                await self._coordinator.async_request_refresh()
            except asyncio.CancelledError:
                return
            finally:
                self._task = None

        self._task = self._hass.async_create_task(_run())

    def cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None


class GatewayRateLimiter:
    """单网关软件步进全局限速器（挂在 config entry 上，不绑死模块级全局 Lock）。

    仅在用户显式传了超长 transition、不得不走软件步进时使用；固件原生循环调光
    只发启/停帧，不经过此限速。按网关 UID 独立限流，多台网关互不干扰。
    """

    def __init__(self, max_hz: float = FADE_GATEWAY_MAX_HZ) -> None:
        self._min_interval = 1.0 / max(0.5, float(max_hz))
        self._locks: dict[str, asyncio.Lock] = {}
        self._next_slot: dict[str, float] = {}

    async def acquire(self, gateway_uid: str) -> None:
        key = gateway_uid or "_default"
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        async with lock:
            now = time.monotonic()
            slot = self._next_slot.get(key, 0.0)
            if slot > now:
                await asyncio.sleep(slot - now)
                now = time.monotonic()
            self._next_slot[key] = now + self._min_interval


class HabitatAvailabilityMixin:
    """网关实体共享基类：

    1. **订阅协调器推送（`_attr_should_poll = False`）**：只要 `coordinator` 拉到新数据，
       实体毫秒级同步给 HA 与 HomeKit Bridge，不再干等 HA 实体平台默认的 30 秒轮询周期。
    2. **动态可用性**：设备在网关上离线时标记为 unavailable（若启用双链路且云端在线则由云端兜底）；
       实体在 setup 时无条件创建，离线后恢复上线自动可用，无需重载集成。
    """

    _attr_should_poll = False
    _device_data: dict

    async def async_added_to_hass(self) -> None:
        """加入 HA 后立刻订阅 coordinator 更新，彻底消除实体级 30 秒刷新迟滞。"""
        await super().async_added_to_hass()
        coordinator = getattr(self, "_coordinator", None)
        if coordinator is not None and hasattr(coordinator, "async_add_listener"):
            self.async_on_remove(
                coordinator.async_add_listener(self._handle_coordinator_update)
            )

    def _handle_coordinator_update(self) -> None:
        """收到 coordinator 新数据时更新本实体状态并推送到 HA。"""
        coordinator = getattr(self, "_coordinator", None)
        uid = getattr(self, "_device_uid", "")
        if coordinator is not None and uid:
            for device in coordinator.data or []:
                if device.get("deviceUid") == uid:
                    self._device_data = device
                    if hasattr(self, "_update_state"):
                        self._update_state()
                    break
        if hasattr(self, "async_write_ha_state") and getattr(self, "hass", None) is not None:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """网关上报 online=false 时不可用；若启用双链路且云端在线，则由云端兜底保持可用。"""
        data = getattr(self, "_device_data", None) or {}
        router = getattr(self, "_control_router", None)
        uid = getattr(self, "_device_uid", "")
        if router is not None and uid:
            return router.is_device_available(uid, data)
        return bool(data.get("online", True))
