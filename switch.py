"""Switch platform for 栖息地智能家庭."""

import asyncio
import logging
import re
import time
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import HabitatAPI
from .const import (
    DOMAIN,
    SWITCH_CHANNEL_FALLBACK,
    SWITCH_CHANNEL_NAME_ATTR_PATTERNS,
    SWITCH_MODEL_CHANNEL_LABELS,
    SWITCH_MODEL_STATE_LABELS,
    SWITCH_MODELS,
    SWITCH_MODELS_HIDDEN_BY_DEFAULT,
    SWITCH_REAL_RELAY_INDICES,
)
from .control import HabitatControlRouter
from .helpers import DebouncedRefresher, HabitatAvailabilityMixin, friendly_model_name
from .metadata import (
    has_cloud_metadata_for_device,
    resolve_channel_name,
    resolve_device_area,
    resolve_device_name,
)

_LOGGER = logging.getLogger(__name__)

_STATE_INDEX_RE = re.compile(r"^state(\d+)$")
OPTIMISTIC_GUARD_SECONDS = 10.0


def _extract_state_indices(dev_attrs: list) -> list[int]:
    """只提取网关 dev_attrs 里实际存在的 state<N> 编号，杜绝幽灵通道（如双键开关的 state2/3/4）。"""
    indices: set[int] = set()
    for attr in dev_attrs or []:
        name = str(attr.get("name") or "")
        m = _STATE_INDEX_RE.match(name)
        if m:
            indices.add(int(m.group(1)))
    return sorted(indices)


def _channel_label_for_switch(
    dev_attrs: list,
    model: str,
    channel_index: int,
    *,
    cloud_channel_name: str | None = None,
) -> str:
    """解析通道显示名称：云端普通灯名 > 网关属性 > 按 state 编号的型号映射 > 旧版索引映射 > 通用兜底。"""
    if cloud_channel_name:
        return cloud_channel_name
    for pattern in SWITCH_CHANNEL_NAME_ATTR_PATTERNS:
        attr_name = pattern.format(i=channel_index)
        for attr in dev_attrs:
            if attr.get("name") == attr_name:
                val = attr.get("value")
                if val is None:
                    val = attr.get("valueStr")
                if val is not None and str(val).strip():
                    return str(val).strip()
                break
    state_map = SWITCH_MODEL_STATE_LABELS.get(model)
    if state_map and channel_index in state_map:
        return state_map[channel_index]
    defaults = SWITCH_MODEL_CHANNEL_LABELS.get(model)
    if defaults and 0 <= channel_index < len(defaults):
        return defaults[channel_index]
    return SWITCH_CHANNEL_FALLBACK.format(i=channel_index + 1)


def _should_enable_switch_channel(
    model: str,
    device_uid: str,
    state_index: int,
    metadata: dict[str, Any] | None,
    panels_smart_only: set[str],
) -> bool:
    """判断某个开关通道是否应该默认启用（仅影响新注册实体，绝不动老用户已调整过的实体）。

    判定逻辑：
    1. 云端明确标记该通道接了普通灯（LI02）→ 启用。
    2. 情景/五合一/1+4 等多功能面板 → 默认禁用（无本地灯具继电器）。
    3. 已知单/双键开关的非继电器辅助通道（如 ZSW5GGJ 的 state0/5、ZSW5BGJ 的 state0/2/3/4）→ 默认禁用。
    4. 有云端元数据但该通道没有 LI02 记录（说明接的是常火智能灯控器）→ 默认禁用，防误关断电。
    5. 纯本地模式：若网关分组显示该面板只控智能灯（组成员不含自己）→ 默认禁用；否则启用。
    """
    if resolve_channel_name(metadata, device_uid, state_index) is not None:
        return True
    if model in SWITCH_MODELS_HIDDEN_BY_DEFAULT:
        return False
    real_relays = SWITCH_REAL_RELAY_INDICES.get(model)
    if real_relays is not None and state_index not in real_relays:
        return False
    if has_cloud_metadata_for_device(metadata, device_uid):
        return False
    if device_uid in panels_smart_only:
        return False
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up switches from a config entry."""
    data = hass.data[DOMAIN][config_entry.entry_id]
    apis_by_uid = data.get("apis_by_uid") or {}
    primary_uid = data.get("primary_uid", "")
    default_api: HabitatAPI = data["api"]
    coordinator: DataUpdateCoordinator = data["coordinator"]
    gateway_identifier: str = data["gateway_identifier"]
    control_router: HabitatControlRouter | None = data.get("control_router")
    refresher: DebouncedRefresher | None = data.get("debounced_refresher")
    metadata: dict[str, Any] = data.get("cloud_metadata") or {}
    panels_smart_only: set[str] = data.get("panels_smart_only") or set()
    devices = coordinator.data or []

    switches = []
    seen_uids: set[str] = set()
    for device in devices:
        model = device.get("model", "")
        device_uid = device.get("deviceUid", "")
        if not device_uid or device_uid in seen_uids:
            continue
        seen_uids.add(device_uid)

        if model not in SWITCH_MODELS:
            continue

        dev_attrs = device.get("dev_attrs", [])
        gw_name = device_uid
        for attr in dev_attrs:
            if attr.get("name") == "devName":
                gw_name = str(attr.get("value", device_uid))
                break

        device_name = resolve_device_name(metadata, device_uid, gw_name)
        suggested_area = resolve_device_area(metadata, device_uid)
        indices = _extract_state_indices(dev_attrs)
        if not indices:
            # 纯情景开关（如 CUN01GJ）网关根本没有 state* 属性，不再硬建无效的 state0 开关
            _LOGGER.debug("开关 %s (%s) 没有 state* 通道，跳过创建 switch 实体", device_uid, model)
            continue

        for idx in indices:
            cloud_ch_name = resolve_channel_name(metadata, device_uid, idx)
            channel_label = _channel_label_for_switch(
                dev_attrs, model, idx, cloud_channel_name=cloud_ch_name
            )
            # 云端已给出明确灯名（如「台盆镜柜灯带」）时直接用作实体名；否则「设备名 通道名」
            entity_name = cloud_ch_name if cloud_ch_name else f"{device_name} {channel_label}"
            enabled_default = _should_enable_switch_channel(
                model, device_uid, idx, metadata, panels_smart_only
            )
            switches.append(
                HabitatSwitch(
                    apis_by_uid,
                    primary_uid,
                    default_api,
                    coordinator,
                    gateway_identifier,
                    device_uid,
                    device_name,
                    entity_name,
                    device,
                    idx,
                    enabled_default=enabled_default,
                    suggested_area=suggested_area,
                    control_router=control_router,
                    refresher=refresher,
                )
            )

    async_add_entities(switches)


class HabitatSwitch(HabitatAvailabilityMixin, SwitchEntity):
    """Representation of a Habitat switch."""

    def __init__(
        self,
        apis_by_uid: dict,
        primary_uid: str,
        default_api: HabitatAPI,
        coordinator: DataUpdateCoordinator,
        gateway_identifier: str,
        device_uid: str,
        device_name: str,
        entity_name: str,
        device_data: dict,
        switch_index: int,
        enabled_default: bool = True,
        suggested_area: str | None = None,
        control_router: HabitatControlRouter | None = None,
        refresher: DebouncedRefresher | None = None,
    ):
        """Initialize the switch. enabled_default=False 仅影响新注册实体，不影响老用户已有实体。"""
        self._apis_by_uid = apis_by_uid or {}
        self._primary_uid = primary_uid
        self._default_api = default_api
        self._coordinator = coordinator
        self._gateway_identifier = gateway_identifier
        self._device_uid = device_uid
        self._device_name = device_name
        self._name = entity_name
        self._device_data = device_data
        self._switch_index = switch_index
        self._suggested_area = suggested_area
        self._control_router = control_router
        self._refresher = refresher
        self._state = False
        self._last_control_time: float = 0.0
        self._expected_state: bool | None = None
        self._control_seq: int = 0
        self._refresh_task: asyncio.Task | None = None
        # 修复历史反转 Bug：同时设置 enabled_default 与 visible_default
        self._attr_entity_registry_enabled_default = enabled_default
        self._attr_entity_registry_visible_default = enabled_default

        self._update_state()

    def _update_state(self):
        """从网关数据更新状态：保护期内只接受已追上期望值的更新，拒绝旧缓存回弹。"""
        dev_attrs = self._device_data.get("dev_attrs", [])
        attr_name = f"state{self._switch_index}" if self._switch_index > 0 else "state0"
        gw_state = self._state
        has_state = False
        for attr in dev_attrs:
            if attr.get("name") == attr_name:
                gw_state = bool(attr.get("value", 0))
                has_state = True
                break

        in_guard = (
            self._last_control_time > 0.0
            and (time.monotonic() - self._last_control_time) < OPTIMISTIC_GUARD_SECONDS
        )
        if in_guard and self._expected_state is not None:
            if has_state and gw_state == self._expected_state:
                self._last_control_time = 0.0
                self._expected_state = None
                self._state = gw_state
            return

        self._last_control_time = 0.0
        self._expected_state = None
        self._state = gw_state

    def _schedule_refresh(self) -> None:
        if self._refresher is not None:
            self._refresher.schedule(2.5)
            return
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_task.cancel()

        async def _delayed() -> None:
            try:
                await asyncio.sleep(2.5)
                await self._coordinator.async_request_refresh()
            except asyncio.CancelledError:
                return
            finally:
                self._refresh_task = None

        self._refresh_task = self.hass.async_create_task(_delayed())

    def _cancel_local_refresh(self) -> None:
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_task.cancel()
        self._refresh_task = None

    def _get_api(self) -> HabitatAPI:
        """按设备当前所属网关解析 API，设备在网关间迁移后无需重载集成。"""
        for device in self._coordinator.data or []:
            if device.get("deviceUid") == self._device_uid:
                child_uid = device.get("childGatewayId") or self._primary_uid
                return (
                    self._apis_by_uid.get(child_uid)
                    or self._apis_by_uid.get(self._primary_uid)
                    or self._default_api
                )
        return self._apis_by_uid.get(self._primary_uid) or self._default_api

    @property
    def unique_id(self) -> str:
        """Return unique ID."""
        return f"habitat_switch_{self._device_uid}_{self._switch_index}"

    @property
    def name(self) -> str:
        """Return name."""
        return self._name

    @property
    def is_on(self) -> bool:
        """Return true if switch is on."""
        return self._state

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info. All channels share same physical device."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_uid)},
            name=self._device_name,
            manufacturer="栖息地",
            model=friendly_model_name(self._device_data.get("model", ""), "智能开关"),
            suggested_area=self._suggested_area,
            via_device=(DOMAIN, self._gateway_identifier),
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """先乐观更新界面，网关在后台执行。"""
        old_state = self._state
        self._control_seq += 1
        seq = self._control_seq
        self._cancel_local_refresh()

        self._state = True
        self._expected_state = True
        self._last_control_time = time.monotonic()
        self.async_write_ha_state()
        self.hass.async_create_task(self._send_switch_and_sync(seq, 1, old_state))

    async def async_turn_off(self, **kwargs: Any) -> None:
        """先乐观更新界面，网关在后台执行。"""
        old_state = self._state
        self._control_seq += 1
        seq = self._control_seq
        self._cancel_local_refresh()

        self._state = False
        self._expected_state = False
        self._last_control_time = time.monotonic()
        self.async_write_ha_state()
        self.hass.async_create_task(self._send_switch_and_sync(seq, 0, old_state))

    async def _send_switch_and_sync(self, seq: int, state: int, old_state: bool) -> None:
        """后台：发开关指令（支持本地优先 + 云端快速回退），失败则回滚，成功则预约防抖刷新。"""
        if self._control_router is not None:
            success = await self._control_router.async_set_switch(
                self._device_uid, state, self._switch_index
            )
        else:
            success = await self._get_api().set_switch(
                self._device_uid, state, self._switch_index
            )
        if seq != self._control_seq:
            return
        if not success:
            self._last_control_time = 0.0
            self._expected_state = None
            self._state = old_state
            self.async_write_ha_state()
            return
        self._schedule_refresh()

    async def async_update(self) -> None:
        """Update the entity from coordinator data."""
        for device in self._coordinator.data or []:
            if device.get("deviceUid") == self._device_uid:
                self._device_data = device
                self._update_state()
                break
