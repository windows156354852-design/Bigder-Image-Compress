"""壓縮核心測試。測試圖片都在這裡用程式產生，不需要另外準備檔案。

執行：python -m pytest tests -q
"""

import io
import os
import random
import sys
import threading
from pathlib import Path

import pytest
from PIL import Image, ImageCms

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compressor as C  # noqa: E402


def noisy_rgb(w=800, h=600, seed=1):
    """有細節的測試照片（純色圖壓縮太容易，測不出東西）。"""
    rnd = random.Random(seed)
    img = Image.radial_gradient("L").resize((w, h)).convert("RGB")
    px = img.load()
    for _ in range(w * h // 6):
        x, y = rnd.randrange(w), rnd.randrange(h)
        px[x, y] = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
    return img


@pytest.fixture
def folder(tmp_path):
    return tmp_path


def save(img, path, **kw):
    img.save(path, **kw)
    return path


# ---------- 基本壓縮 ----------

@pytest.mark.parametrize("fmt,ext", [("jpg", ".jpg"), ("png", ".png"), ("webp", ".webp"), ("avif", ".avif")])
def test_each_format(folder, fmt, ext):
    src = save(noisy_rgb(), folder / "a.png")
    r = C.compress_file(src, C.Options(fmt=fmt, quality=70))
    assert r.ok, r.error
    assert r.dst.suffix == ext
    assert r.dst.parent.name == "compressed"
    with Image.open(r.dst) as im:
        assert im.size == (800, 600)


def test_original_untouched(folder):
    src = save(noisy_rgb(), folder / "a.jpg", quality=95)
    before = src.read_bytes()
    C.compress_file(src, C.Options(fmt="jpg", quality=50))
    C.compress_file(src, C.Options(fmt="webp", quality=50))
    assert src.read_bytes() == before


def test_name_collision(folder):
    src = save(noisy_rgb(), folder / "a.jpg", quality=95)
    r1 = C.compress_file(src, C.Options(fmt="jpg", quality=50))
    r2 = C.compress_file(src, C.Options(fmt="jpg", quality=50))
    assert r1.dst.name == "a.jpg"
    assert r2.dst.name == "a (1).jpg"


def test_png_and_jpg_same_stem_do_not_overwrite(folder):
    a = save(noisy_rgb(), folder / "x.png")
    b = save(noisy_rgb(seed=2), folder / "x.jpg", quality=95)
    r1 = C.compress_file(a, C.Options(fmt="jpg"))
    r2 = C.compress_file(b, C.Options(fmt="jpg"))
    assert r1.dst != r2.dst and r1.dst.exists() and r2.dst.exists()


# ---------- 尺寸 ----------

def test_resize_long_edge_and_no_upscale(folder):
    src = save(noisy_rgb(4000, 3000), folder / "big.jpg", quality=90)
    r = C.compress_file(src, C.Options(fmt="jpg", max_long_edge=1920))
    with Image.open(r.dst) as im:
        assert im.size == (1920, 1440)
    small = save(noisy_rgb(400, 300), folder / "small.jpg", quality=90)
    r = C.compress_file(small, C.Options(fmt="jpg", max_long_edge=1920))
    with Image.open(r.dst) as im:
        assert im.size == (400, 300)


# ---------- 目標大小 ----------

@pytest.mark.parametrize("fmt", ["jpg", "webp", "avif"])
def test_target_size(folder, fmt):
    src = save(noisy_rgb(1600, 1200), folder / "t.png")
    r = C.compress_file(src, C.Options(fmt=fmt, quality=95, target_kb=400))
    assert r.ok, r.error
    assert r.after <= 400 * 1024
    assert 5 <= r.quality_used <= 95


def test_target_unreachable_warns(folder):
    src = save(noisy_rgb(3000, 2000), folder / "t.png")
    r = C.compress_file(src, C.Options(fmt="jpg", target_kb=5))
    assert r.ok
    assert any("最低" in n for n in r.notes)


def test_png_target_note(folder):
    src = save(noisy_rgb(), folder / "t.png")
    r = C.compress_file(src, C.Options(fmt="png", target_kb=10))
    assert any("無損" in n for n in r.notes)


# ---------- 色彩模式 ----------

def test_transparent_png_to_jpg_white_background(folder):
    img = Image.new("RGBA", (100, 100), (255, 0, 0, 0))
    src = save(img, folder / "t.png")
    r = C.compress_file(src, C.Options(fmt="jpg", quality=95))
    with Image.open(r.dst) as im:
        r_, g, b = im.convert("RGB").getpixel((50, 50))
        assert r_ > 240 and g > 240 and b > 240


def test_transparent_kept_in_webp(folder):
    img = Image.new("RGBA", (100, 100), (255, 0, 0, 0))
    src = save(img, folder / "t.png")
    r = C.compress_file(src, C.Options(fmt="webp"))
    with Image.open(r.dst) as im:
        assert im.mode == "RGBA"


def test_palette_with_transparency(folder):
    img = Image.new("P", (50, 50), 0)
    img.putpalette([255, 0, 0, 0, 255, 0] + [0] * 762)
    img.info["transparency"] = 0
    src = save(img, folder / "p.png", transparency=0)
    for fmt in ("jpg", "png", "webp", "avif"):
        assert C.compress_file(src, C.Options(fmt=fmt)).ok


def test_cmyk_jpg_stays_cmyk_for_jpg_and_converts_for_webp(folder):
    src = save(noisy_rgb().convert("CMYK"), folder / "c.jpg", quality=95)
    r = C.compress_file(src, C.Options(fmt="jpg"))
    with Image.open(r.dst) as im:
        assert im.mode == "CMYK"
    r = C.compress_file(src, C.Options(fmt="webp"))
    assert r.ok and any("CMYK" in n for n in r.notes)


def test_16bit_grayscale(folder):
    img = Image.linear_gradient("L").resize((256, 256)).convert("I").point(lambda v: v * 256)
    img = img.convert("I;16")
    src = save(img, folder / "g16.png")
    r = C.compress_file(src, C.Options(fmt="jpg"))
    assert r.ok, r.error
    with Image.open(r.dst) as im:
        lo, hi = im.convert("L").getextrema()
        assert hi - lo > 200  # 沒有變成全白或全黑


# ---------- 中繼資料 ----------

def make_exif_jpg(path, orientation=6):
    img = noisy_rgb(400, 200)
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010F] = "TestCam"
    gps = {1: "N", 2: (25.0, 1.0, 0.0)}
    exif[0x8825] = gps
    img.save(path, exif=exif.tobytes(), quality=95)
    return path


def test_auto_rotate(folder):
    src = make_exif_jpg(folder / "r.jpg", orientation=6)  # 需要轉 90 度
    r = C.compress_file(src, C.Options(fmt="jpg"))
    with Image.open(r.dst) as im:
        assert im.size == (200, 400)


def test_strip_exif_removes_gps(folder):
    src = make_exif_jpg(folder / "e.jpg")
    for fmt in ("jpg", "webp", "avif"):
        r = C.compress_file(src, C.Options(fmt=fmt, strip_exif=True))
        with Image.open(r.dst) as im:
            assert len(im.getexif()) == 0, fmt


def test_keep_exif_resets_orientation(folder):
    src = make_exif_jpg(folder / "k.jpg", orientation=6)
    r = C.compress_file(src, C.Options(fmt="jpg", strip_exif=False))
    with Image.open(r.dst) as im:
        ex = im.getexif()
        assert ex.get(0x010F) == "TestCam"
        assert ex.get(0x0112) == 1
        assert im.size == (200, 400)


def test_icc_profile_preserved(folder):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes()
    src = save(noisy_rgb(), folder / "icc.jpg", icc_profile=icc, quality=95)
    for fmt in ("jpg", "png", "webp", "avif"):
        r = C.compress_file(src, C.Options(fmt=fmt))
        with Image.open(r.dst) as im:
            assert im.info.get("icc_profile") == icc, fmt


def test_dpi_preserved(folder):
    src = save(noisy_rgb(), folder / "d.jpg", dpi=(300, 300), quality=95)
    r = C.compress_file(src, C.Options(fmt="jpg"))
    with Image.open(r.dst) as im:
        assert round(im.info["dpi"][0]) == 300


# ---------- 錯誤處理 ----------

def test_broken_file(folder):
    bad = folder / "bad.jpg"
    bad.write_bytes(b"\xff\xd8\xff not really a jpeg")
    r = C.compress_file(bad, C.Options())
    assert not r.ok and r.error


def test_not_an_image(folder):
    txt = folder / "note.txt"
    txt.write_text("hi")
    r = C.compress_file(txt, C.Options())
    assert not r.ok and "不支援" in r.error


def test_large_image_needs_confirm(folder, monkeypatch):
    src = save(noisy_rgb(300, 300), folder / "l.png")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 50_000)  # 模擬超大圖
    r = C.compress_file(src, C.Options())
    assert not r.ok and r.needs_large_confirm
    r = C.compress_file(src, C.Options(), allow_large=True)
    assert r.ok


def test_cancel(folder):
    src = save(noisy_rgb(), folder / "c.png")
    ev = threading.Event()
    ev.set()
    with pytest.raises(C.Cancelled):
        C.compress_file(src, C.Options(target_kb=50), cancel=ev)


def test_keep_format_for_bmp(folder):
    src = save(noisy_rgb(), folder / "b.bmp")
    r = C.compress_file(src, C.Options(fmt="keep"))
    assert r.ok and r.dst.suffix == ".jpg"


def test_already_small_copies_original(folder):
    src = save(noisy_rgb(), folder / "s.jpg", quality=30)
    r = C.compress_file(src, C.Options(fmt="jpg", quality=95, strip_exif=False))
    assert r.ok
    assert r.dst.read_bytes() == src.read_bytes()


# ---------- 收集檔案 / 比較 ----------

def test_collect_skips_compressed(folder):
    save(noisy_rgb(50, 50), folder / "a.jpg")
    (folder / "sub").mkdir()
    save(noisy_rgb(50, 50), folder / "sub" / "b.png")
    (folder / "compressed").mkdir()
    save(noisy_rgb(50, 50), folder / "compressed" / "old.jpg")
    (folder / "readme.txt").write_text("x")
    files = C.collect_files([folder])
    names = sorted(p.name for p in files)
    assert names == ["a.jpg", "b.png"]


def test_compare(folder):
    src = save(noisy_rgb(), folder / "cmp.jpg", quality=95)
    before, rows = C.compare_formats(src, C.Options(quality=75))
    assert before > 0
    assert [r.fmt for r in rows] == ["jpg", "png", "png8", "webp", "avif"]
    assert all(r.ok for r in rows)
    p = C.save_compare_row(src, rows[3])
    assert p.suffix == ".webp" and p.exists()


@pytest.mark.skipif(not C.HEIC_SUPPORTED, reason="沒有安裝 pillow-heif")
def test_heic_input(folder):
    src = folder / "iphone.heic"
    noisy_rgb(400, 300).save(src, format="HEIF", quality=90)
    r = C.compress_file(src, C.Options(fmt="keep"))
    assert r.ok, r.error
    assert r.dst.suffix == ".jpg"


# ---------- 測試大小（預估） ----------

def test_estimate_writes_nothing_and_matches(folder):
    src = save(noisy_rgb(), folder / "e.png")
    opts = C.Options(fmt="webp", quality=70)
    res, enc = C.estimate_file(src, opts)
    assert res.ok and enc is not None and res.after > 0
    assert not (folder / "compressed").exists()          # 預估不寫檔
    real = C.compress_file(src, opts)
    assert real.after == res.after                        # 預估和實際一樣


def test_compress_with_cached_result(folder):
    src = save(noisy_rgb(), folder / "c.png")
    opts = C.Options(fmt="jpg", quality=60, target_kb=40)
    res, enc = C.estimate_file(src, opts)
    out = C.compress_file(src, opts, cached=enc)
    assert out.ok and out.after == res.after
    assert out.dst.read_bytes() == enc.data


def test_estimate_errors(folder):
    bad = folder / "bad.jpg"
    bad.write_bytes(b"nope")
    res, enc = C.estimate_file(bad, C.Options())
    assert not res.ok and enc is None and res.error


# ---------- 目前圖片資訊 ----------

def test_image_summary(folder):
    src = make_exif_jpg(folder / "s.jpg", orientation=6)   # 存成 400×200，轉正後是 200×400
    info = C.image_summary(src)
    assert info.fmt == "JPG" and info.color == "RGB"
    assert (info.width, info.height) == (200, 400)
    cmyk = save(noisy_rgb(50, 40).convert("CMYK"), folder / "c.jpg")
    assert "CMYK" in C.image_summary(cmyk).color
    bad = folder / "bad.png"
    bad.write_bytes(b"x")
    assert C.image_summary(bad).error


# ---------- 四種縮放方式 ----------

def test_resize_percent(folder):
    src = save(noisy_rgb(1000, 600), folder / "p.png")
    r = C.compress_file(src, C.Options(fmt="jpg", scale_percent=50))
    with Image.open(r.dst) as im:
        assert im.size == (500, 300)


def test_resize_print_size_sets_dpi_and_matches_orientation(folder):
    src = save(noisy_rgb(4000, 3000), folder / "photo.jpg", quality=90)   # 橫式
    # 4×6 吋（直式 10.2×15.2 cm），300 DPI → 自動轉成橫式 15.2×10.2 cm（最大 1795×1205 像素）
    # 4:3 的照片要完整放進去、不變形 → 高度碰到 1205，寬度 1607
    r = C.compress_file(src, C.Options(fmt="jpg", print_cm=(10.2, 15.2), print_dpi=300))
    with Image.open(r.dst) as im:
        w, h = im.size
        assert w > h
        assert abs(h - 1205) <= 1 and w <= 1795 and abs(w / h - 4 / 3) < 0.01
        assert round(im.info["dpi"][0]) == 300


def test_resize_print_low_resolution_warns(folder):
    src = save(noisy_rgb(800, 600), folder / "small.jpg", quality=90)
    r = C.compress_file(src, C.Options(fmt="jpg", print_cm=(21.0, 29.7), print_dpi=300))
    with Image.open(r.dst) as im:
        assert im.size == (800, 600)            # 不放大
    assert any("解析度不足" in n for n in r.notes)


def test_target_size_preview():
    assert C.target_size(4032, 3024, C.Options(max_long_edge=1920))[0] == (1920, 1440)
    assert C.target_size(1000, 500, C.Options(max_long_edge=1920))[0] is None
    assert C.target_size(1000, 500, C.Options(scale_percent=25))[0] == (250, 125)


# ---------- PNG 減色 ----------

def test_png8_smaller_and_keeps_alpha(folder):
    img = noisy_rgb(600, 400).convert("RGBA")
    img.putalpha(Image.linear_gradient("L").resize((600, 400)))
    src = save(img, folder / "logo.png")
    full = C.compress_file(src, C.Options(fmt="png"))
    small = C.compress_file(src, C.Options(fmt="png8", quality=80))
    assert small.ok and small.dst.suffix == ".png"
    assert small.after < full.after * 0.7
    with Image.open(small.dst) as im:
        assert im.mode == "P" and "transparency" in im.info


def test_png8_target_size(folder):
    src = save(noisy_rgb(800, 600), folder / "t.png")
    r = C.compress_file(src, C.Options(fmt="png8", quality=100, target_kb=300))
    assert r.ok and (r.after <= 300 * 1024 or any("最低" in n for n in r.notes))


# ---------- 輸出與檔案管理 ----------

def test_output_dir_keep_structure_suffix_and_dates(folder, tmp_path_factory):
    srcdir = folder / "相簿"
    (srcdir / "旅行").mkdir(parents=True)
    save(noisy_rgb(100, 80), srcdir / "a.jpg", quality=95)
    b = save(noisy_rgb(100, 80, seed=3), srcdir / "旅行" / "b.jpg", quality=95)
    old = 1_600_000_000
    os.utime(b, (old, old))
    out = tmp_path_factory.mktemp("輸出")
    items = C.collect_files_with_roots([srcdir])
    opts = C.Options(fmt="jpg", quality=60, output_mode="path", output_dir=str(out), keep_structure=True,
                     name_custom=True, name_suffix="_小", keep_dates=True)
    res = [C.compress_file(p, opts, root=r) for p, r in items]
    names = sorted(r.dst.relative_to(out).as_posix() for r in res)
    assert names == ["相簿/a_小.jpg", "相簿/旅行/b_小.jpg"]
    rb = next(r for r in res if r.src.name == "b.jpg")
    assert int(rb.dst.stat().st_mtime) == old


def test_custom_name_prefix_suffix_seq_and_date(folder):
    src = save(noisy_rgb(50, 50), folder / "image.jpg", quality=95)
    o = C.Options(fmt="webp", name_custom=True, name_prefix="旅遊_", name_suffix="_compressed",
                  name_seq="seq", seq_start=5)
    r = C.compress_file(src, o, index=2)
    assert r.dst.name == "旅遊_image_compressed_07.webp"
    r = C.compress_file(src, C.Options(fmt="jpg", name_custom=True, name_suffix="", name_seq="mdate"))
    assert r.dst.stem.startswith("image_") and len(r.dst.stem) == len("image_") + 8


def test_keep_original_name(folder):
    src = save(noisy_rgb(50, 50), folder / "keep.jpg", quality=95)
    r = C.compress_file(src, C.Options(fmt="jpg", name_custom=False, name_prefix="X"))
    assert r.dst.name == "keep.jpg" and r.dst.parent.name == "compressed"


def test_bad_chars_in_name_text(folder):
    src = save(noisy_rgb(50, 50), folder / "y.jpg", quality=95)
    r = C.compress_file(src, C.Options(fmt="jpg", name_custom=True, name_suffix='_a:b*?'))
    assert r.ok and r.dst.name == "y_a_b__.jpg"


def test_same_folder_auto_numbers_and_never_overwrites(folder):
    src = save(noisy_rgb(80, 60), folder / "same.jpg", quality=95)
    before = src.read_bytes()
    r = C.compress_file(src, C.Options(fmt="jpg", quality=40, output_mode="same"))
    assert r.ok and r.dst.parent == folder and r.dst.name == "same (1).jpg"   # 系統預設的 (1)
    assert src.read_bytes() == before
    r = C.compress_file(src, C.Options(fmt="webp", output_mode="same"))
    assert r.dst.name == "same.webp"                                         # 副檔名不同就不用加


def test_relative_path_is_subfolder_of_each_image(folder):
    (folder / "a").mkdir()
    (folder / "b").mkdir()
    s1 = save(noisy_rgb(50, 50), folder / "a" / "1.jpg", quality=95)
    s2 = save(noisy_rgb(50, 50), folder / "b" / "2.jpg", quality=95)
    o = C.Options(fmt="jpg", output_dir="縮小版")
    assert C.compress_file(s1, o).dst.parent == folder / "a" / "縮小版"
    assert C.compress_file(s2, o).dst.parent == folder / "b" / "縮小版"
    assert C.compress_file(s1, C.Options(fmt="jpg", output_dir="  ")).dst.parent.name == "compressed"


@pytest.fixture
def fake_trash(folder, monkeypatch):
    """假的資源回收筒：把檔案搬到 trash 資料夾，方便檢查。"""
    trash = folder / "_trash"
    trash.mkdir()

    def move(p):
        Path(p).rename(trash / Path(p).name)
    monkeypatch.setattr(C, "send_to_trash", move)
    return trash


def test_overwrite_same_format_replaces_and_trashes_original(folder, fake_trash):
    src = save(noisy_rgb(400, 300), folder / "photo.jpg", quality=95)
    before = src.read_bytes()
    r = C.compress_file(src, C.Options(fmt="jpg", quality=40, overwrite=True))
    assert r.ok and r.dst == src and src.exists()
    assert src.read_bytes() != before and r.after < len(before)
    assert (fake_trash / "photo.jpg").read_bytes() == before        # 原圖在回收筒，可以還原
    assert not list(folder.glob("~*"))                                # 暫存檔不留
    assert any("資源回收筒" in n for n in r.notes)


def test_overwrite_format_change(folder, fake_trash):
    src = save(noisy_rgb(400, 300), folder / "pic.jpg", quality=95)
    r = C.compress_file(src, C.Options(fmt="webp", overwrite=True))
    assert r.ok and r.dst == folder / "pic.webp" and not src.exists()
    assert (fake_trash / "pic.jpg").exists()


def test_overwrite_does_not_clobber_other_existing_file(folder, fake_trash):
    src = save(noisy_rgb(200, 150), folder / "x.jpg", quality=95)
    other = save(noisy_rgb(50, 50, seed=9), folder / "x.webp")
    other_bytes = other.read_bytes()
    r = C.compress_file(src, C.Options(fmt="webp", overwrite=True))
    assert r.dst.name == "x (1).webp" and other.read_bytes() == other_bytes


def test_overwrite_trash_failure_keeps_original(folder, monkeypatch):
    src = save(noisy_rgb(200, 150), folder / "keep.jpg", quality=95)
    before = src.read_bytes()

    def fail(p):
        raise OSError("這個磁碟沒有資源回收筒")
    monkeypatch.setattr(C, "send_to_trash", fail)
    r = C.compress_file(src, C.Options(fmt="jpg", quality=40, overwrite=True))
    assert not r.ok and "跳過" in r.error
    assert src.read_bytes() == before and not list(folder.glob("~*"))


def test_overwrite_skips_when_result_bigger(folder, fake_trash):
    src = save(noisy_rgb(200, 150), folder / "small.jpg", quality=30)
    before = src.read_bytes()
    r = C.compress_file(src, C.Options(fmt="jpg", quality=95, strip_exif=False, overwrite=True))
    assert r.ok and src.read_bytes() == before and not any(fake_trash.iterdir())


def test_encode_key_ignores_output_fields():
    a = C.Options(fmt="jpg", quality=70)
    b = C.Options(fmt="jpg", quality=70, output_mode="same", output_dir="X", name_custom=True, keep_dates=True)
    assert a.encode_key() == b.encode_key()
    assert a.encode_key() != C.Options(fmt="jpg", quality=71).encode_key()


# ---------- 報表 ----------

def test_csv_report_opens_in_excel_encoding(folder):
    rows = [{"name": "a.jpg", "folder": "D:\\相簿", "status": "已壓縮", "before": 2048, "after": 1024,
             "fmt": "JPG", "quality": 80, "dst": "D:\\相簿\\compressed\\a.jpg", "notes": ""},
            {"name": "壞.jpg", "folder": "D:\\相簿", "status": "失敗", "before": 10, "notes": "無法辨識"}]
    out = C.write_csv_report(folder / "報表.csv", rows)
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")           # UTF-8 BOM：Excel 開中文不會亂碼
    import csv
    lines = list(csv.reader(raw.decode("utf-8-sig").splitlines()))
    assert lines[0][0] == "檔名" and lines[1][5] == "50.0"
    assert lines[-1][0] == "合計" and lines[-1][2] == "1 張"


def test_csv_report_blocks_formula_injection(tmp_path):
    """檔名是 =、+、-、@ 開頭時，CSV 裡要加 ' ，Excel 才不會當公式執行。"""
    import csv
    rows = [{"name": "=HYPERLINK(\"http://x\")的照片.jpg", "folder": "+cmd", "status": "完成",
             "before": 2048, "after": 1024, "dst": "@out.jpg", "notes": "-說明"},
            {"name": "一般照片.jpg", "folder": "C:/圖片", "status": "完成", "before": 0, "after": 0}]
    out = C.write_csv_report(tmp_path / "r.csv", rows)
    with open(out, encoding="utf-8-sig", newline="") as f:
        data = list(csv.reader(f))
    assert data[1][0].startswith("'=") and data[1][1] == "'+cmd"
    assert data[1][8] == "'@out.jpg" and data[1][9] == "'-說明"
    assert data[2][0] == "一般照片.jpg"


def test_pasted_screenshot_goes_to_pictures_and_temp_is_cleaned(tmp_path, monkeypatch):
    """貼上的截圖：原圖在暫存區，壓縮結果存到「圖片\\Bigder 剪貼簿」；勾覆蓋原檔也不覆蓋暫存原圖。"""
    import tempfile
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    (tmp_path / "home" / "Pictures").mkdir(parents=True)
    session = C.paste_temp_root() / "session_1"
    session.mkdir(parents=True)
    shot = session / "截圖.png"
    Image.new("RGB", (300, 200), (10, 120, 200)).save(shot)
    assert C.is_pasted(shot)
    for opts in (C.Options(fmt="jpg"), C.Options(fmt="jpg", output_mode="same"),
                 C.Options(fmt="jpg", overwrite=True)):
        res = C.compress_file(shot, opts)
        assert res.ok, res.notes
        assert res.dst.parent == C.paste_output_dir()
        assert shot.exists()                       # 暫存原圖沒被動到
    # 關閉程式：只刪這次的資料夾
    other = C.paste_temp_root() / "session_2"
    other.mkdir()
    C.cleanup_paste_temp(session)
    assert not session.exists() and other.exists()
    assert len(list(C.paste_output_dir().iterdir())) == 3   # 壓縮結果還在


def test_cleanup_paste_temp_only_removes_old_sessions(tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    old, new = C.paste_temp_root() / "session_old", C.paste_temp_root() / "session_new"
    old.mkdir(parents=True)
    new.mkdir()
    t = os.path.getmtime(old) - 2 * 86400
    os.utime(old, (t, t))
    C.cleanup_paste_temp()
    assert not old.exists() and new.exists()


def test_normal_file_is_not_treated_as_pasted(tmp_path):
    f = tmp_path / "a.png"
    Image.new("RGB", (10, 10)).save(f)
    assert not C.is_pasted(f)
