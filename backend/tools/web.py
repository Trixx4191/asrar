"""
Tool: Web
Search the web and fetch page content.
Uses DuckDuckGo (no key needed) with Gemini as fallback for grounding.
Can also reach the deep and dark web: .onion addresses are routed through a
local Tor proxy automatically, and search_onion() finds Tor hidden services.
"""

import re
from dataclasses import dataclass

import httpx

from core import tor


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str


@dataclass
class WebToolResult:
    success: bool
    results: list[SearchResult] | None = None
    page_content: str | None = None
    error: str | None = None


async def search(query: str, max_results: int = 5) -> WebToolResult:
    """Search the web using DuckDuckGo Instant Answer API."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                "https://api.duckduckgo.com/",
                params={"q": query, "format": "json", "no_html": 1, "skip_disambig": 1},
                headers={"User-Agent": "Asrar-Agent/0.1"},
            )
            data = r.json()

        results = []

        # Abstract (top answer)
        if data.get("Abstract"):
            results.append(SearchResult(
                title=data.get("Heading", "Top Result"),
                url=data.get("AbstractURL", ""),
                snippet=data["Abstract"],
            ))

        # Related topics
        for topic in data.get("RelatedTopics", [])[:max_results]:
            if isinstance(topic, dict) and topic.get("Text"):
                results.append(SearchResult(
                    title=topic.get("Text", "")[:60],
                    url=topic.get("FirstURL", ""),
                    snippet=topic.get("Text", ""),
                ))

        if not results:
            return WebToolResult(success=False, error="No results found. Try rephrasing.")

        return WebToolResult(success=True, results=results[:max_results])

    except Exception as e:
        return WebToolResult(success=False, error=str(e))


async def fetch_page(url: str, max_chars: int = 4000) -> WebToolResult:
    """Fetch and extract readable text from a webpage. A .onion address (or any
    page when Tor-for-everything is on) is fetched through the local Tor proxy."""
    proxy = tor.proxy_for(url)
    if proxy and not tor.available(proxy):
        return WebToolResult(success=False, error=tor.unreachable_message(proxy))
    # Hidden services are slow, so give Tor-routed fetches more time.
    client_kwargs = {"timeout": 60 if proxy else 20, "follow_redirects": True}
    if proxy:
        client_kwargs["proxy"] = proxy
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            r = await client.get(url, headers={"User-Agent": "Asrar-Agent/0.1"})
            r.raise_for_status()
            html = r.text

        # Basic extraction — strip tags
        text = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.DOTALL)
        text = re.sub(r"<style[^>]*>.*?</style>", "", text, flags=re.DOTALL)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()

        return WebToolResult(success=True, page_content=text[:max_chars])

    except Exception as e:
        return WebToolResult(success=False, error=str(e))


# --- Dark-web search -------------------------------------------------------
# A v3 onion address is 56 base32 chars; v2 (legacy) is 16.
_ONION_RE = re.compile(r"https?://([a-z2-7]{56}|[a-z2-7]{16})\.onion[^\s\"'<>]*", re.I)


def _extract_onions(html: str, exclude: set[str] | None = None) -> list[SearchResult]:
    """Pull hidden-service links (and nearby titles, when present) out of a
    search-engine results page."""
    exclude = exclude or set()
    results: list[SearchResult] = []
    seen: set[str] = set()
    # Ahmia renders each hit as <li class="result"><h4><a href="ONION">Title</a>
    # ... <p>snippet</p>. Grab title+url+snippet per block when we can.
    for block in re.findall(r"<li[^>]*class=\"[^\"]*result[^\"]*\".*?</li>", html, re.DOTALL | re.I):
        m = _ONION_RE.search(block)
        if not m:
            continue
        url = m.group(0)
        host = m.group(1)
        if host in exclude or url in seen:
            continue
        title = re.search(r"<h4[^>]*>.*?<a[^>]*>(.*?)</a>", block, re.DOTALL | re.I)
        snip = re.search(r"<p[^>]*>(.*?)</p>", block, re.DOTALL | re.I)
        clean = lambda s: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()
        results.append(SearchResult(
            title=clean(title.group(1))[:120] if title else host[:16] + "….onion",
            url=url,
            snippet=clean(snip.group(1))[:300] if snip else "",
        ))
        seen.add(url)
    # Fallback: any onion link anywhere on the page.
    if not results:
        for m in _ONION_RE.finditer(html):
            url, host = m.group(0), m.group(1)
            if host in exclude or url in seen:
                continue
            results.append(SearchResult(title=host[:16] + "….onion", url=url, snippet=""))
            seen.add(url)
    return results


# JavaScript that reads Ahmia's rendered results. Each hit links through an
# internal /search/redirect?...&redirect_url=<real onion> wrapper, so the true
# address lives in that query param, with the title as the link text.
_AHMIA_EXTRACT_JS = r"""() => {
  const out = []; const seen = new Set();
  for (const a of document.querySelectorAll('a[href*="redirect_url="]')) {
    let u;
    try { u = decodeURIComponent((a.href.match(/redirect_url=([^&]+)/) || [])[1] || ''); }
    catch (e) { continue; }
    if (!u || !/\.onion/.test(u)) continue;
    const host = u.replace(/^https?:\/\//, '').split('/')[0];
    if (seen.has(host)) continue; seen.add(host);
    const box = a.closest('li,article') || a.parentElement;
    const p = box && box.querySelector('p');
    out.push({
      title: (a.innerText || '').trim().slice(0, 120),
      url: u,
      snippet: (p ? p.innerText : '').trim().slice(0, 300),
    });
  }
  return out;
}"""


async def search_onion(query: str, max_results: int = 8) -> WebToolResult:
    """Search Tor hidden services via Ahmia (which excludes abuse material from
    its index). Ahmia's results render with JavaScript and the search form carries
    an anti-scrape token, so this drives a headless browser over Tor rather than a
    plain HTTP request. Results are .onion links to open with fetch_page."""
    proxy = tor.proxy_url()
    if not tor.available(proxy):
        return WebToolResult(success=False, error=tor.unreachable_message(proxy))

    from tools import browser as _browser
    ok, msg = _browser.available()
    if not ok:
        return WebToolResult(success=False, error=f"Dark-web search needs the browser: {msg}")

    pw = br = None
    try:
        from playwright.async_api import async_playwright
        pw = await async_playwright().start()
        br = await pw.chromium.launch(
            headless=True, executable_path=_browser.chromium_path(),
            proxy={"server": proxy},
            args=["--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage"],
        )
        page = await br.new_page()
        await page.goto(f"http://{tor.AHMIA_ONION}/", wait_until="domcontentloaded", timeout=90000)
        await page.fill("input[name=q]", query)
        await page.press("input[name=q]", "Enter")
        try:
            await page.wait_for_selector('a[href*="redirect_url="]', timeout=45000)
        except Exception:
            pass  # fall through to whatever rendered
        await page.wait_for_timeout(1500)
        rows = await page.evaluate(_AHMIA_EXTRACT_JS)
        html = await page.content()
    except Exception as e:
        return WebToolResult(success=False, error=f"Dark-web search failed over Tor: {str(e).splitlines()[0][:200]}")
    finally:
        try:
            if br:
                await br.close()
            if pw:
                await pw.stop()
        except Exception:
            pass

    results = [SearchResult(title=r["title"] or "(untitled)", url=r["url"], snippet=r.get("snippet", ""))
               for r in (rows or []) if r.get("url")]
    if not results:  # fallback: scrape onion links straight out of the HTML
        results = _extract_onions(html, exclude={tor.AHMIA_ONION.split(".")[0]})
    if not results:
        return WebToolResult(success=False, error="No hidden services found for that query.")
    return WebToolResult(success=True, results=results[:max_results])


async def search_dark_web(query: str) -> str:
    """High-level dark-web search: formatted .onion results for agent context."""
    result = await search_onion(query)
    if not result.success:
        return f"Dark-web search failed: {result.error}"
    lines = [f"Tor hidden services for: '{query}' (open with fetch_page)\n"]
    for i, r in enumerate(result.results, 1):
        lines.append(f"{i}. {r.title}\n   {r.url}" + (f"\n   {r.snippet}" if r.snippet else ""))
    return "\n".join(lines)


async def search_and_summarize(query: str) -> str:
    """High-level: search + return formatted results string for agent context."""
    result = await search(query)
    if not result.success:
        return f"Web search failed: {result.error}"

    lines = [f"Web results for: '{query}'\n"]
    for i, r in enumerate(result.results, 1):
        lines.append(f"{i}. {r.title}\n   {r.snippet}\n   {r.url}")
    return "\n".join(lines)
