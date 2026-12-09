"""Claude Code-compatible plugins and marketplaces (see core.plugins)."""

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from core import plugins, plugin_health

router = APIRouter()


class MarketplaceAdd(BaseModel):
    source: str = Field(..., min_length=1, max_length=2000)


class PluginInstall(BaseModel):
    plugin: str = Field(..., min_length=1, max_length=300)   # name@marketplace or name
    enable: bool | None = None


class LocalInstall(BaseModel):
    path: str = Field(..., min_length=1, max_length=4000)


class EnableRequest(BaseModel):
    enabled: bool


class ConfigUpdate(BaseModel):
    values: dict


class EnvUpdate(BaseModel):
    values: dict[str, str | None]


def _error(exc: Exception) -> HTTPException:
    return HTTPException(422, str(exc))


async def _call(function, *args, **kwargs):
    try:
        return await asyncio.to_thread(function, *args, **kwargs)
    except plugins.PluginError as exc:
        raise _error(exc) from exc


@router.get("")
async def list_plugins():
    return {"plugins": await _call(plugins.list_plugins),
            "home": str(plugins.plugins_home())}


@router.get("/health")
async def health(enabled_only: bool = False):
    """Checks every installed plugin's MCP servers and hook programs."""
    return {"plugins": await plugin_health.check_all(only_enabled=enabled_only),
            "labels": plugin_health.STATUS_LABELS}


@router.get("/marketplaces")
async def list_marketplaces():
    added = await _call(plugins.list_marketplaces)
    names = {item["name"] for item in added}
    return {"marketplaces": added,
            "suggested": [item for item in plugins.SUGGESTED_MARKETPLACES if item["name"] not in names]}


@router.post("/marketplaces")
async def add_marketplace(req: MarketplaceAdd):
    return {"marketplace": await _call(plugins.add_marketplace, req.source)}


@router.get("/marketplaces/{name}/plugins")
async def marketplace_plugins(name: str):
    return {"plugins": await _call(plugins.marketplace_plugins, name)}


@router.post("/marketplaces/{name}/update")
async def update_marketplace(name: str):
    return {"marketplace": await _call(plugins.update_marketplace, name)}


@router.delete("/marketplaces/{name}")
async def remove_marketplace(name: str):
    await _call(plugins.remove_marketplace, name)
    return {"ok": True}


@router.post("/install")
async def install_plugin(req: PluginInstall):
    return {"plugin": await _call(plugins.install, req.plugin, enable=req.enable)}


@router.post("/install-local")
async def install_local(req: LocalInstall):
    return {"plugin": await _call(plugins.install_local, req.path)}


@router.post("/validate")
async def validate(req: LocalInstall):
    return await _call(plugins.validate, req.path)


def _plugin_or_404(plugin_id: str):
    plugin = plugins.get_plugin(plugin_id)
    if plugin is None:
        raise HTTPException(404, f"Plugin {plugin_id} is not installed.")
    return plugin


@router.get("/{plugin_id}")
async def get_plugin(plugin_id: str):
    plugin = _plugin_or_404(plugin_id)
    summary = plugin.summary()
    summary["user_config_values"] = {
        key: ("••••••" if isinstance(spec, dict) and spec.get("sensitive") and value else value)
        for key, value in plugins.user_config_values(plugin).items()
        for spec in [summary["user_config"].get(key)]
    }
    summary["variables"] = plugins.plugin_variables(plugin)
    return {"plugin": summary}


@router.put("/{plugin_id}/env")
async def set_env(plugin_id: str, req: EnvUpdate):
    """Save environment variables (tokens, hosts) for one plugin's servers and hooks."""
    _plugin_or_404(plugin_id)
    await _call(plugins.set_plugin_env, plugin_id, req.values)
    plugin_health._cache.clear()
    return await get_plugin(plugin_id)


@router.get("/{plugin_id}/health")
async def plugin_health_check(plugin_id: str, refresh: bool = False):
    plugin = _plugin_or_404(plugin_id)
    if refresh:
        plugin_health._cache.clear()
    return {"health": await plugin_health.check_plugin(plugin), "labels": plugin_health.STATUS_LABELS}


@router.post("/{plugin_id}/enabled")
async def set_enabled(plugin_id: str, req: EnableRequest):
    _plugin_or_404(plugin_id)
    plugin = await _call(plugins.set_enabled, plugin_id, req.enabled)
    return {"plugin": plugin.summary()}


@router.put("/{plugin_id}/config")
async def set_config(plugin_id: str, req: ConfigUpdate):
    _plugin_or_404(plugin_id)
    await _call(plugins.set_user_config, plugin_id, req.values)
    return await get_plugin(plugin_id)


@router.post("/{plugin_id}/update")
async def update_plugin(plugin_id: str):
    _plugin_or_404(plugin_id)
    return {"plugin": await _call(plugins.update, plugin_id)}


@router.delete("/{plugin_id}")
async def uninstall_plugin(plugin_id: str, keep_data: bool = False):
    _plugin_or_404(plugin_id)
    await _call(plugins.uninstall, plugin_id, keep_data=keep_data)
    return {"ok": True}
