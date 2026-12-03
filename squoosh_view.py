"""
「單張細部比較」頁簽：並排雙畫面

畫面組成：
  - 左邊是原圖，右邊是用「壓縮」頁簽的設定壓出來的結果
  - 格式、尺寸、目標大小都跟「壓縮」頁同步（這裡只顯示，不調整）
  - 品質可以在這裡調，而且跟「壓縮」頁的品質滑桿是同一個數值，改一邊另一邊跟著變
  - 兩個畫面同步：在任一邊拖曳，兩邊一起移動；滾輪縮放，兩邊一起放大縮小
  - 滑鼠在一邊移動時，另一邊同樣位置會出現十字標記，方便對照
  - 畫面下方用同樣的欄位排出「格式／尺寸／大小／節省」，左右一眼就能比

座標的想法（看不懂可以跳過）：
  兩個畫面共用「放大倍率 zoom」和「畫面左上角對應到原圖哪一點 (ox, oy)」，
  所以只要改這三個數字，兩邊就會顯示完全相同的區域，自然就同步了。
"""

from __future__ import annotations

import io
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Optional

from PIL import Image, ImageTk

import compressor as C
import theme as TH

FMT_NAME = {"jpg": "JPG", "png": "PNG", "png8": "PNG（減色）", "webp": "WebP", "avif": "AVIF"}
SRC_NAME = {"JPEG": "JPG", "MPO": "JPG", "PNG": "PNG", "WEBP": "WebP", "AVIF": "AVIF", "HEIF": "HEIC",
            "GIF": "GIF", "BMP": "BMP", "TIFF": "TIFF"}

GREEN, ORANGE, GRAY = (TH.role_colors("dark")[k] for k in ("GREEN", "ORANGE", "GRAY"))   # 由主程式依主題更新
DEBOUNCE_MS = 350
INFO_KEYS = (("fmt", "格式"), ("dim", "尺寸"), ("size", "大小"), ("save", "節省"))


def to_display(img: Image.Image) -> Image.Image:
    """把任何模式的圖轉成畫面能顯示的 RGBA。"""
    if img.mode.startswith("I") or img.mode == "F":
        img = C._to_8bit(img)
    if img.mode == "RGBA":
        return img
    if img.mode in ("LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        return img.convert("RGBA")
    return img.convert("RGB").convert("RGBA")


def make_pyramid(img: Image.Image) -> list[tuple[float, Image.Image]]:
    """預先做好 1/2、1/4… 的縮小版，縮小顯示時畫質比較好，速度也快。"""
    levels = [(1.0, img)]
    cur = img
    while max(cur.size) > 300:
        cur = cur.reduce(2)
        levels.append((cur.width / img.width, cur))
    return levels


class Side:
    """左或右其中一邊的狀態。"""

    def __init__(self) -> None:
        self.gen = 0                      # 每次設定改變就 +1，舊的計算結果直接丟掉
        self.cancel = threading.Event()
        self.image: Optional[Image.Image] = None
        self.pyramid: list[tuple[float, Image.Image]] = []
        self.data: Optional[bytes] = None
        self.fmt = "orig"
        self.caption = ""


class SidePanel(ttk.Frame):
    """畫面下方的資訊面板。左右用同樣的欄位排列，方便直接對照。"""

    def __init__(self, parent, view: "SquooshView", side: str) -> None:
        super().__init__(parent, padding=(12, 8), style="Panel.TFrame")
        self.view, self.side = view, side
        for c in range(4):
            self.columnconfigure(c, weight=1, uniform="info")

        # 第一列：品質（右邊可調，跟「壓縮」頁同步；左邊是原圖，不適用）
        qrow = ttk.Frame(self)
        qrow.grid(row=0, column=0, columnspan=4, sticky="ew")
        ttk.Label(qrow, text="品質", foreground=GRAY).pack(side="left")
        self.q_label = ttk.Label(qrow, text="", width=4, anchor="e")
        self.q_scale: Optional[ttk.Scale] = None
        if side == "R":
            self.q_scale = ttk.Scale(qrow, from_=1, to=100, variable=view.quality_var,
                                     command=lambda _v: view.quality_moved())
            self.q_label.pack(side="right")
            self.q_scale.pack(side="left", fill="x", expand=True, padx=(8, 6))
        else:
            self.q_label.config(text="原圖，不壓縮", width=0, anchor="w", foreground=GRAY)
            self.q_label.pack(side="left", padx=(8, 0))

        # 第二、三列：格式／尺寸／大小／節省（標題一列、數值一列）
        self.values: dict[str, ttk.Label] = {}
        for col, (key, title) in enumerate(INFO_KEYS):
            ttk.Label(self, text=title, foreground=GRAY).grid(row=1, column=col, sticky="w", pady=(8, 0))
            v = ttk.Label(self, text="—", font=view.font_big if key in ("size", "save") else view.font_b)
            v.grid(row=2, column=col, sticky="w")
            self.values[key] = v

        # 第四列：備註（例如「品質降到最低仍超過目標大小」）
        bottom = ttk.Frame(self)
        bottom.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self.note = ttk.Label(bottom, text="", foreground=GRAY)
        self.note.pack(side="left", fill="x", expand=True)
        self.bind("<Configure>", lambda e: self.note.config(wraplength=max(e.width - 30, 100)))

    def show_quality(self, text: str, slider: bool) -> None:
        """右邊：有損格式顯示滑桿；PNG 這類無損格式收起滑桿。"""
        if self.q_scale is None:
            return
        if slider and not self.q_scale.winfo_manager():
            self.q_label.pack_forget()
            self.q_label.pack(side="right")
            self.q_scale.pack(side="left", fill="x", expand=True, padx=(8, 6))
        elif not slider:
            self.q_scale.pack_forget()
            self.q_label.pack_forget()
            self.q_label.pack(side="left", padx=(8, 0))     # 說明文字靠左，緊接在「品質」後面
        self.q_label.config(text=text, width=4 if slider else 0, anchor="e" if slider else "w",
                            foreground="" if slider else GRAY)

    def set_info(self, fmt="—", dim="—", size="—", save="—", save_color="", note="", note_color="") -> None:
        for key, text in (("fmt", fmt), ("dim", dim), ("size", size), ("save", save)):
            self.values[key].config(text=text, foreground=save_color if key == "save" else "")
        self.note.config(text=note, foreground=note_color or GRAY)

    def show_result(self, text: str, color: str = "") -> None:
        """計算中／失敗這類狀態：顯示在「大小」欄。"""
        self.values["size"].config(text=text, foreground=color)


class SquooshView(ttk.Frame):
    def __init__(self, parent, font, font_b, get_options: Optional[Callable[[], C.Options]] = None,
                 quality_var: Optional[tk.IntVar] = None, on_quality: Optional[Callable[[], None]] = None) -> None:
        super().__init__(parent)
        # 壓縮設定從「壓縮」頁簽取得；品質用同一個變數，兩頁自動同步
        self.get_options = get_options or (lambda: C.Options(fmt="webp"))
        self.quality_var = quality_var or tk.IntVar(value=80)
        self.on_quality = on_quality or (lambda: None)
        self.font, self.font_b = font, font_b
        self.font_big = (font[0], 13, "bold")
        self.q: queue.Queue = queue.Queue()
        self.src: Optional[Path] = None
        self.src_size = 0
        self.orig: Optional[Image.Image] = None       # 讀進來的原圖（壓縮用）
        self.orig_w = self.orig_h = 1
        self._orig_disp: Optional[Image.Image] = None
        self._orig_pyr: list = []
        self._last_key: Optional[tuple] = None        # 上次壓縮用的設定，沒變就不重算
        self._allow_large = False                     # 這張圖是不是使用者同意開啟的超大圖
        self._restore: Optional[tuple] = None         # 釋放記憶體前的縮放位置，重新讀圖後還原
        self.sides = {"L": Side(), "R": Side()}
        self.zoom = 1.0
        self.ox = self.oy = 0.0
        self.fit_mode = True
        self._drag: Optional[tuple] = None
        self._hover: Optional[tuple[str, int, int]] = None   # (哪一邊, x, y)
        self._checker: dict[tuple[int, int], Image.Image] = {}
        self._photos: dict[str, ImageTk.PhotoImage] = {}
        self._redraw_pending = False
        self._after_id: Optional[str] = None

        # 上方工具列
        bar = ttk.Frame(self, padding=(10, 6))
        bar.pack(fill="x")
        ttk.Button(bar, text="開啟圖片", command=self.pick_file).pack(side="left")
        ttk.Button(bar, text="符合視窗", command=self.fit).pack(side="left", padx=(12, 0))
        ttk.Button(bar, text="100%", width=6, command=lambda: self.set_zoom(1.0)).pack(side="left", padx=4)
        ttk.Button(bar, text="－", width=3, command=lambda: self.set_zoom(self.zoom * 0.8)).pack(side="left")
        ttk.Button(bar, text="＋", width=3, command=lambda: self.set_zoom(self.zoom * 1.25)).pack(side="left", padx=4)
        self.zoom_label = ttk.Label(bar, text="", width=7)
        self.zoom_label.pack(side="left")
        self.file_label = ttk.Label(bar, text="", foreground=GRAY)
        self.file_label.pack(side="left", padx=10)
        ttk.Label(bar, text="格式、尺寸跟「壓縮」頁同步｜拖曳移動｜滾輪縮放", foreground=GRAY).pack(side="right")

        # 左右兩欄：上面畫面、下面資訊
        body = ttk.Frame(self, padding=(6, 0, 6, 6))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1, uniform="col")
        body.columnconfigure(1, weight=1, uniform="col")
        body.rowconfigure(0, weight=1)
        self.canvases: dict[str, tk.Canvas] = {}
        self.panels: dict[str, SidePanel] = {}
        # 畫面在第 0 列、資訊在第 1 列：左右資訊高度不同時，兩邊畫面仍然一樣大
        for col, side in enumerate(("L", "R")):
            cv = tk.Canvas(body, bg=TH.palette()["canvas"], highlightthickness=0, cursor="fleur")
            cv.grid(row=0, column=col, sticky="nsew", padx=3)
            panel = SidePanel(body, self, side)
            panel.grid(row=1, column=col, sticky="nsew", padx=3, pady=(6, 0))
            self.canvases[side], self.panels[side] = cv, panel
            self._bind_canvas(cv, side)
        self.sides["L"].caption = "原圖"     # 右邊的設定等切到這個頁簽（sync）或開圖時才去抓
        self.after(80, self._poll)
        self.redraw()

    # ------------------------------------------------------------------ 跟「壓縮」頁同步
    def _current_options(self) -> tuple[Optional[C.Options], str]:
        try:
            return self.get_options(), ""
        except ValueError as e:
            return None, str(e)

    def _describe(self, opts: C.Options, out_fmt: Optional[str] = None) -> str:
        fmt = out_fmt or ("" if opts.fmt == "keep" else opts.fmt)
        parts = [FMT_NAME.get(fmt, "維持原格式") + ("（維持原格式）" if opts.fmt == "keep" and fmt else "")]
        if fmt in C.LOSSY or (not fmt and opts.fmt == "keep"):
            parts.append(f"品質 {int(self.quality_var.get())}" + ("（上限）" if opts.target_kb else ""))
        if opts.target_kb:
            parts.append(f"目標 {opts.target_kb} KB 以下")
        return "　".join(parts)

    def _refresh_quality_row(self, opts: Optional[C.Options], out_fmt: Optional[str] = None) -> None:
        panel = self.panels["R"]
        q = int(float(self.quality_var.get()))
        if opts is None:
            panel.show_quality(str(q), True)
            return
        fmt = out_fmt or opts.fmt
        if fmt in ("png",):
            panel.show_quality("PNG 是無損格式，品質不影響它", False)
        else:
            panel.show_quality(str(q), True)

    def release(self) -> None:
        """離開這個頁簽：丟掉原圖、預覽和壓縮結果，省下記憶體（一張 1200 萬像素的照片約 200 MB）。
        只記住檔案路徑和縮放位置，切回來時重新讀取。"""
        if self.orig is None:
            return
        if self._after_id:
            self.after_cancel(self._after_id)
            self._after_id = None
        for st in self.sides.values():
            st.cancel.set()
            st.gen += 1                          # 還在算的結果回來也直接丟掉
            st.image, st.pyramid, st.data = None, [], None
        self._restore = (self.zoom, self.ox, self.oy, self.fit_mode)
        self.orig, self._orig_disp, self._orig_pyr = None, None, []
        self._photos.clear()
        self._checker.clear()
        for cv in self.canvases.values():
            cv.delete("all")
        self._last_key = None

    def sync(self) -> None:
        """切到這個頁簽、或「壓縮」頁的設定改了：設定有變才重新壓縮。"""
        if self.orig is None and self.src is not None:     # 先前釋放過：重新讀圖（讀完會自動壓縮）
            if self.src.exists():
                self.load(self.src, self._allow_large, restore=True)
            else:
                self.src, self._restore = None, None
                self.file_label.config(text="")
                self.redraw()
            return
        opts, err = self._current_options()
        self._refresh_quality_row(opts)
        if opts is None:
            self.panels["R"].set_info(note=f"「壓縮」頁的設定有誤：{err}", note_color=ORANGE)
            self._last_key = None
            return
        key = opts.encode_key()
        if key != self._last_key or self.sides["R"].image is None:
            self.request_encode(delay=0)

    def quality_moved(self) -> None:
        """右邊的品質滑桿動了：通知「壓縮」頁更新文字，然後重新壓縮。"""
        self.quality_var.set(int(float(self.quality_var.get())))
        self.on_quality()
        self._refresh_quality_row(self._current_options()[0], self.sides["R"].fmt if self.sides["R"].data else None)
        self.request_encode(delay=DEBOUNCE_MS)

    def refresh_background(self) -> None:
        """「壓縮」頁改了「透明轉 JPG 背景色」：重新壓縮。"""
        self.request_encode(delay=0)

    def on_theme(self, _name: str) -> None:
        bg = TH.palette()["canvas"]
        for cv in self.canvases.values():
            cv.configure(bg=bg)
        self.redraw()

    def _bind_canvas(self, cv: tk.Canvas, side: str) -> None:
        # Windows 的滾輪事件只會送給「有焦點」的元件，所以滑鼠一進來就把焦點給它
        cv.bind("<Enter>", lambda _e: cv.focus_set())
        cv.bind("<Configure>", lambda _e: self._on_resize())
        cv.bind("<ButtonPress-1>", lambda e: self._press(e))
        cv.bind("<B1-Motion>", lambda e: self._motion(e))
        cv.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag", None))
        cv.bind("<Motion>", lambda e, s=side: self._on_hover(s, e.x, e.y))
        cv.bind("<Leave>", lambda _e: self._on_hover(None, 0, 0))
        cv.bind("<MouseWheel>", lambda e: self._wheel(e, 1 if e.delta > 0 else -1))
        cv.bind("<Button-4>", lambda e: self._wheel(e, 1))
        cv.bind("<Button-5>", lambda e: self._wheel(e, -1))
        cv.bind("<Double-1>", lambda _e: self.fit())

    # ------------------------------------------------------------------ 載入圖片
    def pick_file(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(C.INPUT_EXTENSIONS))
        f = filedialog.askopenfilename(title="選一張圖片", filetypes=[("圖片", exts), ("所有檔案", "*.*")])
        if f:
            self.load(f)

    def load(self, path, allow_large: bool = False, restore: bool = False) -> None:
        path = Path(path)
        if not restore:
            self._restore = None
        if path.is_dir():
            files = C.collect_files([path])
            if not files:
                return
            path = files[0]
        self.file_label.config(text=f"讀取中：{path.name}")

        def work():
            try:
                img = C.load_image(path, allow_large)
                disp = to_display(img)
                self.q.put(("loaded", path, img, disp, make_pyramid(disp), allow_large))
            except C.LargeImage:
                self.q.put(("large", path))
            except C.CompressError as e:
                self.q.put(("load_error", path, str(e)))
            except Exception as e:
                self.q.put(("load_error", path, f"{type(e).__name__}: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, path: Path, img, disp, pyr, allow_large: bool = False) -> None:
        self.src, self.orig, self._allow_large = path, img, allow_large
        self.src_size = path.stat().st_size
        self.orig_w, self.orig_h = disp.size
        self._orig_disp, self._orig_pyr = disp, pyr
        self.file_label.config(text=path.name)
        left = self.sides["L"]
        left.image, left.pyramid = disp, pyr
        src_fmt = img.info.get("_src_format", "")
        self.panels["L"].set_info(fmt=SRC_NAME.get(src_fmt, src_fmt or "—"),
                                  dim=f"{img.width} × {img.height}", size=C.human_size(self.src_size),
                                  save="—")
        self.sides["R"].image = None
        self._last_key = None
        self.request_encode(delay=0)
        if self._restore and not self._restore[3]:   # 切回來：回到原本放大的位置
            self.zoom, self.ox, self.oy, self.fit_mode = self._restore
            self._restore = None
            self.redraw()
        else:
            self._restore = None
            self.fit()

    # ------------------------------------------------------------------ 背景壓縮（只有右邊）
    def request_encode(self, delay: int) -> None:
        """設定一改就排一次壓縮；短時間內連續改，只算最後一次。"""
        if self._after_id:
            self.after_cancel(self._after_id)
        self._after_id = self.after(delay, self._start_encode)

    def _start_encode(self) -> None:
        self._after_id = None
        st, panel = self.sides["R"], self.panels["R"]
        opts, err = self._current_options()
        if opts is None:
            panel.set_info(note=f"「壓縮」頁的設定有誤：{err}", note_color=ORANGE)
            return
        st.cancel.set()                      # 叫舊的計算停下來
        st.cancel = threading.Event()
        st.gen += 1
        gen, cancel = st.gen, st.cancel
        st.caption = self._describe(opts)
        self._last_key = opts.encode_key()
        if self.orig is None:
            self.redraw()
            return
        panel.show_result("計算中…", GRAY)
        img = self.orig

        def work():
            try:
                enc = C.build(img, opts, cancel)
                with Image.open(io.BytesIO(enc.data)) as im:
                    im.load()
                    size = im.size
                    disp = to_display(im)
                self.q.put(("encoded", gen, opts, enc, size, disp, make_pyramid(disp)))
            except C.Cancelled:
                pass
            except Exception as e:
                self.q.put(("encode_error", gen, str(e)))

        threading.Thread(target=work, daemon=True).start()

    def _encoded(self, gen: int, opts: C.Options, enc: C.Encoded, size, disp, pyr) -> None:
        st, panel = self.sides["R"], self.panels["R"]
        if gen != st.gen:
            return
        st.image, st.pyramid, st.data, st.fmt = disp, pyr, enc.data, enc.out_fmt
        st.caption = self._describe(opts, enc.out_fmt)
        self._refresh_quality_row(opts, enc.out_fmt)
        n = len(enc.data)
        ratio = 1 - n / self.src_size if self.src_size else 0
        save = f"↓ {ratio * 100:.0f}%" if ratio >= 0 else f"↑ {-ratio * 100:.0f}%（變大）"
        notes = list(enc.notes)
        if opts.target_kb and enc.quality is not None:
            notes.insert(0, f"為了符合目標大小，實際用品質 {enc.quality}")
        panel.set_info(fmt=FMT_NAME.get(enc.out_fmt, enc.out_fmt), dim=f"{size[0]} × {size[1]}",
                       size=C.human_size(n), save=save, save_color=GREEN if ratio >= 0 else ORANGE,
                       note="；".join(notes), note_color=ORANGE if enc.notes else GRAY)
        self.redraw()

    def _poll(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "loaded":
                    self._loaded(*msg[1:])
                elif kind == "encoded":
                    self._encoded(*msg[1:])
                elif kind == "encode_error":
                    _, gen, err = msg
                    if gen == self.sides["R"].gen:
                        self.panels["R"].show_result("失敗", ORANGE)
                        self.panels["R"].note.config(text=err, foreground=ORANGE)
                elif kind == "large":
                    if messagebox.askyesno("圖片很大", "這張圖超過約 8900 萬像素，會用到大量記憶體，確定要開啟嗎？"):
                        self.load(msg[1], allow_large=True)
                    else:
                        self.file_label.config(text="")
                elif kind == "load_error":
                    self.file_label.config(text="")
                    messagebox.showwarning("無法開啟", f"{msg[1].name}\n{msg[2]}")
        except queue.Empty:
            pass
        self.after(80, self._poll)

    # ------------------------------------------------------------------ 縮放與移動（兩邊共用）
    def _vw(self) -> tuple[int, int]:
        cv = self.canvases["L"]
        return max(cv.winfo_width(), 10), max(cv.winfo_height(), 10)

    def fit(self) -> None:
        if self.orig is None:
            return
        W, H = self._vw()
        self.fit_mode = True
        self.zoom = min(W / self.orig_w, H / self.orig_h)
        self.ox = (self.orig_w - W / self.zoom) / 2
        self.oy = (self.orig_h - H / self.zoom) / 2
        self.redraw()

    def set_zoom(self, z: float, cx: Optional[float] = None, cy: Optional[float] = None) -> None:
        if self.orig is None:
            return
        W, H = self._vw()
        cx = W / 2 if cx is None else cx
        cy = H / 2 if cy is None else cy
        z = max(0.02, min(z, 32.0))
        u, v = self.ox + cx / self.zoom, self.oy + cy / self.zoom   # 滑鼠下的那一點保持不動
        self.zoom = z
        self.ox, self.oy = u - cx / z, v - cy / z
        self.fit_mode = False
        self.redraw()

    def _wheel(self, e, step: int) -> None:
        self.set_zoom(self.zoom * (1.25 if step > 0 else 0.8), e.x, e.y)

    def _press(self, e) -> None:
        self._drag = (e.x, e.y, self.ox, self.oy)

    def _motion(self, e) -> None:
        if not self._drag:
            return
        x0, y0, ox0, oy0 = self._drag
        self.ox = ox0 - (e.x - x0) / self.zoom
        self.oy = oy0 - (e.y - y0) / self.zoom
        self.fit_mode = False
        self.redraw()

    def _on_hover(self, side: Optional[str], x: int, y: int) -> None:
        self._hover = (side, x, y) if side else None
        self._draw_crosshair()

    def _on_resize(self) -> None:
        if self.fit_mode and self.orig is not None:
            self.fit()
        else:
            self.redraw()

    # ------------------------------------------------------------------ 繪圖
    def redraw(self) -> None:
        """合併短時間內的多次重畫要求，拖動時才不會卡。"""
        if not self._redraw_pending:
            self._redraw_pending = True
            self.after_idle(self._draw)

    def _render_side(self, st: Side, W: int, H: int) -> Optional[Image.Image]:
        if st.image is None:
            return None
        side_f = st.image.width / self.orig_w       # 這一邊縮過尺寸的話，比例會小於 1
        ratio, src = st.pyramid[0]
        for r, im in st.pyramid:                    # 選「解析度剛好夠」的縮小版來畫
            if side_f * r >= self.zoom:
                ratio, src = r, im
        k = side_f * ratio                          # 原圖 1 像素 = src 的 k 像素
        a = k / self.zoom
        resample = Image.Resampling.NEAREST if self.zoom / k >= 2 else Image.Resampling.BILINEAR
        return src.transform((W, H), Image.Transform.AFFINE,
                             (a, 0, self.ox * k, 0, a, self.oy * k),
                             resample=resample, fillcolor=(0, 0, 0, 0))

    def _checkerboard(self, W: int, H: int) -> Image.Image:
        if (W, H) not in self._checker:
            tile = Image.new("RGBA", (16, 16), (200, 200, 200, 255))
            tile.paste((235, 235, 235, 255), (0, 0, 8, 8))
            tile.paste((235, 235, 235, 255), (8, 8, 16, 16))
            bg = Image.new("RGBA", (W, H))
            for x in range(0, W, 16):
                for y in range(0, H, 16):
                    bg.paste(tile, (x, y))
            self._checker = {(W, H): bg}
        return self._checker[(W, H)]

    def _draw(self) -> None:
        self._redraw_pending = False
        for side, cv in self.canvases.items():
            cv.delete("all")
            W, H = max(cv.winfo_width(), 10), max(cv.winfo_height(), 10)
            if self.orig is None:
                if side == "L":
                    cv.create_text(W / 2, H / 2, fill=TH.palette()["muted"], font=(self.font[0], 14),
                                   text="把一張圖片拖到這裡\n或按「開啟圖片」", justify="center")
                continue
            st = self.sides[side]
            frame = Image.new("RGBA", (W, H), TH._rgba(TH.palette()["canvas"]))
            # 圖片範圍內鋪棋盤格，透明的地方才看得出來
            x0, y0 = max(0, int(-self.ox * self.zoom)), max(0, int(-self.oy * self.zoom))
            x1 = min(W, int((self.orig_w - self.ox) * self.zoom))
            y1 = min(H, int((self.orig_h - self.oy) * self.zoom))
            if x1 > x0 and y1 > y0:
                frame.paste(self._checkerboard(W, H).crop((x0, y0, x1, y1)), (x0, y0))
            img = self._render_side(st, W, H)
            if img is not None:
                frame.alpha_composite(img)
            self._photos[side] = ImageTk.PhotoImage(frame)
            cv.create_image(0, 0, anchor="nw", image=self._photos[side])
            # 左上角標籤
            caption = ("◀ 左　" if side == "L" else "右 ▶　") + (st.caption or "")
            if st.image is None:
                caption += "（計算中…）"
            pal = TH.palette()
            t = cv.create_text(14, 12, anchor="nw", text=caption, fill=pal["text"], font=self.font_b)
            bx = cv.bbox(t)
            r = cv.create_rectangle(bx[0] - 8, bx[1] - 4, bx[2] + 8, bx[3] + 4, fill=pal["panel"],
                                    outline=pal["border"])
            cv.tag_lower(r, t)
        self.zoom_label.config(text=f"{self.zoom * 100:.0f}%" if self.orig is not None else "")
        self._draw_crosshair()

    def _draw_crosshair(self) -> None:
        """滑鼠在一邊時，另一邊同樣位置畫十字，方便對照。"""
        for cv in self.canvases.values():
            cv.delete("xhair")
        if not self._hover or self.orig is None:
            return
        side, x, y = self._hover
        other = self.canvases["R" if side == "L" else "L"]
        for color, w in (("black", 4), ("white", 2)):
            other.create_line(x - 14, y, x + 14, y, fill=color, width=w, tags="xhair")
            other.create_line(x, y - 14, x, y + 14, fill=color, width=w, tags="xhair")
