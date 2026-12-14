#!/usr/bin/env python3
"""从多个 IPTV 源筛选凤凰卫视与央视频道，去重合并生成 iptv.m3u。"""

import urllib.request
from pathlib import Path

SOURCES = [
    "https://raw.githubusercontent.com/suxuang/myIPTV/main/ipv4.m3u",
    "https://raw.githubusercontent.com/ngo5/IPTV/main/m3u/ipv4.m3u",
    "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/ipv4/result.m3u",
]

KEYWORDS = ["凤凰", "CCTV", "央视", "中央"]
EPG_URL = "https://live.fanmingming.cn/e.xml"


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        return resp.read().decode("utf-8", "ignore")


def parse(content):
    entries = []
    current = None
    for raw in content.splitlines():
        line = raw.strip()
        if line.startswith("#EXTINF"):
            current = line
        elif current and line and not line.startswith("#"):
            entries.append((current, line))
            current = None
    return entries


def channel_name(extinf):
    return extinf.rsplit(",", 1)[-1].strip() if "," in extinf else ""


def matched(name):
    lowered = name.lower()
    return any(key.lower() in lowered for key in KEYWORDS)


def main():
    merged = []
    seen_urls = set()
    for source in SOURCES:
        try:
            content = fetch(source)
            entries = parse(content)
            added = 0
            for extinf, url in entries:
                name = channel_name(extinf)
                if matched(name) and url not in seen_urls:
                    seen_urls.add(url)
                    merged.append((extinf, url))
                    added += 1
            print(f"OK   {source}  entries={len(entries)}  added={added}")
        except Exception as exc:
            print(f"FAIL {source}  {exc}")

    lines = [f'#EXTM3U x-tvg-url="{EPG_URL}"']
    for extinf, url in merged:
        lines.append(extinf)
        lines.append(url)

    output = Path("iptv.m3u")
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nGenerated {output} with {len(merged)} streams")


if __name__ == "__main__":
    main()
