# 日程台 (ScheduleDesk)

Windows 原生桌面日程调度与多渠道跟进工具：采用 **WPF（.NET 8）** 作为原生桌面界面，搭配 **Python 3** 本地服务与 **Node.js（Baileys）** WhatsApp 桥接，实现 Google Sheets 场次读取、定时/手动发送、群内交互式登记与统计报告。

---

## 核心功能

- **多渠道定时与手动发送**：按 `13h` / `18h` / `21h30` 时段配置发送计划，支持 WhatsApp、Telegram 或双渠道投递，内置去重与失败补发机制。
- **群内互动登记与自动回填**：支持 WhatsApp 投票与 Telegram 按钮向导式登记，自动写回对应的 Google Sheets 日期分表并支持锁表重试。
- **参与记录刷新与统计报告**：自动或手动同步参与时长，支持 21h30 跨表转移及场次报告、日报、周报预览与发送。
- **可插拔本地词汇表**：内置中性通用词库（`terminology.example.json`），支持在设置页导入/导出本地自定义 JSON 词汇表并随时恢复默认。
- **本机安全与自动备份**：在 Windows 上使用 DPAPI（`CurrentUser`）加密保存凭据，桌面端与本地服务通过每会话随机令牌通信，并每日自动生成脱敏本地备份。

---

## 目录结构

```text
├── desktop-native/            # WPF (.NET 8) 原生桌面端源码与主题
├── whatsapp-bridge/           # Node.js Baileys WhatsApp 本地桥接服务
├── app.py                     # Python 本地 HTTP API、调度器与表格同步服务
├── security_vault.py          # Windows DPAPI 本机凭据加密模块
├── terminology.example.json   # 通用默认词汇表模板
├── config.example.json        # 配置文件结构示例（不含敏感信息）
├── .env.example               # 可选运行环境变量模板
├── build_windows.cmd          # Windows 一键打包脚本（生成独立发布包）
└── run.cmd                    # 启动已构建的本地桌面端
```

---

## 快速开始

### 直接使用（推荐）

前往 [GitHub Releases](https://github.com/Alex97FR/ScheduleDesk/releases) 选择以下任一方式运行（均已内置全部依赖，无需提前安装 Python、Node.js 或 .NET）：

- **标准安装版（推荐）**：下载 **`ScheduleDesk-Setup-vX.Y.Z.exe`**，按向导免管理员权限安装到当前用户目录，自动创建桌面/开始菜单快捷方式并支持控制面板标准卸载；覆盖安装即可升级并保留本机数据。
- **绿色免安装单文件版**：下载 **`ScheduleDesk.exe`**，双击即可运行（首次运行自动校验并在 `%LOCALAPPDATA%\ScheduleDesk\bundle\` 准备环境，后续秒开）。

### 环境要求（从源码构建）

- **操作系统**：Windows 10 / 11
- **构建依赖**：Node.js 20+、Python 3.10+、.NET 8 SDK、.NET 8 Desktop Runtime 与 Inno Setup 6

### Google OAuth 配置

- **首次点击「连接 Google」直接导入**：未检测到凭据时，程序会弹出文件选择框，选中从 Google Cloud Console 下载的 **桌面应用（Desktop app）** `credentials.json` 即可自动保存并打开授权页（也可在「设置与备份 → Google 授权凭据」导入，切勿提交到仓库）。
- **团队内部分发免配置打包**：管理员可在本地运行 `build_team_windows.cmd` 将本机 `credentials.json` 私密打入 `dist-team\` 私有安装包（该目录已被 `.gitignore` 严格隔离，不会上传到公开仓库），成员安装后直接点击「连接 Google」登录各自账号即可。

### 从源码构建与运行

```cmd
:: 1. 打包公开干净版（dist-native\ScheduleDesk-Setup-v1.0.4.exe 与 ScheduleDesk.exe）
build_windows.cmd

:: 2. 打包团队私有免配置版（仅本地输出至 dist-team\，切勿公开上传）
build_team_windows.cmd
```

首次启动后，可在窗口右上角点击「连接 Google」完成浏览器 OAuth 授权，并在「WhatsApp」与「设置与备份」页面完成账号扫码或 Telegram Bot 配置。

### 运行测试

```cmd
:: Python 后端与安全测试
.build-venv\Scripts\python.exe -m unittest test_delivery_channels.py

:: WhatsApp 桥接单元测试
node --test test_whatsapp_polls.mjs

:: 桌面端编译与冒烟验证
dotnet build desktop-native\ScheduleDesk.Desktop.csproj -c Debug --no-restore
desktop-native\bin\Debug\net8.0-windows\ScheduleDesk.App.exe --smoke-test
```

---

## 自定义词汇与隐私隔离

- 仓库仅提供中性的 `terminology.example.json` 与 `terminology.private.example.json` 作为模板。
- 个人/组织专属词汇表请在软件「设置与备份 → 词汇表」中导入，文件仅保存在本机数据目录；工作区内的 `*-我的词汇表.json`、`terminology.json`、`terminology.private*.json`（示例模板除外）及词汇说明文档均已通过 `.gitignore` 隔离，不会被提交到公开仓库。

---

## 安全与使用说明

- **切勿分发敏感数据**：发布或分享代码时，请勿附带 `credentials.json`、`token.json`、`config.json`、`whatsapp-auth/` 或 `runtime/` 数据。
- **接口与权限说明**：程序仅绑定 `127.0.0.1` 回环地址并禁用系统代理；Baileys 为非官方 WhatsApp Web 协议库，请仅在授权群组中使用并遵守平台服务条款。
