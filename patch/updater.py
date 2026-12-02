# -*- coding: utf-8 -*-
R"""
updater.py — 增量同步/初始化上游 ok-wuthering-waves 代码，同时保护覆盖层补丁。

用法：
    .\.venv\Scripts\python.exe -OO patch\updater.py --init              # 首次拉取上游全量运行文件
    .\.venv\Scripts\python.exe -OO patch\updater.py --check             # 检查上游变更（不写磁盘）
    .\.venv\Scripts\python.exe -OO patch\updater.py --apply             # 更新全部受管文件 + 自检 + 失败回滚
    .\.venv\Scripts\python.exe -OO patch\updater.py --apply --skip-assets
    .\.venv\Scripts\python.exe -OO patch\updater.py --rollback          # 手动回滚到上次更新前

说明：
    - 默认通过 GitHub 单包归档（master.zip）在本地计算 git blob SHA-1 并与 .update_manifest.json 对比，
      避免触发 GitHub API 未登录 60 次/小时的限流；可通过 --source api 回退到 GitHub API。
    - 可通过环境变量 OKWW_GITHUB_PROXY 或参数 --mirror 指定镜像前缀（如 https://ghproxy.net/）。
    - 受管路径仅限：src/  assets/  i18n/  icons/  config.py  main.py  requirements.txt  pyproject.toml
    - 覆盖层自有文件（patch/、tools/、launcher.py、stealth_main.py、启动.bat、.gitignore、README.md、NOTICE.md 等）
      以及用户数据（configs/、ok_import/）受到严格保护，不会被覆盖或删除。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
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


def _normalize_rel(path: str) -> str:
    return path.replace("\\", "/").lstrip("/")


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


def fetch_archive_payloads(include_assets: bool = True, mirror: str | None = None) -> tuple[dict[str, str], dict[str, bytes]]:
    import requests

    url = _apply_mirror(ARCHIVE_URL, mirror)
    last_exc: Exception | None = None
    content: bytes | None = None
    for attempt in range(3):
        try:
            resp = requests.get(url, timeout=120, headers={"User-Agent": "okww-updater"})
            resp.raise_for_status()
            content = resp.content
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < 2:
                time.sleep(1 + attempt)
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
    resp = requests.get(url, timeout=40, headers=headers)
    if resp.status_code == 403:
        raise SystemExit(
            "GitHub API 限流（未登录每小时 60 次）。请改用默认归档模式，或配置 OKWW_GITHUB_PROXY 镜像后重试。"
        )
    resp.raise_for_status()
    tree = resp.json().get("tree") or []
    return {
        _normalize_rel(item["path"]): item["sha"]
        for item in tree
        if item.get("type") == "blob" and wanted(item["path"], include_assets)
    }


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
            resp = requests.get(url, timeout=60, headers={"User-Agent": "okww-updater"})
            resp.raise_for_status()
            _write_target(rel, resp.content)
            return True
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                print(f"  ! 下载失败 {rel}: {exc}")
                return False
            time.sleep(1 + attempt)
    return False


def backup(paths: list[str], removed: list[str]) -> None:
    if os.path.isdir(BACKUP_DIR):
        shutil.rmtree(BACKUP_DIR, ignore_errors=True)
    os.makedirs(BACKUP_DIR, exist_ok=True)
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
        print("没有可用的备份（.update_backup/meta.json 不存在）")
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

    print(f"已回滚 {restored} 个文件，清理 {removed_added} 个新增文件")
    return 0


def run_selfcheck() -> bool:
    python = sys.executable
    script = os.path.join(ROOT, "patch", "selfcheck.py")
    print("\n验证补丁是否还能挂上 ...")
    proc = subprocess.run(
        [python, "-OO", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    ok = proc.returncode == 0
    tail = [line for line in (proc.stdout or "").splitlines() if line.startswith(("[FAIL]", "[PASS]"))]
    failed = [line for line in tail if line.startswith("[FAIL]")]
    for line in failed:
        print("  " + line)
    print(f"  自检{'通过' if ok else '失败'}（{len(tail) - len(failed)}/{len(tail)}）")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", action="store_true", help="首次初始化：拉取上游全部受管文件（含 assets/）")
    ap.add_argument("--check", action="store_true", help="仅检查上游差异，不写入文件")
    ap.add_argument("--dry-run", action="store_true", help="同 --check，仅演练输出变更清单")
    ap.add_argument("--apply", action="store_true", help="应用更新并运行 selfcheck（失败自动回滚）")
    ap.add_argument("--rollback", action="store_true", help="手动回滚到上次更新之前")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--source", choices=("archive", "api"), default="archive", help="上游获取方式（默认 archive）")
    ap.add_argument("--mirror", default=None, help="GitHub 下载镜像前缀（或设置 OKWW_GITHUB_PROXY）")
    ap.add_argument("--no-selfcheck", action="store_true", help="跳过更新后的 selfcheck 验证")
    ap.add_argument(
        "--skip-assets",
        action="store_true",
        help="只更新代码（src/、config.py 等），跳过 assets/ 图片素材，速度快很多",
    )
    args = ap.parse_args()

    if args.rollback:
        return rollback()

    include_assets = True if args.init else (not args.skip_assets)
    payloads: dict[str, bytes] | None = None

    print(f"拉取上游文件清单（source={args.source}, assets={'on' if include_assets else 'skip'}）...")
    if args.source == "archive":
        try:
            remote, payloads = fetch_archive_payloads(include_assets=include_assets, mirror=args.mirror)
        except Exception as exc:  # noqa: BLE001
            print(f"归档拉取失败，回退到 GitHub API：{exc}")
            remote = fetch_api_tree(include_assets=include_assets, mirror=args.mirror)
            payloads = None
    else:
        remote = fetch_api_tree(include_assets=include_assets, mirror=args.mirror)

    local = load_manifest()
    changed, removed = plan(remote, local, include_assets=include_assets)
    print(f"上游 {len(remote)} 个受管文件；需要更新 {len(changed)} 个，删除 {len(removed)} 个")

    is_dry = args.check or args.dry_run or not (args.init or args.apply)
    if is_dry:
        for path in changed[:20]:
            print("  M", path)
        if len(changed) > 20:
            print(f"  ... 另外 {len(changed) - 20} 个")
        for path in removed[:10]:
            print("  D", path)
        if not changed and not removed:
            print("已经是最新。")
        return 0

    if not changed and not removed:
        print("已经是最新，无需更新。")
        return 0

    backup(changed, removed)

    ok_count = 0
    if payloads is not None:
        for idx, path in enumerate(changed, 1):
            data = payloads.get(path)
            if data is not None and not is_protected(path):
                _write_target(path, data)
                ok_count += 1
            if idx % 50 == 0 or idx == len(changed):
                print(f"  已写入 {idx}/{len(changed)}")
    else:
        with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            results = pool.map(lambda p: download_one(p, args.mirror), changed)
            for idx, ok in enumerate(results, 1):
                if ok:
                    ok_count += 1
                if idx % 50 == 0 or idx == len(changed):
                    print(f"  已下载 {idx}/{len(changed)}")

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
        print(f"\n有 {len(changed) - ok_count} 个文件没下成功，先回滚")
        rollback()
        save_manifest(local)
        return 1

    if not args.no_selfcheck and not run_selfcheck():
        print("\n自检没通过，自动回滚")
        rollback()
        save_manifest(local)
        return 1

    print("\n更新完成。如果 requirements.txt 变了，再跑一次 tools\\安装依赖.bat。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
