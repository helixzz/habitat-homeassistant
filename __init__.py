"""The 栖息地智能家庭 integration."""

import asyncio
import logging
import time
from datetime import timedelta

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PORT
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    BIND_RELAY_LIST_ATTR,
    BIND_RELAY_LIST_NONE,
    CONF_CLOUD_ENABLED,
    CONF_CLOUD_FALLBACK,
    CONF_CLOUD_HOME_ID,
    CONF_CLOUD_METADATA,
    CONF_CLOUD_POLL_INTERVAL,
    CONF_CLOUD_SYNC_LABELS,
    CONF_CLOUD_SYNC_METADATA,
    CONF_CLOUD_TOKEN,
    CONF_CURTAIN_DIR_OVERRIDES,
    CONF_CURTAIN_DIR_WATCHDOG,
    CONF_DECOUPLE_PANEL_BUTTONS,
    CONF_DEFAULT_LIGHT_TRANSITION,
    CONF_POLL_INTERVAL,
    CURTAIN_DIR_ATTR,
    DECOUPLE_DELAY,
    DEFAULT_CLOUD_POLL_INTERVAL,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_PORT,
    DOMAIN,
    PLATFORMS,
    SERVICE_DIAGNOSE_PANEL_BINDINGS,
    SERVICE_REAPPLY_CURTAIN_DIR,
    SERVICE_REAPPLY_PANEL_DECOUPLE,
    SERVICE_SYNC_CLOUD_METADATA,
    SWITCH_MODELS,
)
from .api import HabitatAPI
from .cloud import HabitatCloudAPI, HabitatCloudCoordinator
from .control import HabitatControlRouter
from .helpers import DebouncedRefresher, GatewayRateLimiter
from .metadata import async_apply_cloud_metadata

_LOGGER = logging.getLogger(__name__)

# 网关重启后重新下发方向前的等待时间：等 Zigbee 网络与设备恢复
REAPPLY_DELAY = 45.0

# 发现新设备后自动重载的冷却时间，避免设备闪进闪出时反复重载
NEW_DEVICE_RELOAD_COOLDOWN = 300.0

SERVICE_REAPPLY_SCHEMA = vol.Schema(
    {
        vol.Optional("device_uid"): cv.string,
    }
)

SERVICE_SYNC_METADATA_SCHEMA = vol.Schema(
    {
        vol.Optional("overwrite_area", default=False): cv.boolean,
        vol.Optional("overwrite_name", default=False): cv.boolean,
        vol.Optional("apply_labels", default=True): cv.boolean,
        vol.Optional("dry_run", default=False): cv.boolean,
        vol.Optional("refresh_from_cloud", default=True): cv.boolean,
    }
)


# 只有这些配置项变化时才自动重载集成；内部缓存写入（cloud_metadata / curtain_dir_overrides）
# 绝不触发重载循环。
_RELOAD_OPTION_KEYS = (
    "inverted_cover_uids",
    "additional_gateways",
    CONF_POLL_INTERVAL,
    CONF_CURTAIN_DIR_WATCHDOG,
    CONF_DECOUPLE_PANEL_BUTTONS,
    CONF_DEFAULT_LIGHT_TRANSITION,
    CONF_CLOUD_ENABLED,
    CONF_CLOUD_TOKEN,
    CONF_CLOUD_HOME_ID,
    CONF_CLOUD_POLL_INTERVAL,
    CONF_CLOUD_SYNC_METADATA,
    CONF_CLOUD_SYNC_LABELS,
    CONF_CLOUD_FALLBACK,
)


def _reload_fingerprint(entry: ConfigEntry) -> tuple:
    """计算需要触发重载的配置指纹（含 entry.data 和 reload 相关 options）。"""
    opts = entry.options or {}
    return (
        dict(entry.data or {}),
        {k: opts.get(k) for k in _RELOAD_OPTION_KEYS},
    )


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """在 HA 将新 options/data 完整落盘后触发重载，避免 OptionsFlow 内提前重载竞态。"""
    entry_data = (hass.data.get(DOMAIN) or {}).get(entry.entry_id) or {}
    prev = entry_data.get("_reload_fingerprint")
    curr = _reload_fingerprint(entry)
    if prev is not None and prev == curr:
        return
    await hass.config_entries.async_reload(entry.entry_id)


def _build_apis_by_uid(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, HabitatAPI]:
    """主网关来自 entry.data，子网关来自 entry.options.additional_gateways。复用 HA 共享连接池降低延迟。"""
    config = entry.data
    primary_uid = config.get("uid", "")
    session = async_get_clientsession(hass)
    apis: dict[str, HabitatAPI] = {}
    primary_api = HabitatAPI(
        host=config.get("host", ""),
        access_id=config.get("access_id", "FBee.key"),
        key=config.get("key"),
        uid=primary_uid,
        pwd=config.get("pwd"),
        port=config.get(CONF_PORT, DEFAULT_PORT),
        session=session,
    )
    apis[primary_uid] = primary_api
    for g in (getattr(entry, "options", None) or {}).get("additional_gateways") or []:
        uid = g.get("uid")
        if not uid or not g.get("host") or g.get("key") is None or g.get("pwd") is None:
            continue
        apis[uid] = HabitatAPI(
            host=g["host"],
            access_id="FBee.key",
            key=g["key"],
            uid=uid,
            pwd=g["pwd"],
            port=g.get("port", DEFAULT_PORT),
            session=session,
        )
    return apis


def _resolve_api(
    device_uid: str,
    apis_by_uid: dict,
    primary_uid: str,
    default_api: HabitatAPI,
    devices: list | None,
) -> HabitatAPI:
    """按设备当前所属网关解析 API。"""
    for device in devices or []:
        if device.get("deviceUid") == device_uid:
            child_uid = device.get("childGatewayId") or primary_uid
            return (
                apis_by_uid.get(child_uid)
                or apis_by_uid.get(primary_uid)
                or default_api
            )
    return apis_by_uid.get(primary_uid) or default_api


async def _reapply_curtain_directions(
    hass: HomeAssistant,
    entry: ConfigEntry,
    device_uid: str | None = None,
    delay: float = 0.0,
) -> int:
    """把 options 里记录的方向重新下发给电机。

    网关本身不保存 curtainDir（只转发），所以网关重启或云端同步后可能被重置；
    这里以 HA 的 config entry options 作为「真值源」补齐。
    """
    overrides: dict = (entry.options or {}).get(CONF_CURTAIN_DIR_OVERRIDES) or {}
    if device_uid:
        overrides = (
            {device_uid: overrides[device_uid]}
            if device_uid in overrides
            else {}
        )
    if not overrides:
        return 0

    if delay:
        await asyncio.sleep(delay)

    data = hass.data.get(DOMAIN, {}).get(entry.entry_id) or {}
    coordinator: DataUpdateCoordinator | None = data.get("coordinator")
    apis_by_uid: dict = data.get("apis_by_uid") or {}
    primary_uid: str = data.get("primary_uid", "")
    default_api: HabitatAPI | None = data.get("api")
    if default_api is None:
        return 0
    devices = (coordinator.data if coordinator else None) or []

    inverted_uids = set((entry.options or {}).get("inverted_cover_uids") or [])
    written = 0
    for uid, value in overrides.items():
        if uid in inverted_uids:
            _LOGGER.warning(
                "窗帘 %s 同时开启了硬件方向看护（curtainDir=%s）与软件反向（inverted_cover_uids），"
                "两者可能互相抵消，建议只保留其中一种",
                uid,
                value,
            )
        api = _resolve_api(uid, apis_by_uid, primary_uid, default_api, devices)
        try:
            ok = await api.set_device_attribute(uid, CURTAIN_DIR_ATTR, int(value))
        except Exception:  # noqa: BLE001 - 网络异常不应影响看护流程
            _LOGGER.exception("重新下发窗帘方向失败: %s", uid)
            continue
        if ok:
            written += 1
        else:
            _LOGGER.warning("重新下发窗帘方向被网关拒绝: %s -> %s", uid, value)
    if written:
        _LOGGER.info("已重新下发 %s 个窗帘的方向", written)
    return written


def _index_groups_by_owner(groups) -> dict[str, list]:
    """把分组按「归属设备」索引：deviceUid -> 该设备名下的分组列表。"""
    idx: dict[str, list] = {}
    for group in groups or []:
        owner = ((group.get("belongToDevSection") or {}).get("deviceUid")) or ""
        if owner:
            idx.setdefault(owner, []).append(group)
    return idx


def _group_member_uids(group) -> list[str]:
    return [
        (m.get("deviceUid") if isinstance(m, dict) else m)
        for m in (group.get("members") or [])
    ]


async def _collect_groups_by_gateway(
    apis_by_uid: dict, primary_uid: str, default_api: HabitatAPI | None
) -> dict[str, list]:
    """读取**每台网关各自**的分组列表。

    分组是保存在各台网关自己的数据库里的 —— 只在主网关上查会漏掉子网关的分组，
    这正是「面板的组建在另一台网关上」这个坑难以发现的原因之一。
    """
    out: dict[str, list] = {}
    apis = dict(apis_by_uid or {})
    if primary_uid and primary_uid not in apis and default_api is not None:
        apis[primary_uid] = default_api
    for uid, api in apis.items():
        try:
            out[uid] = await api.get_groups() or []
        except Exception:  # noqa: BLE001 - 单台网关读不到不应影响整体
            _LOGGER.warning("读取网关 %s 的分组失败", uid)
            out[uid] = []
    return out


async def _diagnose_panel_bindings(
    hass: HomeAssistant, entry: ConfigEntry, delay: float = 0.0
) -> int:
    """检查面板的「按键分组」是否建在它自己所属的网关上，返回有问题的面板数。

    背景（本项目实测确认的根因）：**云端只把配置下发到它记录的网关**。
    如果设备实际配在另一台网关上（重新配网、装机时配到另一台等），云端下发的
    按键绑定配置就永远到不了设备 —— 表现为 App 里保存配置转圈约 10 秒后失败、
    面板按键一直停留在出厂行为（直接吸合自己的继电器）。

    本地可检测的症状：**面板所属的网关上找不到它的按键分组，而另一台网关上却有。**

    本函数只做诊断与告警，不修改任何东西，因此无论「面板按键解绑」选项是否开启
    都会执行 —— 这类问题越早暴露越好。
    """
    if delay:
        await asyncio.sleep(delay)

    data = hass.data.get(DOMAIN, {}).get(entry.entry_id) or {}
    coordinator: DataUpdateCoordinator | None = data.get("coordinator")
    apis_by_uid: dict = data.get("apis_by_uid") or {}
    primary_uid: str = data.get("primary_uid", "")
    default_api: HabitatAPI | None = data.get("api")
    if default_api is None or coordinator is None:
        return 0

    groups_by_gw = await _collect_groups_by_gateway(
        apis_by_uid, primary_uid, default_api
    )
    idx_by_gw = {gw: _index_groups_by_owner(gs) for gw, gs in groups_by_gw.items()}

    devices = coordinator.data or []
    seen: set[str] = set()
    problems = 0
    for device in devices:
        uid = device.get("deviceUid") or ""
        if not uid or uid in seen:
            continue
        seen.add(uid)
        if device.get("model") not in SWITCH_MODELS:
            continue
        if BIND_RELAY_LIST_ATTR not in {a.get("name") for a in device.get("dev_attrs") or []}:
            continue
        gw = device.get("childGatewayId") or primary_uid
        if (idx_by_gw.get(gw) or {}).get(uid):
            continue  # 自己的网关上就有分组 → 正常
        elsewhere = [
            other
            for other, idx in idx_by_gw.items()
            if other != gw and idx.get(uid)
        ]
        if elsewhere:
            problems += 1
            _LOGGER.warning(
                "面板 %s 的按键分组建在网关 %s 上，但它实际属于网关 %s —— "
                "云端只把配置下发到它记录的网关，因此该面板的按键绑定会保存失败、"
                "按键会停留在出厂行为。请把该设备重新配网到云端记录的那台网关"
                "（诊断与修复步骤见 GATEWAY.md 第 4 节）",
                uid,
                elsewhere,
                gw,
            )
    if problems:
        _LOGGER.warning(
            "共检测到 %s 台面板的按键分组不在其所属网关上（云端/实际网关不一致）",
            problems,
        )
    return problems


async def _reapply_panel_decouple(
    hass: HomeAssistant,
    entry: ConfigEntry,
    device_uid: str | None = None,
    delay: float = 0.0,
) -> int:
    """解除面板按键的本地继电器绑定，让按键改为发 Zigbee 组播控制智能灯。

    （默认关闭；启用前请阅读下面的安全前提。）

    **机制（已实测确认）**：一个面板按键能做三件事 ——
      ① `bindRelayList` 里列出该继电器时，**直接吸合自己的继电器**（会切断负载供电）
      ② 向 `ownGroupList` 里的 Zigbee 组发组播（控制智能灯）
      ③ 把按键事件上报给网关
    出厂默认是 ①。写 `bindRelayList = "[]"` 后按键不再驱动继电器（②生效）。

    ⚠️ **安全前提（本项目踩过的坑）**：写 `[]` 之前，**组必须是有效的** ——
    即该组必须存在于**面板自己所属的那台网关**上、成员已注册。
    如果组是坏的（例如建在另一台网关上），写 `[]` 之后按键会**完全失去输出**，
    变成哑键（既不切继电器、也不发组播），只能重新配网或恢复出厂才能恢复。

    因此本函数现在**只在确认面板所属网关上存在它的按键分组时才下发**；
    否则跳过并告警（见 `_diagnose_panel_bindings`）。

    另外：如果分组里包含面板自己，说明负载就是它自己的继电器输出（普通灯），
    切继电器是唯一能开关那盏灯的方式 → 必须保留，跳过。

    下发时值必须传**字符串** "[]"：传 Python 列表虽然也能下发，但网关拼 HTTP 响应
    时会崩（500），反复触发会把它的 HTTP 服务压死；字符串形式返回 200、同样下发
    zgb_val:0，且不受「值没变就跳过」限制。
    """
    if delay:
        await asyncio.sleep(delay)

    data = hass.data.get(DOMAIN, {}).get(entry.entry_id) or {}
    coordinator: DataUpdateCoordinator | None = data.get("coordinator")
    apis_by_uid: dict = data.get("apis_by_uid") or {}
    primary_uid: str = data.get("primary_uid", "")
    default_api: HabitatAPI | None = data.get("api")
    if default_api is None:
        return 0

    groups_by_gw = await _collect_groups_by_gateway(
        apis_by_uid, primary_uid, default_api
    )
    idx_by_gw = {gw: _index_groups_by_owner(gs) for gw, gs in groups_by_gw.items()}

    devices = (coordinator.data if coordinator else None) or []
    written = 0
    seen: set[str] = set()
    for device in devices:
        uid = device.get("deviceUid") or ""
        if not uid or uid in seen:  # 主网关的列表里已包含子网设备，去重
            continue
        seen.add(uid)
        if device_uid and uid != device_uid:
            continue
        if device.get("model") not in SWITCH_MODELS:
            continue
        if BIND_RELAY_LIST_ATTR not in {a.get("name") for a in device.get("dev_attrs") or []}:
            continue  # 该型号没有继电器绑定字段

        gw = device.get("childGatewayId") or primary_uid
        own_groups = (idx_by_gw.get(gw) or {}).get(uid) or []
        if not own_groups:
            # 没有有效分组 → 绝不能写 []，否则按键会变成哑键
            _LOGGER.debug(
                "面板 %s 在所属网关 %s 上没有按键分组，跳过解绑（避免产生哑键）", uid, gw
            )
            continue
        if any(uid in _group_member_uids(g) for g in own_groups):
            _LOGGER.debug(
                "面板 %s 的按键负载是自身继电器（普通灯），保留继电器绑定", uid
            )
            continue

        api = _resolve_api(uid, apis_by_uid, primary_uid, default_api, devices)
        try:
            code = await api.set_device_attribute_raw(
                uid, BIND_RELAY_LIST_ATTR, BIND_RELAY_LIST_NONE
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("解绑面板 %s 的按键继电器绑定失败", uid)
            continue
        if code == 200:
            written += 1
            _LOGGER.info(
                "已解除面板 %s 的按键继电器绑定（按键改为只发 Zigbee 组播控制智能灯）", uid
            )
        else:
            _LOGGER.warning("解绑面板 %s 失败，网关返回 %s", uid, code)
        await asyncio.sleep(0.5)  # 稍微错开，别把网关的 HTTP 服务打满
    return written


async def _async_setup_cloud(
    hass: HomeAssistant, entry: ConfigEntry
) -> HabitatCloudCoordinator | None:
    """搭建云端设备轮询（网关看不到的设备，如四合一水处理器）。

    刻意与网关协调器**隔离**：云端挂了不能让整个集成（灯、窗帘、开关）跟着不可用，
    所以首次同步失败只记警告并照常返回协调器，让周期性轮询自己去重试。
    """
    options = entry.options or {}
    if not options.get(CONF_CLOUD_ENABLED):
        return None
    token = options.get(CONF_CLOUD_TOKEN)
    home_id = options.get(CONF_CLOUD_HOME_ID)
    if not token or not home_id:
        _LOGGER.warning(
            "云端账号已启用但尚未登录：请在集成选项中用短信验证码登录后，"
            "云端设备（如四合一水处理器）才会出现"
        )
        return None

    try:
        interval = int(
            options.get(CONF_CLOUD_POLL_INTERVAL, DEFAULT_CLOUD_POLL_INTERVAL)
            or DEFAULT_CLOUD_POLL_INTERVAL
        )
    except (TypeError, ValueError):
        interval = DEFAULT_CLOUD_POLL_INTERVAL
    if interval < 10:
        interval = DEFAULT_CLOUD_POLL_INTERVAL

    api = HabitatCloudAPI(
        async_get_clientsession(hass), token=token, home_id=home_id
    )
    coordinator = HabitatCloudCoordinator(
        hass, api, interval, config_entry=entry
    )
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception as err:  # noqa: BLE001 - 云端异常不能拖垮整个集成
        _LOGGER.warning(
            "云端首次同步失败（%s: %s），网关设备不受影响，稍后自动重试",
            type(err).__name__,
            err,
        )
    return coordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up 栖息地 from a config entry."""
    config = entry.data
    apis_by_uid = _build_apis_by_uid(hass, entry)
    primary_uid = config.get("uid", "")
    api = apis_by_uid.get(primary_uid)

    # 记录上一次拉取是否失败：由失败转为成功 = 网关重启/重连过
    gateway_was_down = False

    async def _async_fetch_devices() -> list:
        """从主网关拉取设备列表（主网关可返回主+子网下设备）。"""
        nonlocal gateway_was_down
        try:
            devices = await api.get_devices()
        except Exception:
            gateway_was_down = True
            raise
        if not devices:
            gateway_was_down = True
            raise UpdateFailed("Gateway returned no devices")
        if gateway_was_down:
            gateway_was_down = False
            if (entry.options or {}).get(CONF_CURTAIN_DIR_WATCHDOG, False):
                _LOGGER.info("网关重新上线，稍后重新下发窗帘方向")
                hass.async_create_task(
                    _reapply_curtain_directions(hass, entry, delay=REAPPLY_DELAY)
                )
            if (entry.options or {}).get(CONF_DECOUPLE_PANEL_BUTTONS, False):
                _LOGGER.info("网关重新上线，稍后重新解绑面板的按键继电器绑定")
                hass.async_create_task(
                    _reapply_panel_decouple(hass, entry, delay=DECOUPLE_DELAY)
                )
            hass.async_create_task(
                _diagnose_panel_bindings(hass, entry, delay=DECOUPLE_DELAY)
            )
        return devices

    # 轮询间隔可配置：网关没有推送接口，非 HA 发起的变更（物理开关/面板/栖息地 App）
    # 只能等下一次轮询才会反映到 HA，所以间隔直接决定「看起来有多及时」。
    try:
        poll_interval = int(
            (entry.options or {}).get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
            or DEFAULT_POLL_INTERVAL
        )
    except (TypeError, ValueError):
        poll_interval = DEFAULT_POLL_INTERVAL
    if poll_interval < 1:
        poll_interval = DEFAULT_POLL_INTERVAL

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=DOMAIN,
        update_method=_async_fetch_devices,
        update_interval=timedelta(seconds=poll_interval),
    )
    await coordinator.async_config_entry_first_refresh()

    _LOGGER.info("Found %s devices on gateway", len(coordinator.data))

    dev_reg = dr.async_get(hass)
    gateway_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="栖息地",
        model="Zigbee 网关",
    )

    hass.data.setdefault(DOMAIN, {})

    # 云端设备（网关看不到的水处理器，以及全屋元数据与双链路云端回退）
    cloud_coordinator = await _async_setup_cloud(hass, entry)

    # 合并元数据：优先用云端最新拉取的结果，没有时回退到上次缓存在 options 里的元数据
    # （这样即使用户后来退出云端登录以避免与手机 App 互踢，已导入的房间和设备名也继续保留）
    options = entry.options or {}
    cached_metadata = options.get(CONF_CLOUD_METADATA) or {}
    cloud_metadata = (
        cloud_coordinator.metadata
        if cloud_coordinator is not None and cloud_coordinator.metadata
        else cached_metadata
    )
    if (
        cloud_coordinator is not None
        and cloud_coordinator.metadata
        and cloud_coordinator.metadata.get("devices") != (cached_metadata.get("devices") if isinstance(cached_metadata, dict) else None)
    ):
        updated_options = dict(options)
        updated_options[CONF_CLOUD_METADATA] = cloud_coordinator.metadata
        hass.config_entries.async_update_entry(entry, options=updated_options)

    # 纯本地模式下也尽量识别「只控智能灯（组成员不含自己）」的面板，避免把常火继电器开关暴露出来
    panels_smart_only: set[str] = set()
    try:
        groups_by_gw = await _collect_groups_by_gateway(apis_by_uid, primary_uid, api)
        idx_by_gw = {gw: _index_groups_by_owner(gs) for gw, gs in groups_by_gw.items()}
        for device in coordinator.data or []:
            uid = device.get("deviceUid") or ""
            if not uid or device.get("model") not in SWITCH_MODELS:
                continue
            gw = device.get("childGatewayId") or primary_uid
            own_groups = (idx_by_gw.get(gw) or {}).get(uid) or []
            if own_groups and not any(uid in _group_member_uids(g) for g in own_groups):
                panels_smart_only.add(uid)
    except Exception:  # noqa: BLE001 - 分组读取失败不应阻塞启动
        _LOGGER.debug("启动阶段读取分组以识别智能灯面板失败，跳过")

    # 双控制链路路由器（本地优先，失败自动快速回退云端）
    control_router = HabitatControlRouter(
        apis_by_uid=apis_by_uid,
        primary_uid=primary_uid,
        default_api=api,
        local_coordinator=coordinator,
        cloud_api=cloud_coordinator.api if cloud_coordinator is not None else None,
        cloud_coordinator=cloud_coordinator,
        cached_metadata=cloud_metadata,
        fallback_enabled=bool(options.get(CONF_CLOUD_FALLBACK, True))
        and bool(options.get(CONF_CLOUD_ENABLED, False)),
    )

    debounced_refresher = DebouncedRefresher(hass, coordinator, default_delay=2.5)
    light_rate_limiter = GatewayRateLimiter()

    hass.data[DOMAIN][entry.entry_id] = {
        "api": api,
        "apis_by_uid": apis_by_uid,
        "primary_uid": primary_uid,
        "coordinator": coordinator,
        "debounced_refresher": debounced_refresher,
        "light_rate_limiter": light_rate_limiter,
        "gateway_device_id": gateway_device.id,
        "gateway_identifier": entry.entry_id,
        "cloud_coordinator": cloud_coordinator,
        "cloud_metadata": cloud_metadata,
        "panels_smart_only": panels_smart_only,
        "control_router": control_router,
        "_reload_fingerprint": _reload_fingerprint(entry),
    }

    # 用 HA 标准的 update_listener 在 options/data 落盘后再触发重载，彻底消除竞态
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    if cloud_coordinator is not None:
        # 与网关协调器同样的坑：没有监听者就不会继续轮询
        @callback
        def _async_on_cloud_update() -> None:
            if cloud_coordinator.metadata:
                hass.data[DOMAIN][entry.entry_id]["cloud_metadata"] = cloud_coordinator.metadata
                control_router.update_cached_metadata(cloud_coordinator.metadata)

        entry.async_on_unload(
            cloud_coordinator.async_add_listener(_async_on_cloud_update)
        )
        if cloud_coordinator.data:
            _LOGGER.info(
                "云端同步 %s 条记录（%s 台物理设备）",
                len(cloud_coordinator.data),
                len(cloud_coordinator.devices_by_uid),
            )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # 平台加载后，若已有云端元数据且未关闭自动同步，则执行一次「只补空白、绝不覆盖手动设置」的同步
    if cloud_metadata and options.get(CONF_CLOUD_SYNC_METADATA, True):
        hass.async_create_task(
            async_apply_cloud_metadata(
                hass,
                entry,
                cloud_metadata,
                overwrite_area=False,
                overwrite_name=False,
                apply_labels=bool(options.get(CONF_CLOUD_SYNC_LABELS, True)),
                dry_run=False,
            )
        )

    # ⚠️ 必须保留一个监听者，否则协调器只刷新一次就永久停摆。
    # DataUpdateCoordinator._async_refresh() 的 finally 分支是：
    #     if not auth_failed and self._listeners and not self.hass.is_stopping:
    #         self._schedule_refresh()
    # 也就是说「没有监听者 => 不再安排下一次刷新」。本集成的实体是普通实体
    # （自己在 async_update 里读 coordinator.data），从不调用 async_add_listener，
    # 所以 _listeners 一直为空 —— 结果是集成加载后除了首次拉取之外再也不会轮询，
    # 所有传感器/开关/灯的状态会永久停在加载那一刻。
    #
    # 下面这个监听者一举两得：既把周期性轮询打开，又负责发现「后入网」的新设备。
    known_device_uids = {d.get("deviceUid") for d in (coordinator.data or [])}
    last_reload = 0.0

    @callback
    def _async_check_new_devices() -> None:
        """设备可能在集成启动之后才入网（Zigbee 配网、固件重置后重新入网等）。

        各平台只在 setup 时按 coordinator.data 创建实体，所以这些新设备会一直没有
        实体（HA 里只留一个 restored 空壳），必须手动重载集成才会出现。
        这里监听协调器更新，一旦发现新设备就自动重载一次。
        """
        nonlocal known_device_uids, last_reload
        current = {d.get("deviceUid") for d in (coordinator.data or [])}
        new_uids = current - known_device_uids
        if new_uids:
            known_device_uids = current
            now = time.monotonic()
            if now - last_reload < NEW_DEVICE_RELOAD_COOLDOWN:
                return  # 冷却中：设备在闪进闪出，避免反复重载
            last_reload = now
            _LOGGER.info("发现新入网设备 %s，重载集成以创建实体", sorted(new_uids))
            hass.config_entries.async_schedule_reload(entry.entry_id)
        else:
            known_device_uids = current

    entry.async_on_unload(coordinator.async_add_listener(_async_check_new_devices))

    bg_tasks: list[asyncio.Task] = []

    # 启动时补发硬件窗帘方向（仅当用户显式开启「窗帘方向看护」时执行，默认关闭，
    # 避免误覆盖电机方向或与软件「反向」勾选冲突）
    if (entry.options or {}).get(CONF_CURTAIN_DIR_WATCHDOG, False):
        bg_tasks.append(
            hass.async_create_task(
                _reapply_curtain_directions(hass, entry, delay=REAPPLY_DELAY)
            )
        )

    # 同理：面板固件更新/重置会清掉本地的继电器绑定，启动时补一次
    # （仅在「面板按键解绑」选项开启时执行，而且只在确认分组有效时才下发）
    if (entry.options or {}).get(CONF_DECOUPLE_PANEL_BUTTONS, False):
        bg_tasks.append(
            hass.async_create_task(
                _reapply_panel_decouple(hass, entry, delay=DECOUPLE_DELAY)
            )
        )

    # 诊断：面板的按键分组是否建在它自己所属的网关上。
    # 「云端记录的网关 ≠ 设备实际网关」会让配置静默失败（App 保存转圈后报错、
    # 面板停留在出厂行为）。只告警、不修改，因此与上面的选项无关，始终执行。
    bg_tasks.append(
        hass.async_create_task(
            _diagnose_panel_bindings(hass, entry, delay=DECOUPLE_DELAY)
        )
    )
    hass.data[DOMAIN][entry.entry_id]["_bg_tasks"] = bg_tasks

    async def _async_reapply_service(call: ServiceCall) -> None:
        """手动重新下发窗帘方向。"""
        target = call.data.get("device_uid")
        for config_entry in hass.config_entries.async_entries(DOMAIN):
            await _reapply_curtain_directions(hass, config_entry, device_uid=target)

    if not hass.services.has_service(DOMAIN, SERVICE_REAPPLY_CURTAIN_DIR):
        hass.services.async_register(
            DOMAIN,
            SERVICE_REAPPLY_CURTAIN_DIR,
            _async_reapply_service,
            schema=SERVICE_REAPPLY_SCHEMA,
        )

    async def _async_decouple_service(call: ServiceCall) -> None:
        """手动重新解绑面板的按键继电器绑定。"""
        target = call.data.get("device_uid")
        for config_entry in hass.config_entries.async_entries(DOMAIN):
            await _reapply_panel_decouple(hass, config_entry, device_uid=target)

    if not hass.services.has_service(DOMAIN, SERVICE_REAPPLY_PANEL_DECOUPLE):
        hass.services.async_register(
            DOMAIN,
            SERVICE_REAPPLY_PANEL_DECOUPLE,
            _async_decouple_service,
            schema=SERVICE_REAPPLY_SCHEMA,
        )

    async def _async_diagnose_service(call: ServiceCall) -> None:
        """手动诊断面板的按键分组网关归属（不改动任何配置）。"""
        total = 0
        for config_entry in hass.config_entries.async_entries(DOMAIN):
            total += await _diagnose_panel_bindings(hass, config_entry)
        if not total:
            _LOGGER.info("面板按键分组诊断完成：未发现问题")

    if not hass.services.has_service(DOMAIN, SERVICE_DIAGNOSE_PANEL_BINDINGS):
        hass.services.async_register(
            DOMAIN,
            SERVICE_DIAGNOSE_PANEL_BINDINGS,
            _async_diagnose_service,
        )

    async def _async_sync_metadata_service(call: ServiceCall) -> None:
        """手动用云端数据同步设备房间、名称与标签（默认只补空白，绝不覆盖手动设置；支持 dry_run）。"""
        overwrite_area = bool(call.data.get("overwrite_area", False))
        overwrite_name = bool(call.data.get("overwrite_name", False))
        apply_labels = bool(call.data.get("apply_labels", True))
        dry_run = bool(call.data.get("dry_run", False))
        refresh_from_cloud = bool(call.data.get("refresh_from_cloud", True))

        for config_entry in hass.config_entries.async_entries(DOMAIN):
            entry_data = (hass.data.get(DOMAIN) or {}).get(config_entry.entry_id) or {}
            cc = entry_data.get("cloud_coordinator")
            meta = entry_data.get("cloud_metadata") or (config_entry.options or {}).get(CONF_CLOUD_METADATA) or {}
            if refresh_from_cloud and cc is not None:
                try:
                    await cc.async_refresh()
                    if cc.metadata:
                        meta = cc.metadata
                        entry_data["cloud_metadata"] = meta
                        router = entry_data.get("control_router")
                        if router is not None:
                            router.update_cached_metadata(meta)
                        if not dry_run:
                            opts = dict(config_entry.options or {})
                            opts[CONF_CLOUD_METADATA] = meta
                            hass.config_entries.async_update_entry(config_entry, options=opts)
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("同步前刷新云端失败，将改用本地缓存元数据：%s", err)
            if not meta or not meta.get("devices"):
                _LOGGER.warning("条目 %s 尚无云端元数据，请先在集成选项中登录一次云端账号", config_entry.title)
                continue
            await async_apply_cloud_metadata(
                hass,
                config_entry,
                meta,
                overwrite_area=overwrite_area,
                overwrite_name=overwrite_name,
                apply_labels=apply_labels,
                dry_run=dry_run,
            )

    if not hass.services.has_service(DOMAIN, SERVICE_SYNC_CLOUD_METADATA):
        hass.services.async_register(
            DOMAIN,
            SERVICE_SYNC_CLOUD_METADATA,
            _async_sync_metadata_service,
            schema=SERVICE_SYNC_METADATA_SCHEMA,
        )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        # 用 pop(..., None)：正常卸载时 entry.async_on_unload 已经跑过，
        # 这里只是兜底，不应该因为键缺失而抛 KeyError 让卸载失败。
        data = (hass.data.get(DOMAIN) or {}).pop(entry.entry_id, None) or {}
        for task in data.get("_bg_tasks") or []:
            if not task.done():
                task.cancel()
        refresher = data.get("debounced_refresher")
        if refresher is not None:
            refresher.cancel()
        coordinator = data.get("coordinator")
        if coordinator is not None:
            await coordinator.async_shutdown()
        cloud_coordinator = data.get("cloud_coordinator")
        if cloud_coordinator is not None:
            await cloud_coordinator.async_shutdown()
        # 若这是最后一个栖息地条目，注销全局服务避免残留
        if not (hass.data.get(DOMAIN) or {}):
            for svc in (
                SERVICE_REAPPLY_CURTAIN_DIR,
                SERVICE_REAPPLY_PANEL_DECOUPLE,
                SERVICE_DIAGNOSE_PANEL_BINDINGS,
                SERVICE_SYNC_CLOUD_METADATA,
            ):
                if hass.services.has_service(DOMAIN, svc):
                    hass.services.async_remove(DOMAIN, svc)
    return unload_ok
