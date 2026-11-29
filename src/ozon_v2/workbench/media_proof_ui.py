from __future__ import annotations

from html import escape
from pathlib import Path


def build_media_proof_html(run_id: str) -> str:
    # Template, style and interactions ship together in the Python package.
    resources = Path(__file__).with_name("media_proof_assets")
    template = (resources / "view.html").read_text(encoding="utf-8")
    return (template.replace("__STYLE__", (resources / "view.css").read_text(encoding="utf-8"))
            .replace("__SCRIPT__", (resources / "view.js").read_text(encoding="utf-8"))
            .replace("__RUN__", escape(run_id, quote=True)))
