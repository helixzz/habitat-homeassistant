"""云端元数据构建、缓存解析与安全同步到 HA 注册表。

解决三个问题：
1. 网关本地 API 只返回 `CCT Lights`、`窗帘电机`、`双键智能开关` 这类出厂名，且没有任何房间信息；
   云端 `searchDeviceConditionByHome` 一次调用就能拿到全屋每台设备的真实 `room_name`、
   `device_name`、开关每路接了哪盏普通灯（`LI02`），以及云端控制所需的 `device_id`/`room_id`。
2. 即使老用户不想长期保持云端登录（避免与手机 App 单会话互踢），也可以同步一次后持久化缓存到
   config entry options，平时纯本地运行也能继续享有房间和名称。
3. **严格尊重用户手动配置**：默认只补空白（未分房间、未手动改名），绝不覆盖 `area_id`、
   `name_by_user`、用户改过名的实体，也不删除用户自定义标签；支持 `dry_run` 预览。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from .const import DOMAIN, GENERIC_FACTORY_NAMES

_LOGGER = logging.getLogger(__name__)

_STATE_ATTR_RE = re.compile(r"^state(\d+)$")

# 复合设备（同一个 device_number 在云端有多条记录）的优先级：
# 决定物理设备的「主记录」（用于取默认设备名和主品类标签）
_PRIMARY_SUBTYPE_PRIORITY = {
    "LI01": 100,
    "EC01": 100,
    "GA01": 100,
    "WT01": 100,
    "SW07": 90,   # 五合一面板本身优先于其附属的 AC01/FA01/SE01/UH01
    "SW04": 85,   # 1+4 面板
    "SW03": 85,   # 双键开关优先于其附属 LI02（各路普通灯进 channels）
    "SW01": 85,   # 单键开关优先于其附属 LI02
    "SW08": 85,   # 4键情景开关
    "AC01": 50,
    "FA01": 45,
    "UH01": 40,
    "SE01": 30,
    "LI02": 20,
}

# 用于生成 HA 设备标签的品类映射（简短、直观）
_LABEL_BY_SUBTYPE = {
    "LI01": "色温灯",
    "LI02": "普通灯",
    "EC01": "电动窗帘",
    "AC01": "中央空调",
    "FA01": "新风",
    "UH01": "地暖",
    "SE01": "环境传感器",
    "GA01": "燃气报警器",
    "WT01": "水处理",
    "SW07": "五合一面板",
    "SW08": "情景开关",
    "SW04": "1+4面板",
    "SW03": "双键开关",
    "SW01": "单键开关",
}


def _extract_attr_names(raw: dict[str, Any]) -> list[str]:
    """从原始云端 deviceInfo 或已压平的设备对象提取属性名列表。"""
    if isinstance(raw.get("attrs"), dict):
        return list(raw["attrs"].keys())
    names: list[str] = []
    for node in raw.get("list") or []:
        if not isinstance(node, dict):
            continue
        for attr in node.get("productTypeNodeAttrInfoList") or []:
            if isinstance(attr, dict) and attr.get("node_attr_name"):
                names.append(str(attr["node_attr_name"]))
    return names


def _format_display_name(device_name: str, room_name: str) -> str:
    """若云端设备名属于出厂通用名（如「智能窗帘电机」「五合一面板」），自动拼上房间名区分。"""
    name = (device_name or "").strip()
    room = (room_name or "").strip()
    if not name:
        return room or ""
    if room and name in GENERIC_FACTORY_NAMES and not name.startswith(room):
        return f"{room}{name}"
    return name


def build_cloud_metadata(
    cloud_devices: list[dict[str, Any]],
    home_id: str = "",
) -> dict[str, Any]:
    """把云端全屋设备列表汇总为按 `deviceUid` (`device_number`) 索引的元数据字典。

    接受原始 `searchDeviceConditionByHome` 的 deviceInfo 列表，也兼容 `cloud._normalize_device`
    输出，方便在轮询和一次性同步里复用。
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    rooms: dict[str, str] = {}

    for item in cloud_devices or []:
        if not isinstance(item, dict):
            continue
        info = item.get("deviceInfo") or item
        if not isinstance(info, dict):
            continue
        uid = str(info.get("device_number") or "").strip()
        if not uid:
            continue
        room_id = info.get("roomId") if info.get("roomId") is not None else info.get("room_id")
        room_name = str(info.get("room_name") or info.get("room") or "").strip()
        if room_id is not None and room_name:
            rooms[str(room_id)] = room_name
        grouped.setdefault(uid, []).append(info)

    devices_meta: dict[str, dict[str, Any]] = {}
    for uid, records in grouped.items():
        # 按主品类优先级选主记录
        def _prio(rec: dict[str, Any]) -> tuple[int, str]:
            sub = str(rec.get("product_sub_type_code") or rec.get("sub_type_code") or "")
            return (_PRIMARY_SUBTYPE_PRIORITY.get(sub, 10), str(rec.get("device_id") or ""))

        records_sorted = sorted(records, key=_prio, reverse=True)
        primary = records_sorted[0]

        room_name = ""
        room_id_str = ""
        gateway_number = ""
        for rec in records_sorted:
            rn = str(rec.get("room_name") or rec.get("room") or "").strip()
            rid = rec.get("roomId") if rec.get("roomId") is not None else rec.get("room_id")
            gw = str(rec.get("gateway_number") or "").strip()
            if rn and not room_name:
                room_name = rn
            if rid is not None and not room_id_str:
                room_id_str = str(rid)
            if gw and not gateway_number:
                gateway_number = gw

        raw_name = str(primary.get("device_name") or primary.get("name") or "").strip()
        display_name = _format_display_name(raw_name, room_name)
        primary_type = str(primary.get("product_type_code") or primary.get("type_code") or "")
        primary_sub = str(primary.get("product_sub_type_code") or primary.get("sub_type_code") or "")
        primary_type_name = str(primary.get("product_type_name") or "")
        primary_sub_name = str(primary.get("product_sub_type_name") or "")

        channels: dict[str, str] = {}
        cloud_targets: dict[str, dict[str, Any]] = {}
        labels_list: list[str] = []

        for rec in records_sorted:
            sub = str(rec.get("product_sub_type_code") or rec.get("sub_type_code") or "")
            tcode = str(rec.get("product_type_code") or rec.get("type_code") or "")
            did = str(rec.get("device_id") or "")
            rid_raw = rec.get("roomId") if rec.get("roomId") is not None else rec.get("room_id")
            rid = str(rid_raw) if rid_raw is not None else room_id_str
            rname = str(rec.get("device_name") or rec.get("name") or "").strip()

            lbl = _LABEL_BY_SUBTYPE.get(sub)
            if lbl and lbl not in labels_list:
                labels_list.append(lbl)

            if not did:
                continue

            if sub == "LI02":
                # 普通灯（挂在单键/双键/1+4 开关某一路继电器上）
                attr_names = _extract_attr_names(rec)
                state_attr = next(
                    (a for a in attr_names if _STATE_ATTR_RE.match(a)),
                    "state1",
                )
                if rname:
                    channels[state_attr] = rname
                cloud_targets[f"LI02:{state_attr}"] = {
                    "device_id": did,
                    "room_id": rid,
                    "sub_type": sub,
                    "name": rname,
                    "attr": state_attr,
                }
            elif tcode in ("LI", "EC", "AC", "FA", "UH", "WT", "GA"):
                cloud_targets[tcode] = {
                    "device_id": did,
                    "room_id": rid,
                    "sub_type": sub,
                    "name": rname,
                }

        devices_meta[uid] = {
            "room_name": room_name,
            "room_id": room_id_str,
            "device_name": display_name,
            "raw_device_name": raw_name,
            "product_type_code": primary_type,
            "product_type_name": primary_type_name,
            "product_sub_type_code": primary_sub,
            "product_sub_type_name": primary_sub_name,
            "gateway_number": gateway_number,
            "labels": labels_list,
            "channels": channels,
            "cloud_targets": cloud_targets,
        }

    return {
        "synced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "home_id": str(home_id or ""),
        "rooms": rooms,
        "devices": devices_meta,
    }


def get_device_metadata(
    metadata: dict[str, Any] | None, device_uid: str
) -> dict[str, Any] | None:
    """按 deviceUid 取单台设备的云端元数据。"""
    if not metadata or not device_uid:
        return None
    devices = metadata.get("devices")
    if not isinstance(devices, dict):
        return None
    return devices.get(device_uid)


def resolve_device_name(
    metadata: dict[str, Any] | None, device_uid: str, fallback_name: str
) -> str:
    """优先返回云端设备名；无云端缓存时回退到网关 devName / deviceUid。"""
    meta = get_device_metadata(metadata, device_uid)
    if meta:
        cloud_name = str(meta.get("device_name") or "").strip()
        if cloud_name:
            return cloud_name
    return fallback_name


def resolve_device_area(
    metadata: dict[str, Any] | None, device_uid: str
) -> str | None:
    """返回云端房间名（供 DeviceInfo.suggested_area 使用）。"""
    meta = get_device_metadata(metadata, device_uid)
    if meta:
        room = str(meta.get("room_name") or "").strip()
        if room:
            return room
    return None


def resolve_channel_name(
    metadata: dict[str, Any] | None, device_uid: str, state_index: int
) -> str | None:
    """如果云端把开关某一路标成了普通灯（LI02），返回那盏灯的名称（如「台盆镜柜灯带」）。"""
    meta = get_device_metadata(metadata, device_uid)
    if not meta:
        return None
    channels = meta.get("channels") or {}
    name = channels.get(f"state{state_index}")
    return str(name).strip() if name else None


def has_cloud_metadata_for_device(
    metadata: dict[str, Any] | None, device_uid: str
) -> bool:
    """是否存在该设备的云端元数据。"""
    return get_device_metadata(metadata, device_uid) is not None


def _ensure_area(area_reg: Any, room_name: str, *, dry_run: bool) -> tuple[str | None, bool]:
    """按名称查或建 HA Area，返回 (area_id, whether_created)。"""
    existing = area_reg.async_get_area_by_name(room_name)
    if existing is not None:
        return existing.id, False
    if dry_run:
        return f"<new-area:{room_name}>", True
    created = area_reg.async_create(room_name)
    return created.id, True


def _ensure_label(label_reg: Any, label_name: str, *, dry_run: bool) -> str | None:
    """按名称查或建 HA Label（兼容不支持 label_registry 的旧版 HA）。"""
    if label_reg is None:
        return None
    existing = label_reg.async_get_label_by_name(label_name)
    if existing is not None:
        return existing.label_id
    if dry_run:
        return f"<new-label:{label_name}>"
    created = label_reg.async_create(label_name)
    return created.label_id


def _device_has_user_renamed_entities(ent_reg: Any, device_id: str) -> bool:
    """判断该设备下是否已有实体被用户手动改过名（entity.name 非空）。"""
    try:
        entries = [
            e for e in ent_reg.entities.values() if getattr(e, "device_id", None) == device_id
        ]
    except Exception:  # noqa: BLE001
        return False
    return any(getattr(e, "name", None) for e in entries)


async def async_apply_cloud_metadata(
    hass: Any,
    entry: Any,
    metadata: dict[str, Any] | None,
    *,
    overwrite_area: bool = False,
    overwrite_name: bool = False,
    apply_labels: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """把云端元数据（房间、名称、标签）安全同步到 HA 的设备/区域/标签注册表。

    **严格不覆盖原则（默认）**：
    - `area_id`：仅当设备当前没有分配房间（`device.area_id is None`）时写入；
      用户手动分过房间的设备**绝不动**，除非显式传 `overwrite_area=True`。
    - `name`：
      * 若用户设置过 `device.name_by_user` → 跳过（除非 `overwrite_name=True`）；
      * 若该设备下已有实体被用户手动改名（`entity.name` 非空）→ 视作用户已整理过，跳过
        （除非 `overwrite_name=True`）；
      * 默认只更新设备的插件默认 `name`，**从不写 `name_by_user`**。
    - `labels`：**仅增量追加**（`existing | auto_labels`），绝不删除用户已打的标签。
    - `entity_id` / `unique_id`：**永远不改**，不破坏已有自动化与仪表盘。
    """
    from homeassistant.helpers import (
        area_registry as ar,
        device_registry as dr,
        entity_registry as er,
    )

    try:
        from homeassistant.helpers import label_registry as lr
        label_reg = lr.async_get(hass)
    except Exception:  # noqa: BLE001 - 旧版 HA 无 label_registry
        label_reg = None

    summary: dict[str, Any] = {
        "dry_run": dry_run,
        "areas_created": 0,
        "areas_assigned": 0,
        "areas_skipped_manual": 0,
        "names_updated": 0,
        "names_skipped_manual": 0,
        "labels_added": 0,
        "devices_matched": 0,
        "actions": [],
    }
    if not metadata or not isinstance(metadata.get("devices"), dict):
        return summary

    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)
    ent_reg = er.async_get(hass)
    devices_meta: dict[str, dict[str, Any]] = metadata["devices"]

    for uid, meta in devices_meta.items():
        # 既匹配本地网关设备 (DOMAIN, uid)，也匹配云端独立设备 (DOMAIN, f"cloud_{uid}")
        dev = dev_reg.async_get_device(identifiers={(DOMAIN, uid)})
        if dev is None:
            dev = dev_reg.async_get_device(identifiers={(DOMAIN, f"cloud_{uid}")})
        if dev is None:
            continue
        if entry is not None and entry.entry_id not in (dev.config_entries or set()):
            continue

        summary["devices_matched"] += 1
        update_kwargs: dict[str, Any] = {}
        notes: list[str] = []

        # 1) 房间（Area）
        room_name = str(meta.get("room_name") or "").strip()
        if room_name:
            if dev.area_id is not None and not overwrite_area:
                summary["areas_skipped_manual"] += 1
            else:
                area_id, created = _ensure_area(area_reg, room_name, dry_run=dry_run)
                if created:
                    summary["areas_created"] += 1
                if area_id and area_id != dev.area_id:
                    update_kwargs["area_id"] = area_id
                    summary["areas_assigned"] += 1
                    notes.append(f"房间→{room_name}")

        # 2) 设备名（严格保护 name_by_user 及已有手动改名的实体）
        target_name = str(meta.get("device_name") or "").strip()
        if target_name:
            has_user_dev_name = bool(getattr(dev, "name_by_user", None))
            has_user_ent_name = _device_has_user_renamed_entities(ent_reg, dev.id)
            if (has_user_dev_name or has_user_ent_name) and not overwrite_name:
                summary["names_skipped_manual"] += 1
            elif target_name != (dev.name or "") or (overwrite_name and has_user_dev_name):
                update_kwargs["name"] = target_name
                if overwrite_name and has_user_dev_name:
                    update_kwargs["name_by_user"] = None
                summary["names_updated"] += 1
                notes.append(f"名称→{target_name}")

        # 3) 标签（增量追加，绝不删用户已有标签）
        if apply_labels and label_reg is not None:
            auto_labels = meta.get("labels") or []
            existing_labels = set(getattr(dev, "labels", None) or set())
            added_ids: set[str] = set()
            for lbl_name in auto_labels:
                lid = _ensure_label(label_reg, str(lbl_name), dry_run=dry_run)
                if lid and lid not in existing_labels:
                    added_ids.add(lid)
            if added_ids:
                update_kwargs["labels"] = existing_labels | added_ids
                summary["labels_added"] += len(added_ids)
                notes.append(f"标签+{list(auto_labels)}")

        if update_kwargs:
            summary["actions"].append(f"{uid}: {', '.join(notes)}")
            if not dry_run:
                try:
                    dev_reg.async_update_device(dev.id, **update_kwargs)
                except TypeError:
                    # 某些旧版 HA 的 async_update_device 不接受 labels 参数
                    update_kwargs.pop("labels", None)
                    if update_kwargs:
                        dev_reg.async_update_device(dev.id, **update_kwargs)

    mode = "【演练预览 dry_run】" if dry_run else ""
    _LOGGER.info(
        "%s云端元数据同步完成：匹配 %s 台设备；新建房间 %s，分配房间 %s（跳过已手动分房 %s）；"
        "更新名称 %s（跳过已手动命名 %s）；追加标签 %s",
        mode,
        summary["devices_matched"],
        summary["areas_created"],
        summary["areas_assigned"],
        summary["areas_skipped_manual"],
        summary["names_updated"],
        summary["names_skipped_manual"],
        summary["labels_added"],
    )
    return summary
