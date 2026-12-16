"""포털이 잠들지 않게 진짜 브라우저로 한 번 연다.

Streamlit Community Cloud 는 12시간 동안 접속이 없으면 앱을 재운다. 잠들어 있으면 깨우기 버튼을 누르고,
앱 첫 화면(이메일 입력)이 뜰 때까지 기다린다. 이메일을 넣지 않으므로 방문 수에는 잡히지 않는다.
포털 저장소의 scripts/keep_awake.py 와 같은 내용이다(실행 주기는 keep-portal-awake.yml 참고).

  python scripts/keep_portal_awake.py [URL]
성공 0, 앱이 끝내 뜨지 않으면 1.
"""
from __future__ import annotations

import re
import sys
import time

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

URL = "https://tta-radar.streamlit.app/"
APP_MARK = "TTA INTELLIGENCE RADAR"  # 앱 첫 화면 제호
WAKE_BUTTON = re.compile(r"get this app back up", re.IGNORECASE)
WAIT_SECONDS = 300  # 잠든 앱이 다시 뜨는 데 1~3분


def keep_awake(url: str = URL) -> bool:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        app_text = page.frame_locator('iframe[title="streamlitApp"]').get_by_text(APP_MARK)
        wake = page.get_by_role("button", name=WAKE_BUTTON)
        deadline = time.monotonic() + WAIT_SECONDS
        woke = False
        while time.monotonic() < deadline:
            try:
                app_text.first.wait_for(timeout=10_000)
                print(f"앱이 깨어 있음{' (깨우기 버튼을 누름)' if woke else ''}: {url}")
                browser.close()
                return True
            except PlaywrightTimeout:
                pass
            if not woke and wake.count():
                wake.first.click()
                woke = True
                print("잠든 앱 — 깨우기 버튼을 누름")
        page.screenshot(path="keep_portal_awake_failed.png", full_page=True)
        browser.close()
    print(f"{WAIT_SECONDS}초 안에 앱이 뜨지 않음: {url}")
    return False


if __name__ == "__main__":
    sys.exit(0 if keep_awake(sys.argv[1] if len(sys.argv) > 1 else URL) else 1)
