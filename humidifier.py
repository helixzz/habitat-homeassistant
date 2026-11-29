"""Humidifier 平台：五合一面板新风加湿 — 湿度目标，归入 HA 原生「加湿器」类别。"""

import asyncio
import logging

from homeassistant.components.humidifier import HumidifierEntity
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


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """为五合一面板创建 Humidifier 实体（湿度目标，新风按此加湿）。

    全屋新风加湿仅由主面板实际控制，因此非主面板的实体默认禁用（不影响老用户已有实体）。
    """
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

        if model not in PANEL_5IN1_MODELS:
            continue

        gw_name = device_uid
        for attr in dev_attrs:
            if attr.get("name") == "devName":
                gw_name = str(attr.get("value", device_uid))
                break

        name = resolve_device_name(metadata, device_uid, gw_name)
        suggested_area = resolve_device_area(metadata, device_uid)
        main = is_main_panel(dev_attrs)
        entities.append(
            HabitatHumidifier(
                apis_by_uid,
                primary_uid,
                default_api,
                coordinator,
                gateway_device_id,
                device_uid,
                name,
                device,
                enabled_default=main,
                suggested_area=suggested_area,
                control_router=control_router,
            )
        )

    async_add_entities(entities)


class HabitatHumidifier(HabitatAvailabilityMixin, HumidifierEntity):
    """五合一面板加湿器实体：当前湿度、目标湿度可读写，新风按目标加湿。"""

    _attr_min_humidity = 0
    _attr_max_humidity = 100
    _attr_target_humidity_step = 1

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
        enabled_default: bool = True,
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
        self._attr_entity_registry_enabled_default = enabled_default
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
        cur = get_attr_value(dev_attrs, "humidity")
        tgt = get_attr_value(dev_attrs, "newWindSetHumi")
        try:
            self._attr_current_humidity = (
                int(cur) / 10.0 if cur is not None else None
            )
            self._attr_target_humidity = (
                int(tgt) / 10.0 if tgt is not None else None
            )
        except (TypeError, ValueError):
            self._attr_current_humidity = None
            self._attr_target_humidity = None
        # 有目标即视为“开启”加湿逻辑
        self._attr_is_on = self._attr_target_humidity is not None

    @property
    def unique_id(self) -> str:
        return f"habitat_humidifier_{self._device_uid}"

    @property
    def name(self) -> str:
        return "湿度目标"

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

    async def async_set_humidity(self, humidity: int) -> None:
        humi_x10 = int(round(humidity * 10))
        if self._control_router is not None:
            ok = await self._control_router.async_set_humidity(
                self._device_uid, humi_x10
            )
        else:
            ok = await self._get_api().set_device_attribute(
                self._device_uid, "newWindSetHumi", humi_x10
            )
        if not ok:
            await self._coordinator.async_request_refresh()
            self._refresh_device_data()
            self.async_write_ha_state()
            return
        self._attr_target_humidity = float(humidity)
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
