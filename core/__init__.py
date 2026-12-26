"""Core package for Perchance MCP Better (lazy exports)."""

__all__ = ["PerchanceAPI", "BrowserSession", "PerchanceDSL", "Workspace", "LiveEditor"]

def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    from importlib import import_module
    mod = {"PerchanceAPI": "api", "BrowserSession": "browser", "PerchanceDSL": "dsl",
           "Workspace": "workspace", "LiveEditor": "editor"}[name]
    return getattr(import_module(f".{mod}", __name__), name)
