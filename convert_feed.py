#!/usr/bin/env python3
"""
dfplus.io の Criteo 用フィード → 画像だけ JPEG に差し替えたフィード

流れ:
  1. dfplus.io が出力した CSV をダウンロード
  2. bigimage 列の webp 画像を JPEG に変換して docs/images/ に保存（前回までに作った画像は再利用）
  3. bigimage の URL だけを JPEG（GitHub Pages）の URL に書きかえる
     ほかの列・行の順番・クォートの付け方・文字コードは元のまま
  4. docs/feed.csv と docs/status.json を書き出す

使い方:
  python convert_feed.py                    # 通常実行
  python convert_feed.py --source 元.csv     # 手元の CSV ファイルで試す
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
import yaml
from PIL import Image

ROOT = Path(__file__).resolve().parent
DOCS = ROOT / "docs"
IMG_DIR = DOCS / "images"
FEED_PATH = DOCS / "feed.csv"
STATUS_PATH = DOCS / "status.json"
JST = timezone(timedelta(hours=9))


def log(*a):
    print(datetime.now(JST).strftime("%H:%M:%S"), *a, flush=True)


class StopUpdate(Exception):
    """安全のため更新を止める（前回のフィードをそのまま残す）"""


# ------------------------------------------------------------------ CSV（元の書式をそのまま保つ）
def detect_format(text: str) -> dict:
    lines = text.split("\n", 2)
    header_quoted = lines[0].startswith('"')
    data_quoted = len(lines) > 1 and lines[1].startswith('"')
    return {
        "newline": "\r\n" if "\r\n" in text[:5000] else "\n",
        "header_quoted": header_quoted,
        "data_quoted": data_quoted,
        "ends_with_newline": text.endswith("\n"),
    }


def parse_csv(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline="")))


def dump_csv(rows: list[list[str]], fmt: dict) -> str:
    out = io.StringIO(newline="")
    nl = fmt["newline"]
    hq = csv.QUOTE_ALL if fmt["header_quoted"] else csv.QUOTE_MINIMAL
    dq = csv.QUOTE_ALL if fmt["data_quoted"] else csv.QUOTE_MINIMAL
    csv.writer(out, quoting=hq, lineterminator=nl).writerow(rows[0])
    csv.writer(out, quoting=dq, lineterminator=nl).writerows(rows[1:])
    s = out.getvalue()
    if not fmt["ends_with_newline"] and s.endswith(nl):
        s = s[: -len(nl)]
    return s


# ------------------------------------------------------------------ 画像
def needs_convert(url: str, exts: list[str]) -> bool:
    path = urlparse(url).path.lower()
    return any(path.endswith("." + e.lower()) for e in exts)


def jpeg_name(url: str) -> str:
    stem = Path(urlparse(url).path).stem
    stem = re.sub(r"[^\w-]", "_", stem) or "image"
    return f"{stem}.jpg"


def to_jpeg(data: bytes, quality: int, min_width: int) -> bytes:
    im = Image.open(io.BytesIO(data))
    im.load()
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    else:
        im = im.convert("RGB")
    if min_width and im.width < min_width:
        im = im.resize((min_width, round(im.height * min_width / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
    return buf.getvalue()


class ImageConverter:
    def __init__(self, cfg: dict, session: requests.Session):
        self.cfg = cfg
        self.s = session
        self.delay = float(cfg.get("delay_seconds", 0.2))
        self.new = 0
        self.reused = 0
        self.errors: dict[str, int] = {}
        self.error_samples: list[str] = []
        self.lock = threading.Lock()

    def download(self, url: str) -> bytes | None:
        last = None
        for i in range(3):
            try:
                r = self.s.get(url, timeout=30)
                if r.status_code == 200 and r.content:
                    return r.content
                last = r.status_code
                if r.status_code in (403, 404, 410):
                    break
            except requests.RequestException as e:
                last = type(e).__name__
            time.sleep(3 * (i + 1))
        # 失敗の理由（HTTPの番号など）を記録する
        with self.lock:
            self.errors[str(last)] = self.errors.get(str(last), 0) + 1
            if len(self.error_samples) < 5:
                self.error_samples.append(f"{last} {url}")
        return None

    def convert(self, url: str) -> str | None:
        """変換した JPEG のファイル名を返す。失敗したら None"""
        name = jpeg_name(url)
        if (IMG_DIR / name).exists():
            self.reused += 1
            return name
        data = self.download(url)
        time.sleep(self.delay)
        if data is None:
            return None
        try:
            jpg = to_jpeg(data, int(self.cfg.get("image_quality", 85)), int(self.cfg.get("image_min_width") or 0))
        except Exception as e:
            log("  画像を変換できませんでした:", url, e)
            return None
        IMG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = IMG_DIR / (name + ".tmp")
        tmp.write_bytes(jpg)
        tmp.replace(IMG_DIR / name)
        self.new += 1
        return name


# ------------------------------------------------------------------ メイン
def load_source(cfg: dict, session: requests.Session, local: str | None) -> str:
    if local:
        raw = Path(local).read_bytes()
    else:
        r = session.get(cfg["source_url"], timeout=60)
        if r.status_code != 200:
            raise StopUpdate(f"元のフィードを取得できませんでした（HTTP {r.status_code}）。dfplus.io の出力URLが変わっていないか確認してください")
        raw = r.content
    if raw.startswith(b"\xef\xbb\xbf"):
        raise StopUpdate("元のフィードに BOM が付いています。想定外の形式なので止めました")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise StopUpdate("元のフィードが UTF-8 ではありません。想定外の形式なので止めました")


def run(cfg: dict, local_source: str | None = None) -> dict:
    session = requests.Session()
    session.headers["User-Agent"] = cfg.get("user_agent", "CriteoFeedConverter/2.0")
    now = datetime.now(JST)
    prev = json.loads(STATUS_PATH.read_text(encoding="utf-8")) if STATUS_PATH.exists() else {}

    text = load_source(cfg, session, local_source)
    fmt = detect_format(text)
    rows = parse_csv(text)
    if len(rows) < 2:
        raise StopUpdate("元のフィードにデータ行がありません")
    header = rows[0]
    cols = [c for c in cfg.get("image_columns", ["bigimage"]) if c in header]
    if not cols:
        raise StopUpdate(f"画像の列 {cfg.get('image_columns')} が見つかりません。列名: {header}")
    n_rows = len(rows) - 1
    prev_rows = prev.get("rows") or 0
    ratio = float(cfg.get("max_drop_ratio", 0.5))
    if prev_rows and n_rows < prev_rows * (1 - ratio):
        raise StopUpdate(f"行数が前回 {prev_rows} 件 → 今回 {n_rows} 件に急減したため、更新を止めました")
    # 元の書式を保てるか確認（保てない場合は止める）
    if dump_csv(rows, fmt) != text:
        raise StopUpdate("元のフィードの書式をそのまま再現できませんでした（想定外の形式）")

    exts = cfg.get("convert_extensions", ["webp"])
    base = cfg["public_base_url"].rstrip("/")
    idx = [header.index(c) for c in cols]
    targets = sorted({r[i] for r in rows[1:] for i in idx if r[i] and needs_convert(r[i], exts)})
    log(f"元フィード {n_rows} 行 / 変換する画像 {len(targets)} 種類")

    conv = ImageConverter(cfg, session)
    with ThreadPoolExecutor(max_workers=int(cfg.get("concurrency", 4))) as ex:
        results = dict(zip(targets, ex.map(conv.convert, targets)))

    failed_rows = []
    on_err = cfg.get("on_image_error", "noimage")
    for r in rows[1:]:
        for i in idx:
            u = r[i]
            if u in results:
                if results[u]:
                    r[i] = f"{base}/images/{results[u]}"
                else:
                    failed_rows.append(r[0])
                    if on_err == "noimage" and cfg.get("fallback_image"):
                        r[i] = cfg["fallback_image"]

    if conv.errors:
        log("  画像を取得できなかった理由（HTTPの番号: 件数）:", conv.errors, "例:", conv.error_samples)
    if targets and len([v for v in results.values() if v]) == 0:
        raise StopUpdate(f"画像が1枚も取得できませんでした（理由 HTTPの番号: 件数 = {conv.errors} / 例: {conv.error_samples[:2]}）")

    DOCS.mkdir(parents=True, exist_ok=True)
    tmp = FEED_PATH.with_suffix(".csv.tmp")
    tmp.write_bytes(dump_csv(rows, fmt).encode("utf-8"))
    tmp.replace(FEED_PATH)

    used = {v for v in results.values() if v}
    removed = 0
    if IMG_DIR.exists():
        for p in IMG_DIR.glob("*.jpg"):
            if p.name not in used:
                p.unlink()
                removed += 1

    status = {
        "ok": True,
        "updated_at": now.isoformat(timespec="seconds"),
        "rows": n_rows,
        "images_total": len(targets),
        "images_new": conv.new,
        "images_reused": conv.reused,
        "images_failed": len(targets) - len(used),
        "failed_ids": failed_rows[:50],
        "images_removed": removed,
        "image_errors": conv.errors,
        "message": "",
    }
    STATUS_PATH.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    log("完了:", json.dumps({k: v for k, v in status.items() if k != "failed_ids"}, ensure_ascii=False))
    return status


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--source", help="URLの代わりに手元のCSVファイルを使う")
    args = ap.parse_args()
    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    try:
        run(cfg, args.source)
    except StopUpdate as e:
        log("更新を止めました:", e)
        prev = json.loads(STATUS_PATH.read_text(encoding="utf-8")) if STATUS_PATH.exists() else {}
        prev.update({"ok": False, "checked_at": datetime.now(JST).isoformat(timespec="seconds"), "message": str(e)})
        DOCS.mkdir(parents=True, exist_ok=True)
        STATUS_PATH.write_text(json.dumps(prev, ensure_ascii=False, indent=2), encoding="utf-8")
        sys.exit(1)  # GitHub Actions を「失敗」にして、メールで気づけるようにする


if __name__ == "__main__":
    main()
