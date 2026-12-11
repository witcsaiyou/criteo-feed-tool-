"""
変換ツールの動作テスト（ネットにはつながず、画像のダウンロードを手元で再現する）
  python tests/run_test.py                      # 同梱のサンプル（20行）で試す
  python tests/run_test.py 元のフィード.csv       # 本物の CSV で試す
"""
import csv
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import convert_feed as cf  # noqa: E402

SAMPLE = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "tests" / "sample_feed.csv"
BROKEN = set()


def fake_webp(seed: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (405, 227), (seed % 255, 120, 80, 255)).save(buf, "WEBP")
    return buf.getvalue()


class FakeResp:
    def __init__(self, status, content=b""):
        self.status_code, self.content = status, content


def fake_get(self, url, timeout=None):
    if url.endswith(".csv"):
        return FakeResp(200, SAMPLE.read_bytes())
    if url in BROKEN:
        return FakeResp(404)
    if url.endswith(".webp"):
        return FakeResp(200, fake_webp(len(url)))
    return FakeResp(404)


def main():
    cf.requests.Session.get = fake_get
    cf.time.sleep = lambda s: None
    work = Path(tempfile.mkdtemp())
    cf.DOCS, cf.IMG_DIR = work / "docs", work / "docs" / "images"
    cf.FEED_PATH, cf.STATUS_PATH = cf.DOCS / "feed.csv", cf.DOCS / "status.json"
    import yaml
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    cfg["public_base_url"] = "https://example.github.io/criteo-feed-tool"

    src_text = SAMPLE.read_text(encoding="utf-8")
    src = list(csv.reader(io.StringIO(src_text, newline="")))
    bi = src[0].index("bigimage")
    webps = [r for r in src[1:] if r[bi].endswith(".webp")]
    BROKEN.add(webps[0][bi])  # 1枚だけ取得失敗させる

    # --- 1回目
    st = cf.run(cfg)
    out_text = cf.FEED_PATH.read_text(encoding="utf-8")
    out = list(csv.reader(io.StringIO(out_text, newline="")))
    assert len(out) == len(src), "行数が変わった"
    changed_other = 0
    for a, b in zip(src, out):
        for j, (x, y) in enumerate(zip(a, b)):
            if j != bi and x != y:
                changed_other += 1
    assert changed_other == 0, "bigimage 以外の値が変わった"
    # bigimage 以外の書式（クォート・改行）も元のまま
    restored = [r[:] for r in out]
    for r_src, r_out in zip(src, restored):
        r_out[bi] = r_src[bi]
    assert cf.dump_csv(restored, cf.detect_format(src_text)) == src_text, "書式が変わった"
    for a, b in zip(src[1:], out[1:]):
        if a[bi] in BROKEN:
            assert b[bi] == cfg["fallback_image"]
        elif a[bi].endswith(".webp"):
            assert b[bi].startswith("https://example.github.io/criteo-feed-tool/images/") and b[bi].endswith(".jpg"), b[bi]
        else:
            assert a[bi] == b[bi]
    jpgs = list(cf.IMG_DIR.glob("*.jpg"))
    im = Image.open(jpgs[0])
    assert im.format == "JPEG" and im.mode == "RGB"
    assert st["images_failed"] == 1 and st["images_new"] == len({r[bi] for r in webps}) - 1
    print("1回目:", {k: v for k, v in st.items() if k != "failed_ids"})

    # --- 2回目: 画像は再利用される
    BROKEN.clear()
    st2 = cf.run(cfg)
    assert st2["images_new"] == 1 and st2["images_failed"] == 0, st2
    print("2回目:", {k: v for k, v in st2.items() if k != "failed_ids"})

    # --- 安全装置: 行数が急減したら止まり、前回のフィードが残る
    before = cf.FEED_PATH.read_bytes()
    small = work / "small.csv"
    small.write_text("\n".join(src_text.split("\n")[:3]) + "\n", encoding="utf-8")
    try:
        cf.run(cfg, str(small))
        raise AssertionError("急減で止まらなかった")
    except cf.StopUpdate as e:
        print("安全装置OK:", e)
    assert cf.FEED_PATH.read_bytes() == before

    # --- 安全装置: 列名が変わったら止まる
    renamed = work / "renamed.csv"
    renamed.write_text(src_text.replace("bigimage", "image_link", 1), encoding="utf-8")
    try:
        cf.run(cfg, str(renamed))
        raise AssertionError("列名変更で止まらなかった")
    except cf.StopUpdate as e:
        print("安全装置OK:", e)

    shutil.rmtree(work)
    print("\nすべてのテストに合格しました")


if __name__ == "__main__":
    main()
