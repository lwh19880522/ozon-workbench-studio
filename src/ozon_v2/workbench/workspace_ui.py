"""Shared presentation for the local workbench pages."""
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

_UI_ROOT = Path(__file__).with_name("ui")

_THEME_BOOT_SCRIPT = (
    '<script id="workspace-boot">'
    "(()=>{"
    "try{"
    "var d=document.documentElement;"
    "var t=localStorage.getItem('ozon_v2_ui_theme');"
    "var f=localStorage.getItem('ozon_v2_ui_frost');"
    "var theme=(t==='dark'||t==='light')?t:'light';"
    "var frost=(f==='clear'||f==='standard'||f==='heavy')?f:'standard';"
    "d.dataset.theme=theme;d.dataset.appearance=theme;d.dataset.frost=frost;"
    "}catch(_){"
    "var r=document.documentElement;"
    "r.dataset.theme='light';r.dataset.appearance='light';r.dataset.frost='standard';"
    "}"
    "})();"
    "</script>"
)


@lru_cache(maxsize=16)
def ui_resource(name: str) -> str:
    return (_UI_ROOT / name).read_text(encoding="utf-8")


def apply_workspace_ui(document: str, request_path: str) -> str:
    path = urlsplit(request_path).path.rstrip("/") or "/"
    head_inject = _THEME_BOOT_SCRIPT + '<style id="workspace-theme">' + ui_resource("workspace.css") + "</style>"
    navigation = ui_resource("navigation.html")
    scripts = ui_resource("frost-art.js") + "\n" + ui_resource("navigation.js")
    if path == "/":
        scripts += "\n" + ui_resource("queue.js")
    return (document.replace("</head>", head_inject + "</head>", 1)
            .replace("<body>", '<body class="workbench-v2">' + navigation, 1)
            .replace("</body>", "</div></div></div></div><script>" + scripts + "</script></body>", 1))
