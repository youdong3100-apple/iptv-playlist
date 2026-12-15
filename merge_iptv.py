#!/usr/bin/env python3
"""从多个 IPTV 源筛选凤凰卫视与央视频道，测活去重后生成 iptv.m3u。

流程：拉取三个上游源 -> 关键词筛选 -> URL 去重 -> 并发 HTTP 测活
     -> 剔除失效/占位/重定向到错误页的流 -> 写入 iptv.m3u。
若存活数过低则保留上一次结果，避免把播放列表写空。
"""

import concurrent.futures
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SOURCES = [
    "https://raw.githubusercontent.com/suxuang/myIPTV/main/ipv4.m3u",
    "https://raw.githubusercontent.com/ngo5/IPTV/main/m3u/ipv4.m3u",
    "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/ipv4/result.m3u",
]

EPG_URL = "https://live.fanmingming.cn/e.xml"
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
TIMEOUT = int(os.environ.get("IPTV_TIMEOUT", "10"))
WORKERS = int(os.environ.get("IPTV_WORKERS", "50"))
ALIVE_FLOOR = int(os.environ.get("IPTV_FLOOR", "10"))

# 重定向到这些标记的最终地址视为占位/错误视频，不算可用流
BAD_MARKERS = [
    "pirated", "error_account", "error-account", "noaccess",
    "access_denied", "forbidden", "expired", "feed_limit",
    "stream offline", "account suspended", "not found",
]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": DEFAULT_UA})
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
    """凤凰卫视系 + 央视系；排除电视剧名误匹配。"""
    if "火凤凰" in name or "凤凰传奇" in name:
        return False
    if "凤凰" in name and any(
        k in name for k in ("卫视", "中文", "资讯", "香港", "电影", "综合")
    ):
        return True
    lowered = name.lower()
    return any(k in lowered for k in ("cctv", "央视", "中央"))


def stream_headers(extinf):
    """从 EXTINF 属性中提取频道自带的 UA / Referer。"""
    headers = {"User-Agent": DEFAULT_UA, "Range": "bytes=0-2048"}
    ua = re.search(r'http-user-agent="([^"]+)"', extinf)
    ref = re.search(r'http-referer="([^"]+)"', extinf)
    if ua:
        headers["User-Agent"] = ua.group(1)
    if ref:
        headers["Referer"] = ref.group(1)
    return headers


def probe(url, headers):
    """发一次带 Range 的 GET，返回 (code, final_url, content_type, body)。"""
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return (
            resp.status,
            resp.geturl(),
            resp.headers.get("Content-Type", ""),
            resp.read(2048),
        )


def check(item):
    extinf, url = item
    headers = stream_headers(extinf)
    try:
        code, final, ctype, body = probe(url, headers)
    except urllib.error.HTTPError as exc:
        code = exc.code
        # 部分源用默认 UA 会 403，换通用浏览器 UA 重试一次
        if code in (401, 403, 406):
            try:
                retry_headers = dict(headers)
                retry_headers["User-Agent"] = DEFAULT_UA
                code, final, ctype, body = probe(url, retry_headers)
            except Exception as exc2:
                return False, extinf, url, f"HTTP {code} -> {type(exc2).__name__}"
        else:
            return False, extinf, url, f"HTTP {code}"
    except Exception as exc:
        return False, extinf, url, f"{type(exc).__name__}: {str(exc)[:40]}"

    if not (200 <= code < 400):
        return False, extinf, url, f"HTTP {code}"

    final_low = final.lower()
    for marker in BAD_MARKERS:
        if marker in final_low:
            return False, extinf, url, f"占位重定向 -> {final[:70]}"
    for marker in BAD_MARKERS:
        if marker.encode() in body[:512].lower():
            return False, extinf, url, f"占位内容 -> {marker}"

    ctype_low = ctype.lower()
    if b"#extm3u" in body[:128].lower() or "mpegurl" in ctype_low:
        return True, extinf, url, f"OK m3u8 ({code})"
    if any(
        t in ctype_low
        for t in ("video/", "audio/mpeg", "application/octet-stream")
    ) and len(body) > 0:
        return True, extinf, url, f"OK {ctype_low.split('/')[-1][:12]} ({code})"
    if len(body) >= 188 and body[0] == 0x47:
        return True, extinf, url, f"OK ts ({code})"

    return False, extinf, url, f"非视频响应 {ctype[:24] or 'empty'} ({code})"


def previous_count(path):
    """读取上次结果条数；仅当文件带 VERIFIED 标记时才用于保护判断。"""
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"^#VERIFIED count=(\d+)", text, re.M)
    return int(m.group(1)) if m else None


def main():
    merged = []
    seen = set()
    for source in SOURCES:
        try:
            entries = parse(fetch(source))
            added = 0
            for extinf, url in entries:
                name = channel_name(extinf)
                if matched(name) and url not in seen:
                    seen.add(url)
                    merged.append((extinf, url))
                    added += 1
            print(f"OK   {source}  entries={len(entries)}  added={added}", flush=True)
        except Exception as exc:
            print(f"FAIL {source}  {exc}", flush=True)

    print(f"\n候选 {len(merged)} 条，并发测活 workers={WORKERS} timeout={TIMEOUT}s", flush=True)
    start = time.time()
    alive = []
    reasons = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for ok, extinf, url, why in ex.map(check, merged):
            if ok:
                alive.append((extinf, url))
            else:
                key = re.sub(r"\d+", "N", why).split(" ->")[0].strip()
                reasons[key] = reasons.get(key, 0) + 1
    elapsed = time.time() - start

    print(f"存活 {len(alive)} / {len(merged)}  用时 {elapsed:.1f}s", flush=True)
    for key, cnt in sorted(reasons.items(), key=lambda x: -x[1])[:10]:
        print(f"  {cnt:4d}  {key}", flush=True)

    output = Path("iptv.m3u")
    prev = previous_count(output)

    # 保护：存活过低或较上次腰斩，保留旧文件，不写空/坏列表
    if len(alive) < ALIVE_FLOOR:
        print(f"ERROR 存活 {len(alive)} < 下限 {ALIVE_FLOOR}，保留原文件不更新", flush=True)
        sys.exit(1)
    if prev and len(alive) < prev * 0.5:
        print(f"ERROR 存活 {len(alive)} 不足上次 {prev} 的一半，疑似网络故障，保留原文件", flush=True)
        sys.exit(1)

    lines = [
        f'#EXTM3U x-tvg-url="{EPG_URL}"',
        f"#VERIFIED count={len(alive)} at {time.strftime('%Y-%m-%dT%H%MZ', time.gmtime())}",
    ]
    for extinf, url in alive:
        lines.append(extinf)
        lines.append(url)

    tmp = output.with_suffix(".m3u.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(output)
    print(f"\n生成 {output}：{len(alive)} 条已验证流", flush=True)


if __name__ == "__main__":
    main()
