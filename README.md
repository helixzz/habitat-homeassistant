# 栖息地智能家庭 Home Assistant 集成

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![HA Version](https://img.shields.io/badge/Home%20Assistant-2024.1%2B-green)](https://www.home-assistant.io/)
[![Release](https://img.shields.io/github/v/release/helixzz/habitat-homeassistant)](https://github.com/helixzz/habitat-homeassistant/releases)

简体中文 | [English](./README_EN.md)

将 **栖息地（Habitat）** 全屋智能系统接入 Home Assistant：**本地局域网直连控制**（不依赖云端，响应更快、可对接 HomeKit），并支持可选关联栖息地云端账号，实现**一键自动分房与命名**、**四合一水处理器监测**以及**本地优先 + 云端自动容灾**。

---

## 支持的设备

| 设备 | 支持功能 | 连接方式 |
|---|---|---|
| 色温灯（CCT） | 开/关、亮度、**默认平滑渐变**（支持 `transition` 与直接跳变切换） | 本地（支持云端回退） |
| 智能开关（单键 / 双键） | 普通灯继电器开/关（自动过滤无用按键通道） | 本地（支持云端回退） |
| 电动窗帘 | 开/关/停、开合度、软件反向 & 硬件方向调节 | 本地（支持云端回退） |
| 空调（五合一面板） | 关机/制冷/制热/除湿/自动、目标温度、1–6 档 & 自动风速 | 本地（支持云端回退） |
| 新风与加湿（主面板） | 新风开关/1–6 档/自动（含 **新风档位** 直选实体）、加湿开关 & 湿度目标、滤芯使用小时 | 本地（支持云端回退） |
| 五合一环境传感器 | 温度、湿度、PM2.5、PM10、CO₂、AQI、地暖状态 | 本地 |
| 燃气报警器 | 报警状态、气体浓度 | 本地 |
| 四合一水处理器（`SHX-ECL1-V1`） | 原水/纯水 TDS、流量、用水量、3 级滤芯寿命、硬度等 14 项监测 | 云端 |
| 多网关（主网关 + 子网关） | 自动按设备所属网关路由控制 | 本地 |

---

## 快速安装（推荐 HACS）

无需敲命令，跟着以下 4 步即可完成，后续也能在 HACS 里一键升级：

1. 确保 Home Assistant 已安装 [HACS](https://hacs.xyz/)。
2. 点击下方按钮直接跳转添加仓库（或打开 **HACS → 右上角 ⋮ → 自定义仓库**，粘贴 `https://github.com/helixzz/habitat-homeassistant`，类别选 **集成**）：

   [![添加到 HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=helixzz&repository=habitat-homeassistant&category=integration)

3. 在 HACS 搜索 **栖息地**（Habitat）→ 点击 **下载**。
4. **重启 Home Assistant**。

> 没有安装 HACS？请查看 [手动安装与凭证获取指南](docs/installation.md)。

---

## 快速配置

### 第一步：添加栖息地网关

1. 进入 Home Assistant **设置 → 设备与服务 → 添加集成**。
2. 搜索 **栖息地智能家庭**，按提示填入主网关的 **IP/主机名、UID、API Key、密码**。
   - 不知道怎么找这几项信息？参考 [获取网关凭证（图文步骤）](docs/installation.md#二获取网关-api-凭证uidkey密码)。
   - 家里有多台网关（主+子网关）？添加完成后在集成 **配置** 页面补充子网关即可。

### 第二步：可选——自动同步房间与设备名称

网关本地接口不会返回房间名和灯具自定义名（灯具会统一叫 `CCT Lights`）。如果你家里设备很多、不想手动一个个分类：

1. 进入 **设置 → 设备与服务 → 栖息地智能家庭 → 配置**。
2. 勾选 **启用云端账号**，填手机号并勾选 **立即登录/重新登录云端**，按提示输入短信验证码。
3. 登录成功后，集成会自动把所有设备的**房间（区域）、真实名称、普通灯通道名和标签**对齐好——**严格只补空白，绝不覆盖你已经手动整理过的房间和名称**。

> 💡 **贴心提示**：栖息地云端同手机号会在手机 App 与 HA 间互踢。如果只需要自动分房/命名，同步完一次后**取消勾选云端账号**即可，房间与名称会永久缓存在本地；如果要长期使用水处理器或云端回退，建议在 App 里给 HA 添加一个独立家庭成员手机号。详见 [云端功能指南](docs/cloud.md)。

---

## 进阶文档与专题指南

| 文档 | 内容 |
|---|---|
| 📖 [安装、凭证获取与多网关配置](docs/installation.md) | HACS / 手动安装、网关凭证获取、主子网关、轮询间隔建议 |
| ☁️ [云端同步、水处理器与双控制链路](docs/cloud.md) | 自动分房命名规则、`sync_cloud_metadata` 预览、水处理器 14 项实体、本地/云端双链路容灾 |
| 🪟 [电动窗帘方向调整](docs/curtain.md) | 软件反向 vs 硬件方向（`curtainDir`）、避免两者冲突、命令行工具 |
| 🔘 [智能开关面板与灯控器断电排查](docs/panel-buttons.md) | 按键切电原理、多网关归属诊断、冗余开关实体说明 |
| 🛠️ [常见问题与故障排除](docs/troubleshooting.md) | 连接失败、状态同步、窗帘方向、空调模式、云端验证码等排错 |
| 📝 [完整更新日志](CHANGELOG.md) | 从 `v0.1.0` 到最新版的全部变更记录 |
| 🔧 [开发者参考：网关与云端 API](GATEWAY.md) | 本地 HTTP 接口、Zigbee 映射、云端接口与实测坑记录 |

---

## 许可证

MIT License
