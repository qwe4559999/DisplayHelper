# -*- coding: utf-8 -*-
"""
reshade.py — 开游戏前关掉 / 之后恢复 ReShade（d3d12.dll / dxgi.dll / d3d11.dll 代理）

为什么需要：
    游戏目录里的 ReShade 代理 DLL 会改色调映射/加后处理，
    导致模板匹配分数下降（表现为"什么都识别不到"）。

状态追踪（configs/reshade_state.json）：
    只记录**本工具亲手重命名**的 DLL（disabled_by_app）。
    如果用户在启动本工具前就已经手动关闭了 ReShade，退出时的
    restore_on_exit() 绝不会越权帮用户重新打开。
"""
from __future__ import annotations

import json
import os
import shutil

__all__ = ["game_bin_dir", "status", "disable", "enable", "restore_on_exit", "game_running"]

PROXY_NAMES = ("d3d12.dll", "dxgi.dll", "d3d11.dll")
DISABLED_SUFFIX = ".reshade-off"


def _root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _state_path() -> str:
    return os.path.join(_root(), "configs", "reshade_state.json")


def _load_state() -> dict:
    try:
        with open(_state_path(), "r", encoding="utf-8") as fp:
            data = json.load(fp)
        if isinstance(data, dict):
            return {
                "dir": str(data.get("dir") or ""),
                "disabled_by_app": [str(x) for x in (data.get("disabled_by_app") or []) if x],
            }
    except (OSError, ValueError):
        pass
    return {"dir": "", "disabled_by_app": []}


def _save_state(folder: str, disabled_by_app: list[str]) -> None:
    path = _state_path()
    cleaned = []
    for item in disabled_by_app:
        if item and item not in cleaned:
            cleaned.append(item)
    if not cleaned:
        try:
            if os.path.isfile(path):
                os.unlink(path)
        except OSError:
            pass
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fp:
            json.dump({"dir": folder, "disabled_by_app": cleaned}, fp, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _running_game_dir() -> str | None:
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return None
    for proc in psutil.process_iter(["name", "exe"]):
        try:
            if (proc.info.get("name") or "").lower() == "client-win64-shipping.exe":
                exe = proc.info.get("exe") or ""
                if exe and os.path.isfile(exe):
                    return os.path.dirname(exe)
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
    return None


def _discover_from_config() -> str | None:
    try:
        from config import calculate_pc_exe_path

        launcher_exe = calculate_pc_exe_path(None)
        if launcher_exe:
            base = os.path.dirname(launcher_exe)
            if (
                os.path.basename(launcher_exe).lower() == "client-win64-shipping.exe"
                or os.path.isfile(os.path.join(base, "Client-Win64-Shipping.exe"))
            ):
                return base
            for rel in (
                os.path.join("Client", "Binaries", "Win64"),
                os.path.join("Wuthering Waves Game", "Client", "Binaries", "Win64"),
            ):
                candidate = os.path.join(base, rel)
                if os.path.isdir(candidate):
                    return candidate
    except Exception:  # noqa: BLE001
        pass
    return None


def game_bin_dir() -> str | None:
    env = os.environ.get("OKWW_GAME_BIN")
    if env and os.path.isdir(env):
        return env

    devices = os.path.join(_root(), "configs", "devices.json")
    try:
        with open(devices, encoding="utf-8") as fp:
            data = json.load(fp)
        full = data.get("pc_full_path") or ""
        if full and os.path.isfile(full):
            return os.path.dirname(full)
    except (OSError, ValueError):
        pass

    running = _running_game_dir()
    if running:
        return running

    return _discover_from_config()


def _is_reshade_dll(path: str) -> bool:
    """确认目标 DLL 确实是 ReShade（避免误改游戏或超分/FSR/DLSS 的同名 DLL）。"""
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as fp:
            blob = fp.read()
        low = blob.lower()
        return b"reshade" in low or b"crosire" in low
    except OSError:
        return False


def status() -> dict:
    """返回 {'dir', 'active', 'disabled', 'owned', 'pending_restore'}。"""
    folder = game_bin_dir()
    state = _load_state()
    owned = list(state["disabled_by_app"]) if (folder and state["dir"] == folder) else []
    info = {
        "dir": folder,
        "active": [],
        "disabled": [],
        "owned": [],
        "pending_restore": False,
    }
    if not folder:
        return info

    for name in PROXY_NAMES:
        active_path = os.path.join(folder, name)
        off_path = active_path + DISABLED_SUFFIX
        if os.path.isfile(active_path) and _is_reshade_dll(active_path):
            info["active"].append(name)
        if os.path.isfile(off_path):
            info["disabled"].append(name + DISABLED_SUFFIX)
            if name in owned:
                info["owned"].append(name)
        elif os.path.isfile(active_path + ".disabled"):
            info["disabled"].append(name + ".disabled")

    info["pending_restore"] = bool(info["owned"])
    return info


def game_running() -> bool:
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return False
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info.get("name") or "").lower() == "client-win64-shipping.exe":
                return True
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
    return False


def disable(auto: bool = False) -> tuple[bool, str]:
    """把 ReShade 的代理 DLL 改名。返回 (成功, 说明)。"""
    folder = game_bin_dir()
    if not folder:
        return False, "找不到游戏目录（可在环境变量设置 OKWW_GAME_BIN）"
    if game_running():
        return False, "游戏正在运行，文件被占用；先关掉游戏再试"

    state = _load_state()
    owned = list(state["disabled_by_app"]) if state["dir"] == folder else []
    moved = []

    for name in PROXY_NAMES:
        src = os.path.join(folder, name)
        if not os.path.isfile(src):
            continue
        if not _is_reshade_dll(src):
            continue
        dst = src + DISABLED_SUFFIX
        try:
            # os.replace 可安全覆盖残留备份，避免 Windows 下 FileExistsError
            os.replace(src, dst)
            moved.append(name)
            if name not in owned:
                owned.append(name)
        except OSError as exc:
            if moved:
                _save_state(folder, owned)
            return False, f"{name} 改名失败：{exc}"

    if moved:
        _save_state(folder, owned)
        return True, "已关闭 ReShade：" + "、".join(moved)

    cur = status()
    if cur["owned"]:
        return True, "ReShade 已由本工具关闭"
    if cur["disabled"]:
        return True, "ReShade 之前已被手动关闭"
    return True, "没找到 ReShade 代理 DLL，无需处理"


def enable(only_owned: bool = False) -> tuple[bool, str]:
    """恢复 ReShade DLL。only_owned=True 时只恢复本工具之前关闭的文件。"""
    folder = game_bin_dir()
    if not folder:
        return False, "找不到游戏目录"

    state = _load_state()
    owned = list(state["disabled_by_app"]) if state["dir"] == folder else []
    targets = list(owned) if only_owned else list(PROXY_NAMES)
    if only_owned and not targets:
        return True, "ReShade 并非由本工具关闭，跳过恢复"

    if game_running():
        return False, "游戏正在运行，先关掉游戏再恢复"

    moved = []
    remaining_owned = list(owned)

    for name in targets:
        dst = os.path.join(folder, name)
        src = dst + DISABLED_SUFFIX
        if not os.path.isfile(src):
            if name in remaining_owned:
                remaining_owned.remove(name)
            continue
        if os.path.isfile(dst):
            # 已有同名活动 DLL（例如用户期间重装了 ReShade），不覆盖
            if name in remaining_owned:
                remaining_owned.remove(name)
            continue
        try:
            shutil.move(src, dst)
            moved.append(name)
            if name in remaining_owned:
                remaining_owned.remove(name)
        except OSError as exc:
            _save_state(folder, remaining_owned)
            return False, f"{name} 恢复失败：{exc}"

    _save_state(folder, remaining_owned)
    if moved:
        return True, "已恢复 ReShade：" + "、".join(moved)
    return True, "没有需要恢复的文件（ReShade 本来就是关的）"


def restore_on_exit() -> tuple[bool, str]:
    """退出时按配置恢复由本工具关闭的 ReShade。"""
    try:
        from patch import stealth_options

        if not stealth_options.load().get("Restore ReShade On Exit", True):
            return True, "已关闭退出自动恢复 ReShade"
    except Exception:  # noqa: BLE001
        pass
    return enable(only_owned=True)
