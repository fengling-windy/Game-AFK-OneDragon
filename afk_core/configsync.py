import hashlib
import json
import logging
import os
import shutil
import stat
import time
from pathlib import Path

from . import config
from .proc import run as proc_run

log = logging.getLogger("afk.configsync")


def _store_dir(key, spec):
    return config.config_dir_for(key, spec)


def _file_digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _backup(store, name, source, keep=10):
    if not source.exists():
        return
    backups = store / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    existing = sorted(backups.glob("*_" + name), reverse=True)
    try:
        digest = _file_digest(source)
    except OSError:
        digest = None
    if digest:
        for item in existing[:3]:
            try:
                if _file_digest(item) == digest:
                    return
            except OSError:
                continue
    stamp = time.strftime("%Y%m%d_%H%M%S") + "." + "{:03d}".format(int(time.time() * 1000) % 1000)
    dest = backups / "{0}_{1}".format(stamp, name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, dest)
    for item in existing[max(0, keep - 1):]:
        try:
            item.unlink()
        except OSError as exc:
            # 旧备份删不掉就白占盘；备份目录还能无限长下去。
            log.debug("remove old backup %s failed: %s", item.name, exc)
    return dest


def _is_link(path):
    path = Path(path)
    try:
        if path.is_symlink():
            return True
    except OSError as exc:
        # 判不出是不是链接就按「不是」处理，但要知道是哪条路径读不动
        log.debug("is_symlink(%s) failed: %s", path, exc)
    checker = getattr(os.path, "isjunction", None)
    if checker is not None:
        try:
            if checker(path):
                return True
        except OSError as exc:
            log.debug("isjunction(%s) failed: %s", path, exc)
    else:
        # Python 3.11 Windows 没有 os.path.isjunction，且 Path.is_symlink() 对 mklink /J
        # 联接点返回 False；兜底检查 Win32 reparse point 属性，避免误入联接点删除用户配置。
        try:
            st = os.lstat(path)
            reparse_tag = getattr(st, "st_reparse_tag", None)
            if reparse_tag:
                mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
                sym_tag = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
                return reparse_tag in (mount_tag, sym_tag)
            attrs = getattr(st, "st_file_attributes", 0)
            reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
            if attrs and (attrs & reparse_flag):
                return True
        except (OSError, AttributeError) as exc:
            log.debug("lstat reparse check(%s) failed: %s", path, exc)
    return False


def _unlink_link_entry(path):
    """移除单个符号链接或 NTFS 目录联接本身（绝不删除其目标目录内容）。"""
    try:
        os.unlink(path)
        return True
    except (OSError, PermissionError):
        try:
            os.rmdir(path)
            return True
        except OSError as exc:
            log.warning("unlink %s failed: %s", path, exc)
            return False


def unlink_links_in_tree(root_dir):
    """遍历目录树并摘除所有符号链接与 NTFS 联接点本身（绝不跟随进入外部目标）。

    返回 (removed_paths, failed_paths)。若 failed_paths 非空，调用方应中止后续
    shutil.rmtree，避免旧版 Python/Windows 沿联接点误删 configs/<项目> 下的用户配置。
    """
    root = Path(root_dir)
    removed = []
    failed = []
    if not root.exists() and not _is_link(root):
        return removed, failed
    if _is_link(root):
        if _unlink_link_entry(root):
            removed.append(root)
        else:
            failed.append(root)
        return removed, failed
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                entries = list(it)
        except OSError as exc:
            log.warning("scan dir %s for links failed: %s", cur, exc)
            continue
        for entry in entries:
            entry_path = Path(entry.path)
            if _is_link(entry_path):
                if _unlink_link_entry(entry_path):
                    removed.append(entry_path)
                else:
                    failed.append(entry_path)
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry_path)
            except OSError:
                continue
    return removed, failed


def _merge_into(source, target):
    target.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        dest = target / item.name
        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True)
        else:
            if not dest.exists():
                shutil.copy2(item, dest)


def _unlink_junction(path):
    """安全移除目录联接/符号链接本身，绝不删除目标目录里的真实数据。"""
    if not _is_link(path):
        return False
    try:
        if os.name == "nt":
            os.rmdir(str(path))
        else:
            os.unlink(str(path))
        return True
    except OSError as exc:
        log.warning("remove legacy junction %s failed: %s", path, exc)
        return False


def _resolve_template_path(raw, store, project):
    text = str(raw or "").format(
        config_dir=str(store),
        project=str(project),
        root=str(config.ROOT),
    )
    p = Path(text)
    if not p.is_absolute():
        p = project / p
    return p


def _copy_missing_file(src, dst):
    if not src.is_file() or dst.exists():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def _copy_missing_tree(src, dst):
    if not src.is_dir():
        return False
    copied = False
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        target = dst / item.name
        if item.is_dir():
            if _copy_missing_tree(item, target):
                copied = True
        elif item.is_file() and not target.exists():
            shutil.copy2(item, target)
            copied = True
    return copied


def _migrate_m7a_userdata(key, spec, store, project):
    """适配三月七小助手新版 userdata 严格目录校验：
    1) 移除项目根目录遗留的 config/settings 目录联接（绝不删 store 目标）；
    2) 将旧版 config/workflows、settings/accounts、cookies、抽卡记录、state 无损迁移到 M7A_DATA_DIR；
    3) 清理项目根目录残留的旧 config.yaml 与失败的 migration.json。
    """
    env_cfg = spec.get("env") or {}
    m7a_raw = env_cfg.get("M7A_DATA_DIR")
    if not m7a_raw:
        return []
    userdata = _resolve_template_path(m7a_raw, store, project)
    userdata.mkdir(parents=True, exist_ok=True)
    results = []

    # 1. 移除旧版 junction（保留 configs/<项目> 里的真实目录）
    for legacy_name in ("config", "settings"):
        legacy_link = project / legacy_name
        if _is_link(legacy_link):
            if _unlink_junction(legacy_link):
                results.append("removed legacy junction {0}".format(legacy_name))

    # 2. 无损迁移历史数据到 M7A_DATA_DIR（仅补齐缺失文件，不覆盖已有新数据）
    if _copy_missing_tree(store / "settings" / "accounts", userdata / "accounts"):
        results.append("migrated accounts -> userdata/accounts")
    if _copy_missing_tree(store / "config" / "workflows", userdata / "workflows"):
        results.append("migrated workflows -> userdata/workflows")
    if _copy_missing_file(store / "settings" / "cookies.enc", userdata / "browser" / "cookies.enc"):
        results.append("migrated cookies.enc -> userdata/browser/cookies.enc")
    if _copy_missing_tree(project / "logs" / "gacha", userdata / "gacha"):
        results.append("migrated logs/gacha -> userdata/gacha")
    if _copy_missing_file(project / "warp.json", userdata / "gacha" / "warp.json"):
        results.append("migrated warp.json -> userdata/gacha/warp.json")
    for name in ("characters.json", "characters.partial.json"):
        if _copy_missing_file(project / name, userdata / "exports" / name):
            results.append("migrated {0} -> userdata/exports/{0}".format(name))
    if _copy_missing_tree(project / "userdata" / "state", userdata / "state"):
        results.append("migrated state -> userdata/state")

    # 3. 保留较新的根 config.yaml 后清理旧位置，避免 M7A 单独启动时再次触发旧目录迁移
    legacy_cfg = project / "config.yaml"
    store_cfg = store / "config.yaml"
    if legacy_cfg.is_file() and not _is_link(legacy_cfg):
        try:
            should_take = (not store_cfg.exists()) or (
                legacy_cfg.stat().st_mtime > store_cfg.stat().st_mtime
            )
            if should_take:
                if store_cfg.exists():
                    _backup(store, "config.yaml", store_cfg)
                store_cfg.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(legacy_cfg, store_cfg)
                results.append("preserved newer legacy config.yaml -> store")
            if not (userdata / "config.yaml").exists() and store_cfg.exists():
                shutil.copy2(store_cfg, userdata / "config.yaml")
            legacy_cfg.unlink()
            results.append("cleaned legacy project config.yaml")
        except OSError as exc:
            log.warning("clean legacy M7A config.yaml failed: %s", exc)

    # 4. 清理旧的失败迁移记录，避免残留报错状态
    mig_file = project / "userdata" / "migration.json"
    if mig_file.is_file():
        try:
            rec = json.loads(mig_file.read_text(encoding="utf-8"))
            if isinstance(rec, dict) and rec.get("phase") == "rolled_back":
                mig_file.unlink()
                results.append("cleaned rolled_back migration.json")
        except Exception:
            pass
    return results


def ensure_links(key, spec):
    store = _store_dir(key, spec)
    project = config.project_dir(spec)
    results = []
    results.extend(_migrate_m7a_userdata(key, spec, store, project))
    proj_res = project.resolve(strict=False)
    store_res = store.resolve(strict=False)
    for link in spec.get("links", []) or []:
        raw_link = str(link["link"]).replace("\\", os.sep).replace("/", os.sep)
        raw_store = str(link["store"]).replace("\\", os.sep).replace("/", os.sep)
        link_path = project / raw_link
        target = store / raw_store
        try:
            # S10: 校验链接自身位于项目目录内时不跟随既有符号链接/junction，避免正常外置链接被误判越界
            lp_norm = Path(os.path.normpath(os.path.join(str(proj_res), raw_link)))
            lp_parent_res = link_path.parent.resolve(strict=False)
            tg_res = target.resolve(strict=False)
            if (
                not lp_norm.is_relative_to(proj_res)
                or lp_norm == proj_res
                or not lp_parent_res.is_relative_to(proj_res)
            ):
                results.append("{0}: refused out-of-bounds link path".format(link["link"]))
                continue
            if not tg_res.is_relative_to(store_res):
                results.append("{0}: refused out-of-bounds store path".format(link["store"]))
                continue
        except (OSError, ValueError):
            results.append("{0}: invalid link/store path".format(link["link"]))
            continue
        if _is_link(link_path):
            try:
                cur_target = link_path.resolve(strict=False)
            except OSError:
                cur_target = None
            if cur_target is not None and cur_target == tg_res:
                results.append("{0}: already linked".format(link["link"]))
                continue
            # 配置目录变更导致旧链接指向过时目标：仅摘除旧链接本身（不碰旧目录内用户文件）后重建
            try:
                try:
                    os.unlink(link_path)
                except (OSError, PermissionError):
                    os.rmdir(link_path)
            except OSError as exc:
                results.append("{0}: failed to retarget existing link ({1})".format(link["link"], exc))
                continue
            results.append("{0}: retargeted link to new config dir".format(link["link"]))
        elif link_path.exists():
            target.mkdir(parents=True, exist_ok=True)
            _merge_into(link_path, target)
            try:
                shutil.rmtree(link_path)
            except OSError as exc:
                results.append("{0}: failed: existing dir busy ({1})".format(link["link"], exc))
                continue
            results.append("{0}: merged existing dir into store".format(link["link"]))
        target.mkdir(parents=True, exist_ok=True)
        link_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            lp_s, tg_s = str(link_path), str(target)
            if any(ch in lp_s or ch in tg_s for ch in '&|<>^%!\r\n'):
                ok, detail = False, "unsafe characters in junction path"
            else:
                proc = proc_run(
                    ["cmd", "/c", "mklink", "/J", lp_s, tg_s],
                    capture_output=True,
                    text=True,
                )
                ok = proc.returncode == 0
                detail = (proc.stdout + proc.stderr).strip()
        else:
            try:
                os.symlink(str(target), str(link_path), target_is_directory=True)
                ok, detail = True, "symlink created"
            except Exception as exc:
                ok, detail = False, str(exc)
        results.append("{0}: {1}".format(link["link"], "linked" if ok else "failed: " + detail))
    return results


def _active_sync_marker(store):
    return store / ".active_sync_store.json"


def _read_active_sync(store):
    marker = _active_sync_marker(store)
    if not marker.is_file():
        return {}
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_active_sync(store, mapping):
    try:
        marker = _active_sync_marker(store)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def sync_in(key, spec):
    store = _store_dir(key, spec)
    project = config.project_dir(spec)
    results = []
    active = _read_active_sync(store)
    active_changed = False
    for entry in spec.get("sync_files", []) or []:
        name = entry["path"]
        store_name = entry.get("store", name)
        store_file = store / store_name
        project_file = _resolve_template_path(name, store, project)
        if store_file.exists() and project_file.exists():
            try:
                if store_file.resolve() == project_file.resolve():
                    results.append("{0}: in-place".format(store_name))
                    continue
            except OSError:
                pass
            same_profile = active.get(name) == store_name
            try:
                project_newer = project_file.stat().st_mtime > store_file.stat().st_mtime + 1.0
            except OSError:
                project_newer = False
            if same_profile and project_newer:
                _backup(store, store_name, store_file)
                shutil.copy2(project_file, store_file)
                results.append("{0}: project -> store (kept newer GUI edits)".format(store_name))
                continue
        if store_file.exists():
            if project_file.exists():
                _backup(store, Path(store_name).name, project_file)
            project_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(store_file, project_file)
            active[name] = store_name
            active_changed = True
            results.append("{0}: store -> project".format(store_name))
        elif project_file.exists():
            store_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(project_file, store_file)
            active[name] = store_name
            active_changed = True
            results.append("{0}: project -> store (seeded)".format(store_name))
        else:
            results.append("{0}: missing".format(store_name))
    if active_changed:
        _write_active_sync(store, active)
    return results


def sync_out(key, spec):
    store = _store_dir(key, spec)
    project = config.project_dir(spec)
    results = []
    for entry in spec.get("sync_files", []) or []:
        name = entry["path"]
        store_name = entry.get("store", name)
        store_file = store / store_name
        project_file = _resolve_template_path(name, store, project)
        if not project_file.exists():
            continue
        try:
            if store_file.exists() and store_file.resolve() == project_file.resolve():
                continue
        except OSError:
            pass
        store_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(project_file, store_file)
        results.append("{0}: project -> store".format(store_name))
    return results


def restore(key, spec):
    store = _store_dir(key, spec)
    project = config.project_dir(spec)
    results = []
    restored_paths = set()
    excluded_backups = set()
    for entry in spec.get("sync_files", []) or []:
        name = entry["path"]
        store_name = entry.get("store", name)
        store_file = store / store_name
        project_file = _resolve_template_path(name, store, project)
        if not store_file.exists():
            continue
        if project_file.exists():
            created = _backup(store, Path(store_name).name, project_file)
            if created is not None:
                excluded_backups.add(created.name)
        project_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(store_file, project_file)
        restored_paths.add(Path(store_name).name)
        results.append("{0}: restored".format(store_name))
    backups = store / "backups"
    if backups.exists():
        latest = {}
        for item in backups.iterdir():
            if not item.is_file() or item.name in excluded_backups:
                continue
            base = item.name.split("_", 2)[-1]
            if base in restored_paths:
                continue
            if base not in latest or item.name > latest[base].name:
                latest[base] = item
        for base, item in latest.items():
            target = project / base
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            results.append("{0}: restored from {1}".format(base, item.name))
    return results


def import_release_config(key, spec):
    raw_source = str((config.settings().get("configsync", {}) or {}).get("source_root", "") or "").strip()
    if not raw_source:
        logging.getLogger("afk.configsync").warning(
            "configsync.source_root 未配置，跳过导入 %s 发布版配置", key
        )
        return []
    source_root = Path(raw_source)
    if not source_root.exists():
        logging.getLogger("afk.configsync").warning(
            "configsync.source_root 路径不存在（%s），跳过导入 %s", source_root, key
        )
        return []
    store = _store_dir(key, spec)
    store.mkdir(parents=True, exist_ok=True)
    results = []
    if key == "BAAH":
        src = source_root / "BAAH" / "BAAH_CONFIGS"
        dst = store
        if src.exists():
            for item in src.iterdir():
                if item.is_file():
                    shutil.copy2(item, dst / item.name)
                    results.append(item.name)
    elif key == "March7thAssistant":
        src = source_root / "March7thAssistant"
        userdata = store / "userdata"
        userdata.mkdir(parents=True, exist_ok=True)
        src_cfg = src / "userdata" / "config.yaml"
        if not src_cfg.is_file():
            src_cfg = src / "config.yaml"
        if src_cfg.is_file():
            shutil.copy2(src_cfg, store / "config.yaml")
            shutil.copy2(src_cfg, userdata / "config.yaml")
            results.append("config.yaml")
        for rel_src, rel_dst in (
            ("userdata/accounts", "accounts"),
            ("settings/accounts", "accounts"),
            ("userdata/workflows", "workflows"),
            ("config/workflows", "workflows"),
            ("userdata/gacha", "gacha"),
            ("logs/gacha", "gacha"),
        ):
            sdir = src / rel_src
            if sdir.is_dir():
                shutil.copytree(sdir, userdata / rel_dst, dirs_exist_ok=True)
                results.append(rel_dst + "/")
        for rel_cookie in ("userdata/browser/cookies.enc", "settings/cookies.enc"):
            sc = src / rel_cookie
            if sc.is_file():
                (userdata / "browser").mkdir(parents=True, exist_ok=True)
                shutil.copy2(sc, userdata / "browser" / "cookies.enc")
                results.append("browser/cookies.enc")
                break
    elif key == "MaaEnd":
        src = source_root / "MaaEnd"
        mapping = {"config": "mxu/config", "debug": "mxu/debug", "cache": "mxu/cache"}
        for name, rel in mapping.items():
            if (src / name).exists():
                shutil.copytree(src / name, store / rel, dirs_exist_ok=True)
                results.append(name + " -> " + rel)
    elif key == "MAA":
        src = source_root / "MAA" / "config"
        if src.is_dir():
            shutil.copytree(src, store / "config", dirs_exist_ok=True)
            results.append("config/")
    return results
