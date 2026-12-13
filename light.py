"""Light platform for 栖息地智能家庭."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any

import aiohttp
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_TRANSITION,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import HabitatAPI
from .const import (
    CONF_DEFAULT_LIGHT_TRANSITION,
    DOMAIN,
    FADE_MAX_STEPS,
    FADE_MIN_LEVEL,
    FADE_PER_LIGHT_MAX_HZ,
    FADE_STEP_MIN_RAW,
    LIGHT_MODELS,
    LIGHT_TRANSITION_NATIVE,
    LOOP_DIR_DOWN,
    LOOP_DIR_UP,
    LOOP_RATE_PER_SEC,
    LOOP_START_ATTR,
    LOOP_START_LATENCY,
    LOOP_STOP_ATTR,
)
from .control import HabitatControlRouter
from .helpers import DebouncedRefresher, GatewayRateLimiter, HabitatAvailabilityMixin
from .metadata import resolve_device_area, resolve_device_name

_LOGGER = logging.getLogger(__name__)

# 控制后防回弹保护窗口（秒）：网关数据库回写常滞后于物理动作，窗口内不接受与期望相反的旧值
OPTIMISTIC_GUARD_SECONDS = 10.0

_LOOP_START_TIMEOUT = aiohttp.ClientTimeout(connect=1.5, total=3.0)
_LOOP_STOP_TIMEOUT = aiohttp.ClientTimeout(connect=1.5, total=2.5)
_STEP_TIMEOUT = aiohttp.ClientTimeout(connect=1.5, total=2.5)


def _coerce_transition_setting(raw: Any) -> str:
    """规范化默认渐变选项：'native' | '0' | 合法正数字符串。"""
    if raw is None or raw == "":
        return LIGHT_TRANSITION_NATIVE
    s = str(raw).strip().lower()
    if s == LIGHT_TRANSITION_NATIVE:
        return LIGHT_TRANSITION_NATIVE
    try:
        val = float(s)
    except (TypeError, ValueError):
        return LIGHT_TRANSITION_NATIVE
    if val <= 0:
        return "0"
    return str(int(val)) if val.is_integer() else str(val)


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
    rate_limiter: GatewayRateLimiter | None = data.get("light_rate_limiter")
    metadata: dict[str, Any] = data.get("cloud_metadata") or {}
    default_transition = _coerce_transition_setting(
        (config_entry.options or {}).get(
            CONF_DEFAULT_LIGHT_TRANSITION, LIGHT_TRANSITION_NATIVE
        )
    )
    devices = coordinator.data or []

    lights: list[HabitatLight] = []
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
                    rate_limiter=rate_limiter,
                    default_transition=default_transition,
                )
            )
    async_add_entities(lights)

    # 安全兜底：如果 HA 在渐变进行中重启/崩溃，灯具固件的循环调光可能会持续扫掠。
    # 启动后温和补发一次 stopLoop（无渐变时无副作用），任务登记到 _bg_tasks 以便卸载时取消。
    if any(light._loop_ready for light in lights):
        bg_tasks = data.setdefault("_bg_tasks", [])
        bg_tasks.append(
            hass.async_create_task(
                _async_startup_safety_stop(lights, coordinator)
            )
        )


async def _async_startup_safety_stop(
    lights: list[HabitatLight],
    coordinator: DataUpdateCoordinator,
    delay: float = 10.0,
) -> None:
    """启动后温和给每盏支持循环调光的灯补发一次 stopLoop，清掉可能残留的渐变。"""
    try:
        await asyncio.sleep(delay)
        if getattr(coordinator, "last_update_success", True) is False:
            return
        for light in lights:
            if not light._loop_ready:
                continue
            try:
                await light._get_api().set_device_attribute(
                    light._device_uid,
                    LOOP_STOP_ATTR,
                    1,
                    timeout=_LOOP_STOP_TIMEOUT,
                )
            except Exception as err:  # noqa: BLE001 - 兜底动作失败不阻塞其余灯
                _LOGGER.debug("启动补发 stopLoop 失败 (%s): %s", light._device_uid, err)
            await asyncio.sleep(0.25)
    except asyncio.CancelledError:
        return


class HabitatLight(HabitatAvailabilityMixin, LightEntity):
    """Representation of a Habitat light with graceful firmware-native transitions."""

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
        rate_limiter: GatewayRateLimiter | None = None,
        default_transition: str = LIGHT_TRANSITION_NATIVE,
    ):
        """Initialize the light.

        默认启用平滑渐变（通过灯具固件原生循环调光通道 startLoopLctLighting /
        stopLoopLctLighting 实现，只耗 3 条 Zigbee 帧、不会给网关带来步进压力）。
        用户可通过选项 ``default_light_transition="0"`` 或调用时显式传
        ``transition=0`` 关闭渐变，恢复直接跳变。
        """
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
        self._rate_limiter = rate_limiter
        self._default_transition = _coerce_transition_setting(default_transition)

        self._state = False
        self._brightness = 0
        # 乐观状态保护与单任务串行：消除并发控制竞态、状态回弹与渐变停止打架
        self._last_control_time: float = 0.0
        self._expected_state: bool | None = None
        self._control_seq: int = 0
        self._action_task: asyncio.Task | None = None
        self._refresh_task: asyncio.Task | None = None
        self._retry_stop_task: asyncio.Task | None = None

        attr_names = {str(attr.get("name")) for attr in device_data.get("dev_attrs", [])}
        self._loop_ready = {LOOP_START_ATTR, LOOP_STOP_ATTR} <= attr_names
        # 正在渐变时，网关列表里仍保存着渐变前的旧亮度；用序号标记直到渐变彻底结束
        self._fade_in_progress: bool = False
        self._fade_hold_until: float = 0.0

        self._update_state()

    def _resolve_gw_and_api(self) -> tuple[str, HabitatAPI]:
        """解析设备当前所属网关 (gateway_uid, HabitatAPI)。"""
        for device in self._coordinator.data or []:
            if device.get("deviceUid") == self._device_uid:
                child_uid = device.get("childGatewayId") or self._primary_uid
                api = (
                    self._apis_by_uid.get(child_uid)
                    or self._apis_by_uid.get(self._primary_uid)
                    or self._default_api
                )
                return child_uid or self._primary_uid, api
        return self._primary_uid, self._apis_by_uid.get(self._primary_uid) or self._default_api

    def _get_api(self) -> HabitatAPI:
        return self._resolve_gw_and_api()[1]

    def _local_available_for_loop(self) -> bool:
        """循环调光走本地网关；若网关正处于熔断/离线且云端兜底开启，则直接走普通指令回退云端。"""
        if self._control_router is not None:
            gw_uid, _ = self._resolve_gw_and_api()
            if self._control_router._is_circuit_open(gw_uid) or self._control_router._local_coordinator_unhealthy():
                return False
        return bool(self._device_data.get("online", True))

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
                self._last_control_time = 0.0
                self._expected_state = None
                self._state = gw_state
                self._adopt_brightness(gw_state, gw_brightness)
            return

        self._last_control_time = 0.0
        self._expected_state = None
        self._state = gw_state
        self._adopt_brightness(gw_state, gw_brightness)

    def _adopt_brightness(self, gw_state: bool, gw_brightness: int) -> None:
        """同步网关亮度；渐变过程中不覆盖实体亮度（网关缓存还是渐变前的旧值）。"""
        if gw_state and (self._fade_in_progress or time.monotonic() < self._fade_hold_until):
            return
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

    def _cancel_retry_stop(self) -> None:
        if self._retry_stop_task is not None and not self._retry_stop_task.done():
            self._retry_stop_task.cancel()
        self._retry_stop_task = None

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
    def supported_features(self) -> LightEntityFeature:
        """支持固件循环调光的灯对外声明 TRANSITION。"""
        if self._loop_ready:
            return LightEntityFeature.TRANSITION
        return LightEntityFeature(0)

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

    async def async_will_remove_from_hass(self) -> None:
        """实体移除/重载时清理所有后台任务。"""
        if self._action_task is not None and not self._action_task.done():
            self._action_task.cancel()
        self._cancel_local_refresh()
        self._cancel_retry_stop()
        await super().async_will_remove_from_hass()

    # --- 优雅渐变调度 ----------------------------------------------------------

    def _effective_transition(self, explicit_transition: Any) -> tuple[bool, float | None]:
        """计算本次控制实际采用的渐变策略。

        返回 ``(should_fade, seconds_or_none)``：
        - 调用方显式传了 ``transition=0`` 或负数 → ``(False, None)``（直接跳变）
        - 调用方显式传了 ``transition > 0`` → ``(True, float(transition))``
        - 调用方未传 ``transition``：
          - 选项为 ``"0"`` → ``(False, None)``
          - 选项为 ``"native"`` → ``(True, None)``（完全走固件自然速率，不拆软件步进）
          - 选项为正数（如 ``"1"``/``"2"``/``"3"``） → ``(True, float(setting))``
        """
        if not self._loop_ready or not self._local_available_for_loop():
            return False, None
        if explicit_transition is not None:
            try:
                sec = float(explicit_transition)
            except (TypeError, ValueError):
                sec = 0.0
            return (True, sec) if sec > 0 else (False, None)
        if self._default_transition == "0":
            return False, None
        if self._default_transition == LIGHT_TRANSITION_NATIVE:
            return True, None
        try:
            sec = float(self._default_transition)
            return (True, sec) if sec > 0 else (False, None)
        except (TypeError, ValueError):
            return True, None

    def _is_stale(self, seq: int) -> bool:
        return seq != self._control_seq

    def _animate(self, seq: int, value: int) -> None:
        if self._is_stale(seq):
            return
        self._brightness = max(0, min(255, int(value)))
        self.async_write_ha_state()

    async def _loop_start(self, direction: int) -> bool:
        try:
            return await self._get_api().set_device_attribute(
                self._device_uid,
                LOOP_START_ATTR,
                direction,
                timeout=_LOOP_START_TIMEOUT,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("startLoop 发送失败 (%s): %s", self._device_uid, err)
            return False

    async def _loop_stop_once(self) -> bool:
        try:
            if await self._get_api().set_device_attribute(
                self._device_uid,
                LOOP_STOP_ATTR,
                1,
                timeout=_LOOP_STOP_TIMEOUT,
            ):
                # 补发一条防止单帧 Zigbee 丢包（灯静止时无副作用）
                await self._get_api().set_device_attribute(
                    self._device_uid,
                    LOOP_STOP_ATTR,
                    1,
                    timeout=_LOOP_STOP_TIMEOUT,
                )
                return True
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("stopLoop 发送失败 (%s): %s", self._device_uid, err)
        return False

    async def _loop_stop_guaranteed(
        self, seq: int, restore_level: int | None = None
    ) -> bool:
        """务必让灯具停下（防止灯具循环调光永不停止），失败则排延迟兜底。"""
        for _ in range(3):
            if await self._loop_stop_once():
                return True
            await asyncio.sleep(0.08)

        _LOGGER.error(
            "灯光 %s 渐变停止帧连续发送失败，已排后台重试；若灯仍在扫掠请手动开关一次",
            self._name,
        )
        self._cancel_retry_stop()
        self._retry_stop_task = self.hass.async_create_task(
            self._delayed_loop_stop(seq, restore_level)
        )
        return False

    async def _delayed_loop_stop(self, seq: int, restore_level: int | None) -> None:
        try:
            for delay in (1.5, 4.0, 8.0):
                await asyncio.sleep(delay)
                if await self._loop_stop_once():
                    _LOGGER.info("延迟重试成功，%s 的渐变已停止", self._name)
                    if restore_level is not None and not self._is_stale(seq):
                        await self._write_level(restore_level)
                    return
        except asyncio.CancelledError:
            return
        finally:
            self._retry_stop_task = None

    async def _write_level(self, value: int) -> bool:
        try:
            return await self._get_api().set_device_attribute(
                self._device_uid,
                "level",
                max(FADE_MIN_LEVEL, min(255, int(value))),
                timeout=_STEP_TIMEOUT,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("写 level 失败 (%s): %s", self._device_uid, err)
            return False

    async def _send_direct_light(
        self, *, state: int | None = None, level: int | None = None
    ) -> bool:
        if self._control_router is not None:
            return await self._control_router.async_set_light(
                self._device_uid, state=state, level=level
            )
        return await self._get_api().set_light(
            self._device_uid, state=state, level=level, color_temp=None
        )

    async def _run_native_fade(
        self, seq: int, start: int, target: int, *, turn_off_after: bool = False
    ) -> bool:
        """固件原生平滑渐变：1 条 startLoop + 等待精确时长 + 保证 stopLoop (+ 钉住精确亮度或关灯)。"""
        delta = target - start
        ramp = abs(delta) / LOOP_RATE_PER_SEC
        duration = ramp + LOOP_START_LATENCY
        if not await self._loop_start(LOOP_DIR_UP if delta > 0 else LOOP_DIR_DOWN):
            return False

        t0 = time.monotonic()
        try:
            while not self._is_stale(seq):
                elapsed = time.monotonic() - t0
                if elapsed >= duration:
                    break
                frac = min(1.0, max(0.0, (elapsed - LOOP_START_LATENCY) / ramp)) if ramp > 0 else 1.0
                self._animate(seq, round(start + delta * frac))
                await asyncio.sleep(min(0.12, max(0.02, duration - elapsed)))
        except asyncio.CancelledError:
            # 即便任务被新操作取消，也必须发停止帧再往外抛！
            await self._loop_stop_guaranteed(seq, restore_level=None)
            raise
        else:
            await self._loop_stop_guaranteed(
                seq, restore_level=None if turn_off_after else target
            )

        if self._is_stale(seq):
            return True
        if not turn_off_after:
            self._animate(seq, target)
            await self._write_level(target)
        return True

    async def _run_gentle_step_fade(
        self,
        seq: int,
        start: int,
        target: int,
        seconds: float,
        *,
        turn_off_after: bool = False,
    ) -> bool:
        """仅在用户显式指定超长渐变时长时启用的温和软件步进，严格限流绝不压垮网关。"""
        delta = target - start
        raw_span = abs(delta)
        # 在单灯最大频率与最大步数内自适应步数（不硬发密集小步）
        max_steps_by_rate = max(2, int(seconds * FADE_PER_LIGHT_MAX_HZ))
        steps = min(
            FADE_MAX_STEPS,
            max_steps_by_rate,
            max(2, math.ceil(raw_span / FADE_STEP_MIN_RAW)),
        )
        interval = seconds / steps
        gw_uid, _ = self._resolve_gw_and_api()
        t0 = time.monotonic()
        fails = 0
        for i in range(1, steps + 1):
            if self._is_stale(seq):
                return True
            if self._rate_limiter is not None:
                await self._rate_limiter.acquire(gw_uid)
                if self._is_stale(seq):
                    return True
            value = round(start + delta * i / steps)
            if await self._write_level(value):
                fails = 0
            else:
                fails += 1
                if fails >= 2:
                    return False
            self._animate(seq, value)
            wait = t0 + i * interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)

        if self._is_stale(seq):
            return True
        if not turn_off_after:
            await self._write_level(target)
        return True

    async def _run_fade(
        self,
        seq: int,
        start: int,
        target: int,
        seconds: float | None,
        *,
        turn_off_after: bool = False,
    ) -> bool:
        start_clamped = max(FADE_MIN_LEVEL, min(255, int(start or FADE_MIN_LEVEL)))
        target_clamped = max(FADE_MIN_LEVEL, min(255, int(target or FADE_MIN_LEVEL)))
        if abs(target_clamped - start_clamped) < FADE_STEP_MIN_RAW:
            if not turn_off_after:
                return await self._write_level(target_clamped)
            return True

        native_duration = abs(target_clamped - start_clamped) / LOOP_RATE_PER_SEC + LOOP_START_LATENCY
        # 默认 native（seconds=None）或用户要求的时长 <= 固件自然时长 * 1.25 时，一律走固件原生
        use_native = seconds is None or seconds <= native_duration * 1.25
        expected_dur = native_duration if use_native else float(seconds)
        self._fade_in_progress = True
        self._fade_hold_until = time.monotonic() + expected_dur + 4.0
        try:
            if use_native:
                return await self._run_native_fade(
                    seq, start_clamped, target_clamped, turn_off_after=turn_off_after
                )
            return await self._run_gentle_step_fade(
                seq, start_clamped, target_clamped, float(seconds), turn_off_after=turn_off_after
            )
        finally:
            self._fade_in_progress = False
            self._fade_hold_until = time.monotonic() + 2.0 if not self._is_stale(seq) else 0.0

    async def _enqueue_action(self, coro_factory) -> None:
        """优雅串行化动作：取消仍在等待中的旧动作，并等待其安全清理（含停止帧）后再执行新动作。"""
        prev = self._action_task
        if prev is not None and not prev.done():
            prev.cancel()

        async def _runner() -> None:
            if prev is not None and not prev.done():
                try:
                    await prev
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001
                    pass
            await coro_factory()

        self._action_task = self.hass.async_create_task(_runner())

    # --- LightEntity 控制入口 -------------------------------------------------

    async def async_turn_on(self, **kwargs: Any) -> None:
        """开灯或调亮度：默认使用固件原生平滑渐变，显式传 transition=0 或选项关闭时直接跳变。"""
        level_ha = kwargs.get(ATTR_BRIGHTNESS)
        old_state = self._state
        old_brightness = self._brightness
        self._control_seq += 1
        seq = self._control_seq
        self._cancel_local_refresh()
        self._cancel_retry_stop()

        target_level = (
            max(FADE_MIN_LEVEL, min(255, int(level_ha)))
            if level_ha is not None
            else (old_brightness if old_brightness >= FADE_MIN_LEVEL else 255)
        )
        should_fade, seconds = self._effective_transition(kwargs.get(ATTR_TRANSITION))

        # 立即给前端展示目标乐观状态
        self._state = True
        self._expected_state = True
        self._brightness = target_level
        self._last_control_time = time.monotonic()
        self.async_write_ha_state()

        await self._enqueue_action(
            lambda: self._exec_turn_on(
                seq,
                level_ha=level_ha,
                target_level=target_level,
                was_off=not old_state,
                old_state=old_state,
                old_brightness=old_brightness,
                should_fade=should_fade,
                seconds=seconds,
            )
        )

    async def _exec_turn_on(
        self,
        seq: int,
        *,
        level_ha: int | None,
        target_level: int,
        was_off: bool,
        old_state: bool,
        old_brightness: int,
        should_fade: bool,
        seconds: float | None,
    ) -> None:
        if self._is_stale(seq):
            return
        success = False
        if should_fade:
            if was_off:
                # 关灯状态下直接写最低亮度会无闪回地从微亮起辉，再平滑爬升到目标亮度
                if target_level <= FADE_MIN_LEVEL:
                    success = await self._write_level(target_level)
                else:
                    if await self._write_level(FADE_MIN_LEVEL):
                        self._animate(seq, FADE_MIN_LEVEL)
                        await asyncio.sleep(0.12)
                        if self._is_stale(seq):
                            return
                        success = await self._run_fade(
                            seq, FADE_MIN_LEVEL, target_level, seconds
                        )
                        if not success and not self._is_stale(seq):
                            # 渐变中途失败时，物理亮度可能停在 FADE_MIN_LEVEL，需退回直接写 target_level
                            success = await self._send_direct_light(
                                state=1, level=target_level
                            )
                            if success:
                                self._animate(seq, target_level)
            else:
                success = await self._run_fade(
                    seq, old_brightness, target_level, seconds
                )

        if not success and not self._is_stale(seq):
            # 在开灯且已设定亮度时，单独写 level 会触发网关 attr_set_level_withOnOff（自动开灯+设亮度），
            # 不需要重复发 state=1（还能少发 1 条请求、避免连续 POST 竞态）
            if level_ha is not None:
                success = await self._send_direct_light(state=None, level=level_ha)
            else:
                success = await self._send_direct_light(state=1, level=None)

        if self._is_stale(seq):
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
        """关灯：默认先固件平滑渐暗再熄灭，显式传 transition=0 或选项关闭时直接熄灭。"""
        old_state = self._state
        old_brightness = self._brightness
        self._control_seq += 1
        seq = self._control_seq
        self._cancel_local_refresh()
        self._cancel_retry_stop()

        should_fade, seconds = self._effective_transition(kwargs.get(ATTR_TRANSITION))
        can_fade_out = should_fade and old_state and old_brightness > FADE_MIN_LEVEL

        # 立即乐观标记为关闭（避免 UI 在渐暗期间显得卡顿），物理层面由后台平滑渐暗后熄灭
        self._state = False
        self._expected_state = False
        self._last_control_time = time.monotonic()
        self.async_write_ha_state()

        await self._enqueue_action(
            lambda: self._exec_turn_off(
                seq,
                old_state=old_state,
                old_brightness=old_brightness,
                can_fade_out=can_fade_out,
                seconds=seconds,
            )
        )

    async def _exec_turn_off(
        self,
        seq: int,
        *,
        old_state: bool,
        old_brightness: int,
        can_fade_out: bool,
        seconds: float | None,
    ) -> None:
        if self._is_stale(seq):
            return
        if can_fade_out:
            await self._run_fade(
                seq, old_brightness, FADE_MIN_LEVEL, seconds, turn_off_after=True
            )
            if self._is_stale(seq):
                return

        success = await self._send_direct_light(state=0)
        if self._is_stale(seq):
            return
        if not success:
            self._last_control_time = 0.0
            self._expected_state = None
            self._state = old_state
            self._brightness = old_brightness
            self.async_write_ha_state()
            return
        if can_fade_out and old_brightness > FADE_MIN_LEVEL:
            # 渐暗到最低亮度再关灯时，先把亮度写回原值还是留作下次开灯起辉？
            # 注意：硬件开关（面板长按/短按）开灯时会按灯具断电/关灯前记住的亮度点亮；
            # 在状态为 0 时写 level 会亮灯吗？不写，保持内存显示值即可，HA 下次开灯会平滑起辉到 target_level
            self._brightness = old_brightness
        self._schedule_refresh()

    async def async_update(self) -> None:
        """Update the entity from coordinator data."""
        for device in self._coordinator.data or []:
            if device.get("deviceUid") == self._device_uid:
                self._device_data = device
                self._update_state()
                break
