"""Optional browser smoke test; install Playwright and Chromium to run."""
import json
from pathlib import Path
import threading
from playwright.sync_api import sync_playwright

from marketing_data_qa.web import make_server

def main():
    server = make_server()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width":1280, "height":900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.click("#demo")
            page.wait_for_function("document.querySelector('#status').textContent.includes('Example loaded')")
            page.click("#run")
            page.wait_for_selector("#results", state="visible")
            assert page.locator("#groups").inner_text() == "2"
            assert page.locator("#warnings").inner_text() == "1"
            assert page.frame_locator("#preview").locator("table").is_visible()
            with page.expect_download() as info:
                page.click("#html")
            assert info.value.suggested_filename == "marketing-audit.html"
            assert "Campaign metrics" in Path(info.value.path()).read_text(encoding="utf-8")
            with page.expect_download() as info:
                page.click("#json")
            assert info.value.suggested_filename == "marketing-audit.json"
            assert len(json.loads(Path(info.value.path()).read_text())["groups"]) == 2
            for key in ("ads", "leads", "payments"):
                page.locator("#"+key).set_input_files(str(Path("examples",key+".csv").resolve()))
            page.click("#run")
            page.wait_for_selector("#results", state="visible")
            assert page.locator("#groups").inner_text() == "2"
            page.locator("#end").fill("2026-10-01")
            page.click("#run")
            page.wait_for_function("document.querySelector('#status').classList.contains('error')")
            assert page.locator("#results").is_hidden()
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

if __name__ == "__main__":
    main()
