"""Select platform for 栖息地智能家庭 — 窗帘电机方向 (curtainDir) 与主面板新风档位选择器。"""

from __future__ import annotations

import asyncio
import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import HabitatAPI
from .const import (
    CONF_CURTAIN_DIR_OVERRIDES,
    COVER_MODELS,
    CURTAIN_DIR_ATTR,
    CURTAIN_DIR_NORMAL,
    CURTAIN_DIR_REVERSED,
    DOMAIN,
    PANEL_5IN1_MODELS,
)
from .control import HabitatControlRouter
from .helpers import DebouncedRefresher, HabitatAvailabilityMixin, get_attr_value, is_main_panel
from .metadata import resolve_device_area, resolve_device_name

_LOGGER = logging.getLogger(__name__)

OPTION_UNMANAGED = "不接管"
OPTION_NORMAL = "正常"
OPTION_REVERSED = "反向"
OPTIONS = [OPTION_UNMANAGED, OPTION_NORMAL, OPTION_REVERSED]

FRESH_AIR_GEAR_OFF = "关闭"
FRESH_AIR_GEAR_AUTO = "自动"
FRESH_AIR_GEAR_OPTIONS = [
    FRESH_AIR_GEAR_OFF,
    FRESH_AIR_GEAR_AUTO,
    "1档",
    "2档",
    "3档",
    "4档",
    "5档",
    "6档",
]
_FRESH_AIR_AUTO_RAW = 11


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """为窗帘创建「窗帘方向」选择器，并为主五合一面板创建直观的新风档位选择器。"""
    data = hass.data[DOMAIN][config_entry.entry_id]
    apis_by_uid: dict = data.get("apis_by_uid") or {}
    primary_uid = data.get("primary_uid", "")
    default_api: HabitatAPI = data["api"]
    coordinator: DataUpdateCoordinator = data["coordinator"]
    gateway_identifier: str = data["gateway_identifier"]
    control_router: HabitatControlRouter | None = data.get("control_router")
    refresher: DebouncedRefresher | None = data.get("debounced_refresher")
    metadata = data.get("cloud_metadata") or {}
    devices = coordinator.data or []

    entities: list[SelectEntity] = []
    seen_uids: set[str] = set()
    for device in devices:
        model = device.get("model", "")
        device_uid = device.get("deviceUid", "")
        if not device_uid or device_uid in seen_uids:
            continue
        seen_uids.add(device_uid)
        dev_attrs = device.get("dev_attrs", [])

        gw_name = device_uid
        for attr in dev_attrs:
            if attr.get("name") == "devName":
                gw_name = str(attr.get("value", device_uid))
                break

        name = resolve_device_name(metadata, device_uid, gw_name)
        suggested_area = resolve_device_area(metadata, device_uid)

        # 1) 窗帘方向选择
        if model in COVER_MODELS and get_attr_value(dev_attrs, CURTAIN_DIR_ATTR) is not None:
            entities.append(
                HabitatCurtainDirection(
                    config_entry,
                    apis_by_uid,
                    primary_uid,
                    default_api,
                    coordinator,
                    gateway_identifier,
                    device_uid,
                    name,
                    device,
                    suggested_area=suggested_area,
                )
            )

        # 2) 主五合一面板：直观新风档位选择器（关闭 / 自动 / 1档~6档）
        if model in PANEL_5IN1_MODELS and is_main_panel(dev_attrs):
            entities.append(
                HabitatFreshAirGearSelect(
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


class HabitatCurtainDirection(HabitatAvailabilityMixin, SelectEntity, RestoreEntity):
    """窗帘电机方向：正常 / 反向。"""

    _attr_options = OPTIONS
    # 这是本集成对 App 缺失能力的补充，默认显示
    _attr_entity_registry_visible_default = True

    def __init__(
        self,
        entry: ConfigEntry,
        apis_by_uid: dict,
        primary_uid: str,
        default_api: HabitatAPI,
        coordinator: DataUpdateCoordinator,
        gateway_identifier: str,
        device_uid: str,
        device_name: str,
        device_data: dict,
        suggested_area: str | None = None,
    ):
        """方向存在电机内，网关只回报默认值 0。

        为了让方向「存得住」，期望值同时写进 config entry options，作为真值源；
        网关重启/重连后由 __init__ 的看护逻辑自动重新下发。
        """
        self._entry = entry
        self._apis_by_uid = apis_by_uid or {}
        self._primary_uid = primary_uid
        self._default_api = default_api
        self._coordinator = coordinator
        self._gateway_identifier = gateway_identifier
        self._device_uid = device_uid
        self._device_name = device_name
        self._device_data = device_data
        self._suggested_area = suggested_area
        self._attr_current_option = OPTION_UNMANAGED

    def _gateway_option(self) -> str | None:
        """从网关 dev_attrs 读取（通常恒为 0，仅作参考）。"""
        raw = get_attr_value(self._device_data.get("dev_attrs", []), CURTAIN_DIR_ATTR)
        if raw is None:
            return None
        try:
            return (
                OPTION_REVERSED
                if int(raw) == CURTAIN_DIR_REVERSED
                else OPTION_NORMAL
            )
        except (TypeError, ValueError):
            return None

    def _get_api(self) -> HabitatAPI:
        """按设备当前所属网关选 API。"""
        for device in self._coordinator.data or []:
            if device.get("deviceUid") == self._device_uid:
                child_uid = device.get("childGatewayId") or self._primary_uid
                return (
                    self._apis_by_uid.get(child_uid)
                    or self._apis_by_uid.get(self._primary_uid)
                    or self._default_api
                )
        return self._default_api

    @property
    def unique_id(self) -> str:
        return f"habitat_curtain_dir_{self._device_uid}"

    @property
    def name(self) -> str:
        return "窗帘方向"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_uid)},
            name=self._device_name,
            manufacturer="栖息地",
            model="电动窗帘",
            suggested_area=self._suggested_area,
            via_device=(DOMAIN, self._gateway_identifier),
        )

    async def async_added_to_hass(self) -> None:
        """恢复期望方向：优先 config entry options（真值源），其次实体历史状态。"""
        await super().async_added_to_hass()
        overrides = (self._entry.options or {}).get(CONF_CURTAIN_DIR_OVERRIDES) or {}
        if self._device_uid in overrides:
            try:
                stored = int(overrides[self._device_uid])
            except (TypeError, ValueError):
                stored = None
            if stored is not None:
                self._attr_current_option = (
                    OPTION_REVERSED if stored == CURTAIN_DIR_REVERSED else OPTION_NORMAL
                )
                return
        last = await self.async_get_last_state()
        if last is not None and last.state in OPTIONS:
            self._attr_current_option = last.state
            # 迁移 v0.2.0 用户：那时方向只存在实体状态里，没写进 options。
            # 补写一次，否则看护逻辑「无值可补」，网关重启后方向仍会被重置。
            if last.state == OPTION_REVERSED:
                self.hass.async_create_task(self._backfill_override())

    async def _backfill_override(self) -> None:
        """把旧版本实体里记录的「反向」补写进 options（延迟执行，避开初始化阶段）。"""
        await asyncio.sleep(5.0)
        if self._attr_current_option != OPTION_REVERSED:
            return
        overrides = (self._entry.options or {}).get(CONF_CURTAIN_DIR_OVERRIDES) or {}
        if self._device_uid in overrides:
            return
        _LOGGER.info("把已有方向记录迁移到 options: %s -> 反向", self._device_uid)
        self._store_override(CURTAIN_DIR_REVERSED)

    def _store_override(self, value: int) -> None:
        """把期望方向写入 config entry options，网关重启后据此自动补发。"""
        options = dict(self._entry.options or {})
        overrides = dict(options.get(CONF_CURTAIN_DIR_OVERRIDES) or {})
        overrides[self._device_uid] = int(value)
        options[CONF_CURTAIN_DIR_OVERRIDES] = overrides
        self.hass.config_entries.async_update_entry(self._entry, options=options)

    def _clear_override(self) -> None:
        """清除该窗帘的硬件方向看护记录，之后启动/重连不再回写 curtainDir。"""
        options = dict(self._entry.options or {})
        overrides = dict(options.get(CONF_CURTAIN_DIR_OVERRIDES) or {})
        if self._device_uid in overrides:
            overrides.pop(self._device_uid, None)
            options[CONF_CURTAIN_DIR_OVERRIDES] = overrides
            self.hass.config_entries.async_update_entry(self._entry, options=options)

    async def async_select_option(self, option: str) -> None:
        """写入网关 curtainDir（电机会重新校准行程）；选「不接管」仅清除看护记录，不动电机。"""
        if option not in OPTIONS:
            return
        if option == OPTION_UNMANAGED:
            self._clear_override()
            self._attr_current_option = OPTION_UNMANAGED
            self.async_write_ha_state()
            return
        value = (
            CURTAIN_DIR_REVERSED if option == OPTION_REVERSED else CURTAIN_DIR_NORMAL
        )
        ok = await self._get_api().set_device_attribute(
            self._device_uid, CURTAIN_DIR_ATTR, value
        )
        if not ok:
            _LOGGER.warning("设置窗帘方向失败: %s -> %s", self._device_uid, option)
            return
        self._attr_current_option = option
        self._store_override(value)
        self.async_write_ha_state()
        self.hass.async_create_task(self._delayed_refresh())

    async def _delayed_refresh(self) -> None:
        """方向改变后电机通常整程运行一次，温和刷新位置（不频繁打网关）。"""
        for _ in range(5):
            await asyncio.sleep(5.0)
            await self._coordinator.async_request_refresh()
        self.async_write_ha_state()


class HabitatFreshAirGearSelect(HabitatAvailabilityMixin, SelectEntity):
    """主五合一面板新风档位直选：关闭 / 自动 / 1档..6档，仪表盘直接显示当前文字档位。"""

    _attr_options = FRESH_AIR_GEAR_OPTIONS
    _attr_icon = "mdi:air-filter"
    _attr_entity_registry_visible_default = True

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
    ) -> None:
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
        self._attr_current_option: str | None = FRESH_AIR_GEAR_OFF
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
            if state_raw is not None and int(state_raw) == 0:
                self._attr_current_option = FRESH_AIR_GEAR_OFF
                return
            level = int(level_raw) if level_raw is not None else 0
            if level == _FRESH_AIR_AUTO_RAW:
                self._attr_current_option = FRESH_AIR_GEAR_AUTO
            elif 1 <= level <= 6:
                self._attr_current_option = f"{level}档"
            else:
                self._attr_current_option = FRESH_AIR_GEAR_OFF
        except (TypeError, ValueError):
            self._attr_current_option = FRESH_AIR_GEAR_OFF

    @property
    def unique_id(self) -> str:
        return f"habitat_fresh_air_gear_{self._device_uid}"

    @property
    def name(self) -> str:
        return "新风档位"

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

    def _schedule_refresh(self) -> None:
        if self._refresher is not None:
            self._refresher.schedule(3.0)
        elif self._coordinator is not None:
            self.hass.async_create_task(self._coordinator.async_request_refresh())

    async def async_select_option(self, option: str) -> None:
        """直接切换新风到 关闭 / 自动 / 1档..6档。"""
        if option not in FRESH_AIR_GEAR_OPTIONS:
            return

        if option == FRESH_AIR_GEAR_OFF:
            if self._control_router is not None:
                ok = await self._control_router.async_set_fan_state(self._device_uid, False)
            else:
                ok = await self._get_api().set_device_attribute(
                    self._device_uid, "newWindState", 0
                )
        elif option == FRESH_AIR_GEAR_AUTO:
            if self._control_router is not None:
                ok = await self._control_router.async_set_fan_speed(
                    self._device_uid, 0, auto=True
                )
            else:
                api = self._get_api()
                ok = await api.set_device_attribute(self._device_uid, "newWindState", 1)
                if ok:
                    ok = await api.set_device_attribute(
                        self._device_uid, "newWind11Fanlevel", _FRESH_AIR_AUTO_RAW
                    )
        else:
            gear = int(option.rstrip("档"))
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
            for device in self._coordinator.data or []:
                if device.get("deviceUid") == self._device_uid:
                    self._device_data = device
                    self._update_state()
                    break
            self.async_write_ha_state()
            return

        self._attr_current_option = option
        self.async_write_ha_state()
        self._schedule_refresh()
