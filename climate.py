"""Climate 平台：五合一面板空调 — 模式（制冷/制热/除湿/自动/关）、温度目标与风速。"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import HabitatAPI
from .const import DOMAIN, FAN_LEVEL_AUTO, PANEL_5IN1_MODELS
from .control import HabitatControlRouter
from .helpers import DebouncedRefresher, HabitatAvailabilityMixin, get_attr_value
from .metadata import resolve_device_area, resolve_device_name

_LOGGER = logging.getLogger(__name__)

# 空调风速：off=0, 1-6 档, auto=11（实测网关与云端均使用 11 表示自动风速）
AC_FAN_MODES = ["off", "1", "2", "3", "4", "5", "6", "auto"]
AC_FAN_AUTO_RAW = 11

# airCond3Mode <-> HVACMode（实测：1=制冷, 2=制热, 3=除湿, 0=自动/水机默认）
_MODE_TO_HVAC = {
    1: HVACMode.COOL,
    2: HVACMode.HEAT,
    3: HVACMode.DRY,
    0: HVACMode.HEAT_COOL,
}
_HVAC_TO_MODE = {
    HVACMode.COOL: 1,
    HVACMode.HEAT: 2,
    HVACMode.DRY: 3,
    HVACMode.HEAT_COOL: 0,
}


def _fan_level_from_mode(mode: str) -> int | None:
    """HA fan_mode -> 内部档位。"""
    if mode == "off":
        return 0
    if mode == "auto":
        return FAN_LEVEL_AUTO
    if mode in ("1", "2", "3", "4", "5", "6"):
        return int(mode)
    return None


def _fan_mode_from_attrs(dev_attrs: list) -> str:
    """从 dev_attrs 解析空调风速：11=auto，1-6=档位，0=off。"""
    level_raw = get_attr_value(dev_attrs, "airCond11Fanlevel")
    try:
        level = int(level_raw) if level_raw is not None else 0
        if level == AC_FAN_AUTO_RAW:
            return "auto"
        if 1 <= level <= 6:
            return str(level)
    except (TypeError, ValueError):
        pass
    return "off"


def _hvac_mode_from_attrs(dev_attrs: list) -> HVACMode:
    """从 airCondState 和 airCond3Mode 解析当前 HVACMode。"""
    state_raw = get_attr_value(dev_attrs, "airCondState")
    mode_raw = get_attr_value(dev_attrs, "airCond3Mode")
    try:
        if state_raw is not None and int(state_raw) == 0:
            return HVACMode.OFF
    except (TypeError, ValueError):
        pass
    try:
        if mode_raw is not None:
            return _MODE_TO_HVAC.get(int(mode_raw), HVACMode.HEAT_COOL)
    except (TypeError, ValueError):
        pass
    return HVACMode.HEAT_COOL


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """为五合一面板创建 Climate 实体（空调开关/模式、室温目标、风速）。"""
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

        if model not in PANEL_5IN1_MODELS:
            continue

        gw_name = device_uid
        for attr in dev_attrs:
            if attr.get("name") == "devName":
                gw_name = str(attr.get("value", device_uid))
                break

        name = resolve_device_name(metadata, device_uid, gw_name)
        suggested_area = resolve_device_area(metadata, device_uid)
        entities.append(
            HabitatClimate(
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


class HabitatClimate(HabitatAvailabilityMixin, ClimateEntity):
    """五合一面板气候实体：支持关机、制冷、制热、除湿、自动（水机默认）、调温与调风速。"""

    _attr_hvac_modes = [
        HVACMode.OFF,
        HVACMode.COOL,
        HVACMode.HEAT,
        HVACMode.DRY,
        HVACMode.HEAT_COOL,
    ]
    _attr_fan_modes = AC_FAN_MODES
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 16.0
    _attr_max_temp = 30.0
    _attr_target_temperature_step = 0.5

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
        self._last_active_mode: HVACMode = HVACMode.COOL
        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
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
        t = get_attr_value(dev_attrs, "temperature")
        s = get_attr_value(dev_attrs, "roomSettemp")
        try:
            self._attr_current_temperature = int(t) / 10.0 if t is not None else None
            self._attr_target_temperature = int(s) / 10.0 if s is not None else None
        except (TypeError, ValueError):
            self._attr_current_temperature = None
            self._attr_target_temperature = None
        self._attr_fan_mode = _fan_mode_from_attrs(dev_attrs)
        mode = _hvac_mode_from_attrs(dev_attrs)
        self._attr_hvac_mode = mode
        if mode != HVACMode.OFF:
            self._last_active_mode = mode

    def _schedule_refresh(self) -> None:
        if self._refresher is not None:
            self._refresher.schedule(3.0)
        elif self._coordinator is not None:
            self.hass.async_create_task(self._coordinator.async_request_refresh())

    @property
    def unique_id(self) -> str:
        return f"habitat_climate_{self._device_uid}"

    @property
    def name(self) -> str:
        return "空调"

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

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """切换空调开关与制冷/制热/除湿/自动模式。"""
        if hvac_mode not in self._attr_hvac_modes:
            return
        if self._control_router is not None:
            ok = await self._control_router.async_set_ac_hvac_mode(
                self._device_uid, str(hvac_mode)
            )
        else:
            api = self._get_api()
            if hvac_mode == HVACMode.OFF:
                ok = await api.set_device_attribute(self._device_uid, "airCondState", 0)
            else:
                ok = await api.set_device_attribute(self._device_uid, "airCondState", 1)
                if ok and hvac_mode in _HVAC_TO_MODE:
                    ok = await api.set_device_attribute(
                        self._device_uid, "airCond3Mode", _HVAC_TO_MODE[hvac_mode]
                    )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._attr_hvac_mode = hvac_mode
        if hvac_mode != HVACMode.OFF:
            self._last_active_mode = hvac_mode
        self.async_write_ha_state()
        self._schedule_refresh()

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(self._last_active_mode or HVACMode.HEAT_COOL)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        target = kwargs.get("temperature")
        if target is None:
            return
        temp_x10 = int(round(target * 10))
        if self._control_router is not None:
            ok = await self._control_router.async_set_ac_temperature(
                self._device_uid, temp_x10
            )
        else:
            ok = await self._get_api().set_device_attribute(
                self._device_uid, "roomSettemp", temp_x10
            )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._attr_target_temperature = target
        self.async_write_ha_state()
        self._schedule_refresh()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        level = _fan_level_from_mode(fan_mode)
        if level is None:
            return
        if self._control_router is not None:
            ok = await self._control_router.async_set_ac_fan_mode(
                self._device_uid, fan_mode, level
            )
        else:
            gw_level = AC_FAN_AUTO_RAW if level == FAN_LEVEL_AUTO else level
            ok = await self._get_api().set_device_attribute(
                self._device_uid, "airCond11Fanlevel", gw_level
            )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._attr_fan_mode = fan_mode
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
