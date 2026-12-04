"""双控制链路路由器：本地网关优先，失败时自动快速回退到云端指令。

设计要点
--------
1. **本地永远优先**：正常情况下 100% 走局域网网关 HTTP API，延迟低、不依赖外网。
2. **快速失败 + 网关级熔断器**：
   - 当云端回退可用时，本地控制指令改用短超时（connect 1.5s / total 3.5s），避免等 10 秒才切云端；
   - 若某台网关连续控制失败达到阈值（默认 2 次），对该网关开启短暂熔断（默认 45 秒），
     熔断期内同类指令 0 延迟直接走云端；冷却到期后再自动探测本地，恢复即切回本地。
3. **仅在有把握的品类上回退**：色温灯/普通灯（LI01/LI02）、窗帘（EC）、空调（AC）、新风（FA）。
   窗帘方向 `curtainDir`、面板解绑 `bindRelayList` 等本地专属能力绝不走云端。
4. **可用性兜底**：网关本地 HTTP 临时失联但云端仍在线时，允许实体保持可用，让用户能触发云端回退。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from .api import HabitatAPI
from .cloud import HabitatCloudAPI, HabitatCloudAuthError, HabitatCloudCoordinator
from .const import (
    CIRCUIT_FAILURE_THRESHOLD,
    CIRCUIT_OPEN_SECONDS,
    FAN_LEVEL_AUTO,
    LOCAL_CONTROL_CONNECT_TIMEOUT,
    LOCAL_CONTROL_TOTAL_TIMEOUT,
)
from .metadata import get_device_metadata

_LOGGER = logging.getLogger(__name__)

FAST_LOCAL_TIMEOUT = aiohttp.ClientTimeout(
    total=LOCAL_CONTROL_TOTAL_TIMEOUT,
    connect=LOCAL_CONTROL_CONNECT_TIMEOUT,
)


class HabitatControlRouter:
    """统一管理本地网关控制与云端自动快速回退。"""

    def __init__(
        self,
        *,
        apis_by_uid: dict[str, HabitatAPI],
        primary_uid: str,
        default_api: HabitatAPI,
        local_coordinator: Any,
        cloud_api: HabitatCloudAPI | None = None,
        cloud_coordinator: HabitatCloudCoordinator | None = None,
        cached_metadata: dict[str, Any] | None = None,
        fallback_enabled: bool = False,
        failure_threshold: int = CIRCUIT_FAILURE_THRESHOLD,
        circuit_open_seconds: float = CIRCUIT_OPEN_SECONDS,
    ) -> None:
        self._apis_by_uid = apis_by_uid or {}
        self._primary_uid = primary_uid
        self._default_api = default_api
        self._local_coordinator = local_coordinator
        self._cloud_api = cloud_api
        self._cloud_coordinator = cloud_coordinator
        self._cached_metadata = cached_metadata or {}
        self._fallback_enabled = fallback_enabled
        self._failure_threshold = failure_threshold
        self._circuit_open_seconds = circuit_open_seconds
        self._failures: dict[str, int] = {}
        self._circuit_open_until: dict[str, float] = {}

    @property
    def fallback_enabled(self) -> bool:
        return bool(
            self._fallback_enabled
            and self._cloud_api is not None
            and self._cloud_api.token
            and self._cloud_api.home_id
        )

    @property
    def metadata(self) -> dict[str, Any]:
        """优先用云端协调器最新元数据，没有时退回缓存元数据。"""
        if self._cloud_coordinator is not None and self._cloud_coordinator.metadata:
            return self._cloud_coordinator.metadata
        return self._cached_metadata

    def update_cached_metadata(self, metadata: dict[str, Any]) -> None:
        if metadata:
            self._cached_metadata = metadata

    def resolve_gateway(self, device_uid: str) -> tuple[str, HabitatAPI]:
        """解析设备当前所属网关 (gateway_uid, HabitatAPI)。"""
        devices = getattr(self._local_coordinator, "data", None) or []
        for device in devices:
            if device.get("deviceUid") == device_uid:
                child_uid = device.get("childGatewayId") or self._primary_uid
                api = (
                    self._apis_by_uid.get(child_uid)
                    or self._apis_by_uid.get(self._primary_uid)
                    or self._default_api
                )
                return child_uid or self._primary_uid, api
        api = self._apis_by_uid.get(self._primary_uid) or self._default_api
        return self._primary_uid, api

    def _get_cloud_target(self, device_uid: str, role: str) -> dict[str, Any] | None:
        """从云端元数据查找 (device_id, room_id) 目标。"""
        meta = get_device_metadata(self.metadata, device_uid)
        if not meta:
            return None
        targets = meta.get("cloud_targets") or {}
        target = targets.get(role)
        if isinstance(target, dict) and target.get("device_id") and target.get("room_id"):
            return target
        return None

    def _is_circuit_open(self, gw_uid: str) -> bool:
        until = self._circuit_open_until.get(gw_uid, 0.0)
        if until and time.monotonic() < until:
            return True
        return False

    def _record_local_success(self, gw_uid: str) -> None:
        was_open = gw_uid in self._circuit_open_until
        self._failures.pop(gw_uid, None)
        self._circuit_open_until.pop(gw_uid, None)
        if was_open:
            _LOGGER.info("本地网关 %s 控制已恢复，切回本地优先链路", gw_uid)

    def _record_local_failure(self, gw_uid: str) -> None:
        count = self._failures.get(gw_uid, 0) + 1
        self._failures[gw_uid] = count
        if count >= self._failure_threshold:
            self._circuit_open_until[gw_uid] = time.monotonic() + self._circuit_open_seconds
            _LOGGER.warning(
                "本地网关 %s 连续控制失败 %s 次，进入熔断 %.0fs（期间直走云端回退）",
                gw_uid,
                count,
                self._circuit_open_seconds,
            )

    def _local_coordinator_unhealthy(self) -> bool:
        """本地网关协调器本身刚拉取失败时，说明局域网链路很可能不通。"""
        if self._local_coordinator is None:
            return False
        return getattr(self._local_coordinator, "last_update_success", True) is False

    async def _run_dual(
        self,
        device_uid: str,
        action_desc: str,
        local_call: Callable[[HabitatAPI, aiohttp.ClientTimeout | None], Awaitable[bool]],
        cloud_call: Callable[[HabitatCloudAPI], Awaitable[bool]] | None,
    ) -> bool:
        """统一执行：本地优先 -> 失败快速回退云端。"""
        gw_uid, local_api = self.resolve_gateway(device_uid)
        can_cloud = self.fallback_enabled and cloud_call is not None

        # 熔断中或本地协调器已离线 → 0 延迟直走云端
        if can_cloud and (self._is_circuit_open(gw_uid) or self._local_coordinator_unhealthy()):
            _LOGGER.debug(
                "网关 %s 处于熔断/离线状态，%s (%s) 直接走云端链路",
                gw_uid,
                action_desc,
                device_uid,
            )
            return await self._exec_cloud(device_uid, action_desc, cloud_call)

        timeout = FAST_LOCAL_TIMEOUT if can_cloud else None
        local_ok = False
        try:
            local_ok = bool(await local_call(local_api, timeout))
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("本地控制异常 %s (%s): %s", action_desc, device_uid, err)
            local_ok = False

        if local_ok:
            self._record_local_success(gw_uid)
            return True

        self._record_local_failure(gw_uid)
        if not can_cloud:
            return False

        _LOGGER.warning(
            "本地网关 %s 执行 %s (%s) 失败，自动快速回退云端指令",
            gw_uid,
            action_desc,
            device_uid,
        )
        return await self._exec_cloud(device_uid, action_desc, cloud_call)

    async def _exec_cloud(
        self,
        device_uid: str,
        action_desc: str,
        cloud_call: Callable[[HabitatCloudAPI], Awaitable[bool]],
    ) -> bool:
        assert self._cloud_api is not None
        try:
            ok = bool(await cloud_call(self._cloud_api))
            if ok:
                _LOGGER.info("云端回退执行成功：%s (%s)", action_desc, device_uid)
            else:
                _LOGGER.warning("云端回退执行失败：%s (%s)", action_desc, device_uid)
            return ok
        except HabitatCloudAuthError as err:
            _LOGGER.warning("云端回退鉴权失败（需重新短信登录）：%s", err)
            return False
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("云端回退异常 %s (%s): %s", action_desc, device_uid, err)
            return False

    # --- 各品类控制入口 ----------------------------------------------------

    async def async_set_light(
        self,
        device_uid: str,
        *,
        state: int | None = None,
        level: int | None = None,
    ) -> bool:
        target = self._get_cloud_target(device_uid, "LI")

        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            return await api.set_light(device_uid, state=state, level=level, color_temp=None, timeout=timeout)

        async def _cloud(capi: HabitatCloudAPI) -> bool:
            assert target is not None
            did, rid = target["device_id"], target["room_id"]
            if state == 0:
                return await capi.async_set_light_state(did, rid, False)
            if state == 1 and level is None:
                return await capi.async_set_light_state(did, rid, True)
            if state == 1 and level is not None:
                ok = await capi.async_set_light_state(did, rid, True)
                if not ok:
                    return False
                return await capi.async_set_light_brightness(did, rid, level)
            if level is not None:
                return await capi.async_set_light_brightness(did, rid, level)
            return False

        return await self._run_dual(
            device_uid,
            f"light(state={state},level={level})",
            _local,
            _cloud if target else None,
        )

    async def async_set_cover(
        self,
        device_uid: str,
        *,
        state: int | None = None,
        level: int | None = None,
    ) -> bool:
        target = self._get_cloud_target(device_uid, "EC")

        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            return await api.set_cover(device_uid, state=state, level=level, timeout=timeout)

        async def _cloud(capi: HabitatCloudAPI) -> bool:
            assert target is not None
            did, rid = target["device_id"], target["room_id"]
            if state is not None:
                if not await capi.async_set_cover_state(did, rid, state):
                    return False
            if level is not None:
                if not await capi.async_set_cover_level(did, rid, level):
                    return False
            return True

        return await self._run_dual(
            device_uid,
            f"cover(state={state},level={level})",
            _local,
            _cloud if target else None,
        )

    async def async_set_switch(
        self, device_uid: str, state: int, switch_index: int = 0
    ) -> bool:
        # 仅当云端把该通道标为普通灯（LI02）时才有已验证的云端回退接口
        target = self._get_cloud_target(device_uid, f"LI02:state{switch_index}")

        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            return await api.set_switch(device_uid, state, switch_index, timeout=timeout)

        async def _cloud(capi: HabitatCloudAPI) -> bool:
            assert target is not None
            return await capi.async_set_light_state(
                target["device_id"], target["room_id"], bool(state)
            )

        return await self._run_dual(
            device_uid,
            f"switch(state{switch_index}={state})",
            _local,
            _cloud if target else None,
        )

    async def async_set_ac_temperature(self, device_uid: str, temp_x10: int) -> bool:
        target = self._get_cloud_target(device_uid, "AC")

        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            return await api.set_device_attribute(
                device_uid, "roomSettemp", temp_x10, timeout=timeout
            )

        async def _cloud(capi: HabitatCloudAPI) -> bool:
            assert target is not None
            return await capi.async_set_ac_temperature(
                target["device_id"], target["room_id"], temp_x10
            )

        return await self._run_dual(
            device_uid,
            f"ac_temp({temp_x10})",
            _local,
            _cloud if target else None,
        )

    async def async_set_ac_hvac_mode(self, device_uid: str, hvac_mode: str) -> bool:
        """设置空调运行模式（off / cool / heat / dry / heat_cool），本地优先、云端回退。"""
        target = self._get_cloud_target(device_uid, "AC")
        # 实测映射：airCond3Mode 1=制冷, 2=制热, 3=除湿, 0=自动/水机默认
        mode_map = {"cool": 1, "heat": 2, "dry": 3, "heat_cool": 0}

        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            if hvac_mode == "off":
                return await api.set_device_attribute(
                    device_uid, "airCondState", 0, timeout=timeout
                )
            ok = await api.set_device_attribute(
                device_uid, "airCondState", 1, timeout=timeout
            )
            if not ok:
                return False
            gw_mode = mode_map.get(hvac_mode)
            if gw_mode is not None:
                return await api.set_device_attribute(
                    device_uid, "airCond3Mode", gw_mode, timeout=timeout
                )
            return True

        async def _cloud(capi: HabitatCloudAPI) -> bool:
            assert target is not None
            did, rid = target["device_id"], target["room_id"]
            if hvac_mode == "off":
                return await capi.async_set_ac_state(did, rid, False)
            if not await capi.async_set_ac_state(did, rid, True):
                return False
            gw_mode = mode_map.get(hvac_mode)
            if gw_mode in (1, 2, 3):
                return await capi.async_set_ac_mode(did, rid, gw_mode)
            return True

        return await self._run_dual(
            device_uid,
            f"ac_mode({hvac_mode})",
            _local,
            _cloud if target else None,
        )

    async def async_set_ac_fan_mode(
        self, device_uid: str, fan_mode: str, local_level: int
    ) -> bool:
        target = self._get_cloud_target(device_uid, "AC")

        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            # 实测网关空调自动风速为 airCond11Fanlevel=11（此前写 0 + airCond3Mode=2 会误把模式切去制热！）
            gw_level = 11 if (fan_mode == "auto" or local_level == FAN_LEVEL_AUTO) else local_level
            return await api.set_device_attribute(
                device_uid, "airCond11Fanlevel", gw_level, timeout=timeout
            )

        async def _cloud(capi: HabitatCloudAPI) -> bool:
            assert target is not None
            return await capi.async_set_ac_fan_mode(
                target["device_id"], target["room_id"], fan_mode
            )

        return await self._run_dual(
            device_uid,
            f"ac_fan({fan_mode})",
            _local,
            _cloud if target else None,
        )

    async def async_set_fan_state(self, device_uid: str, on: bool) -> bool:
        target = self._get_cloud_target(device_uid, "FA")

        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            ok = await api.set_device_attribute(
                device_uid, "newWindState", 1 if on else 0, timeout=timeout
            )
            if ok and not on:
                await api.set_device_attribute(
                    device_uid, "newWind11Fanlevel", 0, timeout=timeout
                )
            return ok

        async def _cloud(capi: HabitatCloudAPI) -> bool:
            assert target is not None
            return await capi.async_set_fan_state(
                target["device_id"], target["room_id"], on
            )

        return await self._run_dual(
            device_uid,
            f"fresh_air_state({on})",
            _local,
            _cloud if target else None,
        )

    async def async_set_fan_speed(
        self, device_uid: str, level: int, *, auto: bool = False
    ) -> bool:
        target = self._get_cloud_target(device_uid, "FA")

        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            if level == 0 and not auto:
                return await api.set_device_attribute(
                    device_uid, "newWindState", 0, timeout=timeout
                )
            await api.set_device_attribute(
                device_uid, "newWindState", 1, timeout=timeout
            )
            if auto:
                ok = await api.set_device_attribute(
                    device_uid, "newWind11Fanlevel", 11, timeout=timeout
                )
                if ok:
                    await api.set_device_attribute(
                        device_uid, "newWindMode", 2, timeout=timeout
                    )
                return ok
            return await api.set_device_attribute(
                device_uid, "newWind11Fanlevel", level, timeout=timeout
            )

        async def _cloud(capi: HabitatCloudAPI) -> bool:
            assert target is not None
            return await capi.async_set_fan_speed(
                target["device_id"], target["room_id"], "auto" if auto else level
            )

        return await self._run_dual(
            device_uid,
            f"fresh_air({'auto' if auto else level})",
            _local,
            _cloud if target else None,
        )

    async def async_set_humidifier_state(self, device_uid: str, on: bool) -> bool:
        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            return await api.set_device_attribute(
                device_uid, "newWindHumidifierState", 1 if on else 0, timeout=timeout
            )

        return await self._run_dual(
            device_uid,
            f"humidifier_state({on})",
            _local,
            None,
        )

    async def async_set_humidity(self, device_uid: str, humi_x10: int) -> bool:
        target = self._get_cloud_target(device_uid, "FA")

        async def _local(api: HabitatAPI, timeout: aiohttp.ClientTimeout | None) -> bool:
            return await api.set_device_attribute(
                device_uid, "newWindSetHumi", humi_x10, timeout=timeout
            )

        async def _cloud(capi: HabitatCloudAPI) -> bool:
            assert target is not None
            return await capi.async_set_humidity(
                target["device_id"], target["room_id"], humi_x10
            )

        return await self._run_dual(
            device_uid,
            f"humidity({humi_x10})",
            _local,
            _cloud if target else None,
        )

    # --- 可用性兜底 --------------------------------------------------------

    def is_device_available(
        self, device_uid: str, local_device_data: dict[str, Any] | None
    ) -> bool:
        """本地在线 → 可用；本地离线或网关失联时，若双链路开启且云端在线 → 仍可用。"""
        local_online = bool((local_device_data or {}).get("online", True))
        if local_online and not self._local_coordinator_unhealthy():
            return True
        if self.fallback_enabled and self._cloud_coordinator is not None:
            records = (self._cloud_coordinator.devices_by_uid or {}).get(device_uid) or []
            if any(rec.get("online") for rec in records):
                return True
        return local_online
