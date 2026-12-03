"""
「單張細部比較」頁簽：並排雙畫面

畫面組成：
  - 左右兩個畫面，顯示同一張圖，各自套用自己的壓縮設定
  - 兩個畫面同步：在任一邊拖曳，兩邊一起移動；滾輪縮放，兩邊一起放大縮小
  - 滑鼠在一邊移動時，另一邊同樣位置會出現十字標記，方便對照
  - 每個畫面下方有自己的設定面板（格式、尺寸、品質），即時顯示壓縮後大小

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
from typing import Optional

from PIL import Image, ImageTk

import compressor as C
import theme as TH

ORIGINAL = C.Choice("orig", "原圖", "完全沒有壓縮", "檔案最大", "當作比較基準", 0)
SIDE_FORMATS: list[C.Choice] = [ORIGINAL] + [c for c in C.FORMAT_CHOICES if c.key != "keep"]
SIZE_FIXED = [(c, v) for c, v in C.SIZE_CHOICES if c.key not in C.SIZE_INPUT_KEYS]
SIZE_MAP = {c.label: v for c, v in SIZE_FIXED}

GREEN, ORANGE, GRAY = (TH.role_colors("dark")[k] for k in ("GREEN", "ORANGE", "GRAY"))   # 由主程式依主題更新
DEBOUNCE_MS = 350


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
    """畫面下方的設定面板（橫向排列，不擋住圖片）。"""

    def __init__(self, parent, view: "SquooshView", side: str, default_fmt: str, default_q: int) -> None:
        super().__init__(parent, padding=(12, 8), style="Panel.TFrame")
        self.view, self.side = view, side
        self.columnconfigure(1, weight=1)
        self.columnconfigure(3, weight=1)

        ttk.Label(self, text="格式").grid(row=0, column=0, sticky="w")
        self.fmt = ttk.Combobox(self, state="readonly", width=14, values=[c.label for c in SIDE_FORMATS])
        self.fmt.current(next(i for i, c in enumerate(SIDE_FORMATS) if c.key == default_fmt))
        self.fmt.grid(row=0, column=1, sticky="ew", padx=(4, 10))
        self.fmt.bind("<<ComboboxSelected>>", lambda _e: self._changed(now=True))

        ttk.Label(self, text="尺寸").grid(row=0, column=2, sticky="w")
        self.size = ttk.Combobox(self, state="readonly", width=28, values=[c.label for c, _ in SIZE_FIXED])
        self.size.current(0)
        self.size.grid(row=0, column=3, sticky="ew", padx=(4, 0))
        self.size.bind("<<ComboboxSelected>>", lambda _e: self._changed(now=True))

        ttk.Label(self, text="品質").grid(row=1, column=0, sticky="w", pady=(6, 0))
        qrow = ttk.Frame(self)
        qrow.grid(row=1, column=1, columnspan=3, sticky="ew", pady=(6, 0))
        self.q = tk.IntVar(value=default_q)
        self.q_scale = ttk.Scale(qrow, from_=1, to=100, variable=self.q, command=lambda _v: self._changed())
        self.q_scale.pack(side="left", fill="x", expand=True, padx=(4, 6))
        self.q_label = ttk.Label(qrow, text=str(default_q))
        self.q_label.pack(side="left")

        self.pros = ttk.Label(self, text="", foreground=GREEN)
        self.pros.grid(row=2, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self.cons = ttk.Label(self, text="", foreground=ORANGE)
        self.cons.grid(row=3, column=0, columnspan=4, sticky="w")

        bottom = ttk.Frame(self)
        bottom.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self.result = ttk.Label(bottom, text="", font=view.font_big)
        self.result.pack(side="left")
        self.save_btn = ttk.Button(bottom, text="儲存這個版本", command=lambda: view.save_side(side))
        self.save_btn.pack(side="right")
        self.bind("<Configure>", lambda e: self._wrap(e.width))
        self._refresh_static()

    def _wrap(self, width: int) -> None:
        for lbl in (self.pros, self.cons):
            lbl.config(wraplength=max(width - 20, 100))

    def choice(self) -> C.Choice:
        return SIDE_FORMATS[self.fmt.current()]

    def options(self) -> Optional[C.Options]:
        ch = self.choice()
        if ch.key == "orig":
            return None
        return C.Options(fmt=ch.key, quality=int(self.q.get()),
                         max_long_edge=SIZE_MAP[self.size.get()], strip_exif=True,
                         background=tuple(self.view.get_background()))

    def describe(self) -> str:
        ch = self.choice()
        if ch.key == "orig":
            return "原圖"
        parts = [ch.label]
        if ch.key in C.LOSSY:
            parts.append(f"品質 {int(self.q.get())}")
        if SIZE_MAP[self.size.get()]:
            parts.append(self.size.get())
        return "　".join(parts)

    def _refresh_static(self) -> None:
        q = int(float(self.q.get()))
        self.q.set(q)
        ch = self.choice()
        self.pros.config(text=f"優勢：{ch.pros}")
        self.cons.config(text=f"劣勢：{ch.cons}")
        lossy = ch.key in C.LOSSY
        # 不需要品質的格式（原圖、PNG）：收起滑桿，不用「停用」狀態（停用的圖片滑桿畫起來不好看）
        if lossy:
            if not self.q_scale.winfo_manager():
                self.q_scale.pack(side="left", fill="x", expand=True, padx=(4, 6), before=self.q_label)
            self.q_label.config(text=str(q), foreground="")
        else:
            self.q_scale.pack_forget()
            self.q_label.config(text="此格式不適用", foreground=GRAY)
        self.size.state(["!disabled"] if ch.key != "orig" else ["disabled"])

    def _changed(self, now: bool = False) -> None:
        self._refresh_static()
        self.view.request_encode(self.side, delay=0 if now else DEBOUNCE_MS)

    def show_result(self, text: str, color: str = "") -> None:
        self.result.config(text=text, foreground=color)


class SquooshView(ttk.Frame):
    def __init__(self, parent, font, font_b, get_background=None) -> None:
        super().__init__(parent)
        # 透明背景轉 JPG 時用的底色：跟批次頁簽的「透明轉 JPG 背景色」同步
        self.get_background = get_background or (lambda: (255, 255, 255))
        self.font, self.font_b = font, font_b
        self.font_big = (font[0], 13, "bold")
        self.q: queue.Queue = queue.Queue()
        self.src: Optional[Path] = None
        self.src_size = 0
        self.orig: Optional[Image.Image] = None       # 讀進來的原圖（壓縮用）
        self.orig_w = self.orig_h = 1
        self._orig_disp: Optional[Image.Image] = None
        self._orig_pyr: list = []
        self.sides = {"L": Side(), "R": Side()}
        self.zoom = 1.0
        self.ox = self.oy = 0.0
        self.fit_mode = True
        self._drag: Optional[tuple] = None
        self._hover: Optional[tuple[str, int, int]] = None   # (哪一邊, x, y)
        self._checker: dict[tuple[int, int], Image.Image] = {}
        self._photos: dict[str, ImageTk.PhotoImage] = {}
        self._redraw_pending = False
        self._after_ids: dict[str, Optional[str]] = {"L": None, "R": None}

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
        ttk.Label(bar, text="兩邊同步｜拖曳移動｜滾輪縮放", foreground=GRAY).pack(side="right")

        # 左右兩欄：上面畫面、下面設定
        body = ttk.Frame(self, padding=(6, 0, 6, 6))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1, uniform="col")
        body.columnconfigure(1, weight=1, uniform="col")
        body.rowconfigure(0, weight=1)
        self.canvases: dict[str, tk.Canvas] = {}
        self.panels: dict[str, SidePanel] = {}
        for col, (side, fmt) in enumerate((("L", "orig"), ("R", "webp"))):
            box = ttk.Frame(body)
            box.grid(row=0, column=col, sticky="nsew", padx=3)
            cv = tk.Canvas(box, bg=TH.palette()["canvas"], highlightthickness=0, cursor="fleur")
            cv.pack(fill="both", expand=True)
            panel = SidePanel(box, self, side, fmt, 75)
            panel.pack(fill="x", pady=(6, 0))
            self.canvases[side], self.panels[side] = cv, panel
            self._bind_canvas(cv, side)
        self.after(80, self._poll)
        self.redraw()

    def refresh_background(self) -> None:
        """批次頁簽改了「透明轉 JPG 背景色」：輸出 JPG 的那一邊重新壓縮。"""
        for side, panel in self.panels.items():
            if panel.choice().key == "jpg":
                self.request_encode(side, delay=0)

    def on_theme(self, _name: str) -> None:
        bg = TH.palette()["canvas"]
        for cv in self.canvases.values():
            cv.configure(bg=bg)
        for side, panel in self.panels.items():
            col = panel.result.cget("foreground")
            panel.show_result(panel.result.cget("text"), col)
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

    def load(self, path, allow_large: bool = False) -> None:
        path = Path(path)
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
                self.q.put(("loaded", path, img, disp, make_pyramid(disp)))
            except C.LargeImage:
                self.q.put(("large", path))
            except C.CompressError as e:
                self.q.put(("load_error", path, str(e)))
            except Exception as e:
                self.q.put(("load_error", path, f"{type(e).__name__}: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, path: Path, img, disp, pyr) -> None:
        self.src, self.orig = path, img
        self.src_size = path.stat().st_size
        self.orig_w, self.orig_h = disp.size
        self._orig_disp, self._orig_pyr = disp, pyr
        self.file_label.config(text=f"{path.name}　{self.orig_w}×{self.orig_h}　{C.human_size(self.src_size)}")
        for s in ("L", "R"):
            self.sides[s].image = None
            self.request_encode(s, delay=0)
        self.fit()

    # ------------------------------------------------------------------ 背景壓縮
    def request_encode(self, side: str, delay: int) -> None:
        """設定一改就排一次壓縮；短時間內連續改，只算最後一次。"""
        if self._after_ids[side]:
            self.after_cancel(self._after_ids[side])
        self._after_ids[side] = self.after(delay, lambda: self._start_encode(side))

    def _start_encode(self, side: str) -> None:
        self._after_ids[side] = None
        st, panel = self.sides[side], self.panels[side]
        st.cancel.set()                      # 叫舊的計算停下來
        st.cancel = threading.Event()
        st.gen += 1
        gen, cancel = st.gen, st.cancel
        st.caption = panel.describe()
        if self.orig is None:
            return
        opts = panel.options()
        if opts is None:                     # 原圖
            st.fmt, st.data = "orig", None
            st.image, st.pyramid = self._orig_disp, self._orig_pyr
            panel.show_result(f"原圖 {C.human_size(self.src_size)}")
            panel.save_btn.state(["disabled"])
            self.redraw()
            return
        panel.show_result("計算中…", GRAY)
        panel.save_btn.state(["disabled"])
        img = self.orig

        def work():
            try:
                enc = C.build(img, opts, cancel)
                with Image.open(io.BytesIO(enc.data)) as im:
                    im.load()
                    disp = to_display(im)
                self.q.put(("encoded", side, gen, enc, disp, make_pyramid(disp)))
            except C.Cancelled:
                pass
            except Exception as e:
                self.q.put(("encode_error", side, gen, str(e)))

        threading.Thread(target=work, daemon=True).start()

    def _encoded(self, side: str, gen: int, enc: C.Encoded, disp, pyr) -> None:
        st, panel = self.sides[side], self.panels[side]
        if gen != st.gen:
            return
        st.image, st.pyramid, st.data, st.fmt = disp, pyr, enc.data, enc.out_fmt
        n = len(enc.data)
        ratio = 1 - n / self.src_size if self.src_size else 0
        arrow = f"↓{ratio * 100:.0f}%" if ratio >= 0 else f"↑{-ratio * 100:.0f}%"
        panel.show_result(f"{C.human_size(n)}  {arrow}", GREEN if ratio >= 0 else ORANGE)
        panel.save_btn.state(["!disabled"])
        self.redraw()

    def save_side(self, side: str) -> None:
        st = self.sides[side]
        if not (self.src and st.data):
            return
        dst = C.write_unique(C.output_dir_for(self.src), self.src.stem, C._EXT[st.fmt], st.data)
        messagebox.showinfo("儲存完成", f"已儲存：\n{dst}")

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
                    _, side, gen, err = msg
                    if gen == self.sides[side].gen:
                        self.panels[side].show_result("失敗", ORANGE)
                        messagebox.showwarning("壓縮失敗", err)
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
