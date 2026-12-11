"""Genera docs/diseno.html (con diagramas renderizados) desde docs/DISENO.md.

Uso: python docs/build_html.py
"""
import json
from pathlib import Path

here = Path(__file__).parent
md = (here / "DISENO.md").read_text(encoding="utf-8")

TEMPLATE = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Wallbit Copilot - Diseño v1</title>
<style>
 body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:980px;margin:0 auto;padding:24px;line-height:1.55;color:#1f2328;background:#fff}
 h1{border-bottom:2px solid #0b99ff;padding-bottom:8px} h2{margin-top:2.2em;border-bottom:1px solid #d0d7de;padding-bottom:4px} h3{margin-top:1.6em}
 table{border-collapse:collapse;width:100%;margin:12px 0;font-size:14px} th,td{border:1px solid #d0d7de;padding:6px 10px;text-align:left;vertical-align:top} th{background:#f6f8fa}
 code{background:#f6f8fa;padding:1px 5px;border-radius:4px;font-size:90%} pre{background:#f6f8fa;padding:12px;border-radius:6px;overflow:auto} pre code{padding:0}
 blockquote{border-left:4px solid #0b99ff;margin:0;padding:4px 14px;background:#f0f8ff}
 .mermaid{background:#fff;border:1px solid #d0d7de;border-radius:8px;padding:12px;margin:14px 0;text-align:center;overflow:auto}
</style></head><body><div id="c">Cargando…</div>
<script src="https://cdn.jsdelivr.net/npm/marked@12/marked.min.js"></script>
<script type="module">
 import mermaid from "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs";
 const md = __MD__;
 const c = document.getElementById("c");
 c.innerHTML = marked.parse(md);
 c.querySelectorAll("code.language-mermaid").forEach(el => {
   const d = document.createElement("div"); d.className = "mermaid"; d.textContent = el.textContent;
   el.parentElement.replaceWith(d);
 });
 mermaid.initialize({startOnLoad:false, theme:"default", securityLevel:"strict"});
 await mermaid.run({querySelector:".mermaid"});
</script></body></html>"""

out = TEMPLATE.replace("__MD__", json.dumps(md).replace("</", "<\\/"))
(here / "diseno.html").write_text(out, encoding="utf-8")
print("ok:", here / "diseno.html")
