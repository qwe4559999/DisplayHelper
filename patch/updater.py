# -*- coding: utf-8 -*-
R"""
updater.py — 增量同步/初始化上游 ok-wuthering-waves 代码，同时保护覆盖层补丁。

用法：
    python -u -OO patch\updater.py --init                  # 首次拉取上游全量运行文件
    python -u -OO patch\updater.py --check                 # 检查上游变更（不写磁盘）
    python -u -OO patch\updater.py --apply                 # 更新全部受管文件 + 自检 + 失败回滚
    python -u -OO patch\updater.py --apply --skip-assets   # 仅更新代码（跳过 assets/）
    python -u -OO patch\updater.py --apply --sync-deps     # 更新代码并同步 Python 依赖
    python -u -OO patch\updater.py --rollback              # 手动回滚到上次更新前
    python -u -OO patch\updater.py --check-release         # 检查 DisplayHelper 本体最新 Release

说明：
    - 默认 --source auto：优先使用 GitHub Trees API（1 次轻量请求，通常 1-2 秒完成），
      遇到 HTTP 403 限流或 API 失败时自动回退到流式归档下载（master.zip，带进度与总超时）。
    - 可通过环境变量 OKWW_GITHUB_PROXY 或参数 --mirror 指定镜像前缀（如 https://ghproxy.net/）。
    - 受管路径仅限：src/  assets/  i18n/  icons/  config.py  main.py  requirements.txt  pyproject.toml
    - 覆盖层自有文件（patch/、tools/、launcher.py、stealth_main.py、启动.bat、.gitignore、README.md、NOTICE.md 等）
      以及用户数据（configs/、ok_import/）受到严格保护，不会被覆盖或删除。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

REPO_SLUG = "ok-oldking/ok-wuthering-waves"
BRANCH = "master"
ARCHIVE_URL = f"https://github.com/{REPO_SLUG}/archive/refs/heads/{BRANCH}.zip"
API_TREE = f"https://api.github.com/repos/{REPO_SLUG}/git/trees/{BRANCH}?recursive=1"
RAW_URL = f"https://raw.githubusercontent.com/{REPO_SLUG}/{BRANCH}/{{}}"

OVERLAY_REPO_SLUG = "qwe4559999/DisplayHelper"
OVERLAY_RELEASE_LATEST_URL = f"https://github.com/{OVERLAY_REPO_SLUG}/releases/latest"

MANAGED_PREFIXES = ("src/", "assets/", "i18n/", "icons/")
MANAGED_FILES = {"config.py", "main.py", "requirements.txt", "pyproject.toml"}

# 覆盖层自有文件与用户目录：绝不允许被上游同步覆盖或删除
PROTECTED_PREFIXES = ("patch/", "tools/", "configs/", "ok_import/", "logs/", "screenshots/", "cache/")
PROTECTED_FILES = {
    ".gitignore",
    ".github/workflows/release.yml",
    "README.md",
    "NOTICE.md",
    "LICENSE.txt",
    "launcher.py",
    "stealth_main.py",
    "启动.bat",
    "requirements-stealth.txt",
}

MANIFEST = os.path.join(ROOT, ".update_manifest.json")
BACKUP_DIR = os.path.join(ROOT, ".update_backup")
SKIP_NAMES = {"__pycache__"}

ARCHIVE_TOTAL_TIMEOUT = 180.0
CORE_DEP_NAMES = (
    "ok-script",
    "ok-opencv-minimal",
    "openvino-minimal",
    "ok-pyside-minimal",
    "pyappify",
    "onnxocr-ppocrv6",
)
_REQ_PIN_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?\s*==\s*([A-Za-z0-9_.+-]+)")


def _log(*args, **kwargs) -> None:
    kwargs.setdefault("flush", True)
    print(*args, **kwargs)


def _normalize_rel(path: str) -> str:
    return path.replace("\\", "/").lstrip("/")


def _normalize_pkg(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _resolve_python_exe() -> str:
    exe = sys.executable
    base = os.path.basename(exe).lower()
    if base == "pythonw.exe":
        sibling = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(sibling):
            return sibling
    return exe


def _subprocess_creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def is_protected(path: str) -> bool:
    rel = _normalize_rel(path)
    return rel in PROTECTED_FILES or rel.startswith(PROTECTED_PREFIXES)


def wanted(path: str, include_assets: bool = True) -> bool:
    rel = _normalize_rel(path)
    if not rel or is_protected(rel):
        return False
    if any(part in SKIP_NAMES for part in rel.split("/")):
        return False
    if not include_assets and rel.startswith("assets/"):
        return False
    return rel.startswith(MANAGED_PREFIXES) or rel in MANAGED_FILES


def git_blob_sha1(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("utf-8")
    return hashlib.sha1(header + data).hexdigest()


def _apply_mirror(url: str, mirror: str | None) -> str:
    prefix = (mirror if mirror is not None else os.environ.get("OKWW_GITHUB_PROXY", "")).strip()
    if not prefix:
        return url
    if not prefix.endswith("/"):
        prefix += "/"
    return prefix + url


def load_manifest() -> dict[str, str]:
    try:
        with open(MANIFEST, encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_manifest(data: dict[str, str]) -> None:
    with open(MANIFEST, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=1, sort_keys=True)


class ApiRateLimitError(RuntimeError):
    """GitHub API 返回 403 限流。"""


def fetch_archive_payloads(
    include_assets: bool = True,
    mirror: str | None = None,
    total_timeout: float = ARCHIVE_TOTAL_TIMEOUT,
) -> tuple[dict[str, str], dict[str, bytes]]:
    import requests

    url = _apply_mirror(ARCHIVE_URL, mirror)
    last_exc: Exception | None = None
    content: bytes | None = None
    for attempt in range(2):
        buf = io.BytesIO()
        started = time.monotonic()
        next_report = 10 * 1024 * 1024
        try:
            _log(f"正在流式下载上游归档（限时 {int(total_timeout)}s）...")
            with requests.get(
                url,
                timeout=(20, 45),
                stream=True,
                headers={"User-Agent": "okww-updater"},
            ) as resp:
                resp.raise_for_status()
                for chunk in resp.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    buf.write(chunk)
                    total = buf.tell()
                    if total >= next_report:
                        _log(f"  已下载归档 {total / (1024 * 1024):.1f} MB ...")
                        next_report += 10 * 1024 * 1024
                    if time.monotonic() - started > total_timeout:
                        raise TimeoutError(
                            f"归档下载超过 {int(total_timeout)}s（已下载 {total / (1024 * 1024):.1f} MB）"
                        )
            content = buf.getvalue()
            _log(f"归档下载完成（{len(content) / (1024 * 1024):.1f} MB），正在解包比对 ...")
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt == 0:
                _log(f"  ! 归档下载中断，准备重试：{exc}")
                time.sleep(1.5)
    if content is None:
        raise RuntimeError(f"下载上游归档失败 ({url}): {last_exc}")

    sha_map: dict[str, str] = {}
    payloads: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = info.filename.split("/", 1)
            if len(parts) < 2:
                continue
            rel = _normalize_rel(parts[1])
            if not wanted(rel, include_assets):
                continue
            data = zf.read(info.filename)
            sha_map[rel] = git_blob_sha1(data)
            payloads[rel] = data
    return sha_map, payloads


def fetch_api_tree(include_assets: bool = True, mirror: str | None = None) -> dict[str, str]:
    import requests

    url = _apply_mirror(API_TREE, mirror)
    headers = {"User-Agent": "okww-updater"}
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = requests.get(url, timeout=25, headers=headers)
    if resp.status_code == 403:
        raise ApiRateLimitError(
            "GitHub API 限流（未登录每小时 60 次），可稍后重试或配置 OKWW_GITHUB_PROXY 镜像。"
        )
    resp.raise_for_status()
    tree = resp.json().get("tree") or []
    return {
        _normalize_rel(item["path"]): item["sha"]
        for item in tree
        if item.get("type") == "blob" and wanted(item["path"], include_assets)
    }


def fetch_remote(
    source: str = "auto",
    include_assets: bool = True,
    mirror: str | None = None,
) -> tuple[dict[str, str], dict[str, bytes] | None]:
    if source == "api":
        return fetch_api_tree(include_assets=include_assets, mirror=mirror), None
    if source == "archive":
        return fetch_archive_payloads(include_assets=include_assets, mirror=mirror)
    # source == "auto": API 优先（1-2 秒），遇 403 限流或异常再回退流式归档
    try:
        return fetch_api_tree(include_assets=include_assets, mirror=mirror), None
    except Exception as exc:  # noqa: BLE001
        _log(f"GitHub API 获取清单失败，自动回退到归档模式：{exc}")
        return fetch_archive_payloads(include_assets=include_assets, mirror=mirror)


def plan(remote: dict[str, str], local: dict[str, str], include_assets: bool = True) -> tuple[list[str], list[str]]:
    changed = [p for p, sha in remote.items() if wanted(p, include_assets) and local.get(p) != sha]
    # 仅在当前同步作用域内判断删除；--skip-assets 时绝不把 assets/* 误判为已删除
    removed = [p for p in local if wanted(p, include_assets) and p not in remote]
    return sorted(changed), sorted(removed)


def _write_target(rel: str, data: bytes) -> None:
    if is_protected(rel):
        raise ValueError(f"拒绝写入受保护路径: {rel}")
    target = os.path.join(ROOT, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "wb") as fp:
        fp.write(data)


def download_one(rel: str, mirror: str | None = None) -> bool:
    import requests

    if is_protected(rel):
        return False
    url = _apply_mirror(RAW_URL.format(rel), mirror)
    for attempt in range(3):
        try:
            resp = requests.get(url, timeout=45, headers={"User-Agent": "okww-updater"})
            resp.raise_for_status()
            _write_target(rel, resp.content)
            return True
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                _log(f"  ! 下载失败 {rel}: {exc}")
                return False
            time.sleep(1 + attempt)
    return False


def backup(paths: list[str], removed: list[str]) -> None:
    if os.path.isdir(BACKUP_DIR):
        shutil.rmtree(BACKUP_DIR, ignore_errors=True)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    if os.path.isfile(MANIFEST):
        shutil.copy2(MANIFEST, os.path.join(BACKUP_DIR, "manifest.json"))
    meta: dict[str, list[str]] = {"files": [], "added": [], "removed": list(removed)}
    for rel in paths:
        if is_protected(rel):
            continue
        src = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(src):
            meta["added"].append(rel)
            continue
        dst = os.path.join(BACKUP_DIR, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        meta["files"].append(rel)
    for rel in removed:
        if is_protected(rel):
            continue
        src = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(src):
            continue
        dst = os.path.join(BACKUP_DIR, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        meta["files"].append(rel)
    with open(os.path.join(BACKUP_DIR, "meta.json"), "w", encoding="utf-8") as fp:
        json.dump(meta, fp, ensure_ascii=False, indent=1)


def rollback() -> int:
    meta_path = os.path.join(BACKUP_DIR, "meta.json")
    if not os.path.isfile(meta_path):
        _log("没有可用的备份（.update_backup/meta.json 不存在）")
        return 1
    with open(meta_path, encoding="utf-8") as fp:
        meta = json.load(fp)

    restored = 0
    for rel in meta.get("files", []):
        if is_protected(rel):
            continue
        src = os.path.join(BACKUP_DIR, rel.replace("/", os.sep))
        dst = os.path.join(ROOT, rel.replace("/", os.sep))
        if os.path.isfile(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            restored += 1

    removed_added = 0
    for rel in meta.get("added", []):
        if is_protected(rel):
            continue
        dst = os.path.join(ROOT, rel.replace("/", os.sep))
        if os.path.isfile(dst):
            os.unlink(dst)
            removed_added += 1

    backup_manifest = os.path.join(BACKUP_DIR, "manifest.json")
    if os.path.isfile(backup_manifest):
        shutil.copy2(backup_manifest, MANIFEST)

    _log(f"已回滚 {restored} 个文件，清理 {removed_added} 个新增文件")
    return 0


def parse_requirements_pins(req_path: str | None = None) -> dict[str, str]:
    path = req_path or os.path.join(ROOT, "requirements.txt")
    pins: dict[str, str] = {}
    if not os.path.isfile(path):
        return pins
    try:
        with open(path, encoding="utf-8") as fp:
            for line in fp:
                m = _REQ_PIN_RE.match(line)
                if m:
                    pins[_normalize_pkg(m.group(1))] = m.group(2)
    except OSError:
        pass
    return pins


def get_installed_version(pkg_name: str) -> str | None:
    try:
        return importlib.metadata.version(pkg_name)
    except importlib.metadata.PackageNotFoundError:
        return None


def detect_dependency_drift(req_path: str | None = None) -> list[tuple[str, str | None, str]]:
    pins = parse_requirements_pins(req_path)
    drifts: list[tuple[str, str | None, str]] = []
    for pkg in CORE_DEP_NAMES:
        norm = _normalize_pkg(pkg)
        required = pins.get(norm)
        if not required:
            continue
        installed = get_installed_version(pkg)
        if installed != required:
            drifts.append((pkg, installed, required))
    return drifts


def sync_dependencies() -> bool:
    python = _resolve_python_exe()
    req_main = os.path.join(ROOT, "requirements.txt")
    req_stealth = os.path.join(ROOT, "requirements-stealth.txt")
    if not os.path.isfile(req_main):
        _log("未找到 requirements.txt，跳过依赖同步。")
        return True

    # 检查 pip 是否可用
    probe = subprocess.run(
        [python, "-m", "pip", "--version"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_subprocess_creationflags(),
    )
    if probe.returncode != 0:
        _log("当前 Python 运行时缺少 pip，无法自动同步依赖；请下载最新 DisplayHelper Release 安装包。")
        return False

    pins = parse_requirements_pins(req_main)
    conflicts: list[str] = []
    if "ok-opencv-minimal" in pins:
        for old in ("opencv-python", "opencv-python-headless"):
            if get_installed_version(old):
                conflicts.append(old)
    if "openvino-minimal" in pins and get_installed_version("openvino"):
        conflicts.append("openvino")

    if conflicts:
        _log(f"正在清理将被替代的旧依赖：{', '.join(conflicts)} ...")
        subprocess.run(
            [python, "-m", "pip", "uninstall", "-y", *conflicts],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_subprocess_creationflags(),
        )

    cmd = [python, "-m", "pip", "install", "--upgrade", "-r", req_main]
    if os.path.isfile(req_stealth):
        cmd.extend(["-r", req_stealth])
    _log("\n正在同步 Python 依赖（可能需要 1-3 分钟）...")
    proc = subprocess.Popen(
        cmd,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_subprocess_creationflags(),
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        text = line.rstrip()
        if text:
            _log("  " + text)
    rc = proc.wait()
    if rc != 0:
        _log(f"  ! 依赖同步失败（exit={rc}），可稍后重试或下载最新 DisplayHelper Release。")
        return False
    _log("依赖同步完成。")
    return True


def _print_dep_guidance(drifts: list[tuple[str, str | None, str]]) -> None:
    if not drifts:
        return
    summary = ", ".join(f"{pkg}: {inst or '未安装'} -> {req}" for pkg, inst, req in drifts)
    _log(f"\n[deps] 检测到核心依赖版本变化：{summary}")
    has_tools_install = os.path.isfile(os.path.join(ROOT, "tools", "安装依赖.bat"))
    has_runtime = os.path.isdir(os.path.join(ROOT, "runtime"))
    if has_runtime or not has_tools_install:
        _log("[deps] 便携版/MSI 用户：可在更新对话框勾选「同步 Python 依赖」，或前往 GitHub Releases 下载新版 DisplayHelper。")
    else:
        _log("[deps] 源码用户：可加 --sync-deps 参数，或重新运行 tools\\安装依赖.bat 同步依赖。")


def check_latest_release(mirror: str | None = None) -> int:
    import requests

    urls = [OVERLAY_RELEASE_LATEST_URL]
    mirrored = _apply_mirror(OVERLAY_RELEASE_LATEST_URL, mirror)
    if mirrored != OVERLAY_RELEASE_LATEST_URL:
        urls.insert(0, mirrored)

    last_exc: Exception | None = None
    for url in urls:
        try:
            resp = requests.get(
                url,
                timeout=20,
                allow_redirects=True,
                headers={"User-Agent": "DisplayHelper-updater"},
            )
            resp.raise_for_status()
            final_url = resp.url
            m = re.search(r"/releases/tag/([^/?#]+)", final_url)
            if not m:
                m = re.search(
                    rf"/{re.escape(OVERLAY_REPO_SLUG)}/releases/tag/([vV0-9][A-Za-z0-9._-]*)",
                    resp.text,
                )
            if m:
                tag = m.group(1)
                tag_url = f"https://github.com/{OVERLAY_REPO_SLUG}/releases/tag/{tag}"
                _log(f"[release] latest={tag} url={tag_url}")
                return 0
            last_exc = RuntimeError(f"未能从响应中解析最新版本号 ({final_url})")
        except Exception as exc:  # noqa: BLE001
            last_exc = exc

    _log(f"[release] 检查本体最新版失败：{last_exc}")
    _log(f"[release] 可手动访问：{OVERLAY_RELEASE_LATEST_URL}（或配置 OKWW_GITHUB_PROXY 镜像后重试）")
    return 1


def run_selfcheck() -> bool:
    python = _resolve_python_exe()
    script = os.path.join(ROOT, "patch", "selfcheck.py")
    _log("\n验证补丁是否还能挂上 ...")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.run(
        [python, "-u", "-OO", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=_subprocess_creationflags(),
    )
    ok = proc.returncode == 0
    stdout_lines = (proc.stdout or "").splitlines()
    stderr_lines = [line for line in (proc.stderr or "").splitlines() if line.strip()]
    tail = [line for line in stdout_lines if line.startswith(("[FAIL]", "[PASS]"))]
    failed = [line for line in tail if line.startswith("[FAIL]")]
    for line in failed:
        _log("  " + line)
    if not ok:
        if not failed and stdout_lines:
            _log("  --- selfcheck stdout (tail) ---")
            for line in stdout_lines[-15:]:
                _log("  " + line)
        if stderr_lines:
            _log("  --- selfcheck stderr ---")
            for line in stderr_lines[-20:]:
                _log("  " + line)
    _log(f"  自检{'通过' if ok else '失败'}（{len(tail) - len(failed)}/{len(tail)}）")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", action="store_true", help="首次初始化：拉取上游全部受管文件（含 assets/）")
    ap.add_argument("--check", action="store_true", help="仅检查上游差异，不写入文件")
    ap.add_argument("--dry-run", action="store_true", help="同 --check，仅演练输出变更清单")
    ap.add_argument("--apply", action="store_true", help="应用更新并运行 selfcheck（失败自动回滚）")
    ap.add_argument("--rollback", action="store_true", help="手动回滚到上次更新之前")
    ap.add_argument("--sync-deps", action="store_true", help="同步 requirements.txt 与 requirements-stealth.txt 依赖")
    ap.add_argument("--check-release", action="store_true", help="检查 DisplayHelper 本体最新 GitHub Release")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument(
        "--source",
        choices=("auto", "api", "archive"),
        default="auto",
        help="上游获取方式（默认 auto：API 优先，限流时自动回退流式归档）",
    )
    ap.add_argument("--mirror", default=None, help="GitHub 下载镜像前缀（或设置 OKWW_GITHUB_PROXY）")
    ap.add_argument("--no-selfcheck", action="store_true", help="跳过更新后的 selfcheck 验证")
    ap.add_argument(
        "--skip-assets",
        action="store_true",
        help="只更新代码（src/、config.py 等），跳过 assets/ 图片素材",
    )
    args = ap.parse_args()

    if args.check_release:
        return check_latest_release(mirror=args.mirror)

    if args.rollback:
        return rollback()

    if args.sync_deps and not (args.init or args.apply or args.check or args.dry_run):
        return 0 if sync_dependencies() else 1

    include_assets = True if args.init else (not args.skip_assets)

    _log(f"拉取上游文件清单（source={args.source}, assets={'on' if include_assets else 'skip'}）...")
    try:
        remote, payloads = fetch_remote(
            source=args.source,
            include_assets=include_assets,
            mirror=args.mirror,
        )
    except Exception as exc:  # noqa: BLE001
        _log(f"拉取上游清单失败：{exc}")
        _log("提示：若直连 GitHub 较慢或失败，可配置镜像前缀（--mirror 或环境变量 OKWW_GITHUB_PROXY）后重试。")
        return 1

    local = load_manifest()
    changed, removed = plan(remote, local, include_assets=include_assets)
    _log(f"上游 {len(remote)} 个受管文件；需要更新 {len(changed)} 个，删除 {len(removed)} 个")

    is_dry = args.check or args.dry_run or not (args.init or args.apply)
    if is_dry:
        for path in changed[:20]:
            _log("  M", path)
        if len(changed) > 20:
            _log(f"  ... 另外 {len(changed) - 20} 个")
        for path in removed[:10]:
            _log("  D", path)
        if not changed and not removed:
            _log("已经是最新。")
        drifts = detect_dependency_drift()
        if drifts:
            _print_dep_guidance(drifts)
        return 0

    if not changed and not removed:
        _log("已经是最新，无需更新。")
        if args.sync_deps:
            return 0 if sync_dependencies() else 1
        drifts = detect_dependency_drift()
        if drifts:
            _print_dep_guidance(drifts)
        return 0

    req_changed = "requirements.txt" in changed
    backup(changed, removed)

    ok_count = 0
    if payloads is not None:
        for idx, path in enumerate(changed, 1):
            data = payloads.get(path)
            if data is not None and not is_protected(path):
                _write_target(path, data)
                ok_count += 1
            if idx % 20 == 0 or idx == len(changed):
                _log(f"  已写入 {idx}/{len(changed)}")
    else:
        with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            results = pool.map(lambda p: download_one(p, args.mirror), changed)
            for idx, ok in enumerate(results, 1):
                if ok:
                    ok_count += 1
                if idx % 20 == 0 or idx == len(changed):
                    _log(f"  已下载 {idx}/{len(changed)}")

    for path in removed:
        if is_protected(path):
            continue
        target = os.path.join(ROOT, path.replace("/", os.sep))
        if os.path.isfile(target):
            os.unlink(target)

    new_manifest = dict(local)
    for path in removed:
        new_manifest.pop(path, None)
    new_manifest.update(remote)
    save_manifest(new_manifest)

    for base, dirs, _files in os.walk(os.path.join(ROOT, "src")):
        if "__pycache__" in dirs:
            shutil.rmtree(os.path.join(base, "__pycache__"), ignore_errors=True)

    if ok_count < len(changed):
        _log(f"\n有 {len(changed) - ok_count} 个文件没下成功，先回滚")
        rollback()
        save_manifest(local)
        return 1

    if args.sync_deps:
        if not sync_dependencies():
            _log("\n依赖同步失败，正在回滚上游文件 ...")
            rollback()
            save_manifest(local)
            return 1

    if not args.no_selfcheck and not run_selfcheck():
        _log("\n自检没通过，自动回滚")
        rollback()
        save_manifest(local)
        return 1

    drifts = detect_dependency_drift()
    if req_changed or drifts:
        _print_dep_guidance(drifts)
    _log("\n更新完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
