<div align="center">
  <img src="patch/assets/app_icon.png" width="96" alt="Display Helper" />
  <h1>DisplayHelper</h1>
</div>

一个用于 [ok-oldking/ok-wuthering-waves](https://github.com/ok-oldking/ok-wuthering-waves) 的**非侵入式运行时反检测与控制台覆盖层（Clean Overlay）**。

本仓库仅托管覆盖层自身的补丁、启动器、工具脚本与文档，**不直接打包上游大体积素材与源码**；首次安装或更新时，通过 `patch/updater.py` 自动从上游同步运行所需文件并执行自检与回滚保护。

---

## 核心特性

- **零侵入运行时注入**：通过 `stealth_main.py` 在 `ok.OK` 启动前挂载 `patch/` 模块，不修改上游 `src/`、`config.py`、`main.py`，上游更新不会覆盖补丁。
- **身份伪装与痕迹清理**：
  - 随机/中性化窗口标题、日志文件名、Overlay 窗口类与快捷方式名称（默认 `Display Helper`），状态持久化在本地 `configs/identity.json`（不入库）。
  - 禁用上游遥测、启动更新检查、桌面/开始菜单自动快捷方式与全局互斥体临时文件。
- **采集与输入层增强**：
  - 采集链支持 `DXGI` / `WGC` / `WGC_HDR` / `DesktopBitBlt` / `BitBlt_RenderFull` 自动回退与 HDR 适配（`patch/capture_dxcam.py`）。
  - 输入层支持硬件 `HID`（Arduino Pro Micro）与 `SendInput` 降级，支持点击/延迟拟人化抖动（`patch/input_hid.py`、`patch/humanize.py`）。
- **独立控制台与内嵌页面**：
  - `launcher.py` 提供独立的 PySide6 控制台（状态监控、一键启动/停止、自检、审计、上游更新、Stealth 设置）。
  - `patch/console_page.py` 与 `patch/echo_builds_page.py` 在主程序内提供控制台与声骸配装页。
- **安全增量更新**：
  - `patch/updater.py` 默认通过 GitHub 单包归档（`master.zip`）在本地比对 git blob SHA-1，避免触发 GitHub API 60 次/小时限流；更新前自动备份至 `.update_backup/`，更新后自动运行 `patch/selfcheck.py`，失败则整批回滚。

---

## 目录结构

```text
.
├─ 启动.bat                     # 唯一日常入口（以 -OO 无黑框拉起 launcher.py）
├─ launcher.py                  # PySide6 独立控制台
├─ stealth_main.py              # 覆盖层主入口（挂接 patch/* 后启动 ok-ww）
├─ requirements-stealth.txt     # 覆盖层额外依赖（dxcam 等）
├─ patch/                       # 运行时补丁模块、selfcheck、audit、updater、Arduino HID 固件
├─ tools/                       # 安装依赖、更新、自检、审计、桌面快捷方式、便携版打包脚本
├─ NOTICE.md                    # 上游版权归属与修改说明
└─ LICENSE.txt                  # GNU AGPL-3.0 许可证
```

运行时由 `tools\安装依赖.bat` / `patch/updater.py` 自动拉取并受 `.gitignore` 忽略的上游目录：
`src/`、`assets/`、`i18n/`、`icons/`、`config.py`、`main.py`、`requirements.txt`、`pyproject.toml`。

---

## 快速开始

### 1. 终端用户（推荐：直接下载 Release）
在 GitHub Releases 下载以下任一产物，无需手动配置 Python 环境或双击 `.bat`：
- **`DisplayHelper-vX.Y.Z-setup.msi`**：免提权每用户安装包（安装至 `%LocalAppData%\DisplayHelper` 并创建桌面/开始菜单快捷方式，支持控制面板干净卸载）。
- **`DisplayHelper-vX.Y.Z-portable.zip`**：绿色便携压缩包，解压后直接双击 **`DisplayHelper.exe`**（原生 C# WinExe 启动器，无黑框、无 PyInstaller/Nuitka 壳）。

### 2. 从源码运行（开发者）
1. 安装 **Python 3.12 或 3.13**（安装时勾选 `Add python.exe to PATH`）。
2. 双击运行 `tools\安装依赖.bat`：
   - 自动创建 `.venv`
   - 若尚未拉取上游文件，自动执行 `patch\updater.py --init` 拉取上游运行文件
   - 安装 `requirements.txt` 与 `requirements-stealth.txt`
3. 如需镜像加速，可在运行前设置环境变量：
   ```powershell
   $env:OKWW_GITHUB_PROXY = "https://ghproxy.net/"
   ```
4. 运行 `pwsh -File tools\build_exe.ps1` 可编译原生 `DisplayHelper.exe`（或直接双击 `启动.bat`）。

### 3. 日常启动与更新
- **启动**：双击 `DisplayHelper.exe`（或 `启动.bat` / `tools\创建桌面快捷方式.bat` 生成的桌面快捷方式）。
- **更新上游**：双击 `tools\更新.bat`（或在控制台点击「更新」），仅同步变更代码并自动执行 `patch/selfcheck.py`（64 项自检），不通过自动回滚。
- **自检 / 审计**：在控制台点击对应按钮，或运行 `tools\自检.bat` / `tools\审计.bat`。

### 4. 本地打包便携版与 MSI
```powershell
pwsh -File .\tools\build_exe.ps1
pwsh -File .\tools\打包便携版.ps1
# 如本机已安装 WiX v4/v5 (dotnet tool install --global wix)：
pwsh -File .\tools\build_msi.ps1 -Version 1.0.0
```
产物默认输出至 `.\dist\`（已纳入 `.gitignore`，自动剔除 `configs/`、`logs/`、`screenshots/`、`cache/` 等本机隐私/运行数据）。推送 `v*` 标签到 GitHub 时，`.github/workflows/release.yml` 会自动构建并发布 `.zip` 与 `.msi`。

---

## 开源协议与免责声明

- 本项目遵循与上游一致的 **GNU Affero General Public License v3.0 (AGPL-3.0)**，详见 [LICENSE.txt](LICENSE.txt) 与 [NOTICE.md](NOTICE.md)。
- 本软件仅供个人学习与技术研究使用，严禁用于任何商业或盈利目的。使用第三方自动化工具可能违反游戏运营方条款并存在账号风险，使用者需自行承担全部责任。
