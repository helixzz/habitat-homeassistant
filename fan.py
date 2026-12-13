"""Fan 平台：五合一面板主面板 — 新风送风，归入 HA 原生「风扇」类别。"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util.percentage import (
    percentage_to_ranged_value,
    ranged_value_to_percentage,
)
from homeassistant.util.scaling import int_states_in_range

from .api import HabitatAPI
from .const import DOMAIN, PANEL_5IN1_MODELS
from .control import HabitatControlRouter
from .helpers import DebouncedRefresher, HabitatAvailabilityMixin, get_attr_value, is_main_panel
from .metadata import resolve_device_area, resolve_device_name

_LOGGER = logging.getLogger(__name__)

NEWWIND_PRESET_AUTO = "auto"
NEWWIND_PRESET_MANUAL = "manual"
NEWWIND_AUTO_RAW = 11
SPEED_RANGE = (1, 6)  # 1~6 档


def _level_from_percentage(percentage: int) -> int:
    """将 HA 百分比映射回 0 / 1..6 档（与 HA 标准 ranged_value 保持一致）。"""
    if percentage <= 0:
        return 0
    raw = percentage_to_ranged_value(SPEED_RANGE, percentage)
    return max(SPEED_RANGE[0], min(SPEED_RANGE[1], round(raw)))


def _percentage_from_level(level: int) -> int:
    """将 1..6 档映射到 HA 标准百分比（17 / 33 / 50 / 67 / 83 / 100）。"""
    if SPEED_RANGE[0] <= level <= SPEED_RANGE[1]:
        return ranged_value_to_percentage(SPEED_RANGE, level)
    return 0


def format_fresh_air_gear(is_on: bool, level_raw: Any) -> str:
    """返回直观中文档位文字：关闭 / 自动 / 1档..6档。"""
    if not is_on:
        return "关闭"
    try:
        lvl = int(level_raw) if level_raw is not None else 0
    except (TypeError, ValueError):
        lvl = 0
    if lvl == NEWWIND_AUTO_RAW:
        return "自动"
    if SPEED_RANGE[0] <= lvl <= SPEED_RANGE[1]:
        return f"{lvl}档"
    return "未知"


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """仅为主面板创建新风 Fan 实体（英文 UI 显示 Fresh Air）。"""
    data = hass.data[DOMAIN][config_entry.entry_id]
    apis_by_uid = data.get("apis_by_uid") or {}
    primary_uid = data.get("primary_uid", "")
    default_api: HabitatAPI = data["api"]
    coordinator: DataUpdateCoordinator = data["coordinator"]
    gateway_identifier: str = data["gateway_identifier"]
    control_router: HabitatControlRouter | None = data.get("control_router")
    refresher: DebouncedRefresher | None = data.get("debounced_refresher")
    metadata = data.get("cloud_metadata") or {}
    devices = coordinator.data or []

    entities = []
    seen_uids: set[str] = set()
    for device in devices:
        model = device.get("model", "")
        device_uid = device.get("deviceUid", "")
        if not device_uid or device_uid in seen_uids:
            continue
        seen_uids.add(device_uid)
        dev_attrs = device.get("dev_attrs", [])

        if model not in PANEL_5IN1_MODELS or not is_main_panel(dev_attrs):
            continue

        gw_name = device_uid
        for attr in dev_attrs:
            if attr.get("name") == "devName":
                gw_name = str(attr.get("value", device_uid))
                break

        name = resolve_device_name(metadata, device_uid, gw_name)
        suggested_area = resolve_device_area(metadata, device_uid)
        entities.append(
            HabitatFan(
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

    async_add_entities(entities)


class HabitatFan(HabitatAvailabilityMixin, FanEntity):
    """主面板新风送风：0-6 档 + 自动/手动预设，对应 HA 风扇的 percentage 与 preset_mode。"""

    _attr_translation_key = "fresh_air"
    _attr_preset_modes = [NEWWIND_PRESET_AUTO, NEWWIND_PRESET_MANUAL]
    _attr_speed_count = int_states_in_range(SPEED_RANGE)
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.PRESET_MODE
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )

    def __init__(
        self,
        apis_by_uid: dict,
        primary_uid: str,
        default_api: HabitatAPI,
        coordinator: DataUpdateCoordinator,
        gateway_identifier: str,
        device_uid: str,
        device_name: str,
        device_data: dict,
        suggested_area: str | None = None,
        control_router: HabitatControlRouter | None = None,
        refresher: DebouncedRefresher | None = None,
    ):
        self._apis_by_uid = apis_by_uid or {}
        self._primary_uid = primary_uid
        self._default_api = default_api
        self._coordinator = coordinator
        self._gateway_identifier = gateway_identifier
        self._device_uid = device_uid
        self._device_name = device_name
        self._device_data = device_data
        self._suggested_area = suggested_area
        self._control_router = control_router
        self._refresher = refresher
        self._current_gear_num: int | None = None
        self._last_manual_gear: int = 2
        self._update_state()

    def _get_api(self) -> HabitatAPI:
        for device in self._coordinator.data or []:
            if device.get("deviceUid") == self._device_uid:
                child_uid = device.get("childGatewayId") or self._primary_uid
                return (
                    self._apis_by_uid.get(child_uid)
                    or self._apis_by_uid.get(self._primary_uid)
                    or self._default_api
                )
        return self._default_api

    def _update_state(self) -> None:
        dev_attrs = self._device_data.get("dev_attrs", [])
        state_raw = get_attr_value(dev_attrs, "newWindState")
        level_raw = get_attr_value(dev_attrs, "newWind11Fanlevel")
        try:
            level = int(level_raw) if level_raw is not None else 0
        except (TypeError, ValueError):
            level = 0

        if SPEED_RANGE[0] <= level <= SPEED_RANGE[1]:
            self._last_manual_gear = level
            self._current_gear_num = level
        elif level == NEWWIND_AUTO_RAW:
            self._current_gear_num = NEWWIND_AUTO_RAW
        else:
            self._current_gear_num = None

        try:
            is_on = True if state_raw is None else (int(state_raw) != 0)
        except (TypeError, ValueError):
            is_on = False

        if not is_on:
            self._attr_percentage = 0
            self._attr_preset_mode = None
            self._attr_is_on = False
            return

        if level == NEWWIND_AUTO_RAW:
            self._attr_percentage = None
            self._attr_preset_mode = NEWWIND_PRESET_AUTO
            self._attr_is_on = True
        elif SPEED_RANGE[0] <= level <= SPEED_RANGE[1]:
            self._attr_percentage = _percentage_from_level(level)
            self._attr_preset_mode = NEWWIND_PRESET_MANUAL
            self._attr_is_on = True
        else:
            self._attr_percentage = 0
            self._attr_preset_mode = None
            self._attr_is_on = False

    def _schedule_refresh(self) -> None:
        if self._refresher is not None:
            self._refresher.schedule(3.0)
        elif self._coordinator is not None:
            self.hass.async_create_task(self._coordinator.async_request_refresh())

    @property
    def unique_id(self) -> str:
        return f"habitat_fan_fresh_air_{self._device_uid}"

    @property
    def name(self) -> str:
        return "新风送风"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """附加可读档位信息，方便仪表盘模板与自动化直接读取。"""
        is_on = bool(self._attr_is_on)
        gear_text = format_fresh_air_gear(is_on, self._current_gear_num)
        gear_num = (
            self._current_gear_num
            if is_on and self._current_gear_num in range(SPEED_RANGE[0], SPEED_RANGE[1] + 1)
            else None
        )
        return {
            "gear": gear_text,
            "gear_level": gear_num,
            "is_auto": bool(is_on and self._attr_preset_mode == NEWWIND_PRESET_AUTO),
        }

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_uid)},
            name=self._device_name,
            manufacturer="栖息地",
            model="五合一面板",
            suggested_area=self._suggested_area,
            via_device=(DOMAIN, self._gateway_identifier),
        )

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        if preset_mode is not None:
            await self.async_set_preset_mode(preset_mode)
            return
        if percentage is not None and percentage > 0:
            await self.async_set_percentage(percentage)
            return
        # 无参数开机：仅打开 newWindState=1，保留面板原档位（自动或上次手动档）
        if self._control_router is not None:
            ok = await self._control_router.async_set_fan_state(self._device_uid, True)
        else:
            ok = await self._get_api().set_device_attribute(
                self._device_uid, "newWindState", 1
            )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._attr_is_on = True
        if self._current_gear_num == NEWWIND_AUTO_RAW:
            self._attr_preset_mode = NEWWIND_PRESET_AUTO
            self._attr_percentage = None
        elif self._current_gear_num in range(SPEED_RANGE[0], SPEED_RANGE[1] + 1):
            self._attr_preset_mode = NEWWIND_PRESET_MANUAL
            self._attr_percentage = _percentage_from_level(self._current_gear_num)
        else:
            self._attr_preset_mode = NEWWIND_PRESET_MANUAL
            self._attr_percentage = _percentage_from_level(self._last_manual_gear)
        self.async_write_ha_state()
        self._schedule_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        if self._control_router is not None:
            ok = await self._control_router.async_set_fan_state(self._device_uid, False)
        else:
            ok = await self._get_api().set_device_attribute(
                self._device_uid, "newWindState", 0
            )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._attr_percentage = 0
        self._attr_preset_mode = None
        self._attr_is_on = False
        self.async_write_ha_state()
        self._schedule_refresh()

    async def async_set_percentage(self, percentage: int) -> None:
        level = _level_from_percentage(percentage)
        if level == 0:
            await self.async_turn_off()
            return
        if self._control_router is not None:
            ok = await self._control_router.async_set_fan_speed(self._device_uid, level)
        else:
            api = self._get_api()
            ok = await api.set_device_attribute(self._device_uid, "newWindState", 1)
            if ok:
                ok = await api.set_device_attribute(
                    self._device_uid, "newWind11Fanlevel", level
                )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._last_manual_gear = level
        self._current_gear_num = level
        self._attr_percentage = _percentage_from_level(level)
        self._attr_preset_mode = NEWWIND_PRESET_MANUAL
        self._attr_is_on = True
        self.async_write_ha_state()
        self._schedule_refresh()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in (NEWWIND_PRESET_AUTO, NEWWIND_PRESET_MANUAL):
            return
        if preset_mode == NEWWIND_PRESET_AUTO:
            if self._control_router is not None:
                ok = await self._control_router.async_set_fan_speed(
                    self._device_uid, 0, auto=True
                )
            else:
                api = self._get_api()
                ok = await api.set_device_attribute(self._device_uid, "newWindState", 1)
                if ok:
                    ok = await api.set_device_attribute(
                        self._device_uid, "newWind11Fanlevel", NEWWIND_AUTO_RAW
                    )
            if not ok:
                await self._coordinator.async_request_refresh()
                self._refresh_device_data()
                self.async_write_ha_state()
                return
            self._current_gear_num = NEWWIND_AUTO_RAW
            self._attr_percentage = None
            self._attr_preset_mode = NEWWIND_PRESET_AUTO
            self._attr_is_on = True
            self.async_write_ha_state()
            self._schedule_refresh()
            return

        # 切到「手动」预设：退出自动挡，切到最近使用的手动档（默认 2 档）
        gear = self._last_manual_gear if SPEED_RANGE[0] <= self._last_manual_gear <= SPEED_RANGE[1] else 2
        if self._control_router is not None:
            ok = await self._control_router.async_set_fan_speed(self._device_uid, gear)
        else:
            api = self._get_api()
            ok = await api.set_device_attribute(self._device_uid, "newWindState", 1)
            if ok:
                ok = await api.set_device_attribute(
                    self._device_uid, "newWind11Fanlevel", gear
                )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._current_gear_num = gear
        self._attr_percentage = _percentage_from_level(gear)
        self._attr_preset_mode = NEWWIND_PRESET_MANUAL
        self._attr_is_on = True
        self.async_write_ha_state()
        self._schedule_refresh()

    def _refresh_device_data(self) -> None:
        for device in self._coordinator.data or []:
            if device.get("deviceUid") == self._device_uid:
                self._device_data = device
                self._update_state()
                break

    async def async_update(self) -> None:
        self._refresh_device_data()
