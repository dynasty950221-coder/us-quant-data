import json
import os
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.request import Request, urlopen

DATAROMA_URL = "https://www.dataroma.com/m/managers.php"
OUTPUT_PATH = "superinvestors.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


class TableTextExtractor(HTMLParser):
    """간단한 HTML 텍스트 추출기 (외부 의존성 없이 표준 라이브러리만 사용)."""

    def __init__(self):
        super().__init__()
        self._skip = False
        self.tokens = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip = True

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = False
        if tag in ("tr", "td", "th", "p", "div", "br", "li", "h1", "h2", "h3", "a"):
            self.tokens.append("\n")

    def handle_data(self, data):
        if not self._skip:
            cleaned = re.sub(r"\s+", " ", data).strip()
            if cleaned:
                self.tokens.append(cleaned)


def fetch_html(url: str) -> str:
    req = Request(url, headers=HEADERS)
    with urlopen(req, timeout=25) as resp:
        raw = resp.read()
    return raw.decode("utf-8", errors="ignore")


def parse_managers_fallback(html: str) -> list[dict]:
    """
    Dataroma 레이아웃 변경을 대비한 보수적 파서.
    a 태그의 /m/holdings.php?m=... 링크 주변 텍스트에서 매니저/티커/비중을 추출.
    """
    extractor = TableTextExtractor()
    extractor.feed(html)
    lines = [line.strip() for line in "\n".join(extractor.tokens).splitlines() if line.strip()]

    managers = []
    # 티커 + 비중(%) 패턴을 묶어 상위 보유 종목 후보를 추출
    ticker_re = re.compile(r"^[A-Z]{1,5}(?:\.[A-Z])?$")
    pct_re = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*of\s*portfolio", re.I)

    current = None
    i = 0
    while i < len(lines):
        line = lines[i]
        # 포트폴리오 규모($1.98 B / $30.8 B / $461 M)가 나오면 새 매니저 블록 신호로 활용
        if re.fullmatch(r"\$\s*\d+(?:\.\d+)?\s*[BM]", line):
            prev_name = lines[i - 1] if i >= 1 else "Unknown Manager"
            stock_count = 0
            if i + 1 < len(lines) and re.fullmatch(r"\d{1,4}", lines[i + 1]):
                stock_count = int(lines[i + 1])
            if current and current["holdings"]:
                managers.append(current)
            current = {
                "id": re.sub(r"[^a-z0-9]+", "-", prev_name.lower()).strip("-")[:40],
                "name": prev_name,
                "portfolioValue": line,
                "stockCount": stock_count,
                "holdings": [],
            }
            i += 2
            continue

        if current is not None and ticker_re.match(line):
            ticker = line
            # 근처 라인에서 비중 찾기
            weight = None
            name = ticker
            for look in range(1, 6):
                if i + look >= len(lines):
                    break
                nxt = lines[i + look]
                m = pct_re.search(nxt)
                if m:
                    weight = float(m.group(1))
                    if look >= 2 and not pct_re.search(lines[i + 1]):
                        name = lines[i + 1]
                    break
            if weight is not None and len(current["holdings"]) < 10:
                if not any(h["ticker"] == ticker for h in current["holdings"]):
                    current["holdings"].append({
                        "ticker": ticker,
                        "name": name,
                        "weightPct": weight,
                    })
        i += 1

    if current and current["holdings"]:
        managers.append(current)

    # 노이즈 제거 (유효한 매니저만 유지)
    return [m for m in managers if len(m["holdings"]) >= 2][:30]


def load_existing_payload() -> dict | None:
    if not os.path.exists(OUTPUT_PATH):
        return None
    try:
        with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("managers"), list) and data["managers"]:
            return data
    except Exception:
        return None
    return None


def main():
    existing = load_existing_payload()
    try:
        html = fetch_html(DATAROMA_URL)
        managers = parse_managers_fallback(html)
        if not managers:
            raise RuntimeError("Parsed 0 managers from Dataroma HTML")

        payload = {
            "source": "dataroma-13f",
            "sourceUrl": DATAROMA_URL,
            "updatedAtUtc": datetime.now(timezone.utc).isoformat(),
            "managerCount": len(managers),
            "managers": managers,
        }
        with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"Saved {len(managers)} managers to {OUTPUT_PATH}")
    except Exception as exc:
        print(f"Warning: superinvestor scrape failed: {exc}")
        if existing is not None:
            print("Keeping existing superinvestors.json intact.")
            return
        # 최초 실행 시 빈 파일 방지를 위한 최소 시드
        seed = {
            "source": "seed-fallback",
            "sourceUrl": DATAROMA_URL,
            "updatedAtUtc": datetime.now(timezone.utc).isoformat(),
            "managerCount": 0,
            "managers": [],
            "error": str(exc),
        }
        with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
            json.dump(seed, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()