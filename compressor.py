"""
Bigder 圖片壓縮 — 壓縮核心

這個檔案只負責「把一張圖壓好」，完全不碰介面，方便單獨測試。

處理一張圖的流程：
  1. 讀檔（含超大圖保護）→ 依 EXIF 自動轉正
  2. 記下原本的 ICC 色彩設定檔、DPI、EXIF
  3. 依輸出格式轉換色彩模式（透明→鋪背景、CMYK→RGB、16 位元→8 位元…）
  4. 依「長邊最大像素」等比例縮小（不放大）
  5. 編碼：一般模式直接用指定品質；有「目標大小」時用二分搜尋找最高可用品質
  6. 寫到原資料夾底下的 compressed\\，撞名自動加 (1)、(2)，絕不覆蓋原檔
"""

from __future__ import annotations

import io
import os
import threading
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageCms, ImageOps, features

# iPhone 的 HEIC 照片：有裝 pillow-heif 才能讀，沒裝也不影響其他功能
try:
    import pillow_heif  # type: ignore

    pillow_heif.register_heif_opener()
    HEIC_SUPPORTED = True
except Exception:  # pragma: no cover - 依環境而定
    HEIC_SUPPORTED = False

AVIF_SUPPORTED = bool(features.check("avif"))

OUTPUT_DIR_NAME = "compressed"

INPUT_EXTENSIONS = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".avif",
    ".bmp", ".tif", ".tiff", ".gif", ".heic", ".heif",
}


# ---------------------------------------------------------------------------
# 下拉選單的選項與說明（介面直接讀這裡的文字，改文案只要改這裡）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Choice:
    key: str
    label: str
    pros: str
    cons: str
    use: str
    compat: int = 0  # 相容性 1–5 顆星；0 代表不顯示


FORMAT_CHOICES: list[Choice] = [
    Choice("keep", "維持原格式",
           "不會發生對方打不開的問題",
           "不能利用新格式再省空間；HEIC、TIFF 等格式會改存成 JPG",
           "不確定對方用什麼軟體時", 0),
    Choice("jpg", "JPG",
           "誰都打得開，印刷廠也收",
           "不支援透明背景；同畫質下檔案比新格式大",
           "寄信、LINE、交給印刷廠", 5),
    Choice("png", "PNG（無損）",
           "畫質完全不變，支援透明背景",
           "照片會非常大；品質滑桿和目標大小對它無效",
           "截圖、Logo、文字圖", 5),
    Choice("png8", "PNG（減色・檔案小）",
           "顏色減到256色以內，通常省60～80%，保留透明背景",
           "漸層、照片可能出現色階；品質滑桿＝顏色數量",
           "Logo、截圖、圖示、插畫", 5),
    Choice("webp", "WebP",
           "比JPG小約2～3成，支援透明背景",
           "舊版Office、部分印刷廠和舊軟體可能不收",
           "網站、社群平台", 4),
    Choice("avif", "AVIF",
           "比JPG小約4～5成，畫質好",
           "壓縮很慢；部分看圖軟體、Office打不開",
           "網站、追求最小檔案", 3),
]

# 尺寸選單：value 是「長邊最大像素」；custom / percent / print 三種需要另外輸入數值
SIZE_CHOICES: list[tuple[Choice, Optional[int]]] = [
    (Choice("orig", "原尺寸（不縮放）", "保留所有細節", "檔案縮不太小", "印刷、之後還要修圖"), None),
    (Choice("3840", "長邊 3840 像素（4K 螢幕）", "大螢幕看依然清楚", "檔案約是1920的3～4倍", "作品集、大螢幕展示"), 3840),
    (Choice("2560", "長邊 2560 像素（2K 螢幕）", "清晰度和大小平衡", "手機上看不出跟1920的差別", "電腦瀏覽、相簿"), 2560),
    (Choice("1920", "長邊 1920 像素（Full HD・網路分享）", "最常用，檔案省很多", "放大裁切時細節不足", "網路分享、寄信"), 1920),
    (Choice("1280", "長邊 1280 像素（LINE・表單上傳）", "檔案很小，上傳很快", "電腦全螢幕看會略糊", "LINE、聊天軟體、表單上傳"), 1280),
    (Choice("1080", "長邊 1080 像素（IG 貼文）", "符合IG貼文寬度，上傳不會被再壓縮", "電腦全螢幕看會略糊", "Instagram、社群貼文"), 1080),
    (Choice("800", "長邊 800 像素（網頁小圖）", "非常小，網頁載入快", "只適合當小圖或縮圖", "網頁插圖、商品小圖、Email內文"), 800),
    (Choice("custom", "自訂長邊像素…", "想要多少像素都可以", "需要自己輸入數字", "有指定尺寸要求時"), None),
    (Choice("percent", "依百分比縮小…", "不用管像素，直接縮成原本的幾成", "每張圖結果尺寸不同", "只想「縮小一半」的時候"), None),
    (Choice("print", "依列印尺寸…", "輸入公分和DPI，自動算出像素並寫入DPI", "原圖解析度不夠時無法變清楚", "沖洗相片、印名片、海報"), None),
]
SIZE_INPUT_KEYS = {"custom", "percent", "print"}

# 常用列印尺寸（寬 × 高，公分；直式）
PRINT_PRESETS: list[tuple[str, Optional[tuple[float, float]]]] = [
    ("4×6 吋相片（10.2 × 15.2 cm）", (10.2, 15.2)),
    ("5×7 吋相片（12.7 × 17.8 cm）", (12.7, 17.8)),
    ("名片（9 × 5.4 cm）", (5.4, 9.0)),
    ("A5（14.8 × 21 cm）", (14.8, 21.0)),
    ("A4（21 × 29.7 cm）", (21.0, 29.7)),
    ("A3（29.7 × 42 cm）", (29.7, 42.0)),
    ("自訂", None),
]

TARGET_CHOICES: list[tuple[Choice, Optional[int]]] = [
    (Choice("none", "不限大小", "完全依品質滑桿，結果最可預期", "檔案大小不固定", "一般使用"), None),
    (Choice("2048", "2 MB 以下", "畫質幾乎不受影響", "部分網站仍嫌太大", "寄信附件"), 2048),
    (Choice("1024", "1 MB 以下", "多數網站和表單都能上傳", "大張照片可能需要降低品質", "網站上傳、報名表"), 1024),
    (Choice("500", "500 KB 以下", "上傳很快，省空間", "大照片建議同時縮小尺寸，否則品質會降很多", "政府/學校表單、履歷照片"), 500),
    (Choice("200", "200 KB 以下", "非常小", "畫質會明顯下降，務必搭配縮小尺寸", "大頭貼、有嚴格限制的表單"), 200),
]

EXIF_CHOICES: list[tuple[Choice, bool]] = [
    (Choice("strip", "移除", "刪除GPS位置、相機資訊，保護隱私，檔案也小一點",
            "拍攝日期等資訊也會一併刪除", "分享給別人、上傳網路"), True),
    (Choice("keep", "保留", "保留拍攝日期、相機設定", "照片可能帶有GPS位置，分享時有隱私風險",
            "自己備份、交給需要拍攝資訊的人"), False),
]


# ---------------------------------------------------------------------------
# 選項與結果
# ---------------------------------------------------------------------------

@dataclass
class Options:
    fmt: str = "jpg"                       # keep / jpg / png / webp / avif
    quality: int = 80                      # 1–100
    max_long_edge: Optional[int] = None    # 長邊最大像素（固定尺寸、自訂像素）；None = 不縮
    scale_percent: Optional[float] = None  # 依百分比縮小，例如 50 = 一半
    print_cm: Optional[tuple[float, float]] = None  # 依列印尺寸（寬, 高）公分
    print_dpi: int = 300                   # 列印解析度
    target_kb: Optional[int] = None        # None = 不限
    strip_exif: bool = True
    keep_icc: bool = True                  # v1 固定保留，避免顏色跑掉
    background: tuple[int, int, int] = (255, 255, 255)  # 透明轉 JPG 時的背景色
    # 輸出與檔案管理（不影響壓縮結果，只影響存到哪裡、叫什麼名字）
    output_mode: str = "path"              # path＝存到路徑欄的位置；same＝存回原資料夾
    output_dir: str = OUTPUT_DIR_NAME      # 相對路徑（例如 compressed）＝每張圖所在資料夾裡的子資料夾；
                                           # 完整路徑（例如 D:\\Pictures\\Compressed）＝存到那個資料夾
    keep_structure: bool = True            # 存到完整路徑時，保留拖進來的資料夾結構
    overwrite: bool = False                # 覆蓋原檔：原圖移到資源回收筒，壓好的檔案放回原位置
    name_custom: bool = False              # False＝保留原檔名；True＝自訂命名規則
    name_prefix: str = ""
    name_suffix: str = "_compressed"
    name_seq: str = "none"                 # none／seq 序號／mdate 修改日期／today 今天日期
    seq_start: int = 1
    keep_dates: bool = False               # 保留原檔的修改日期

    OUTPUT_FIELDS = ("output_mode", "output_dir", "keep_structure", "overwrite", "name_custom", "name_prefix",
                     "name_suffix", "name_seq", "seq_start", "keep_dates")

    def encode_key(self) -> tuple:
        """只看「會影響壓縮結果」的設定（測試大小的結果能不能沿用就看這個）。"""
        return tuple(sorted((k, v) for k, v in self.__dict__.items() if k not in self.OUTPUT_FIELDS))

    def resizes(self) -> bool:
        return bool(self.max_long_edge or self.scale_percent or self.print_cm)


@dataclass
class Result:
    src: Path
    ok: bool
    dst: Optional[Path] = None
    before: int = 0
    after: int = 0
    out_fmt: str = ""
    quality_used: Optional[int] = None
    notes: list[str] = field(default_factory=list)
    error: str = ""
    needs_large_confirm: bool = False      # 超大圖：介面要問使用者是否繼續

    @property
    def saved_ratio(self) -> float:
        if not self.before:
            return 0.0
        return 1 - self.after / self.before


class Cancelled(Exception):
    """使用者按了取消。"""


class CompressError(Exception):
    """可預期的錯誤（壞檔、不支援格式…），訊息會直接顯示給使用者。"""


class LargeImage(Exception):
    """圖片超過 Pillow 的安全門檻，需要使用者確認。"""


# ---------------------------------------------------------------------------
# 1. 讀檔
# ---------------------------------------------------------------------------

def load_image(path: Path, allow_large: bool = False) -> Image.Image:
    """讀圖並自動轉正。壞檔、超大圖都會轉成清楚的中文錯誤。"""
    if not path.exists():
        raise CompressError("找不到檔案")
    if path.suffix.lower() in (".heic", ".heif") and not HEIC_SUPPORTED:
        raise CompressError("缺少 HEIC 支援套件（pillow-heif）")

    with warnings.catch_warnings():
        # 超過約 8900 萬像素時 Pillow 只會「警告」，這裡把它變成要確認的狀況
        if allow_large:
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        else:
            warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(path) as im:
                im.load()
                src_format = im.format
                img = ImageOps.exif_transpose(im)
                img = img.copy() if img is im else img
        except Image.DecompressionBombWarning:
            raise LargeImage()
        except Image.DecompressionBombError:
            raise CompressError("圖片超過 1.7 億像素，為了安全不處理")
        except PermissionError:
            raise CompressError("沒有讀取權限（檔案可能被其他程式開啟）")
        except (Image.UnidentifiedImageError, SyntaxError):
            raise CompressError("無法辨識的圖片，可能檔案已損壞或不是圖片")
        except OSError as e:
            raise CompressError(f"讀取失敗，檔案可能已損壞（{e}）")

    img.info["_src_format"] = src_format or ""
    return img


# ---------------------------------------------------------------------------
# 2. 決定輸出格式
# ---------------------------------------------------------------------------

_PIL_TO_KEY = {"JPEG": "jpg", "MPO": "jpg", "PNG": "png", "WEBP": "webp", "AVIF": "avif"}
_EXT = {"jpg": ".jpg", "png": ".png", "png8": ".png", "webp": ".webp", "avif": ".avif"}


def _has_alpha(img: Image.Image) -> bool:
    return img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)


def resolve_format(img: Image.Image, fmt: str, notes: list[str]) -> str:
    if fmt != "keep":
        if fmt == "avif" and not AVIF_SUPPORTED:
            raise CompressError("這台電腦的 Pillow 不支援 AVIF，請改選其他格式")
        return fmt
    src = img.info.get("_src_format", "")
    key = _PIL_TO_KEY.get(src)
    if key == "avif" and not AVIF_SUPPORTED:
        key = None
    if key:
        return key
    out = "png" if _has_alpha(img) else "jpg"
    notes.append(f"原格式 {src or '未知'} 無法直接輸出，改存 {out.upper()}")
    return out


# ---------------------------------------------------------------------------
# 3. 色彩模式轉換
# ---------------------------------------------------------------------------

_SRGB_BYTES: Optional[bytes] = None


def _srgb_profile_bytes() -> bytes:
    global _SRGB_BYTES
    if _SRGB_BYTES is None:
        _SRGB_BYTES = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    return _SRGB_BYTES


def _cmyk_to_rgb(img: Image.Image, icc: Optional[bytes], notes: list[str]) -> tuple[Image.Image, Optional[bytes]]:
    """CMYK 轉 RGB：有色彩設定檔就用色彩管理轉，顏色才不會偏。"""
    if icc:
        try:
            src_prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            dst_prof = ImageCms.createProfile("sRGB")
            out = ImageCms.profileToProfile(img, src_prof, dst_prof, outputMode="RGB")
            notes.append("CMYK 已依色彩設定檔轉成 RGB（sRGB）")
            return out, _srgb_profile_bytes()
        except Exception:
            pass
    notes.append("CMYK 已轉成 RGB（原圖沒有色彩設定檔，顏色可能略有差異）")
    return img.convert("RGB"), None


def _to_8bit(img: Image.Image) -> Image.Image:
    """16 位元 / 32 位元灰階 → 8 位元，直接轉會變全白或全黑。"""
    if img.mode == "F":
        return img.point(lambda v: v * 255).convert("L")
    if img.mode != "I":
        img = img.convert("I")
    return img.point(lambda v: v * (1 / 256)).convert("L")


def prepare_mode(img: Image.Image, out: str, opts: Options, icc: Optional[bytes],
                 notes: list[str]) -> tuple[Image.Image, Optional[bytes]]:
    """把圖片轉成輸出格式能接受的色彩模式，回傳 (圖片, 要寫入的 ICC)。"""
    if img.mode.startswith("I") or img.mode == "F":
        img = _to_8bit(img)
        notes.append("16 位元圖已轉成 8 位元")
    if img.mode == "1":
        img = img.convert("L")

    if img.mode == "CMYK":
        if out == "jpg":
            return img, icc                      # JPG 可以直接存 CMYK，印刷用最安全
        img, icc = _cmyk_to_rgb(img, icc, notes)

    if img.mode in ("P", "PA"):
        if out in ("png", "png8"):
            return img, icc                      # PNG 保留調色盤，檔案比較小
        img = img.convert("RGBA" if _has_alpha(img) else "RGB")
    if img.mode == "LA" and out in ("webp", "avif", "png8"):
        img = img.convert("RGBA")
    if img.mode not in ("RGB", "RGBA", "L", "LA", "CMYK"):
        img = img.convert("RGBA" if _has_alpha(img) else "RGB")

    if out == "jpg" and img.mode in ("RGBA", "LA"):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, opts.background)
        bg.paste(rgba, mask=rgba.getchannel("A"))
        img = bg
        notes.append("透明背景已填成背景色")
    return img, icc


# ---------------------------------------------------------------------------
# 4. 縮放
# ---------------------------------------------------------------------------

def target_size(w: int, h: int, opts: Options) -> tuple[Optional[tuple[int, int]], list[str]]:
    """算出縮放後的尺寸（不放大）。回傳 (新尺寸或 None＝不縮, 說明)。介面的「即時試算」也用這個。"""
    notes: list[str] = []
    scale = 1.0
    if opts.print_cm:
        cw, ch = opts.print_cm
        if (w >= h) != (cw >= ch):              # 圖片和紙張直橫不同 → 紙張轉向配合圖片
            cw, ch = ch, cw
        pw, ph = cw / 2.54 * opts.print_dpi, ch / 2.54 * opts.print_dpi
        scale = min(pw / w, ph / h)
        if scale >= 1:
            real_dpi = min(w / (cw / 2.54), h / (ch / 2.54))
            if real_dpi < opts.print_dpi * 0.95:
                notes.append(f"原圖解析度不足：印成 {cw:g}×{ch:g} cm 約只有 {real_dpi:.0f} DPI"
                             f"（目標 {opts.print_dpi}），可能不夠清楚")
    elif opts.scale_percent:
        scale = opts.scale_percent / 100
    elif opts.max_long_edge:
        scale = opts.max_long_edge / max(w, h)
    if scale >= 1:
        return None, notes
    return (max(1, round(w * scale)), max(1, round(h * scale))), notes


def resize_image(img: Image.Image, opts: Options, notes: list[str]) -> Image.Image:
    new, extra = target_size(img.width, img.height, opts)
    notes.extend(extra)
    if new is None:
        return img
    if img.mode == "P":
        img = img.convert("RGBA")
    return img.resize(new, Image.Resampling.LANCZOS)


def resize_long_edge(img: Image.Image, max_edge: Optional[int]) -> Image.Image:
    """舊介面相容：只依長邊縮小。"""
    return resize_image(img, Options(max_long_edge=max_edge), [])


# ---------------------------------------------------------------------------
# 5. 編碼
# ---------------------------------------------------------------------------

LOSSY = {"jpg", "webp", "avif", "png8"}   # 有「品質」可以調的格式（png8 的品質＝顏色數量）


def png8_colors(quality: int) -> int:
    """PNG 減色：品質 1～100 對應 8～256 色。"""
    return max(8, min(256, round(8 + (quality / 100) * 248)))


def encode(img: Image.Image, out: str, quality: int, icc: Optional[bytes],
           exif: Optional[bytes], dpi) -> bytes:
    """把圖片編碼成 bytes（在記憶體裡做，不寫硬碟）。"""
    clean = img.copy()
    clean.info = {}  # 清空，避免 Pillow 偷偷把原本的 EXIF/XMP 帶出去
    kw: dict = {}
    if icc:
        kw["icc_profile"] = icc
    if exif:
        kw["exif"] = exif

    if out == "jpg":
        kw.update(quality=quality, optimize=True, progressive=True,
                  subsampling=0 if quality >= 90 else 2)
        if dpi:
            kw["dpi"] = dpi
        fmt = "JPEG"
    elif out == "png":
        kw.update(optimize=True)
        if dpi:
            kw["dpi"] = dpi
        fmt = "PNG"
    elif out == "png8":
        # 減色（量化）：把相近的顏色合併，24 位元變成 8 位元調色盤，透明也會保留
        if clean.mode not in ("RGB", "RGBA"):
            clean = clean.convert("RGBA" if "A" in clean.mode or "transparency" in img.info else "RGB")
        method = Image.Quantize.FASTOCTREE if clean.mode == "RGBA" else Image.Quantize.MEDIANCUT
        clean = clean.quantize(png8_colors(quality), method=method, dither=Image.Dither.FLOYDSTEINBERG)
        kw.update(optimize=True)
        if dpi:
            kw["dpi"] = dpi
        fmt = "PNG"
    elif out == "webp":
        kw.update(quality=quality, method=4)
        fmt = "WEBP"
    elif out == "avif":
        kw.update(quality=quality, speed=6)
        fmt = "AVIF"
    else:
        raise CompressError(f"未知的輸出格式：{out}")

    buf = io.BytesIO()
    clean.save(buf, fmt, **kw)
    return buf.getvalue()


def _check_cancel(cancel: Optional[threading.Event]) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def encode_to_target(img: Image.Image, out: str, target_bytes: int, max_q: int,
                     icc, exif, dpi, cancel=None) -> tuple[bytes, int, bool]:
    """
    二分搜尋：找出「檔案 ≤ 目標大小」的最高品質。
    回傳 (資料, 品質, 是否達標)。品質降到最低仍超過時，回傳最低品質的結果並標示未達標。
    """
    lo, hi = 5, max(5, min(max_q, 95))
    best: Optional[tuple[bytes, int]] = None
    smallest: Optional[tuple[bytes, int]] = None
    while lo <= hi:
        _check_cancel(cancel)
        mid = (lo + hi) // 2
        data = encode(img, out, mid, icc, exif, dpi)
        if smallest is None or len(data) < len(smallest[0]):
            smallest = (data, mid)
        if len(data) <= target_bytes:
            best = (data, mid)
            lo = mid + 1
        else:
            hi = mid - 1
    if best:
        return best[0], best[1], True
    assert smallest is not None
    return smallest[0], smallest[1], False


# ---------------------------------------------------------------------------
# 6. 輸出路徑
# ---------------------------------------------------------------------------

def output_dir_for(src: Path) -> Path:
    return src.parent / OUTPUT_DIR_NAME


_BAD_NAME_CHARS = '<>:"/\\|?*'


def safe_name(text: str) -> str:
    """去掉 Windows 檔名不能用的字元。"""
    return "".join("_" if c in _BAD_NAME_CHARS or ord(c) < 32 else c for c in text).strip(" .")


def output_target(src: Path, opts: Options, root: Optional[Path] = None, index: int = 0) -> tuple[Path, str]:
    """決定輸出的資料夾和檔名（不含副檔名）。
    root：使用者拖進來的資料夾（單獨拖的檔案是 None）；index：批次中的第幾張（序號用，從 0 開始）。"""
    pasted = is_pasted(src)
    if opts.overwrite and not pasted:
        return src.parent, src.stem                   # 覆蓋原檔：同資料夾、同檔名（實際寫入見 _overwrite_original）
    target_raw = Path((opts.output_dir or "").strip() or OUTPUT_DIR_NAME)
    if pasted and (opts.overwrite or opts.output_mode == "same" or not target_raw.is_absolute()):
        folder = paste_output_dir()                   # 暫存截圖：結果存到「圖片\Bigder 剪貼簿」，不放暫存區
    elif opts.output_mode == "same":
        folder = src.parent
    else:
        target = Path((opts.output_dir or "").strip() or OUTPUT_DIR_NAME)
        if target.is_absolute():                      # 完整路徑：全部存到同一個資料夾
            folder = target
            if opts.keep_structure and root is not None:
                try:
                    folder = folder / root.name / src.parent.relative_to(root)
                except ValueError:
                    pass
        else:                                         # 相對路徑：每張圖所在資料夾裡的子資料夾
            folder = src.parent / target

    stem = src.stem
    if opts.name_custom:
        extra = ""
        if opts.name_seq == "seq":
            extra = f"_{opts.seq_start + index:02d}"
        elif opts.name_seq in ("mdate", "today"):
            import datetime as _dt
            try:
                t = src.stat().st_mtime if opts.name_seq == "mdate" else _dt.datetime.now().timestamp()
            except OSError:
                t = _dt.datetime.now().timestamp()
            extra = "_" + _dt.datetime.fromtimestamp(t).strftime("%Y%m%d")
        stem = f"{safe_name(opts.name_prefix)}{src.stem}{safe_name(opts.name_suffix)}{extra}"
    # 檔名跟原檔一樣時，write_unique 會自動加 (1)、(2)，絕不覆蓋
    return folder, (stem or src.stem)


# ---------------------------------------------------------------------------
# Ctrl+V 貼上的截圖：原圖只放暫存資料夾，壓縮結果才存到「圖片」資料夾
# ---------------------------------------------------------------------------

PASTE_TEMP_NAME = "Bigder 剪貼簿"


def paste_temp_root() -> Path:
    """所有暫存截圖的上層資料夾（系統暫存區，例如 %TEMP%\\Bigder 剪貼簿）。"""
    import tempfile
    return Path(tempfile.gettempdir()) / PASTE_TEMP_NAME


def paste_output_dir() -> Path:
    """貼上截圖壓縮後的存放位置：「圖片」資料夾裡的 Bigder 剪貼簿。"""
    pics = Path.home() / "Pictures"
    return (pics if pics.exists() else Path.home()) / PASTE_TEMP_NAME


def is_pasted(src: Path) -> bool:
    """這張圖是不是貼上的暫存截圖（放在 暫存區\\Bigder 剪貼簿\\<程式編號>\\ 裡）。"""
    try:
        return os.path.normcase(str(src.resolve().parent.parent)) == os.path.normcase(str(paste_temp_root().resolve()))
    except OSError:
        return False


def cleanup_paste_temp(session: Optional[Path] = None, older_than_s: float = 86400) -> None:
    """清掉暫存截圖。session：這次開啟程式的資料夾（關閉時整個刪）；
    沒給的話，刪掉超過一天的舊資料夾（上次程式異常結束留下的）。同時開兩個程式也不會互刪。"""
    import shutil
    root = paste_temp_root()
    if session is not None:
        if os.path.normcase(str(session.resolve().parent)) == os.path.normcase(str(root.resolve())):
            shutil.rmtree(session, ignore_errors=True)
        return
    if not root.is_dir():
        return
    now = time.time()
    for d in root.iterdir():
        try:
            if d.is_dir() and not d.is_symlink() and now - d.stat().st_mtime > older_than_s:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def send_to_trash(path: Path) -> None:
    """把檔案移到資源回收筒（Windows）／垃圾桶。失敗會丟出例外。"""
    try:
        from send2trash import send2trash
    except ImportError:
        raise CompressError("缺少 send2trash 套件，無法把原圖移到資源回收筒")
    send2trash(str(path))


def _overwrite_original(src: Path, enc: "Encoded") -> Path:
    """覆蓋原檔：①先寫成暫存檔 ②原圖移到資源回收筒 ③暫存檔改成原檔名。
    第②步失敗就整張跳過，原圖完全不動。"""
    ext = _EXT[enc.out_fmt]
    if enc.out_fmt == "jpg" and src.suffix.lower() in (".jpg", ".jpeg", ".jpe", ".jfif"):
        ext = src.suffix                              # 原本是 .jpeg 就維持 .jpeg，檔名完全不變
    tmp = write_unique(src.parent, f"~{src.stem}.bigder-tmp", ext, enc.data)
    try:
        send_to_trash(src)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        if isinstance(e, CompressError):
            raise
        raise CompressError(f"原圖無法移到資源回收筒，這張已跳過，原圖沒有被更動（{e}）")
    final = src.with_suffix(ext)
    if final.exists():                                # 換了副檔名、剛好又有同名的「別的檔案」→ 不能蓋掉它
        n = 1
        while (cand := src.parent / f"{src.stem} ({n}){ext}").exists():
            n += 1
        final = cand
    os.replace(tmp, final)
    return final


def write_unique(folder: Path, stem: str, ext: str, data: bytes) -> Path:
    """寫檔，撞名就加 (1)、(2)…；用「獨佔建立」模式，保證不會蓋掉任何檔案。"""
    folder.mkdir(parents=True, exist_ok=True)
    n = 0
    while True:
        name = f"{stem}{ext}" if n == 0 else f"{stem} ({n}){ext}"
        path = folder / name
        try:
            with open(path, "xb") as f:
                f.write(data)
            return path
        except FileExistsError:
            n += 1


# ---------------------------------------------------------------------------
# 主要入口：壓一張圖
# ---------------------------------------------------------------------------

@dataclass
class Encoded:
    data: bytes
    out_fmt: str
    quality: Optional[int]
    notes: list[str]


def build(img: Image.Image, opts: Options, cancel=None) -> Encoded:
    """對已讀入的圖片執行 2～5 步，回傳壓好的資料（不寫檔）。一鍵比較也用這個。"""
    notes: list[str] = []
    out = resolve_format(img, opts.fmt, notes)

    icc = img.info.get("icc_profile") if opts.keep_icc else None
    dpi = img.info.get("dpi")
    exif_bytes: Optional[bytes] = None
    if not opts.strip_exif:
        exif = img.getexif()
        if len(exif):
            exif[0x0112] = 1                    # 已經轉正，方向標記要改回「正常」
            exif_bytes = exif.tobytes()

    work, icc = prepare_mode(img, out, opts, icc, notes)
    work = resize_image(work, opts, notes)
    if opts.print_cm:
        dpi = (opts.print_dpi, opts.print_dpi)    # 寫入列印 DPI，印刷軟體才會顯示正確的實體尺寸
        if out in ("webp", "avif"):
            notes.append(f"{out.upper()} 不記錄 DPI，印刷用途建議改用 JPG 或 PNG")
    _check_cancel(cancel)

    quality: Optional[int] = opts.quality if out in LOSSY else None
    if opts.target_kb:
        target = opts.target_kb * 1024
        if out in LOSSY:
            data, quality, reached = encode_to_target(
                work, out, target, opts.quality, icc, exif_bytes, dpi, cancel)
            if not reached:
                notes.append("品質降到最低仍超過目標大小，建議同時縮小尺寸")
        else:
            data = encode(work, out, 0, icc, exif_bytes, dpi)
            if len(data) > target:
                notes.append("PNG 是無損格式，無法靠品質縮到目標大小，建議改用 WebP 或縮小尺寸")
    else:
        data = encode(work, out, opts.quality, icc, exif_bytes, dpi)
    return Encoded(data, out, quality, notes)


def _src_has_metadata(path: Path) -> bool:
    try:
        with Image.open(path) as im:
            return bool(len(im.getexif())) or "xmp" in im.info or "XML:com.adobe.xmp" in im.info
    except Exception:
        return True


def _keep_original(src: Path, enc: Encoded, opts: Options, before: int) -> bool:
    """壓完反而變大：同格式、沒縮尺寸、也不需要清除隱私資訊時，直接保留原檔。"""
    ext = _EXT[enc.out_fmt]
    same_format = src.suffix.lower() in ({".jpg", ".jpeg", ".jpe", ".jfif"} if enc.out_fmt == "jpg" else {ext})
    return (len(enc.data) >= before and same_format and not opts.resizes()
            and not (opts.strip_exif and _src_has_metadata(src)))


def _final_notes(src: Path, enc: Encoded, opts: Options, before: int) -> tuple[bool, list[str]]:
    notes = list(enc.notes)
    keep = _keep_original(src, enc, opts, before)
    if keep:
        notes.append("原檔已經很精簡，直接複製原檔")
    elif len(enc.data) >= before:
        notes.append("⚠ 結果比原檔大")
    return keep, notes


def _run_safely(res: Result, fn) -> None:
    """執行 fn，把可預期的錯誤寫進 res，除了「取消」以外不丟出例外。"""
    try:
        fn()
    except Cancelled:
        raise
    except LargeImage:
        res.needs_large_confirm = True
        res.error = "圖片非常大（超過約 8900 萬像素），需要確認後才處理"
    except CompressError as e:
        res.error = str(e)
    except MemoryError:
        res.error = "記憶體不足，圖片太大"
    except Exception as e:  # 最後防線：任何意外都不讓程式閃退
        res.error = f"處理失敗：{type(e).__name__}: {e}"


def estimate_file(src: Path | str, opts: Options, allow_large: bool = False,
                  cancel: Optional[threading.Event] = None) -> tuple[Result, Optional[Encoded]]:
    """「測試大小」：在記憶體裡壓一次，回傳預估結果，完全不寫檔。
    回傳的 Encoded 可以交給 compress_file(cached=...) 直接寫檔，不用再壓第二次。"""
    src = Path(src)
    res = Result(src=src, ok=False)
    box: dict = {}

    def work():
        res.before = src.stat().st_size
        if src.suffix.lower() not in INPUT_EXTENSIONS:
            raise CompressError("不支援的檔案格式")
        img = load_image(src, allow_large)
        enc = build(img, opts, cancel)
        keep, res.notes = _final_notes(src, enc, opts, res.before)
        res.out_fmt, res.quality_used = enc.out_fmt, enc.quality
        res.after = res.before if keep else len(enc.data)
        res.ok = True
        box["enc"] = enc

    _run_safely(res, work)
    return res, box.get("enc")


def compress_file(src: Path | str, opts: Options, allow_large: bool = False,
                  cancel: Optional[threading.Event] = None, cached: Optional[Encoded] = None,
                  root: Optional[Path] = None, index: int = 0) -> Result:
    """壓一張圖並寫到 compressed\\。除了「取消」以外不會丟出例外，錯誤都寫在 Result 裡。
    cached：先前「測試大小」算好的結果（同一份設定），有的話直接寫檔。"""
    src = Path(src)
    if cached is None:
        res, enc = estimate_file(src, opts, allow_large, cancel)
        if not res.ok or enc is None:
            return res
    else:
        res, enc = Result(src=src, ok=False), cached
    _check_cancel(cancel)

    def work():
        res.before = src.stat().st_size
        keep, res.notes = _final_notes(src, enc, opts, res.before)
        res.out_fmt, res.quality_used = enc.out_fmt, enc.quality
        if opts.overwrite and not is_pasted(src):    # 暫存截圖不覆蓋（暫存區關程式就會清掉）
            if keep:                                  # 壓完反而變大：保留原檔，不覆蓋
                res.notes = [n for n in res.notes if "直接複製原檔" not in n] + ["原檔已經很精簡，保留原檔不覆蓋"]
                res.dst, res.after, res.ok = src, res.before, True
                return
            st = src.stat()
            dst = _overwrite_original(src, enc)
            if opts.keep_dates:
                os.utime(dst, (st.st_atime, st.st_mtime))
            res.notes.append("原圖已移到資源回收筒")
            res.dst, res.after, res.ok = dst, dst.stat().st_size, True
            return
        folder, stem = output_target(src, opts, root, index)
        if keep:
            dst = write_unique(folder, stem, src.suffix, src.read_bytes())
        else:
            dst = write_unique(folder, stem, _EXT[enc.out_fmt], enc.data)
        if os.path.normcase(str(dst.resolve())) == os.path.normcase(str(src.resolve())):
            raise CompressError("輸出路徑和原檔相同，已停止")   # 理論上不會發生（獨佔建立），多一層保險
        if opts.keep_dates:
            st = src.stat()
            os.utime(dst, (st.st_atime, st.st_mtime))
        res.dst = dst
        res.after = dst.stat().st_size
        res.ok = True

    res.ok = False
    _run_safely(res, work)
    return res


# ---------------------------------------------------------------------------
# 收集檔案（拖進資料夾時）
# ---------------------------------------------------------------------------

def collect_files_with_roots(paths: list[str | Path]) -> list[tuple[Path, Optional[Path]]]:
    """跟 collect_files 一樣，但同時回傳每張圖來自哪個「拖進來的資料夾」（保留資料夾結構用）。"""
    out: list[tuple[Path, Optional[Path]]] = []
    for raw in paths:
        p = Path(raw)
        root = p if p.is_dir() else None
        for f in collect_files([p]):
            out.append((f, root))
    seen: set[str] = set()
    uniq = []
    for f, r in out:
        k = os.path.normcase(str(f.resolve()))
        if k not in seen:
            seen.add(k)
            uniq.append((f, r))
    return uniq


def collect_files(paths: list[str | Path]) -> list[Path]:
    """展開資料夾（含子資料夾），跳過 compressed\\，避免重複壓到上次的結果。"""
    found: list[Path] = []
    seen: set[str] = set()

    def add(p: Path) -> None:
        key = os.path.normcase(str(p.resolve()))
        if key not in seen:
            seen.add(key)
            found.append(p)

    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for root, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if d.lower() != OUTPUT_DIR_NAME)
                for name in sorted(files):
                    if Path(name).suffix.lower() in INPUT_EXTENSIONS and ".bigder-tmp" not in name:
                        add(Path(root) / name)
        elif p.exists():
            add(p)  # 直接選的檔案就算格式不支援也列出來，讓使用者看到原因
    return found


# ---------------------------------------------------------------------------
# 一鍵比較
# ---------------------------------------------------------------------------

@dataclass
class CompareRow:
    fmt: str
    label: str
    ok: bool
    size: int = 0
    seconds: float = 0.0
    quality: Optional[int] = None
    compat: int = 0
    data: bytes = b""
    note: str = ""


def compare_formats(src: Path | str, opts: Options, allow_large: bool = False,
                    cancel: Optional[threading.Event] = None,
                    on_row: Optional[Callable[[CompareRow], None]] = None) -> tuple[int, list[CompareRow]]:
    """同一張圖用每種格式各壓一次（只在記憶體裡，不寫檔），回傳 (原始大小, 結果)。"""
    src = Path(src)
    before = src.stat().st_size
    img = load_image(src, allow_large)
    rows: list[CompareRow] = []
    for ch in FORMAT_CHOICES:
        if ch.key == "keep":
            continue
        _check_cancel(cancel)
        row = CompareRow(ch.key, ch.label, ok=False, compat=ch.compat)
        if ch.key == "avif" and not AVIF_SUPPORTED:
            row.note = "此電腦不支援"
        else:
            t0 = time.perf_counter()
            try:
                o = Options(**{**opts.__dict__, "fmt": ch.key})
                enc = build(img, o, cancel)
                row.ok, row.size, row.quality, row.data = True, len(enc.data), enc.quality, enc.data
                row.note = "；".join(enc.notes)
            except Cancelled:
                raise
            except Exception as e:
                row.note = str(e)
            row.seconds = time.perf_counter() - t0
        rows.append(row)
        if on_row:
            on_row(row)
    return before, rows


def save_compare_row(src: Path | str, row: CompareRow) -> Path:
    src = Path(src)
    return write_unique(output_dir_for(src), src.stem, _EXT[row.fmt], row.data)


_FORMAT_LABEL = {"JPEG": "JPG", "MPO": "JPG", "HEIF": "HEIC", "TIFF": "TIFF", "PNG": "PNG",
                 "WEBP": "WebP", "AVIF": "AVIF", "BMP": "BMP", "GIF": "GIF"}
_MODE_LABEL = {"RGB": "RGB", "RGBA": "RGB＋透明", "CMYK": "CMYK（印刷）", "L": "灰階", "LA": "灰階＋透明",
               "P": "調色盤", "PA": "調色盤＋透明", "1": "黑白", "I;16": "16 位元灰階", "I": "32 位元灰階"}


@dataclass
class ImageSummary:
    name: str
    size: int
    fmt: str = ""
    width: int = 0
    height: int = 0
    color: str = ""
    error: str = ""


def image_summary(path: Path | str) -> ImageSummary:
    """讀圖片的基本資料（名稱、大小、格式、尺寸、色彩），只讀檔頭，不會解碼整張圖。"""
    path = Path(path)
    info = ImageSummary(name=path.name, size=path.stat().st_size if path.exists() else 0)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(path) as im:
                info.fmt = _FORMAT_LABEL.get(im.format or "", im.format or "未知")
                w, h = im.size
                # 手機直拍的照片：顯示轉正後的寬高
                if im.getexif().get(0x0112) in (5, 6, 7, 8):
                    w, h = h, w
                info.width, info.height = w, h
                mode = im.mode
                if mode == "P" and "transparency" in im.info:
                    mode = "PA"
                info.color = _MODE_LABEL.get(mode, mode)
    except Exception:
        info.error = "無法讀取（可能已損壞或不是圖片）"
    return info


REPORT_COLUMNS = ["檔名", "原始位置", "狀態", "原始大小(KB)", "壓縮後(KB)", "節省(%)",
                  "輸出格式", "品質", "輸出檔案", "說明"]


def _csv_cell(value) -> str:
    """防止 CSV 公式注入：檔名如果是「=HYPERLINK(...)」這類開頭，Excel 會把它當公式執行。
    在 = + - @ 和 Tab、換行開頭的文字前加一個 ' ，Excel 就只會當成普通文字顯示。"""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def write_csv_report(path: Path | str, rows: list[dict]) -> Path:
    """匯出壓縮報表（CSV）。用 UTF-8 BOM 編碼，Excel 直接打開中文也不會亂碼。最後一列是合計。"""
    import csv
    path = Path(path)
    total_before = sum(r.get("before", 0) for r in rows if r.get("after"))
    total_after = sum(r.get("after", 0) for r in rows if r.get("after"))
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(REPORT_COLUMNS)
        for r in rows:
            before, after = r.get("before", 0), r.get("after", 0)
            w.writerow([
                _csv_cell(r.get("name", "")), _csv_cell(r.get("folder", "")), r.get("status", ""),
                f"{before / 1024:.1f}" if before else "",
                f"{after / 1024:.1f}" if after else "",
                f"{(1 - after / before) * 100:.1f}" if before and after else "",
                r.get("fmt", ""), r.get("quality", ""), _csv_cell(r.get("dst", "")), _csv_cell(r.get("notes", "")),
            ])
        if total_before:
            w.writerow(["合計", "", f"{len([r for r in rows if r.get('after')])} 張",
                        f"{total_before / 1024:.1f}", f"{total_after / 1024:.1f}",
                        f"{(1 - total_after / total_before) * 100:.1f}", "", "", "", ""])
    return path


def human_size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} B"
