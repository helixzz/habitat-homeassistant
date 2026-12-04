"""Light platform for 栖息地智能家庭."""

import asyncio
import logging
import time
from typing import Any

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import HabitatAPI
from .const import DOMAIN, LIGHT_MODELS
from .control import HabitatControlRouter
from .helpers import DebouncedRefresher, HabitatAvailabilityMixin
from .metadata import resolve_device_area, resolve_device_name

_LOGGER = logging.getLogger(__name__)

# 控制后防回弹保护窗口（秒）：网关数据库回写常滞后于物理动作，窗口内不接受与期望相反的旧值
OPTIMISTIC_GUARD_SECONDS = 10.0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up lights from a config entry."""
    data = hass.data[DOMAIN][config_entry.entry_id]
    apis_by_uid = data.get("apis_by_uid") or {}
    primary_uid = data.get("primary_uid", "")
    default_api: HabitatAPI = data["api"]
    coordinator: DataUpdateCoordinator = data["coordinator"]
    gateway_identifier: str = data["gateway_identifier"]
    control_router: HabitatControlRouter | None = data.get("control_router")
    refresher: DebouncedRefresher | None = data.get("debounced_refresher")
    metadata: dict[str, Any] = data.get("cloud_metadata") or {}
    devices = coordinator.data or []

    lights = []
    seen_uids: set[str] = set()
    for device in devices:
        model = device.get("model", "")
        device_uid = device.get("deviceUid", "")
        if not device_uid or device_uid in seen_uids:
            continue
        seen_uids.add(device_uid)

        if model in LIGHT_MODELS:
            dev_attrs = device.get("dev_attrs", [])
            gw_name = device_uid
            for attr in dev_attrs:
                if attr.get("name") == "devName":
                    gw_name = str(attr.get("value", device_uid))
                    break
            name = resolve_device_name(metadata, device_uid, gw_name)
            suggested_area = resolve_device_area(metadata, device_uid)
            lights.append(
                HabitatLight(
                    apis_by_uid,
                    primary_uid,
                    default_api,
                    coordinator,
                    gateway_identifier,
                    device_uid,
                    name,
                    device,
                    suggested_area=suggested_area,
                    control_router=control_router,
                    refresher=refresher,
                )
            )
    async_add_entities(lights)


class HabitatLight(HabitatAvailabilityMixin, LightEntity):
    """Representation of a Habitat light."""

    def __init__(
        self,
        apis_by_uid: dict,
        primary_uid: str,
        default_api: HabitatAPI,
        coordinator: DataUpdateCoordinator,
        gateway_identifier: str,
        device_uid: str,
        name: str,
        device_data: dict,
        suggested_area: str | None = None,
        control_router: HabitatControlRouter | None = None,
        refresher: DebouncedRefresher | None = None,
    ):
        """Initialize the light. 控制时按设备当前所属网关(childGatewayId)选 API；支持双链路云端回退。"""
        self._apis_by_uid = apis_by_uid or {}
        self._primary_uid = primary_uid
        self._default_api = default_api
        self._coordinator = coordinator
        self._gateway_identifier = gateway_identifier
        self._device_uid = device_uid
        self._name = name
        self._device_data = device_data
        self._suggested_area = suggested_area
        self._control_router = control_router
        self._refresher = refresher
        self._state = False
        self._brightness = 0
        # 乐观状态保护：记录最近一次控制时间、期望状态与递增序号，彻底消除「先关→弹回开」竞态
        self._last_control_time: float = 0.0
        self._expected_state: bool | None = None
        self._control_seq: int = 0
        self._refresh_task: asyncio.Task | None = None

        self._update_state()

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

    def _update_state(self):
        """从网关数据更新状态：保护期内只接受已追上期望值的更新，拒绝旧缓存回弹。"""
        dev_attrs = self._device_data.get("dev_attrs", [])
        gw_state = self._state
        gw_brightness = self._brightness
        has_state = False
        for attr in dev_attrs:
            attr_name = attr.get("name")
            raw = attr.get("value") if attr.get("value") is not None else attr.get("valueStr")
            if attr_name == "state":
                try:
                    gw_state = bool(int(raw)) if raw is not None else False
                    has_state = True
                except (TypeError, ValueError):
                    gw_state = False
            elif attr_name == "level":
                try:
                    val = int(float(raw)) if raw is not None else 0
                    gw_brightness = max(0, min(255, val))
                except (TypeError, ValueError):
                    gw_brightness = 0

        in_guard = (
            self._last_control_time > 0.0
            and (time.monotonic() - self._last_control_time) < OPTIMISTIC_GUARD_SECONDS
        )
        if in_guard and self._expected_state is not None:
            if has_state and gw_state == self._expected_state:
                # 网关已经追上期望状态，提前解除保护并同步亮度
                self._last_control_time = 0.0
                self._expected_state = None
                self._state = gw_state
                self._brightness = gw_brightness
            # 网关仍停留在旧值：保持乐观状态，不把界面弹回
            return

        self._last_control_time = 0.0
        self._expected_state = None
        self._state = gw_state
        self._brightness = gw_brightness

    def _schedule_refresh(self) -> None:
        """预约一次防抖合并后的网关状态刷新。"""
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

    @property
    def unique_id(self) -> str:
        """Return unique ID."""
        return f"habitat_light_{self._device_uid}"

    @property
    def name(self) -> str:
        """Return name."""
        return self._name

    @property
    def is_on(self) -> bool:
        """Return true if light is on."""
        return self._state

    @property
    def brightness(self) -> int:
        """Return brightness (0-255)."""
        return self._brightness

    @property
    def color_mode(self) -> ColorMode:
        """Return color mode."""
        return ColorMode.BRIGHTNESS

    @property
    def supported_color_modes(self):
        """Return supported color modes. 仅开关+亮度，色温由设备侧控制。"""
        return {ColorMode.BRIGHTNESS}

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_uid)},
            name=self._name,
            manufacturer="栖息地",
            model="色温灯",
            suggested_area=self._suggested_area,
            via_device=(DOMAIN, self._gateway_identifier),
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the light. 立即写状态并返回，网关请求在后台执行。"""
        level_ha = kwargs.get("brightness")
        old_state = self._state
        old_brightness = self._brightness
        self._control_seq += 1
        seq = self._control_seq
        self._cancel_local_refresh()

        self._state = True
        self._expected_state = True
        if level_ha is not None:
            self._brightness = level_ha
        elif not self._brightness:
            self._brightness = 255
        self._last_control_time = time.monotonic()
        self.async_write_ha_state()
        self.hass.async_create_task(
            self._send_turn_on_and_sync(seq, level_ha, old_state, old_brightness)
        )

    async def _send_turn_on_and_sync(
        self, seq: int, level_ha: int | None, old_state: bool, old_brightness: int
    ) -> None:
        """后台：发开灯指令（本地优先 + 云端快速回退），失败回滚，成功则预约防抖刷新。"""
        if self._control_router is not None:
            success = await self._control_router.async_set_light(
                self._device_uid,
                state=1,
                level=level_ha,
            )
        else:
            success = await self._get_api().set_light(
                self._device_uid,
                state=1,
                level=level_ha,
                color_temp=None,
            )
        if seq != self._control_seq:
            # 期间已有更新的操作，忽略过期结果
            return
        if not success:
            self._last_control_time = 0.0
            self._expected_state = None
            self._state = old_state
            self._brightness = old_brightness
            self.async_write_ha_state()
            return
        self._schedule_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the light. 立即写状态并返回，网关在后台执行。"""
        old_state = self._state
        self._control_seq += 1
        seq = self._control_seq
        self._cancel_local_refresh()

        self._state = False
        self._expected_state = False
        self._last_control_time = time.monotonic()
        self.async_write_ha_state()
        self.hass.async_create_task(self._send_turn_off_and_sync(seq, old_state))

    async def _send_turn_off_and_sync(self, seq: int, old_state: bool) -> None:
        """后台：发关灯指令（本地优先 + 云端快速回退），失败回滚，成功则预约防抖刷新。"""
        if self._control_router is not None:
            success = await self._control_router.async_set_light(
                self._device_uid, state=0
            )
        else:
            success = await self._get_api().set_light(self._device_uid, state=0)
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
