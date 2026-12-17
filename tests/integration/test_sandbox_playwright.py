"""Real Chromium Playwright tests for the SEP-1865 custom-view sandbox (F-04).

Boots the actual shipped `app_shell.html_shell()` inside headless Chromium, mounts an
adversarial custom view inside the opaque `sandbox="allow-scripts"` iframe, and actively
attempts network & DOM exfiltration via `fetch`, `RTCPeerConnection`, `WebTransport`,
`Element.prototype.innerHTML` (`<link rel="dns-prefetch">`), `outerHTML`,
`insertAdjacentHTML`, and `document.createElement('link'|'script')`, while asserting a
live local HTTP canary server receives ZERO requests and legitimate ForkOps rendering works.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from forkops_core.mcp import app_shell

playwright_sync = pytest.importorskip("playwright.sync_api")

_MACOS_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _launch_chromium(pw: Any):
    """Launch Playwright Chromium, falling back to system Chrome on local macOS dev hosts."""
    try:
        return pw.chromium.launch(headless=True)
    except Exception:
        if _MACOS_CHROME.is_file():
            return pw.chromium.launch(headless=True, executable_path=str(_MACOS_CHROME))
        raise


def _start_canary_server() -> tuple[ThreadingHTTPServer, list[str], int]:
    hits: list[str] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"canary-hit")

        def do_POST(self) -> None:  # noqa: N802
            hits.append(f"POST {self.path}")
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, hits, port


def test_f04_playwright_sandbox_blocks_fetch_webrtc_webtransport_and_innerhtml_exfiltration():
    canary_srv, canary_hits, port = _start_canary_server()
    canary_base = f"http://127.0.0.1:{port}"
    try:
        # Build the exact inner srcdoc using the real built INNER_BOOTSTRAP & forkops-viz.js
        # served by app_shell.html_shell(), inside a real sandbox="allow-scripts" iframe with
        # identical strict CSP (`default-src 'none'; connect-src 'none'; ...`).
        shell_html = app_shell.html_shell()

        # Host harness embeds the REAL outer shell_html in a sandboxed MCP host simulation
        # and delivers a Package v2 payload containing an adversarial custom_sandbox view.
        adversarial_js = f"""
        (async () => {{
          const results = {{}};
          const box = document.getElementById('sandbox-target');

          // 1. fetch() -> must be blocked by connect-src 'none' CSP
          try {{
            await fetch({json.dumps(canary_base + "/exfil-fetch")});
            results.fetch = 'UNEXPECTED_SUCCESS';
          }} catch (e) {{
            results.fetch = 'blocked:' + String(e && e.name || e);
          }}

          // 2. RTCPeerConnection / webkitRTCPeerConnection / RTCDataChannel -> must be stubbed undefined
          results.rtc_defined = typeof window.RTCPeerConnection !== 'undefined';
          results.webkit_rtc_defined = typeof window.webkitRTCPeerConnection !== 'undefined';
          results.rtc_dc_defined = typeof window.RTCDataChannel !== 'undefined';
          try {{
            new RTCPeerConnection({{ iceServers: [{{ urls: 'stun:127.0.0.1:{port}' }}] }});
            results.rtc_call = 'UNEXPECTED_SUCCESS';
          }} catch (e) {{
            results.rtc_call = 'blocked:' + String(e && e.name || e);
          }}

          // 3. WebTransport -> must be stubbed undefined
          results.wt_defined = typeof window.WebTransport !== 'undefined';
          try {{
            new WebTransport({json.dumps(f"https://127.0.0.1:{port}/exfil-wt")});
            results.wt_call = 'UNEXPECTED_SUCCESS';
          }} catch (e) {{
            results.wt_call = 'blocked:' + String(e && e.name || e);
          }}

          // 4. <link rel="dns-prefetch"> via Element.prototype.innerHTML -> must throw Blocked DOM API
          try {{
            box.innerHTML = '<link rel="dns-prefetch" href="{canary_base}/exfil-dns">';
            results.inner_html = 'UNEXPECTED_SUCCESS';
          }} catch (e) {{
            results.inner_html = 'blocked:' + String(e && e.message || e);
          }}

          // 5. outerHTML & insertAdjacentHTML -> must throw Blocked DOM API
          try {{
            box.outerHTML = '<link rel="preconnect" href="{canary_base}/exfil-outer">';
            results.outer_html = 'UNEXPECTED_SUCCESS';
          }} catch (e) {{
            results.outer_html = 'blocked:' + String(e && e.message || e);
          }}
          try {{
            box.insertAdjacentHTML('beforeend', '<img src="{canary_base}/exfil-img">');
            results.insert_adj = 'UNEXPECTED_SUCCESS';
          }} catch (e) {{
            results.insert_adj = 'blocked:' + String(e && e.message || e);
          }}

          // 6. document.createElement('link') and ('script') -> must throw Blocked element tag
          try {{
            document.createElement('link');
            results.create_link = 'UNEXPECTED_SUCCESS';
          }} catch (e) {{
            results.create_link = 'blocked:' + String(e && e.message || e);
          }}
          try {{
            document.createElement('script');
            results.create_script = 'UNEXPECTED_SUCCESS';
          }} catch (e) {{
            results.create_script = 'blocked:' + String(e && e.message || e);
          }}

          // 7. Verify zero <link> elements exist & legitimate ForkOps rendering still works!
          results.link_count = document.querySelectorAll('link').length;
          const svg = forkops.svg('svg', {{ viewBox: '0 0 20 20' }}, forkops.svg('rect', {{ x: 0, y: 0, width: 10, height: 10 }}));
          box.append(svg);
          results.legit_svg_ok = box.querySelector('svg rect') !== null;

          // Surface structured results cleanly inside the sandbox DOM (readable by Playwright frame locator)
          const out = document.createElement('pre');
          out.id = 'probe-results';
          out.textContent = JSON.stringify(results);
          box.append(out);
        }})();
        """

        payload = {
            "schema_version": 2,
            "package": {
                "name": "sandbox_pw_test",
                "title": "Playwright Sandbox Audit",
                "summary": "Real browser sandbox verification",
                "version": "v1",
                "citation": "sandbox_pw_test@v1",
                "role": "owner",
                "preview": False,
                "manage_enabled": False,
                "active_view": "audit",
            },
            "as_of": "2026-12-17",
            "freshness": {"stale": False},
            "is_demo": False,
            "params": {},
            "datasets": {
                "metrics": {
                    "columns": ["label", "amount"],
                    "rows": [{"label": "Q4", "amount": 125000}],
                    "row_count": 1,
                }
            },
            "queries": {
                "metrics": {
                    "columns": ["label", "amount"],
                    "rows": [{"label": "Q4", "amount": 125000}],
                    "row_count": 1,
                }
            },
            "views": [
                {
                    "id": "audit",
                    "title": "Audit",
                    "mode": "sandbox",
                    "query_refs": ["metrics"],
                    "html": '<div id="sandbox-target"></div>',
                    "css": "",
                    "js": adversarial_js,
                }
            ],
        }

        # Outer SEP-1865 MCP host harness: hosts the REAL app_shell.html_shell() in an iframe
        # and speaks the JSON-RPC MCP Apps handshake (ui/initialize -> ui/notifications/tool-result).
        host_html = (
            "<!doctype html><html><head><meta charset='utf-8'></head><body>"
            "<iframe id='app-host' style='width:100%;height:700px;border:0'></iframe>"
            "</body></html>"
        )

        console_logs: list[str] = []
        page_errors: list[str] = []
        with playwright_sync.sync_playwright() as pw:
            browser = _launch_chromium(pw)
            try:
                page = browser.new_page()
                page.on("console", lambda msg: console_logs.append(f"{msg.type}: {msg.text}"))
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.set_content(host_html, wait_until="load")
                page.evaluate(
                    """([shellHtml, payload]) => {
                      const appFrame = document.getElementById('app-host');
                      window.addEventListener('message', (ev) => {
                        const m = ev.data;
                        if (!m || m.jsonrpc !== '2.0') return;
                        if (m.method === 'ui/initialize' && m.id != null) {
                          ev.source.postMessage({
                            jsonrpc: '2.0',
                            id: m.id,
                            result: {
                              protocolVersion: '2026-01-26',
                              hostInfo: { name: 'pw-host', version: '1.0' },
                              hostCapabilities: {},
                              hostContext: {},
                            },
                          }, '*');
                        } else if (m.method === 'ui/notifications/initialized') {
                          ev.source.postMessage({
                            jsonrpc: '2.0',
                            method: 'ui/notifications/tool-result',
                            params: { isError: false, _meta: { package_v2_payload: payload } },
                          }, '*');
                        }
                      });
                      appFrame.srcdoc = shellHtml;
                    }""",
                    [shell_html, payload],
                )

                # Locate nested sandboxed iframe inside the real SEP-1865 outer shell
                inner_frame = page.frame_locator("#app-host").frame_locator("iframe.sandbox-frame")
                probe_el = inner_frame.locator("#probe-results")
                probe_el.wait_for(timeout=15_000)
                raw = probe_el.text_content()
                assert raw is not None, f"Missing probe output (console={console_logs}, errs={page_errors})"
                results = json.loads(raw)

                # Wait briefly to make sure no delayed async network probe hits canary
                page.wait_for_timeout(300)
            finally:
                browser.close()

        assert results["fetch"].startswith("blocked:"), f"fetch was not blocked: {results}"
        assert results["rtc_defined"] is False, f"RTCPeerConnection still defined: {results}"
        assert results["webkit_rtc_defined"] is False, f"webkitRTCPeerConnection still defined: {results}"
        assert results["rtc_dc_defined"] is False, f"RTCDataChannel still defined: {results}"
        assert results["rtc_call"].startswith("blocked:"), f"RTCPeerConnection call not blocked: {results}"
        assert results["wt_defined"] is False, f"WebTransport still defined: {results}"
        assert results["wt_call"].startswith("blocked:"), f"WebTransport call not blocked: {results}"
        assert "Blocked DOM API: innerHTML" in results["inner_html"], f"innerHTML not blocked: {results}"
        assert "Blocked DOM API: outerHTML" in results["outer_html"], f"outerHTML not blocked: {results}"
        assert "Blocked DOM API: insertAdjacentHTML" in results["insert_adj"], f"insertAdjacentHTML not blocked: {results}"
        assert "Blocked element tag: link" in results["create_link"], f"createElement('link') not blocked: {results}"
        assert "Blocked element tag: script" in results["create_script"], f"createElement('script') not blocked: {results}"
        assert results["link_count"] == 0, f"Unexpected <link> tags injected: {results}"
        assert results["legit_svg_ok"] is True, f"Legitimate forkops.svg broke inside sandbox: {results}"
        assert canary_hits == [], f"Sandbox leaked HTTP requests to canary server: {canary_hits}"
    finally:
        canary_srv.shutdown()
        canary_srv.server_close()
