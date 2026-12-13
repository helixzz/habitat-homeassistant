"""Constants for 栖息地智能家庭 integration."""

from homeassistant.const import Platform

DOMAIN = "habitat"
PLATFORMS = [
    Platform.LIGHT,
    Platform.SWITCH,
    Platform.COVER,
    Platform.SENSOR,
    Platform.NUMBER,
    Platform.CLIMATE,
    Platform.HUMIDIFIER,
    Platform.FAN,
    Platform.SELECT,
]

# Default configuration
DEFAULT_HOST = ""
DEFAULT_PORT = 80

# 轮询间隔（秒）。网关没有推送/长轮询接口（除 getgatewaydevice 外本地端点都是 404），
# 所以所有状态都靠轮询整个设备列表获得 —— 间隔越短，由物理开关/面板/栖息地 App
# 引起的变更在 HA 里出现得越快，代价是更多局域网流量（设备列表约 85 KB / 次）。
CONF_POLL_INTERVAL = "poll_interval"
DEFAULT_POLL_INTERVAL = 15
POLL_INTERVAL_CHOICES = [5, 10, 15, 30, 60, 120]

# 兼容旧引用
UPDATE_INTERVAL_SEC = DEFAULT_POLL_INTERVAL

# API configuration
API_GET_DEVICES = "/gateway/getgatewaydevice"
API_SET_DEVICE = "/gateway/setDeviceAttribute"

# Device type mapping
DEVICE_TYPE_LIGHT = "LI"       # 灯
DEVICE_TYPE_SWITCH = "SW"      # 开关
DEVICE_TYPE_COVER = "EC"       # 窗帘
DEVICE_TYPE_SENSOR = "SE"      # 传感器
DEVICE_TYPE_AC = "AC"          # 空调
DEVICE_TYPE_UH = "UH"          # 地暖
DEVICE_TYPE_FA = "FA"          # 新风
DEVICE_TYPE_GA = "GA"          # 燃气报警器

# Model to platform mapping (legacy; prefer *_MODELS below)
MODEL_PLATFORMS = {
    "ZBW4CGJ": Platform.LIGHT,  # 色温灯
    "SHC-6D01-SW": Platform.LIGHT,  # 色温灯 (App)
    "SHC-8Q02-SW": Platform.SWITCH, # 单键开关
    "SHC-8Q03-SW": Platform.SWITCH, # 双键开关
    "SHC-8W01-SW": Platform.SWITCH, # 五合一面板
    "SHC-8W02-SW": Platform.SWITCH, # 4键情景开关
    "SHC-8Q04-SW": Platform.SWITCH, # 4+1开关面板
    "CUN01GJ": Platform.SWITCH,     # 情景开关
    "ZT21LGJ": Platform.COVER,      # 电动窗帘
    "EC02000001": Platform.COVER,   # 电动窗帘 (App)
    "SHC-4J01-SW": Platform.SENSOR, # 五合一传感器
    "FP_1020R": Platform.SENSOR,    # 水机室内机 (空调)
    "FP_510R": Platform.SENSOR,     # 水机室内机
    "FP_510L": Platform.SENSOR,     # 水机室内机
    "8DO": Platform.SWITCH,         # 地暖控制器
    "XF-430": Platform.SENSOR,      # 全热净化新风机
    "JT-HS8CG": Platform.SENSOR,    # 燃气报警器
}

# Light transition（灯光平滑渐变）配置与固件通道常量
# 灯具固件内置「循环调光」通道：startLoopLctLighting (0=变亮, 1=变暗) + stopLoopLctLighting=1，
# 固件以约 85/秒（0→255 约 3 秒）的恒定速率平滑渐变，只耗 3 条 Zigbee 帧，不会压垮网关。
# 默认全部开启平滑渐变；用户可在集成选项中设为「0（直接跳变）」或在调用服务时传 transition=0。
CONF_DEFAULT_LIGHT_TRANSITION = "default_light_transition"
# 默认渐变模式：native（随固件自然速率约 0~3 秒内平滑完成，0 网关步进压力），
# 或显式选 0（关闭，直接跳变）、1.0 / 2.0 / 3.0 / 5.0 秒等固定时长。
DEFAULT_LIGHT_TRANSITION_SECONDS = 1.5
LIGHT_TRANSITION_CHOICES: dict[str, str] = {
    "native": "平滑渐变（随固件自然速率，最稳妥，推荐）",
    "0": "关闭（直接跳变，不渐变）",
    "1": "约 1 秒（快于 1 秒按 1 秒计）",
    "2": "约 2 秒",
    "3": "约 3 秒",
    "5": "约 5 秒（柔和慢渐）",
}
LIGHT_TRANSITION_NATIVE = "native"

LOOP_START_ATTR = "startLoopLctLighting"
LOOP_STOP_ATTR = "stopLoopLctLighting"
LOOP_DIR_UP = 0
LOOP_DIR_DOWN = 1
LOOP_RATE_PER_SEC = 85.0  # 固件实测速率：约 85（0-255 刻度）/秒
LOOP_START_LATENCY = 0.05  # 启动指令到实际亮度变化的微延迟

# 当用户显式要求比固件更慢的渐变（如 transition=10s/30s）时，固件无法放慢，只能退回
# 温和的软件步进。为防止多灯并发写网关压垮协调器（见 GATEWAY.md §10），严格限流：
FADE_STEP_MIN_RAW = 4
FADE_MIN_LEVEL = 1
FADE_PER_LIGHT_MAX_HZ = 2.5   # 单盏灯软件步进不超过 2.5 步/秒
FADE_GATEWAY_MAX_HZ = 6.0     # 单台网关所有灯合计不超过 6 步/秒（绝不打爆网关）
FADE_MAX_STEPS = 25           # 单次软件渐变最多拆成 25 步

# Single source of truth: model lists per platform (gateway returns these model strings)
LIGHT_MODELS = ["ZBW4CGJ", "SHC-6D01-SW"]
SWITCH_MODELS = [
    "ZSW5BGJ", "ZSW5GGJ", "ZSW5HGJ", "ZWN04GJ", "CUN01GJ", "8DO",
    "SHC-8Q02-SW", "SHC-8Q03-SW", "SHC-8W01-SW", "SHC-8W02-SW", "SHC-8Q04-SW",
]
COVER_MODELS = ["ZT21LGJ", "EC02000001"]
# 窗帘电机方向参数（存在电机内，App 未暴露；网关本地 API 可写）
# 网关属性名 curtainDir：0=正常，1=反向；写入后电机会重新校准行程（可能整程运行一次）
CURTAIN_DIR_ATTR = "curtainDir"
CURTAIN_DIR_NORMAL = 0
CURTAIN_DIR_REVERSED = 1
# 网关**不持久化** curtainDir（只把它转发给电机，不写数据库），所以方向可能被
# 网关重启/云端同步重置。为让方向「存得住」，集成把期望值记在 config entry
# options 里，并在网关重连、集成启动时自动重新下发：
#   curtain_dir_overrides: {"<deviceUid>": 0|1}
CONF_CURTAIN_DIR_OVERRIDES = "curtain_dir_overrides"
CONF_CURTAIN_DIR_WATCHDOG = "curtain_dir_watchdog"
SERVICE_REAPPLY_CURTAIN_DIR = "reapply_curtain_direction"

# --- 云端（App）账号 -------------------------------------------------------------
# 有些设备**不在 Zigbee 网关上**，只存在于厂商云端（实测：四合一水处理器
# SHX-ECL1-V1，设备号以 YD 开头）。这类设备只能通过云端 API 读取。
# 同时，云端还保存着每个设备的真实房间名（room_name）、设备名（device_name）、
# 开关哪一路接了普通灯（LI02），以及各品类的云端控制目标（device_id/room_id），
# 可用于：① 自动分房/命名/打标（不覆盖用户手动设置）；② 本地控制失败时快速回退云端。
# 云端登录只有短信验证码一种方式，且**没有 token 刷新接口** —— 过期后必须重新
# 走一次短信登录（集成会触发 HA 的「重新认证」流程）。
CONF_CLOUD_ENABLED = "cloud_enabled"
CONF_CLOUD_MOBILE = "cloud_mobile"
CONF_CLOUD_TOKEN = "cloud_token"
CONF_CLOUD_HOME_ID = "cloud_home_id"
CONF_CLOUD_POLL_INTERVAL = "cloud_poll_interval"
# 自动用云端同步房间、名称与标签（严格不覆盖用户手动修改过的配置）
CONF_CLOUD_SYNC_METADATA = "cloud_sync_metadata"
CONF_CLOUD_SYNC_LABELS = "cloud_sync_labels"
# 持久化的云端元数据缓存：即使退出云端登录（避免和手机 App 抢单会话），
# 已导入的房间、名称和普通灯通道映射也继续保留。
CONF_CLOUD_METADATA = "cloud_metadata"
# 双控制链路：本地网关优先，失败时自动快速回退云端指令
CONF_CLOUD_FALLBACK = "cloud_fallback"
# 手动触发云端元数据同步的服务（支持 dry_run 预览、默认只补空白不覆盖）
SERVICE_SYNC_CLOUD_METADATA = "sync_cloud_metadata"
# 云端前面有 WAF：请求必须伪装成 App 的 User-Agent，否则验证码根本不会发出
CLOUD_AUTH_HOST = "habitat-app-cloud.nanshe-tech.com"
CLOUD_APP_USER_AGENT = "qi xi de/2.7.1 (iPhone; iOS 26.5.1; Scale/3.00)"
# 云端设备变化很慢（TDS、滤芯寿命），没必要频繁轮询
DEFAULT_CLOUD_POLL_INTERVAL = 60
CLOUD_POLL_INTERVAL_CHOICES = [30, 60, 120, 300]
# 云端设备类型代码
CLOUD_WATER_TYPE = "WT"
CLOUD_FLOORHEAT_TYPE = "UH"
# 本地控制快速失败与熔断参数（仅在启用云端回退时缩短控制超时）
LOCAL_CONTROL_CONNECT_TIMEOUT = 1.5
LOCAL_CONTROL_TOTAL_TIMEOUT = 3.5
CIRCUIT_FAILURE_THRESHOLD = 2
CIRCUIT_OPEN_SECONDS = 45.0
# 网关/云端出厂默认名（这些名字在各房间大量重复，需要拼上房间名区分，也用于判定是否「未手动命名」）
GENERIC_FACTORY_NAMES = frozenset({
    "CCT Lights",
    "智能窗帘电机",
    "窗帘电机",
    "五合一面板",
    "单键智能开关",
    "双键智能开关",
    "4键情景开关",
    "1+4面板",
    "传感器",
    "可燃气体传感器",
})

# --- 面板「按键直控继电器」解绑 -------------------------------------------------
# 面板固件里有两套彼此独立的绑定：
#   ① 组绑定     按键 → 向 Zigbee 组发组播命令（ownGroupList）
#   ② 继电器绑定 bindRelayList，按键 → 吸合面板自己的继电器（本地行为）
# 当某面板名下所有组的成员**都不包含它自己**时，说明它的负载是**独立的智能灯控器**
# （常火供电），按键只需发组播；此时如果继电器绑定还在，按键会额外切断灯控器的
# 供电 —— 灯控器靠电容撑几分钟后掉线（表现为「灯忽然不可用」）。
# 把 bindRelayList 写成空数组即可解绑。注意：网关**值没变化就不下发**，所以必须先
# 写一个非空值制造变化，再写空值。
BIND_RELAY_LIST_ATTR = "bindRelayList"
# 解绑要下发「空数组」。注意必须传**字符串** "[]" 而不是 Python 列表：
#   * 传列表：网关能正确下发，但拼 HTTP 响应时会崩（返回 500）——反复触发会把
#     网关的 HTTP 服务压死（实测出现过一分钟不可用）。
#   * 传字符串：返回 200 不崩，同样下发 zgb_val:0，而且**不受「值没变就跳过」
#     限制**（列表写法在数据库里已经是 [] 时会静默不下发）。
# 所以这里用字符串形式。
BIND_RELAY_LIST_NONE = "[]"
CONF_DECOUPLE_PANEL_BUTTONS = "decouple_panel_buttons"
SERVICE_REAPPLY_PANEL_DECOUPLE = "reapply_panel_decouple"
# 诊断：面板的按键分组是否建在它自己所属的网关上（云端/实际网关不一致会导致配置静默失败）
SERVICE_DIAGNOSE_PANEL_BINDINGS = "diagnose_panel_bindings"
# 面板解绑继电器绑定的等待时间（等 Zigbee 网络稳定）
DECOUPLE_DELAY = 20.0
# 五合一传感器 (environmental)
SENSOR_MODELS = ["ZSW5HGJ", "SHC-4J01-SW"]
# 空调、新风、燃气
AC_MODELS = ["FP_1020R", "FP_510R", "FP_510L"]
FA_MODEL = "XF-430"
GA_MODEL = "JT-HS8CG"

# 多键开关：API 中可能表示“第 N 路/按键名称”的 dev_attrs 属性名（{i} 为通道索引，按优先级尝试）
SWITCH_CHANNEL_NAME_ATTR_PATTERNS = [
    "state{i}Name",
    "channel{i}Name",
    "key{i}Name",
    "buttonName{i}",
    "name{i}",
    "channelName{i}",
]
# 按模型为多键开关提供的默认通道名（索引 0 对应 state0；与 App/网关 对齐）
# 网关返回的 model 可能与 App 不同，如五合一面板网关为 ZSW5HGJ、App 为 SHC-8W01-SW
SWITCH_MODEL_CHANNEL_LABELS: dict[str, list[str]] = {
    "SHC-8Q04-SW": ["单键", "情景1", "情景2", "情景3", "情景4"],   # 四加一面板
    "SHC-8W02-SW": ["情景1", "情景2", "情景3", "情景4"],           # 4键快充/情景
    "SHC-8W01-SW": ["按键1", "按键2", "按键3", "按键4", "按键5"],   # 五合一面板 (App 型号)
    "ZSW5HGJ": ["按键1", "按键2", "按键3", "按键4", "按键5"],       # 五合一面板 (网关型号，state0-4)
    "SHC-8Q03-SW": ["S1", "S2"],                                   # 双键
    "SHC-8Q02-SW": ["开关"],                                       # 单键
    "CUN01GJ": ["情景"],                                           # 情景开关
}
# 无匹配时的通用后缀
SWITCH_CHANNEL_FALLBACK = "按键{i}"

# 五合一面板：空调/新风/地暖控制；主面板判定为滤芯或加湿器使用小时非零
PANEL_5IN1_MODELS = frozenset({"ZSW5HGJ", "SHC-4J01-SW"})
PANEL_5IN1_MAIN_ATTRS = ("newWindFilterelementServicehours", "newWindHumidifierServicehours")
FAN_LEVEL_AUTO = 7  # 空调/新风风速 0=关 1-6=档位 7=自动

# 按模型和实际网关 state 编号映射通道名（实测：ZSW5GGJ 的 S1=state1、S2=state6，
# ZSW5BGJ 的 S1=state1，并非从 state0 连续编号）
SWITCH_MODEL_STATE_LABELS: dict[str, dict[int, str]] = {
    "ZSW5GGJ": {1: "S1", 6: "S2", 0: "通道0", 5: "通道5"},
    "SHC-8Q03-SW": {1: "S1", 6: "S2", 0: "通道0", 5: "通道5"},
    "ZSW5BGJ": {1: "S1", 0: "通道0", 2: "通道2", 3: "通道3", 4: "通道4"},
    "SHC-8Q02-SW": {1: "S1", 0: "通道0", 2: "通道2", 3: "通道3", 4: "通道4"},
    "ZWN04GJ": {1: "单键", 0: "通道0", 2: "情景2", 3: "情景3", 4: "情景4"},
    "SHC-8Q04-SW": {1: "单键", 0: "通道0", 2: "情景2", 3: "情景3", 4: "情景4"},
    "ZSW5HGJ": {0: "按键1", 1: "按键2", 2: "按键3", 3: "按键4", 4: "按键5"},
    "SHC-8W01-SW": {0: "按键1", 1: "按键2", 2: "按键3", 3: "按键4", 4: "按键5"},
}
# 各开关型号实际对应物理负载继电器的 state 编号（与云端 LI02 普通灯属性实测对齐）。
# 不在此集合里的 state* 通道（如双键开关的 state0/5、单键开关的 state0/2/3/4）为辅助/非继电器通道，
# 默认禁用以避免产生一堆无用开关实体。
SWITCH_REAL_RELAY_INDICES: dict[str, frozenset[int]] = {
    "ZSW5BGJ": frozenset({1}),
    "SHC-8Q02-SW": frozenset({1}),
    "ZSW5GGJ": frozenset({1, 6}),
    "SHC-8Q03-SW": frozenset({1, 6}),
    "ZWN04GJ": frozenset({1}),
    "SHC-8Q04-SW": frozenset({1}),
}

# 情景/五合一/多合一面板：其上“开关”实体默认在实体注册表中禁用（且隐藏），
# 仅影响新注册实体，不会动老用户已手动启用/调整过的实体。
SWITCH_MODELS_HIDDEN_BY_DEFAULT = frozenset({
    "ZSW5HGJ",      # 五合一面板 (网关型号)
    "SHC-8W01-SW",  # 五合一面板 (App 型号)
    "SHC-8W02-SW",  # 4 键情景
    "ZWN04GJ",      # 四加一面板 (网关型号)
    "SHC-8Q04-SW",  # 四加一面板 (App 型号)
    "CUN01GJ",      # 情景开关 (网关型号)
})
