"""Optional local-only plugin loader (disabled by default in public builds)."""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import weakref
from pathlib import Path
from typing import Any

from .config import load_config
from .db import DATA_ROOT, ROOT

_LOADED_APPS: weakref.WeakSet[Any] = weakref.WeakSet()
_LOADED_PLUGINS: list[dict[str, Any]] = []
_PLUGIN_TABS: list[dict[str, Any]] = []
_TAXONOMY_PROVIDERS: dict[str, Any] = {}
_LOADED_TAXONOMY_MODS: dict[str, Any] = {}


def local_plugins_enabled() -> bool:
    """Return True only when explicitly opted in via env var or local config.json."""
    env = (os.environ.get("CHAT_CONTEXT_ENABLE_LOCAL_PLUGINS") or "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    return bool(load_config().get("enable_local_plugins", False))


def reset_plugin_cache() -> None:
    """Clear cached plugin registries (used by tests)."""
    _LOADED_APPS.clear()
    _LOADED_PLUGINS.clear()
    _PLUGIN_TABS.clear()
    _TAXONOMY_PROVIDERS.clear()
    _LOADED_TAXONOMY_MODS.clear()


def _plugin_dirs() -> list[Path]:
    dirs: list[Path] = []
    seen: set[str] = set()
    for base in (DATA_ROOT / "dev_archive" / "plugins", ROOT / "plugins"):
        if not base.is_dir():
            continue
        base_res = base.resolve()
        for child in sorted(base.iterdir()):
            if child.is_symlink() or not child.is_dir():
                continue
            pfile = child / "plugin.py"
            if pfile.is_symlink() or not pfile.is_file():
                continue
            try:
                if not child.resolve().is_relative_to(base_res) or not pfile.resolve().is_relative_to(base_res):
                    continue
            except OSError:
                continue
            key = child.name.lower()
            if key not in seen:
                seen.add(key)
                dirs.append(child)
    return dirs


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return mod


def load_local_plugins(app: Any, connect_fn: Any) -> list[dict[str, Any]]:
    """Discover and mount local plugins only when enable_local_plugins is true."""
    if not local_plugins_enabled():
        return []
    try:
        if app in _LOADED_APPS:
            return list(_LOADED_PLUGINS)
        _LOADED_APPS.add(app)
    except TypeError:
        # Avoid permanent id(app) retention for non-weakrefable objects (address reuse risk).
        pass

    loaded_here: list[dict[str, Any]] = []
    seen_tabs = {str(t.get("id") or t.get("sub") or "") for t in _PLUGIN_TABS}
    seen_plugins = {str(p.get("id") or "") for p in _LOADED_PLUGINS}
    for pdir in _plugin_dirs():
        slug = pdir.name
        mod_slug = re.sub(r"[^A-Za-z0-9_]", "_", slug)
        mod_name = f"ctx_local_plugin_{mod_slug}"
        try:
            mod = _load_module(mod_name, pdir / "plugin.py")
            if mod is None:
                continue
            register = getattr(mod, "register", None)
            meta: dict[str, Any] = {"id": slug, "name": slug}
            if callable(register):
                res = register(app=app, connect_fn=connect_fn, plugin_dir=pdir)
                if isinstance(res, dict):
                    meta.update({k: v for k, v in res.items() if k in ("id", "name", "version", "description")})
                    for tab in res.get("tabs") or []:
                        if isinstance(tab, dict) and tab.get("src") and tab.get("label"):
                            tid = str(tab.get("id") or tab.get("sub") or "")
                            if tid and tid not in seen_tabs:
                                _PLUGIN_TABS.append(dict(tab))
                                seen_tabs.add(tid)
                    for preset_name, provider in (res.get("taxonomies") or {}).items():
                        _TAXONOMY_PROVIDERS[str(preset_name).strip().lower()] = provider
            meta_id = str(meta.get("id") or slug)
            if meta_id not in seen_plugins and slug not in seen_plugins:
                _LOADED_PLUGINS.append(meta)
                seen_plugins.add(meta_id)
                seen_plugins.add(slug)
            loaded_here.append(meta)
        except Exception as exc:
            print(f"[plugins] Failed to load local plugin '{slug}': {exc}", flush=True)
    return loaded_here


def get_loaded_plugins_info() -> dict[str, Any]:
    plugins_out: list[dict[str, Any]] = []
    for p in _LOADED_PLUGINS:
        entry: dict[str, Any] = {"id": p.get("id"), "name": p.get("name", p.get("id"))}
        if p.get("version") is not None:
            entry["version"] = p.get("version")
        if p.get("description") is not None:
            entry["description"] = p.get("description")
        plugins_out.append(entry)
    return {
        "enabled": local_plugins_enabled(),
        "plugins": plugins_out,
        "tabs": list(_PLUGIN_TABS),
    }


def get_plugin_taxonomy(preset: str) -> tuple[dict[str, list[str]], dict[str, str]] | None:
    """Return (categories, definitions) from an enabled local plugin matching preset."""
    if not local_plugins_enabled():
        return None
    key = (preset or "").strip().lower()
    if not key:
        return None
    provider = _TAXONOMY_PROVIDERS.get(key)
    if callable(provider):
        try:
            res = provider()
            if isinstance(res, tuple) and len(res) == 2:
                return res
        except Exception as exc:
            print(f"[plugins] Failed to invoke taxonomy provider for '{key}': {exc}", file=sys.stderr, flush=True)
    for pdir in _plugin_dirs():
        tax_file = pdir / "taxonomy.py"
        if tax_file.is_symlink() or not tax_file.is_file():
            continue
        try:
            if not tax_file.resolve().is_relative_to(pdir.resolve()):
                continue
        except OSError:
            continue
        tax_slug = re.sub(r"[^A-Za-z0-9_]", "_", pdir.name)
        mod_name = f"ctx_local_plugin_{tax_slug}_taxonomy"
        try:
            mod = _LOADED_TAXONOMY_MODS.get(mod_name)
            if mod is None:
                mod = _load_module(mod_name, tax_file)
                if mod is not None:
                    _LOADED_TAXONOMY_MODS[mod_name] = mod
            fn = getattr(mod, "get_preset_taxonomy", None)
            if callable(fn):
                res = fn(key)
                if isinstance(res, tuple) and len(res) == 2:
                    return res
        except Exception as exc:
            print(f"[plugins] Failed to load taxonomy from plugin '{pdir.name}': {exc}", file=sys.stderr, flush=True)
            continue
    return None
