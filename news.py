"""Noticias por RSS de Google News (gratis, sin key). El texto es dato no confiable:
solo se guarda titulo, fuente, fecha y URL; nunca se interpreta como instruccion."""
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import httpx

_URL = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
# Paginas de cotizaciones de opciones/cadenas: no son noticias
_NOISE = re.compile(r"\b[A-Z]{1,5}\s?\d{6}\s?[CP]\s?\d|options chain|stock price, news, quote", re.I)


def fetch(symbol: str, limit: int = 5) -> list[dict]:
    q = quote_plus(f'"{symbol.upper()}" stock when:1d')
    r = httpx.get(_URL.format(q=q), timeout=15, follow_redirects=True,
                  headers={"User-Agent": "Mozilla/5.0 (rss-reader)"})
    r.raise_for_status()
    root = ET.fromstring(r.content)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not title or not link.startswith("https://") or _NOISE.search(title):
            continue
        items.append({"title": title[:300], "url": link, "source": (it.findtext("source") or "").strip()[:100],
                      "published_at": (it.findtext("pubDate") or "").strip()})
        if len(items) >= limit:
            break
    return items
