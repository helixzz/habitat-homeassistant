# 栖息地 / 飞比（FBee）网关本地 API 参考

本文件记录在逆向与调试过程中实测确认的网关行为，供后续维护参考。
对应网关：`SHC-2G01-SW`（飞比 FBee 方案，南社科技 / 栖息地贴牌），固件 `DS1.5.3`。
所有结论均来自抓取网关自身日志（`/gateway/loggerpush`）与逐条实验，**不是厂商文档**。

> ⚠️ 本文件里的地址、UID、密钥都是示例，请以你自己的网关注册信息为准。

---

## 1. 本地 HTTP 接口

网关 `80` 端口是**无鉴权**的本地控制接口（[见第 6 节](#6-安全注意)），服务端为 `simple-http-server/0.12.2`（HTTP/1.1）。

> ⚠️ **Keep-Alive 断连坑（实测）**：`simple-http-server/0.12.2` 响应**不返回 `Connection: close`，但实际会在请求后关闭 TCP 连接**。若客户端启用连接池复用连续发两次 `POST`，第二条请求会直接抛 `aiohttp.ServerDisconnectedError`！请求务必带上 `Connection: close`。

请求体统一为：

```json
{
  "accessID": "FBee.key",
  "key": "<应用 key，固定值>",
  "ver": "1.0",
  "uid": "2G01_00000001",
  "pwd": "<网关密码>",
  "params": { }
}
```

接口按**基址**分成四组：

| 基址 | 接口 | 说明 |
|---|---|---|
| `/gateway/` | `getgatewayproperties` | 网关属性（含 `gatewayPwd`、`gatewayId`） |
| | `login` | 登录（实际不校验） |
| | `getgatewaydevice` | **全部设备 + 全部属性**（约 85 KB） |
| | `setDeviceAttribute` | 写设备属性（见第 3 节） |
| | `loggerpush` | 拉取网关内部日志压缩包（最重要的调试手段） |
| | `setpermitjoin` | 允许设备入网 |
| | `deldevice` | 删除设备 |
| | `find` / `reboot` / `enablessh` / `localupgrade` / `triggerUpgrade` / `checkUpgrade` | 寻找 / 重启 / 开 SSH / 升级 |
| | `setbase` / `setnetwork` / `setother` | 网关自身配置 |
| `/group/` | `getall` / `add` / `del` / `exec` | Zigbee 分组 |
| `/autoscene/` | `getall` / `add` / `del` / `exec` / `setstate` | 自动化场景 |
| `/defense/` | `getall` / `setstate` | 安防 |

**注意**：`/gateway/group_getall` 不存在（404），分组必须走 `/group/getall`。
`/group/*` 用 JSON 提交正常，用表单编码会 500（`'NoneType' object has no attribute 'get'`）。

### 允许设备入网

```bash
curl -s -X POST http://<网关IP>/gateway/setpermitjoin \
  -H 'Content-Type: application/json' \
  -d '{"accessID":"FBee.key","key":"<key>","ver":"1.0","uid":"<uid>","pwd":"<pwd>",
       "params":{"childGatewayId":"<uid>","state":1,"time":60}}'
```

- 不带 `params` 会返回 **403 Forbidden**（看起来像鉴权失败，其实是缺参数）
- `time` 被固件**钳死在 60 秒**，要长时间配网必须每 <60 秒续开一次
- 是否生效看网关日志：`permit join status` 与 `permit time 60`

---

## 2. 属性名 → 设备侧的映射

网关用**两套互不相干的处理器命名**，判断「某个属性能不能真正下发到设备」时必须两套都找：

| 命名 | 所在文件 | 含义 | 例子 |
|---|---|---|---|
| `privAttr_<名字>_down` | `privAttr_*.c` | 厂商私有属性下行 | `privAttr_state0_down` |
| `attr_set_<名字>` | `mAttr_down.c` | **模型属性下行** | `attr_set_curtain_dir`、`attr_set_bindRelayList` |

> 只搜 `privAttr_*` 会得出「该属性不可写」的**错误结论** —— 我在 `bindRelayList` 上就栽过这个跟头。

判断某个属性是否有下发能力，还可以看日志里有没有这行：

```
(model.c:3752) the dev index for attr <名字> is <索引>
```

`-1` 表示模型层没有该属性的设备侧映射。

---

## 3. `setDeviceAttribute` 的行为

```bash
curl -s -X POST http://<网关IP>/gateway/setDeviceAttribute \
  -H 'Content-Type: application/json' \
  -d '{"accessID":"FBee.key","key":"<key>","ver":"1.0","uid":"<uid>","pwd":"<pwd>",
       "params":{"childGatewayId":"<uid>","deviceUid":"<设备IEEE>",
                 "dev_attr":{"name":"<属性名>","value":<值>}}}'
```

### 3.1 值没变化就不下发

**网关会拿新值和数据库里已有的值比较，相同则不产生任何下行**（日志里连 `attr_set_*` 都不会出现）。
所以「写一个等于当前值的值」是**静默无效**的 —— 调试时极易误判。

### 3.2 传数组会让网关崩

以 `bindRelayList`（取值是数组）为例：

| 传法 | HTTP 响应 | 是否下发 | 备注 |
|---|---|---|---|
| JSON 数组 `[]` / `[1,2,3,4]` | **500** | ✅ 会 | 网关解析正确、也真的下发了，但**拼响应时崩**；反复触发会**压死 HTTP 服务**（实测约 1 分钟完全无响应、之后自愈）。而且受 3.1 影响，值没变就静默跳过 |
| 字符串 `"[]"` | **200** | ✅ 会 | 解析路径不同（日志出现 `wrong json array data!`），**固定下发 `zgb_val:0`**，不受 3.1 限制，一条请求即可 ✅ |
| 字符串 `"[1,2,3,4]"` | **200** | ⚠️ 下发的是 `0` | 字符串形式无法表达非空数组 |

**结论**：需要把数组属性清零时，传字符串 `"[]"`；需要设成非空数组时无安全写法（用数组形式但控制频率）。

日志证据：

```
(mAttr_down.c:3419) attr_set_bindRelayList starts...
(mAttr_down.c:3442) buf: []
(mAttr_down.c:3447) zgb_val:0
(common.c:189) Gw[2G01_00000001]Sd[13] Send:15 00 42 01 42 25 FE 8D 0C 02 4F 68 01 00 FB 05 00 02 20 01 00
```

### 3.3 关键属性清单（实测）

| 属性 | 类型 | 可下发 | 说明 |
|---|---|---|---|
| `state0`…`state6` | int | ✅ | 面板各路继电器 / 开关通道 |
| `curtainDir` | int | ✅ | 窗帘电机方向（0 正常 / 1 反向），**电机内**存储，网关不持久化 |
| `curtainLevel` | int | ✅ | 窗帘位置，**原始 0–255**，0=全开、255=全关（与 HA 语义相反） |
| `bindRelayList` | **数组** | ✅（见 3.2） | **按键输出绑定表** —— 按键有没有输出、输出到哪几路。⚠️ **空数组 = 按键完全没有输出**（不只是不驱动继电器，连 Zigbee 组播控灯也一起失效，按键变死键，只能恢复出厂设置恢复）。它**不是**「按键→继电器」的独立开关 |
| `ownGroupList` | 数组 | ❌ 只上行 | 按键绑定的 Zigbee 组；要改只能通过 `/group/add` 重新下发 |
| `LCsetDirection` / `LCcurrentDirection` | int | ❌ 只上行 | 本地控制方向相关，实测两种工作模式下都是 `0`，与按键行为无关 |
| `levelMixColorTemp` / `stateOffset` / `sectionNums` | int | — | 描述性字段 |
| `startLoopLctLighting` | int | ✅ | **固件原生循环调光启动**：`0`=向上变亮，`1`=向下变暗；恒定速率约 `85/s`（`0→255` 约 3 秒）。**不会自己停**，走到顶/底会折返，必须配合 `stopLoopLctLighting=1` 停止 |
| `stopLoopLctLighting` | int | ✅ | **停止循环调光**：写 `1` 立即停在当前亮度并上报（灯静止时无副作用） |
| `newWindState` / `newWind11Fanlevel` / `newWindHumidifierState` | int | ✅ | 主五合一面板全屋新风控制：`newWindState` (`0`/`1`) 开关，`newWind11Fanlevel` (`1`~`6` 手动档位，`11` 自动挡)，`newWindHumidifierState` (`0`/`1`) 中央加湿开关。⚠️ `newWindMode` 与自动风速无关（实测自动挡时主面板 `newWindMode=1`、副面板 `2`），切自动不要写 `newWindMode=2` |
| `airCondState` / `airCond3Mode` / `airCond11Fanlevel` | int | ✅ | 五合一面板空调：`airCondState` (`0`/`1`)，`airCond3Mode` (`0`=水机自动, `1`=制冷, `2`=制热, `3`=除湿)，`airCond11Fanlevel` (`0`=关, `1`~`6`=档位, `11`=自动) |
| `devName` / `devRSSI` / `sceneState*` / `sceneLp*` | — | ❌ 只上行 | 状态上报 |

> 读取这些属性时，网关的 `getgatewaydevice` 对数组属性会**返回一个指针数值**（不是数组内容），别被误导 —— 数组真实值要从日志里的设备上报报文看。

---

## 4. 面板按键：完整机制与正确配置（已实测验证）

### 4.1 一个按键能做的三件事

| # | 行为 | 依据字段 |
|---|---|---|
| ① | **直接吸合面板自己的继电器** | `bindRelayList` 里列出了该继电器时 |
| ② | **向某个 Zigbee 组发组播**（控制智能灯） | `ownGroupList` + 该组必须在**面板所在的那张 Zigbee 网络**里 |
| ③ | 把按键事件上报给网关 | `stateN` / `sceneLpStart*/End*` |

出厂默认是 ①。②需要额外配置（见 4.3）。

### 4.2 `bindRelayList` = 按键的**输出绑定表**

| 值 | 实际行为 |
|---|---|
| `[1,2,3,4]` | 按键**直接驱动自己的继电器** → 负载（灯控器）会被切断供电 ✗ |
| `[]`（空数组） | 按键**不驱动继电器**，改用 ② 的组播控制智能灯 ✅ |

> ⚠️ **顺序很重要**：写 `[]` 之前必须确保**组是有效的**（组在面板所在的 Zigbee 网络里、成员已注册）。
> 如果组是坏的，写 `[]` 之后按键会变成**哑键**（既不切继电器、也不发组播）—— 实测踩过这个坑。
> 恢复方式：重新配网、或在 App 里重新保存一次配置。

### 4.3 正确配置步骤（本项目实测有效）

以「双键开关 → 控制房间的智能灯（色温灯），且不再切断灯控器供电」为目标：

1. **确认面板挂在哪台网关**（`childGatewayId` 字段，见 4.4 的陷阱）
2. **在面板所在的那台网关上建组**：`POST /group/add`
   - `name`: `gn_<homeId>_<roomId>_<sectionOrder>`
   - `members`: `[{"gatewayId": "<该网关UID>", "deviceUid": "<灯>", "index": -1}]`
     （成员对象的字段是 **`gatewayId`**，不是 `childGatewayId`；漏了 `index` 会 400）
   - `belongToDevSection`: `{"deviceUid": "<面板IEEE>", "sectionOrder": N}`
   - 建组成功后 `ownGroupList` 会显示该组名，且网关会向相关设备发送 Zigbee 帧（日志可见 `Send:34 00 05 03...`）
3. **验证组播可用**：`POST /group/exec {"name": "<组名>", "state": 0|1}` → 组成员灯应正确响应
4. **最后**写 `bindRelayList = "[]"`（**字符串**形式，见 3.2）→ 面板日志出现
   `attr_set_bindRelayList` / `zgb_val:0` + 一个 `Send:15 ...` 帧

实测结果：按键**正确控制全部灯具**，而**面板继电器状态全程不变**（`state0/1/5/6` 恒定）。

### 4.4 ⚠️ 隐藏陷阱：云端记录的网关 ≠ 实际网关

本项目的核心坑：**云端给每台设备记了一个「所属网关」，配置下发只发给那台网关。**

如果设备实际挂在另一台网关上（重新配网、网络变化、装机时配对到另一台等），会出现：

| 现象 | 原因 |
|---|---|
| 云端**能读到**设备状态 | 主网关的设备列表**包含子网设备**，云端从主网关读到 |
| App 里**保存配置转圈 10 秒后失败** | 云端把命令发给了它**以为**的那台网关 → 那台没有该设备 → 超时 |
| 设备永远停留在**出厂行为** | 装机时的配置**从未到达**设备 |

**判定方法**：对比
- 云端 `getDeviceInfo` 的 `gateway_number`
- 本地两台网关 `getgatewaydevice` 里该设备的 `childGatewayId`

**修复**：把设备**重新配网到云端记录的那台网关**（让现实匹配云端），此后配置即可正常下发。

> 排查时的一个有力旁证：拿**同一台网关上另一台设备**做对照命令（例如开关一盏灯）。
> 如果它能成功，说明那条云→网关→设备的下发链路是通的，问题就出在那台设备的**网关归属记录**上。

## 5. 分组（Zigbee 组）

```json
{
  "name": "gn_<homeId>_<roomId>_<序号>",
  "order": 1,
  "imgOrder": 0,
  "members": [ { "childGatewayId": "...", "deviceUid": "..." } ],
  "belongToDevSection": { "deviceUid": "<面板IEEE>", "sectionOrder": 1 }
}
```

- `POST /group/add` 用来**新建或重存**分组；重存时会**把绑定重新下发给面板** —— 这也是「固件更新清掉面板本地组绑定」后唯一能修复的手段
- **必须带 `belongToDevSection`**：漏掉会把该按键的归属清空（我在调试时踩过，把主卧的绑定弄丢过）
- 组名格式：`gn_<homeId>_<roomId>_<sectionOrder>`
- 面板上报的 `ownGroupList` 形如 `[{"sectionOrder":1,"groupName":"gn_..."}]`，`groupName` 为空串表示该按键**没有组绑定**

---

## 6. 安全注意

- **本地 API 没有真正的鉴权**：`pwd` 填错、甚至不填，`getgatewaydevice` 依然返回完整设备列表（含设备密钥类字段）
- `getgatewayproperties` 会直接返回 `gatewayPwd` 明文
- `enablessh` 可开启网关 SSH
- 因此**不要把网关暴露到公网**；如需远程访问请走 VPN / 反向代理 + 额外鉴权

---

## 7. 云端连接

### 7.1 网关自身的长连接（仅记录）

| 用途 | 地址 |
|---|---|
| 主网关长连接 | `v2.fbeecloud.com:18090`（`Account=<网关ID> Passwd=<网关密码>`） |
| 子网关长连接 | `zzz.com:18090` |
| MQTT | `iot-mqtts-cn-north-1.nanshe-tech.com` |
| OTA | `https://ota.nanshe-tech.com/ota/fiveinone/<型号>/update.json` |

云端下行与本地 API 走**同一个属性处理器**（`gm_down_dev_set_attr`），所以云端理论上能改任何一个本地能改的属性 —— 包括 `curtainDir`。

### 7.2 App / 云端 REST API（集成已使用）

有些设备**根本不在网关上**，只在云端有记录 —— 实测的就是**四合一水处理器**
（`SHX-ECL1-V1`，设备号以 `YD` 开头，`product_type_code = WT`）。这类设备只能走云端。

| 项目 | 值 |
|---|---|
| 云端主机 | `https://habitat-app-cloud.nanshe-tech.com` |
| 证书 | DigiCert `*.nanshe-tech.com`，**有效**，不需要关闭 TLS 校验 |
| 认证方式 | 只有短信验证码；token 在**响应头** `token`，之后放请求头 |
| token 刷新 | **没有** —— 过期只能重新短信登录 |
| 必带请求头 | `User-Agent: qi xi de/2.7.1 (iPhone; iOS 26.5.1; Scale/3.00)` |

> ⚠️ **User-Agent 是硬要求**：云端前面有阿里云 WAF。不带 App 的 UA 时，`sms_code`
> 接口会返回 `{"result_code":0,"data":true}` —— **看起来成功，但验证码根本不会发出**。
> 第一次实测时就在这上面卡了很久（发了 8 次一条都没收到）。

接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/app-apis/user/v1/im/sms_code?mobile=<手机号>` | 请求验证码（免鉴权） |
| POST | `/app-apis/user/v1/login/sms_code_login` | body `{"credential":"<验证码>","identifier":"<手机号>"}`，token 在响应头 |
| POST | `/app-apis/user/v1/search/{home_id}/searchDeviceConditionByHome` | body `{"room_ids":[],"product_type_list":[]}`，一次拿全屋设备；`product_type_list` 可为 `["WT"]` 等 |
| GET | `/app-apis/device/v1/{home_id}/{room_id}/{device_id}/getDeviceInfo` | 单台设备详情（含全部属性） |
| POST | `/app-apis/user/logout` | 注销 |

响应约定：业务成功 `result_code: 0`；失败 `result_code: 1` + `message`；鉴权失效是 **HTTP 401**。
设备属性在 `data[].deviceInfo.list[].productTypeNodeAttrInfoList[]`，每项有
`node_attr_name` / `value` / `describe` / `node_attr_control_cd`。

### 7.3 `control_cd`：用它能判断属性可写性

| 值 | 含义 | 实测对照 |
|---|---|---|
| `1` | 只读上报 | 水处理器的全部 16 个属性 |
| `3` | 可读可写 | 灯的 `state` / `level` / `colorTemp`；面板的按键事件 |

所以看到 `control_cd=1` 就不要再去找控制命令了 —— 厂商没开放。

### 7.4 四合一水处理器属性表（`SHX-ECL1-V1` / `WT01`）

| 属性 | 含义 | 单位/换算 |
|---|---|---|
| `ro_rwq` | RO 原水 TDS | 0~999 |
| `ro_pwq` | RO 纯水 TDS | 0~999 |
| `ins_fr` | 软水瞬时流量 | 原始值 ×0.01，单位 立方 |
| `pw_ifr` | RO 净水瞬时流量 | 原始值 ×0.1，单位 升 |
| `rw_pc` | 软水剩余制水量 | ×0.01 立方 |
| `total_wcs` | 软水总用水量 | ×0.01 立方 |
| `wpfe_pct` / `pce_pct` / `rof_pct` | 净化滤芯 / 后置活性炭 / RO 滤芯 寿命 | % |
| `rw_hardness` | 原水硬度 | mg/L |
| `running_state` | 运行状态 | 原始值（手册列出 7 个工艺阶段：净水软水供水、净化滤芯反洗、软化滤芯反洗、吸盐慢洗、软化滤芯正洗、盐箱补水、净化滤芯正洗；**数值到阶段的映射未确认**） |
| `regrn_interval` | 软水再生间隔 | 天 |
| `regrn_time` | 软水再生时间 | 字符串 `"时 ; 分"` |
| `notice` | 告警文本 | 空表示无告警 |

设备自带的 `product_manual_url` 指向产品手册 PDF，单位与换算都以它为准。

### 7.5 云端控制接口（双链路回退已接入）与地暖说明

当本地网关控制超时/失败且启用了双控制链路时，集成按以下已验证的云端接口回退：

| 品类 | 云端 POST 路径 | 属性与换算 |
|---|---|---|
| 色温灯 / 普通灯（`LI01`/`LI02`） | `/app-apis/device/v1/lamp/colorTemperature/state_command` | `state`: `"1"` / `"0"`（`LI02` 虽以 `state1`/`state6` 上报，写入仍用 `state`） |
| 色温灯亮度 | `/app-apis/device/v1/lamp/colorTemperature/levelMixColorTemp_command` | `levelMixColorTemp` & `current_value`: `"1"`–`"100"`（由本地 `0–255` 换算） |
| 窗帘开关/停 | `/app-apis/device/v1/curtain/state_command` | `state`: `"1"`开 / `"0"`关 / `"2"`停 |
| 窗帘位置 | `/app-apis/device/v1/curtain/level_command` | `level`: `"0"`–`"255"`（与网关 `curtainLevel` 一致） |
| 空调开关/温度/风速 | `/app-apis/device/v1/airConditioning/aircond_{state,temp,fanLevel}_command` | 温度 ×10；风速 `"1"`–`"6"`，自动 `"11"` |
| 新风开关/风速/湿度 | `/app-apis/device/v1/newWind/state_command`；`NewWind/fanLevel_command`；`NewWind/setHumi_command` | ⚠️ 大小写敏感；湿度传整数 ×10 |

- **单会话注意**：同一手机号在手机 App 和 HA 同时登录会互踢；长期用云端水处理器或双链路建议在 App 里为 HA 添加一个独立家庭成员账号。
- **地暖（`UH01` / `8DO`）**：云端记录包含两个 `control_cd=3` 属性：`homeFloorheatState`（地暖全局开关）与 `anti_freeze_state`（地暖低温防冻开关）。集成目前只读暴露这两个状态（本地 `homeFloorheatState` + 云端 `anti_freeze_state`），因云端写接口路径尚未抓包验证，暂不猜测写入。

---

## 8. 调试方法

网关自带日志推送，是最有效的排障手段：

```bash
curl -s -X POST http://<网关IP>/gateway/loggerpush \
  -H 'Content-Type: application/json' \
  -d '{"accessID":"FBee.key","key":"<key>","ver":"1.0","uid":"<uid>","pwd":"<pwd>","params":{}}' \
  -o log.gz && tar tzf log.gz
```

关键日志文件：

| 文件 | 内容 |
|---|---|
| `tmp/elog_py/elog_py.log` | 网关主逻辑（属性下行、Zigbee 帧收发、上报） |
| `tmp/elog_GM.log` | 设备模型层 |
| `tmp/elog_sm/elog_sm.log` | Zigbee 协议栈（配网、组、绑定） |

常用检索关键词：

```
attr_set_<属性名>        # 属性下行处理器被调用
privAttr_<属性名>_down   # 私有属性下行处理器
the dev index for attr   # 该属性是否有设备侧映射（-1 = 没有）
Send:15                  # 发往 Zigbee 模块的帧
zgb_up_<属性名>          # 属性上行
permit join              # 配网状态
```

---

## 9. 其它实测坑

- `pkill -f` 会误杀自己的 shell，杀进程请用 PID
- 大量并发写属性（例如穷举 7000 个候选属性名）会把网关 HTTP 服务压到无响应，通常一分钟左右自愈
- 主网关的 `getgatewaydevice` **已经包含子网关下的设备**，遍历两台网关时要按 `deviceUid` 去重
- 网关判设备离线有明显延迟（面板继电器断开供电后，灯控器约 **7 分钟**才变 `online=false`），短时间采样会得出错误结论

---

## 10. ⚠️ 不要把网关的 HTTP API 拉太频繁 —— 会让**全屋开关「失灵」**

**实测（本项目的真实事故）**：高频/并发调用 `getgatewaydevice`（每次约 85 KB）会占满网关 CPU，
进而**饿死它的 Zigbee 协调器**。表现是：

- **全屋面板按键、开关全部没有反应**（按键后灯不响应，但设备在网关里显示 `online=True`）
- 同时 HA 侧出现大量 `Connection reset by peer` / `Cannot connect to host 192.168.1.100:80` /
  `API request timeout`（实测一次事故里积累了 **93 次**，另一次 `Gateway returned no devices`）

**这不是设备损坏，负载一撤就自动恢复。**

复现条件（事故当时的实际负载）：3 秒一次的轮询脚本 × 双网关各拉一遍 ≈ **3.3 MB/分钟**，
再叠加一次 3900 条属性的写入穷举；持续十几分钟即出现上述现象，脚本停掉后立即恢复。

**安全做法**：

| 做法 | 说明 |
|---|---|
| 轮询间隔 ≥ **15 秒** | 集成默认值。选项里的 **5 秒档属于激进设置**，不建议长期使用 |
| 不要同时开多个「轮询设备列表」的脚本 | 每个脚本都在拉完整的 85 KB 设备表 |
| 需要高频观测时缩小范围 | 只查你关心的少数设备，而不是每次拉全表 |
| 调试脚本之间留出间隔 | 写完属性后 sleep 几秒再拉状态 |

> 排查此类问题时，先看 HA 日志里有没有 `Connection reset by peer` / `Gateway returned no devices`
> —— 有的话基本可以确定是网关被 HTTP 请求压住了，而不是 Zigbee 设备或配置出了问题。

