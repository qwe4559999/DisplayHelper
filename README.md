<div align="center">
  <img src="patch/assets/app_icon.png" width="84" alt="Display Helper" />
  <h1>Display Helper</h1>
  <p>面向 <a href="https://github.com/ok-oldking/ok-wuthering-waves">ok-wuthering-waves</a> 的非侵入式运行时覆盖层与原生启动器（DXGI 采集 · 硬件 HID · Qt 控制台 · MSI 安装包）。</p>
  <p>
    <a href="https://github.com/qwe4559999/DisplayHelper/releases/latest"><strong>下载最新版（.msi / .zip）</strong></a>
    ·
    <a href="NOTICE.md">版权与修改说明</a>
    ·
    <a href="LICENSE.txt">AGPL-3.0</a>
  </p>
</div>

---

## 快速开始

- **安装包（推荐）**：在 [Releases](https://github.com/qwe4559999/DisplayHelper/releases/latest) 下载 `DisplayHelper-vX.Y.Z-setup.msi`，双击免提权安装至 `%LocalAppData%\DisplayHelper` 并自动创建桌面与开始菜单快捷方式。
- **绿色便携版**：下载 `DisplayHelper-vX.Y.Z-portable.zip`，解压后直接双击 **`DisplayHelper.exe`** 启动（原生 C# WinExe，无黑框、无 PyInstaller 壳）。
- **保持同步**：日常在软件内「运行概览 → 更新」或双击 `tools\更新.bat` 即可增量同步上游更新，自动执行自检并在失败时回滚。

## 核心特性

- **非侵入式覆盖层**：所有补丁均在运行时挂载，不修改上游 `src/` / `config.py` / `main.py`，上游更新不覆盖配置与补丁。
- **采集与输入增强**：支持 `DXGI` / `WGC` / `DesktopBitBlt` 自动回退与 HDR 适配，支持硬件 HID（Arduino）与 `SendInput` 降级及拟人化抖动。
- **原生 Qt 控制台与声骸工坊**：内嵌运行状态健康卡、一键自检/审计/更新，以及统一的声骸配装与强化策略面板。
- **身份与痕迹隔离**：窗口标题、日志文件名、快捷方式与 Overlay 类名统一中性化，个人配置与运行日志默认隔离且不入库。
- **自动化发布管道**：推送 `v*` 标签自动构建原生 `DisplayHelper.exe`、绿色便携 `.zip` 与 WiX v5 每用户 `.msi` 安装包。

## 开发与打包

<details>
<summary>展开查看源码运行与本地打包命令</summary>

### 1. 从源码初始化（Windows 10/11 + Python 3.12/3.13）
```powershell
# 克隆后双击运行，自动创建 .venv、拉取上游运行时文件并安装依赖
.\tools\安装依赖.bat

# 如需 GitHub 镜像加速，可先设置环境变量
$env:OKWW_GITHUB_PROXY = "https://ghproxy.net/"
```

### 2. 常用脚本与本地构建
```powershell
# 编译原生 WinExe 启动器（输出至 .\dist\DisplayHelper.exe）
pwsh -File .\tools\build_exe.ps1

# 打包绿色便携版（输出至 .\dist\DisplayHelper-portable.zip）
pwsh -File .\tools\打包便携版.ps1

# 构建 WiX v5 每用户 MSI 安装包（需先 dotnet tool install --global wix）
pwsh -File .\tools\build_msi.ps1 -Version 1.0.0
```

- `启动.bat`：开发者备用入口（`-OO` + `PYTHONDONTWRITEBYTECODE=1`）。
- `tools\自检.bat` / `tools\审计.bat` / `tools\更新.bat` / `tools\创建桌面快捷方式.bat`：命令行维护工具。

</details>

## 协议与致谢

- 本项目基于 [ok-oldking/ok-wuthering-waves](https://github.com/ok-oldking/ok-wuthering-waves) 衍生构建，遵循 **GNU AGPL-3.0** 协议，详见 [LICENSE.txt](LICENSE.txt) 与 [NOTICE.md](NOTICE.md)。
- 本项目仅供个人学习与技术研究，严禁用于商业用途；使用第三方自动化工具的风险由使用者自行承担。
