"""栖息地云端（App / 云）REST API 客户端。

为什么需要它
------------
1. 有些设备**不在 Zigbee 网关上**，只存在于厂商云端 —— 例如四合一水处理器
   （型号 ``SHX-ECL1-V1``，设备号以 ``YD`` 开头）。本地网关 API 完全看不到它们。
2. 云端保存着全屋每台设备的真实房间名（``room_name``）、设备名（``device_name``）、
   普通灯通道归属（``LI02``），可用于自动分房与命名（不覆盖用户手动设置）。
3. 在双控制链路模式下，当本地网关不可达或响应超时，可快速回退到云端下发指令。

实测要点
--------
* 登录只有**短信验证码**一种方式：没有密码登录，也**没有 token 刷新接口**
  （实测文档与接口均确认），过期后必须重新走一次短信登录。
* 云端前面有阿里云 WAF，请求必须伪装成 App 的 User-Agent，否则接口会
  「看起来成功」（返回 ``result_code: 0``）但验证码**根本不会发出**。
* 证书有效（DigiCert，``*.nanshe-tech.com``），不需要关闭 TLS 校验。
* token 放在**响应头** ``token`` 里，之后每次请求放在请求头 ``token``。
* 业务错误统一返回 ``result_code != 0`` 并带 ``message``；鉴权失败是 HTTP 401。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    CLOUD_APP_USER_AGENT,
    CLOUD_AUTH_HOST,
)
from .metadata import build_cloud_metadata

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10)
COMMAND_TIMEOUT = aiohttp.ClientTimeout(total=12, connect=5)


class HabitatCloudError(Exception):
    """云端请求失败（网络 / 业务错误）。"""


class HabitatCloudAuthError(HabitatCloudError):
    """云端鉴权失败（token 缺失或已过期）。"""


def _coerce_id(val: Any) -> int | str:
    """云端接口的 home_id/device_id/room_id 多数接受整数，兼容字符串。"""
    try:
        return int(val)
    except (TypeError, ValueError):
        return str(val)


class HabitatCloudAPI:
    """栖息地云端 API 异步客户端（支持登录、全屋枚举、以及已验证的控制指令）。"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str | None = None,
        home_id: str | None = None,
        host: str = CLOUD_AUTH_HOST,
    ) -> None:
        self._session = session
        self._token = token
        self.home_id = home_id
        self._host = host

    @property
    def token(self) -> str | None:
        return self._token

    def _headers(self, auth: bool) -> dict[str, str]:
        headers = {
            # 必须伪装成 App，否则会被 WAF 静默拦掉（验证码不会真的发出）
            "User-Agent": CLOUD_APP_USER_AGENT,
            "Accept": "application/json",
            "caller": "iOS",
        }
        if auth:
            if not self._token:
                raise HabitatCloudAuthError("尚未登录云端账号")
            headers["token"] = self._token
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        auth: bool = True,
        check_result_code: bool = True,
        timeout: aiohttp.ClientTimeout | None = None,
    ) -> tuple[dict[str, Any], Any]:
        """发起请求，返回 (JSON, 响应对象)。"""
        url = f"https://{self._host}{path}"
        try:
            async with self._session.request(
                method,
                url,
                headers=self._headers(auth),
                json=body,
                timeout=timeout or REQUEST_TIMEOUT,
            ) as resp:
                if resp.status == 401:
                    raise HabitatCloudAuthError(
                        "云端登录状态已失效，需要重新用短信验证码登录"
                    )
                if resp.status >= 400:
                    raise HabitatCloudError(
                        f"云端返回 HTTP {resp.status}（{path}）"
                    )
                try:
                    data = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError) as err:
                    raise HabitatCloudError(
                        f"云端返回内容不是 JSON（{path}）"
                    ) from err
                if check_result_code and isinstance(data, dict):
                    code = data.get("result_code")
                    if code not in (0, "0", None):
                        message = str(data.get("message") or "未知错误")
                        if "登录" in message or "token" in message.lower():
                            raise HabitatCloudAuthError(message)
                        raise HabitatCloudError(message)
                return data, resp
        except HabitatCloudError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise HabitatCloudError(f"无法连接云端：{err}") from err

    # --- 登录 -------------------------------------------------------------

    async def async_request_sms_code(self, mobile: str) -> None:
        """请求短信验证码（不需要 token）。"""
        await self._request(
            "GET", f"/app-apis/user/v1/im/sms_code?mobile={mobile}", auth=False
        )

    async def async_login(self, mobile: str, code: str) -> str:
        """用短信验证码登录，返回并记住 token。"""
        data, resp = await self._request(
            "POST",
            "/app-apis/user/v1/login/sms_code_login",
            body={"credential": code, "identifier": mobile},
            auth=False,
        )
        token = resp.headers.get("token")
        if not token:
            raise HabitatCloudAuthError("登录成功但没有返回 token")
        payload = data.get("data") or {}
        self._token = token
        self.home_id = str(payload.get("current_home_id") or "") or self.home_id
        return token

    # --- 设备枚举 ---------------------------------------------------------

    async def async_search_devices(
        self, product_types: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """一次拉取整个家庭下的设备（空列表表示全部品类）。"""
        if not self.home_id:
            raise HabitatCloudError("缺少 home_id，无法查询云端设备")
        data, _ = await self._request(
            "POST",
            f"/app-apis/user/v1/search/{self.home_id}/searchDeviceConditionByHome",
            body={"room_ids": [], "product_type_list": product_types or []},
        )
        payload = data.get("data")
        items = payload if isinstance(payload, list) else (payload or {}).get("list") or []
        devices: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            # 列表里既有设备，也有分组/网关等条目
            info = item.get("deviceInfo") or item
            if isinstance(info, dict) and info.get("device_id"):
                devices.append(info)
        return devices

    async def async_get_device_info(
        self, device_id: str, room_id: str | int
    ) -> dict[str, Any]:
        """查询单台设备的详情（含全部属性）。"""
        if not self.home_id:
            raise HabitatCloudError("缺少 home_id，无法查询云端设备")
        data, _ = await self._request(
            "GET",
            f"/app-apis/device/v1/{self.home_id}/{room_id}/{device_id}/getDeviceInfo",
        )
        return data.get("data") or {}

    # --- 云端控制指令（供双控制链路回退使用） ---------------------------------

    async def async_send_command(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        poll_status: bool = True,
        poll_attempts: int = 6,
        poll_interval: float = 0.5,
    ) -> bool:
        """发送一条云端设备控制命令并轮询执行状态。

        云端下发后返回 ``command_unique_id``，随后通过
        ``GET /app-apis/device/v1/{command_unique_id}/status`` 轮询结果：
        处理中会返回 ``result_code: 1``，执行成功变为 ``result_code: 0``。
        """
        if not self.home_id or not self._token:
            return False
        try:
            data, _ = await self._request(
                "POST", path, body=payload, timeout=COMMAND_TIMEOUT
            )
        except HabitatCloudAuthError:
            raise
        except HabitatCloudError as err:
            _LOGGER.warning("云端控制指令失败 (%s): %s", path, err)
            return False

        cmd_data = data.get("data")
        cmd_id = (
            cmd_data.get("command_unique_id") or cmd_data.get("unique_id")
            if isinstance(cmd_data, dict)
            else None
        )
        if not poll_status or not cmd_id:
            return True

        for _ in range(poll_attempts):
            await asyncio.sleep(poll_interval)
            try:
                st, _ = await self._request(
                    "GET",
                    f"/app-apis/device/v1/{cmd_id}/status",
                    check_result_code=False,
                    timeout=COMMAND_TIMEOUT,
                )
            except HabitatCloudAuthError:
                raise
            except HabitatCloudError:
                continue
            if isinstance(st, dict) and st.get("result_code") in (0, "0"):
                return True
        _LOGGER.warning("云端指令状态轮询超时 (%s, cmd=%s)", path, cmd_id)
        return False

    def _base_cmd(
        self,
        device_id: str | int,
        room_id: str | int,
        node_attr_name: str,
        value: Any,
        *,
        index: int | str = -1,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "node_attr_name": node_attr_name,
            "home_id": _coerce_id(self.home_id),
            "value": value,
            "device_id": _coerce_id(device_id),
            "room_id": _coerce_id(room_id),
            "index": index,
        }
        if extra:
            body.update(extra)
        return body

    async def async_set_light_state(
        self, device_id: str | int, room_id: str | int, on: bool
    ) -> bool:
        """云端开关色温灯（LI01）或普通灯（LI02）。"""
        return await self.async_send_command(
            "/app-apis/device/v1/lamp/colorTemperature/state_command",
            self._base_cmd(device_id, room_id, "state", "1" if on else "0"),
        )

    async def async_set_light_brightness(
        self, device_id: str | int, room_id: str | int, level_0_255: int
    ) -> bool:
        """云端设置色温灯亮度（HA 0–255 -> 云端 1–100 百分比）。"""
        pct = max(1, min(100, round(int(level_0_255) * 100 / 255)))
        val = str(pct)
        return await self.async_send_command(
            "/app-apis/device/v1/lamp/colorTemperature/levelMixColorTemp_command",
            self._base_cmd(
                device_id,
                room_id,
                "levelMixColorTemp",
                val,
                extra={"current_value": val},
            ),
        )

    async def async_set_cover_state(
        self, device_id: str | int, room_id: str | int, state: int
    ) -> bool:
        """云端控制窗帘开关/停止（1=开 / 0=关 / 2=停）。"""
        return await self.async_send_command(
            "/app-apis/device/v1/curtain/state_command",
            self._base_cmd(device_id, room_id, "state", str(int(state))),
        )

    async def async_set_cover_level(
        self, device_id: str | int, room_id: str | int, level_0_255: int
    ) -> bool:
        """云端设置窗帘原始开合度（0–255，与网关 curtainLevel 一致）。"""
        lvl = max(0, min(255, int(level_0_255)))
        return await self.async_send_command(
            "/app-apis/device/v1/curtain/level_command",
            self._base_cmd(device_id, room_id, "level", str(lvl)),
        )

    async def async_set_ac_state(
        self, device_id: str | int, room_id: str | int, on: bool
    ) -> bool:
        """云端开关空调。"""
        return await self.async_send_command(
            "/app-apis/device/v1/airConditioning/aircond_state_command",
            self._base_cmd(device_id, room_id, "state", "1" if on else "0"),
        )

    async def async_set_ac_mode(
        self, device_id: str | int, room_id: str | int, mode: str | int
    ) -> bool:
        """云端设置空调模式（1=制冷 / 2=制热 / 3=除湿；注意路径为 air_conditioning 下划线）。"""
        return await self.async_send_command(
            "/app-apis/device/v1/air_conditioning/aircond_mode_command",
            {
                "node_attr_name": "mode",
                "home_id": str(self.home_id),
                "value": str(mode),
                "device_id": str(device_id),
                "room_id": str(room_id),
                "index": -1,
            },
        )

    async def async_set_ac_temperature(
        self, device_id: str | int, room_id: str | int, temp_x10: int
    ) -> bool:
        """云端设置空调目标温度（×10，如 235 = 23.5°C）。"""
        return await self.async_send_command(
            "/app-apis/device/v1/airConditioning/aircond_temp_command",
            self._base_cmd(device_id, room_id, "set_temperature", str(int(temp_x10))),
        )

    async def async_set_ac_fan_mode(
        self, device_id: str | int, room_id: str | int, fan_mode: str
    ) -> bool:
        """云端设置空调风速（off -> 关机；1–6 档；auto -> '11'）。"""
        if fan_mode == "off":
            return await self.async_set_ac_state(device_id, room_id, False)
        wind = "11" if fan_mode == "auto" else str(fan_mode)
        return await self.async_send_command(
            "/app-apis/device/v1/airConditioning/aircond_fanLevel_command",
            self._base_cmd(device_id, room_id, "wind_speed", wind),
        )

    async def async_set_fan_state(
        self, device_id: str | int, room_id: str | int, on: bool
    ) -> bool:
        """云端开关新风（注意路径为小写 newWind）。"""
        return await self.async_send_command(
            "/app-apis/device/v1/newWind/state_command",
            self._base_cmd(device_id, room_id, "state", "1" if on else "0"),
        )

    async def async_set_fan_speed(
        self, device_id: str | int, room_id: str | int, level: int | str
    ) -> bool:
        """云端设置新风风速（注意路径为 NewWind；auto -> '11'，1–6 档）。"""
        if str(level) == "0":
            return await self.async_set_fan_state(device_id, room_id, False)
        wind = "11" if str(level) == "auto" else str(level)
        return await self.async_send_command(
            "/app-apis/device/v1/NewWind/fanLevel_command",
            self._base_cmd(device_id, room_id, "wind_speed", wind),
        )

    async def async_set_humidity(
        self, device_id: str | int, room_id: str | int, humi_x10: int
    ) -> bool:
        """云端设置新风目标湿度（整数 ×10，如 500 = 50%）。"""
        return await self.async_send_command(
            "/app-apis/device/v1/NewWind/setHumi_command",
            self._base_cmd(device_id, room_id, "set_humidity", int(humi_x10)),
        )


def _normalize_device(raw: dict[str, Any]) -> dict[str, Any]:
    """把云端设备记录压平成便于实体读取的结构。"""
    attrs: dict[str, Any] = {}
    describes: dict[str, str] = {}
    for node in raw.get("list") or []:
        if not isinstance(node, dict):
            continue
        for attr in node.get("productTypeNodeAttrInfoList") or []:
            if not isinstance(attr, dict):
                continue
            name = attr.get("node_attr_name")
            if not name:
                continue
            value = attr.get("value")
            # 云端把空值表示成 "" 或字符串 "None"
            if value in ("", "None"):
                value = None
            attrs[name] = value
            describes[name] = str(attr.get("describe") or "")
    return {
        "device_id": str(raw.get("device_id") or ""),
        "device_number": str(raw.get("device_number") or ""),
        "name": raw.get("device_name") or raw.get("product_model_name") or "栖息地设备",
        "model": raw.get("product_model_code") or "",
        "model_name": raw.get("product_model_name") or "",
        "room": raw.get("room_name") or "",
        "room_id": raw.get("roomId"),
        "gateway_number": str(raw.get("gateway_number") or ""),
        "type_code": raw.get("product_type_code") or "",
        "sub_type_code": raw.get("product_sub_type_code") or "",
        "product_type_name": raw.get("product_type_name") or "",
        "product_sub_type_name": raw.get("product_sub_type_name") or "",
        "online": str(raw.get("online")) == "1",
        "attrs": attrs,
        "describes": describes,
    }


class HabitatCloudCoordinator(DataUpdateCoordinator[list[dict[str, Any]]]):
    """轮询云端全屋设备（一次请求同时支撑水处理器、元数据同步与双链路云端回退）。"""

    def __init__(
        self,
        hass: HomeAssistant,
        api: HabitatCloudAPI,
        update_interval: int,
        config_entry=None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="habitat_cloud",
            update_method=self._async_update_data,
            update_interval=timedelta(seconds=update_interval),
            config_entry=config_entry,
        )
        self.api = api
        # 空列表 = 一次拉全屋，开销几乎与只拉 WT 相同，却能拿到房间/名称/在线状态/控制 ID
        self.product_types: list[str] = []
        self.metadata: dict[str, Any] = {}
        self.devices_by_uid: dict[str, list[dict[str, Any]]] = {}

    async def _async_update_data(self) -> list[dict[str, Any]]:
        try:
            raw_devices = await self.api.async_search_devices(self.product_types)
        except HabitatCloudAuthError as err:
            # 让 HA 启动重新认证流程（token 没有刷新接口，只能重新短信登录）
            raise ConfigEntryAuthFailed(str(err)) from err
        except HabitatCloudError as err:
            raise UpdateFailed(str(err)) from err

        devices = [_normalize_device(d) for d in raw_devices]
        self.metadata = build_cloud_metadata(raw_devices, home_id=self.api.home_id or "")
        by_uid: dict[str, list[dict[str, Any]]] = {}
        for dev in devices:
            uid = dev.get("device_number") or ""
            if uid:
                by_uid.setdefault(uid, []).append(dev)
        self.devices_by_uid = by_uid
        _LOGGER.debug("云端返回 %s 条设备记录（%s 台物理设备）", len(devices), len(by_uid))
        return devices
