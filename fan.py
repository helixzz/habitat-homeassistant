"""Fan 平台：五合一面板主面板 — 新风送风，归入 HA 原生「风扇」类别。"""

import asyncio
import logging

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import HabitatAPI
from .const import DOMAIN, PANEL_5IN1_MODELS
from .control import HabitatControlRouter
from .helpers import HabitatAvailabilityMixin, get_attr_value, is_main_panel
from .metadata import resolve_device_area, resolve_device_name

_LOGGER = logging.getLogger(__name__)

NEWWIND_PRESET_AUTO = "auto"
# 1-6 档映射到百分比（约 16, 33, 50, 66, 83, 100）
LEVEL_TO_PERCENT = (0, 16, 33, 50, 66, 83, 100)


def _level_from_percentage(percentage: int) -> int:
    """0 -> 0, 1-100 -> 1-6 档。"""
    if percentage <= 0:
        return 0
    for level in range(6, 0, -1):
        if percentage >= LEVEL_TO_PERCENT[level]:
            return level
    return 1


def _percentage_from_level(level: int) -> int:
    if 0 <= level <= 6:
        return LEVEL_TO_PERCENT[level]
    return 0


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
    gateway_device_id: str = data["gateway_device_id"]
    control_router: HabitatControlRouter | None = data.get("control_router")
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
                gateway_device_id,
                device_uid,
                name,
                device,
                suggested_area=suggested_area,
                control_router=control_router,
            )
        )

    async_add_entities(entities)


class HabitatFan(HabitatAvailabilityMixin, FanEntity):
    """主面板新风送风：0-6 档 + 自动，对应 HA 风扇的 percentage 与 preset_mode。"""

    _attr_translation_key = "fresh_air"
    _attr_preset_modes = [NEWWIND_PRESET_AUTO]
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED | FanEntityFeature.PRESET_MODE
    )

    def __init__(
        self,
        apis_by_uid: dict,
        primary_uid: str,
        default_api: HabitatAPI,
        coordinator: DataUpdateCoordinator,
        gateway_device_id: str,
        device_uid: str,
        device_name: str,
        device_data: dict,
        suggested_area: str | None = None,
        control_router: HabitatControlRouter | None = None,
    ):
        self._apis_by_uid = apis_by_uid or {}
        self._primary_uid = primary_uid
        self._default_api = default_api
        self._coordinator = coordinator
        self._gateway_device_id = gateway_device_id
        self._device_uid = device_uid
        self._device_name = device_name
        self._device_data = device_data
        self._suggested_area = suggested_area
        self._control_router = control_router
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
        level_raw = get_attr_value(dev_attrs, "newWind11Fanlevel")
        mode_raw = get_attr_value(dev_attrs, "newWindMode")
        try:
            level = int(level_raw) if level_raw is not None else 0
            is_auto = int(mode_raw) == 2 if mode_raw is not None else False
            if level == 0 and is_auto:
                self._attr_percentage = None
                self._attr_preset_mode = NEWWIND_PRESET_AUTO
                self._attr_is_on = True
            elif 0 <= level <= 6:
                self._attr_percentage = _percentage_from_level(level)
                self._attr_preset_mode = None
                self._attr_is_on = level > 0
            else:
                self._attr_percentage = 0
                self._attr_preset_mode = None
                self._attr_is_on = False
        except (TypeError, ValueError):
            self._attr_percentage = 0
            self._attr_preset_mode = None
            self._attr_is_on = False

    @property
    def unique_id(self) -> str:
        return f"habitat_fan_fresh_air_{self._device_uid}"

    @property
    def name(self) -> str:
        return "新风送风"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_uid)},
            name=self._device_name,
            manufacturer="栖息地",
            model="五合一面板",
            suggested_area=self._suggested_area,
            via_device_id=self._gateway_device_id,
        )

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs,
    ) -> None:
        if preset_mode == NEWWIND_PRESET_AUTO:
            await self.async_set_preset_mode(NEWWIND_PRESET_AUTO)
            return
        if percentage is not None and percentage > 0:
            await self.async_set_percentage(percentage)
            return
        # turn_on with no args: set level 1
        await self.async_set_percentage(LEVEL_TO_PERCENT[1])

    async def async_turn_off(self) -> None:
        if self._control_router is not None:
            ok = await self._control_router.async_set_fan_speed(self._device_uid, 0)
        else:
            ok = await self._get_api().set_device_attribute(
                self._device_uid, "newWind11Fanlevel", 0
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
        self.hass.async_create_task(self._delay_refresh())

    async def async_set_percentage(self, percentage: int) -> None:
        level = _level_from_percentage(percentage)
        if self._control_router is not None:
            ok = await self._control_router.async_set_fan_speed(self._device_uid, level)
        else:
            ok = await self._get_api().set_device_attribute(
                self._device_uid, "newWind11Fanlevel", level
            )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._attr_percentage = percentage if percentage > 0 else 0
        self._attr_preset_mode = None
        self._attr_is_on = level > 0
        self.async_write_ha_state()
        self.hass.async_create_task(self._delay_refresh())

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode != NEWWIND_PRESET_AUTO:
            return
        if self._control_router is not None:
            ok = await self._control_router.async_set_fan_speed(
                self._device_uid, 0, auto=True
            )
        else:
            api = self._get_api()
            ok = await api.set_device_attribute(
                self._device_uid, "newWind11Fanlevel", 0
            )
            if ok:
                ok = await api.set_device_attribute(
                    self._device_uid, "newWindMode", 2
                )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._attr_percentage = None
        self._attr_preset_mode = NEWWIND_PRESET_AUTO
        self._attr_is_on = True
        self.async_write_ha_state()
        self.hass.async_create_task(self._delay_refresh())

    def _refresh_device_data(self) -> None:
        for device in self._coordinator.data or []:
            if device.get("deviceUid") == self._device_uid:
                self._device_data = device
                self._update_state()
                break

    async def _delay_refresh(self) -> None:
        await asyncio.sleep(4.0)
        await self._coordinator.async_request_refresh()
        self._refresh_device_data()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        self._refresh_device_data()
