"""
Bigder 圖片壓縮 — 介面

結構：
  - 介面只負責「收集設定、顯示結果」，真正的壓縮都在 compressor.py。
  - 壓縮在背景執行緒跑，透過 queue 把進度傳回主執行緒更新畫面
    （tkinter 只能在主執行緒改畫面，直接從背景執行緒改會隨機閃退）。
"""

from __future__ import annotations

import io
import os
import queue
import sys
import threading
import warnings
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

import compressor as C
import squoosh_view
import theme as TH
from squoosh_view import SquooshView
from version import APP_NAME, VERSION

try:  # 拖放功能：沒裝 tkinterdnd2 也能用，只是不能拖
    from tkinterdnd2 import DND_FILES, TkinterDnD  # type: ignore

    DND_OK = True
except Exception:
    DND_OK = False

if sys.platform == "win32":  # 高解析度螢幕不模糊
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

FONT = (TH.FONT_FAMILY, 10)
FONT_B = (TH.FONT_FAMILY, 10, "bold")
# 文字顏色：實際值依主題而定（切換主題時由 _sync_colors 更新）
GREEN, ORANGE, BLUE, GRAY, RED = (TH.role_colors("dark")[k] for k in ("GREEN", "ORANGE", "BLUE", "GRAY", "RED"))


def _sync_colors() -> None:
    """把 GREEN／ORANGE… 換成目前主題的顏色（之後新設定的文字顏色就會是新主題的）。"""
    global GREEN, ORANGE, BLUE, GRAY, RED
    rc = TH.role_colors()
    GREEN, ORANGE, BLUE, GRAY, RED = rc["GREEN"], rc["ORANGE"], rc["BLUE"], rc["GRAY"], rc["RED"]
    squoosh_view.GREEN, squoosh_view.ORANGE, squoosh_view.GRAY = rc["GREEN"], rc["ORANGE"], rc["GRAY"]


def make_thumbnail(path: str, box: int, bg: tuple = (40, 46, 54)) -> "Image.Image | str | None":
    """產生預覽縮圖：自動轉正，透明的地方鋪棋盤格。大張 JPG 用 draft 快速解碼。
    超大圖（超過 Pillow 的安全上限）回傳 "large"、不解碼：只是點一下預覽，不該吃掉好幾 GB 記憶體。"""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)   # 下面自己判斷
            im = Image.open(path)
        with im:
            if im.format == "JPEG":
                im.draft("RGB", (box * 2, box * 2))   # JPG 可以直接用縮小版解碼，記憶體很少
            limit = Image.MAX_IMAGE_PIXELS or 0
            if limit and im.width * im.height > limit:
                return "large"
            im.load()
            img = ImageOps.exif_transpose(im)
            img = img.copy() if img is im else img
        if img.mode.startswith("I") or img.mode == "F":
            img = C._to_8bit(img)
        img = img.convert("RGBA")
        img.thumbnail((box, box), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (box, box), (*bg[:3], 255))
        board = Image.new("RGBA", img.size, (255, 255, 255, 255))
        for x in range(0, img.width, 10):
            for y in range(0, img.height, 10):
                if (x // 10 + y // 10) % 2:
                    board.paste((220, 220, 220, 255), (x, y, x + 10, y + 10))
        board.alpha_composite(img)
        canvas.paste(board, ((box - img.width) // 2, (box - img.height) // 2))
        return canvas.convert("RGB")
    except Exception:
        return None


def clipboard_folder() -> Path:
    """Ctrl+V 貼上的截圖暫存位置：系統暫存區／Bigder 剪貼簿／<這個程式的編號>。
    關閉程式時整個刪掉；壓縮結果則存到「圖片／Bigder 剪貼簿」（見 compressor.output_target）。"""
    return C.paste_temp_root() / f"session_{os.getpid()}"


class StatusField(ttk.Entry):
    """底部狀態列：唯讀文字框，可以框選、複製，但不能輸入；文字太長時在框內截斷，不會蓋到按鈕。
    相容舊寫法：status.config(text=..., foreground=...)、status.cget("text")。"""

    def __init__(self, master, text: str = "", foreground: str = "") -> None:
        self._var = tk.StringVar(value=text)
        super().__init__(master, textvariable=self._var, state="readonly", takefocus=False)
        self._apply_color(foreground)

    def _apply_color(self, color: str) -> None:
        roles = {v.lower(): k for k, v in TH.palette().items()}
        role = roles.get((color or "").lower(), "muted")
        if role not in ("text", "muted", "good", "warn", "info", "danger"):
            role = "muted"
        ttk.Entry.configure(self, style=f"Status{role.capitalize()}.TEntry")

    def configure(self, cnf=None, **kw):  # type: ignore[override]
        if "text" in kw:
            self._var.set(kw.pop("text"))
            self.icursor(0)
            self.xview_moveto(0)
        if "foreground" in kw:
            self._apply_color(kw.pop("foreground"))
        if kw or cnf:
            return ttk.Entry.configure(self, cnf, **kw)
        return None

    config = configure

    def cget(self, key):  # type: ignore[override]
        if key == "text":
            return self._var.get()
        return ttk.Entry.cget(self, key)


def stars(n: int) -> str:
    return "●" * n + "○" * (5 - n) if n else "—"


class App:
    def __init__(self) -> None:
        self.root = TkinterDnD.Tk() if DND_OK else tk.Tk()
        self.root.title(f"{APP_NAME} v{VERSION}  —  Bigder 製作")
        self.root.geometry("1340x820")
        self.root.minsize(900, 520)
        self.root.option_add("*Font", FONT)
        self.theme = TH.ThemeManager(self.root)
        self.theme.apply("dark")                 # 預設深色模式
        _sync_colors()

        self.q: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.worker: threading.Thread | None = None
        self.items: dict[str, str] = {}      # 檔案路徑 → 清單列 id
        self.roots: dict[str, Path | None] = {}   # 檔案路徑 → 拖進來的資料夾（保留結構用）
        self.results: dict[str, tuple[str, C.Result]] = {}   # 報表用：路徑 → ("預估"/"已壓縮", 結果)
        self.last_out: Path | None = None
        self.background = (255, 255, 255)
        self._stats: list[C.Result] = []
        # 「測試大小」的結果：路徑 → (設定指紋, 壓好的資料或 None, 預估結果)
        self.estimates: dict[str, tuple[tuple, "C.Encoded | None", C.Result]] = {}
        self.est_bytes = 0                   # 暫存資料總量，超過上限就只記大小
        self.EST_CACHE_LIMIT = 300 * 1024 * 1024
        self.run_mode = "compress"
        self._thumbs: "OrderedDict[str, Image.Image]" = OrderedDict()   # 預覽縮圖快取
        self._thumb_gen = 0
        self._drag_sel: tuple | None = None    # 框選中的狀態

        # 頁簽：第一頁壓縮（主畫面），第二頁單張細部比較；右上角是深色／淺色切換
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=(6, 0))
        self.batch_frame = ttk.Frame(self.tabs)
        self.quality = tk.IntVar(value=80)       # 兩個頁簽共用同一個品質數值
        self.single = SquooshView(self.tabs, FONT, FONT_B,
                                  get_options=lambda: self._options(check_output=False),
                                  quality_var=self.quality, on_quality=lambda: self._on_quality())
        self.tabs.add(self.batch_frame, text="壓縮")
        self.tabs.add(self.single, text="單張細部比較")
        self._build()
        self._show_info(self.fmt_combo)
        self.theme_toggle = TH.ThemeToggle(self.root, self.theme)
        self.theme_toggle.place(relx=1.0, x=-18, y=12, anchor="ne")
        self.theme.listeners.append(self._on_theme)
        self.theme.apply("dark")                 # 再套一次：讓卡片裡的元件換成卡片底色
        self.root.after(150, lambda: TH.set_titlebar(self.root, TH.current() == "dark"))
        # 切到「單張細部比較」時，抓「壓縮」頁目前的設定重新比較
        # 離開時釋放那一頁的圖片記憶體，切回來再重新讀取
        self.tabs.bind("<<NotebookTabChanged>>",
                       lambda _e: self.single.sync() if self._in_single() else self.single.release())
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        threading.Thread(target=C.cleanup_paste_temp, daemon=True).start()   # 清掉上次異常結束留下的暫存截圖
        self.root.after(100, self._poll)

    def _on_close(self) -> None:
        """關閉程式：停止背景工作、刪掉這次貼上的暫存截圖。"""
        if self.cancel is not None:
            self.cancel.set()
        C.cleanup_paste_temp(clipboard_folder())
        self.root.destroy()

    # ------------------------------------------------------------------ 介面
    def _build(self) -> None:
        # 先建立底部（進度＋按鈕）並固定在最下面，視窗縮小時按鈕不會被切掉
        self._bottom = ttk.Frame(self.batch_frame, padding=(10, 0, 10, 10))
        self._bottom.pack(side="bottom", fill="x")
        top = ttk.Frame(self.batch_frame, padding=10)
        top.pack(side="top", fill="both", expand=True)

        # 左：設定
        left = ttk.LabelFrame(top, text=" 壓縮設定 ", padding=10)
        left.pack(side="left", fill="y")

        # 目前圖片：清單中選取的那一張
        cur = ttk.LabelFrame(left, text=" 目前圖片 ", padding=(8, 4))
        cur.pack(fill="x", pady=(0, 4))
        self.cur_labels: dict[str, ttk.Label] = {}
        for i, (key, title) in enumerate((("name", "名稱"), ("size", "大小"), ("fmt", "格式"), ("dim", "尺寸"))):
            ttk.Label(cur, text=title, foreground=GRAY).grid(row=i, column=0, sticky="nw", padx=(0, 8))
            lbl = ttk.Label(cur, text="—", wraplength=230, justify="left")
            lbl.grid(row=i, column=1, sticky="w")
            self.cur_labels[key] = lbl
        self._show_current(None)

        self.choice_data: dict[ttk.Combobox, list[C.Choice]] = {}
        self.fmt_combo = self._combo(left, "輸出格式", [c for c in C.FORMAT_CHOICES], default="jpg")
        self.size_combo = self._combo(left, "尺寸", [c for c, _ in C.SIZE_CHOICES], default="orig")
        self._build_size_inputs(left)
        self.target_combo = self._combo(left, "目標大小", [c for c, _ in C.TARGET_CHOICES], default="none")
        self.exif_combo = self._combo(left, "照片隱私資訊（GPS 位置、拍攝日期）", [c for c, _ in C.EXIF_CHOICES], default="strip")

        ttk.Label(left, text="品質").pack(anchor="w", pady=(10, 0))
        qrow = ttk.Frame(left)
        qrow.pack(fill="x")
        self.q_scale = ttk.Scale(qrow, from_=1, to=100, variable=self.quality,
                                 command=lambda _v: self._on_quality())
        self.q_scale.bind("<ButtonRelease-1>", lambda _e: self._invalidate_estimates())
        self.q_scale.pack(side="left", fill="x", expand=True)
        self.q_label = ttk.Label(qrow, text="80", width=4)
        self.q_label.pack(side="left")
        self.q_hint = ttk.Label(left, text="", foreground=GRAY, wraplength=300)
        self.q_hint.pack(anchor="w")
        self._on_quality()

        bgrow = ttk.Frame(left)
        self.bg_row = bgrow
        ttk.Label(bgrow, text="透明轉 JPG 背景色").pack(side="left")
        self.bg_swatch = tk.Label(bgrow, text="   ", bg="#ffffff", relief="solid", bd=1, cursor="hand2")
        self.bg_swatch.pack(side="left", padx=6)
        self.bg_swatch.bind("<Button-1>", lambda _e: self._pick_bg())

        # 說明區：顯示目前選項的優缺點
        info = ttk.LabelFrame(left, text=" 選項說明 ", padding=8)
        info.pack(fill="x", pady=(12, 0))
        self.info_frame = info
        self._update_bg_visibility()
        self.info_title = ttk.Label(info, text="", font=FONT_B, wraplength=300)
        self.info_title.pack(anchor="w")
        self.info_pros = ttk.Label(info, text="", foreground=GREEN, wraplength=300, justify="left")
        self.info_pros.pack(anchor="w", pady=(4, 0))
        self.info_cons = ttk.Label(info, text="", foreground=ORANGE, wraplength=300, justify="left")
        self.info_cons.pack(anchor="w", pady=(4, 0))
        self.info_use = ttk.Label(info, text="", foreground=BLUE, wraplength=300, justify="left")
        self.info_use.pack(anchor="w", pady=(4, 0))
        self.info_compat = ttk.Label(info, text="", wraplength=300)
        self.info_compat.pack(anchor="w", pady=(4, 0))

        # 右半邊：上面是「輸入與輸出檔案管理」（橫跨清單和預覽），下面是清單＋預覽
        rest = ttk.Frame(top, padding=(10, 0, 0, 0))
        rest.pack(side="left", fill="both", expand=True)
        self._build_output_panel(rest)
        lower = ttk.Frame(rest)
        lower.pack(fill="both", expand=True, pady=(6, 0))

        # 預覽（在清單右邊；左邊一條窄欄放三角箭頭，可收起／展開）
        pv_outer = ttk.Frame(lower)
        pv_outer.pack(side="right", fill="y", padx=(8, 0))
        toggle_bar = ttk.Frame(pv_outer, width=26)
        toggle_bar.pack(side="left", fill="y")
        self.preview_toggle = ttk.Button(toggle_bar, text="▶", width=2, style="Small.TButton",
                                         command=self._toggle_preview)
        self.preview_toggle.pack(side="top", pady=(8, 0))
        self.preview_vlabel = ttk.Label(toggle_bar, text="預\n覽", foreground=GRAY, justify="center")
        pv = ttk.LabelFrame(pv_outer, text=" 預覽 ", padding=8, width=290)
        pv.pack(side="left", fill="y")
        pv.pack_propagate(False)
        self.preview_frame = pv
        self.preview_open = True
        self._preview_auto = False          # True＝因為視窗太窄自動收起
        self._preview_user_closed = False   # True＝使用者自己按箭頭收起
        self.root.bind("<Configure>", self._on_window_resize, add="+")
        self.preview_img = tk.Label(pv, bg=TH.palette()["panel"], bd=0)
        self.preview_img.pack(fill="x")
        self.preview_name = ttk.Label(pv, text="", font=FONT_B, wraplength=260, justify="center")
        self.preview_name.pack(pady=(8, 0))
        self.preview_info = ttk.Label(pv, text="", foreground=GRAY, wraplength=260, justify="center")
        self.preview_info.pack()
        self.preview_count = ttk.Label(pv, text="", foreground=BLUE, wraplength=260, justify="center")
        self.preview_count.pack(pady=(6, 0))
        self._preview_photo = None
        self._show_preview(None, 0)

        # 清單
        right = ttk.Frame(lower)
        right.pack(side="left", fill="both", expand=True)
        if DND_OK:   # 拖放：整個視窗都可以拖進來
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<Drop>>", self._on_drop)
            for cv in self.single.canvases.values():
                cv.drop_target_register(DND_FILES)
                cv.dnd_bind("<<Drop>>", self._on_drop)

        btns = ttk.Frame(right)
        btns.pack(fill="x", pady=(0, 6))
        ttk.Button(btns, text="清除清單", command=self._clear).pack(side="right")   # 先放，保證一定在最右邊
        ttk.Button(btns, text="選擇圖片", command=self._pick_files).pack(side="left")
        ttk.Button(btns, text="選擇資料夾", command=self._pick_folder).pack(side="left", padx=6)
        ttk.Button(btns, text="刪除", command=self._remove_selected).pack(side="left")

        cols = ("name", "before", "after", "saved", "status")
        self.tree = ttk.Treeview(right, columns=cols, show="headings", selectmode="extended")
        for col, text, w, anchor in [("name", "檔名", 210, "w"), ("before", "原始", 72, "e"),
                                     ("after", "壓縮後", 82, "e"), ("saved", "節省", 56, "e"),
                                     ("status", "狀態／說明", 180, "w")]:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=w, minwidth=40, anchor=anchor, stretch=(col in ("name", "status")))
        self.tree.tag_configure("ok", foreground=GREEN)
        self.tree.tag_configure("warn", foreground=ORANGE)
        self.tree.tag_configure("err", foreground=RED)
        self.tree.tag_configure("est", foreground=BLUE)
        self.tree.tag_configure("stale", foreground=GRAY)
        sb = ttk.Scrollbar(right, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")          # 捲軸先放在右邊，不會被清單擠掉
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda _e: self._open_in_single())
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_tree_select())
        self.tree.bind("<ButtonPress-1>", self._drag_start, add="+")
        self.tree.bind("<B1-Motion>", self._drag_move, add="+")
        self.tree.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag_sel", None), add="+")
        self.tree.bind("<Delete>", lambda _e: self._remove_selected())
        if DND_OK:
            self.tree.drop_target_register(DND_FILES)
            self.tree.dnd_bind("<<Drop>>", self._on_drop)
        # 清單空白時的提示
        self.empty_hint = TH.DropHint(self.tree, self.theme, [
            "把圖片或資料夾拖到這裡", "或按「選擇圖片」「選擇資料夾」", "也可以按 Ctrl+V 貼上截圖"])
        if DND_OK:
            self.empty_hint.drop_target_register(DND_FILES)
            self.empty_hint.dnd_bind("<<Drop>>", self._on_drop)
        self._update_empty_hint()
        self.root.bind("<Control-v>", self._on_paste)
        self.root.bind("<Control-V>", self._on_paste)

        # 底部：進度與動作
        bottom = self._bottom
        self.progress = ttk.Progressbar(bottom, mode="determinate")
        self.progress.pack(fill="x", pady=(2, 0))
        row = ttk.Frame(bottom)
        row.pack(fill="x", pady=(6, 0))
        # 按鈕先 pack（由右往左），狀態文字框再填滿剩下的空間 → 文字再長也不會蓋到按鈕
        self.open_btn = ttk.Button(row, text="開啟輸出資料夾", command=self._open_out, state="disabled")
        self.open_btn.pack(side="right")
        self.report_btn = ttk.Button(row, text="匯出報表", command=self._export_report)
        self.report_btn.pack(side="right", padx=(0, 5))
        self.compare_btn = ttk.Button(row, text="一鍵比較", command=self._compare)
        self.compare_btn.pack(side="right", padx=(0, 5))
        self.cancel_btn = ttk.Button(row, text="取消", command=self._cancel, state="disabled")
        self.cancel_btn.pack(side="right", padx=(0, 5))
        self.start_btn = ttk.Button(row, text="開始壓縮", style="Accent.TButton", command=self._start)
        self.start_btn.pack(side="right", padx=(0, 5))
        self.test_btn = ttk.Button(row, text="測試大小", command=self._test_size)
        self.test_btn.pack(side="right", padx=(0, 5))
        self.status = StatusField(row, text="準備就緒", foreground=GRAY)
        self.status.pack(side="left", fill="x", expand=True, padx=(0, 12))

    def _combo(self, parent, label: str, choices: list[C.Choice], default: str) -> ttk.Combobox:
        ttk.Label(parent, text=label).pack(anchor="w", pady=(8, 0))
        cb = ttk.Combobox(parent, state="readonly", width=36, values=[c.label for c in choices])
        cb.current(next(i for i, c in enumerate(choices) if c.key == default))
        cb.pack(fill="x")
        self.choice_data[cb] = choices
        cb.bind("<<ComboboxSelected>>", lambda _e, w=cb: self._on_select(w))
        cb.bind("<FocusIn>", lambda _e, w=cb: self._show_info(w))
        return cb

    def _choice(self, cb: ttk.Combobox) -> C.Choice:
        return self.choice_data[cb][cb.current()]

    def _on_select(self, cb: ttk.Combobox) -> None:
        self._show_info(cb)
        self._on_quality()
        if cb is self.size_combo:
            self._show_size_inputs()
        if cb is self.fmt_combo:
            self._update_bg_visibility()
            self._on_output_change()
        self._invalidate_estimates()
        ch = self._choice(cb)
        if cb is self.fmt_combo and ch.key in ("avif",):
            self.status.config(text=f"提醒：{ch.label} 有些軟體打不開，傳給別人前請確認對方能開", foreground=ORANGE)

    def _show_info(self, cb: ttk.Combobox) -> None:
        ch = self._choice(cb)
        self.info_title.config(text=ch.label)
        self.info_pros.config(text=f"優勢：{ch.pros}")
        self.info_cons.config(text=f"劣勢：{ch.cons}")
        self.info_use.config(text=f"適合：{ch.use}")
        compat = f"相容性：{stars(ch.compat)}" if ch.compat else ""
        self.info_compat.config(text=compat, foreground=(ORANGE if 0 < ch.compat <= 3 else GRAY))

    def _on_quality(self) -> None:
        q = int(float(self.quality.get()))
        self.quality.set(q)
        self.q_label.config(text=str(q))
        fmt = self._choice(self.fmt_combo).key
        if fmt == "png":
            hint = "PNG 是無損格式，品質設定不影響它"
        elif self._choice(self.target_combo).key != "none":
            hint = "有設定目標大小：這裡是品質上限，程式會自動往下找"
        elif q >= 90:
            hint = "高品質：幾乎看不出差別，檔案較大"
        elif q >= 70:
            hint = "建議範圍：畫質和大小最平衡"
        elif q >= 50:
            hint = "偏小：細看邊緣可能有點糊"
        else:
            hint = "很低：會看到明顯的方塊或色塊"
        self.q_hint.config(text=hint)

    def _pick_bg(self) -> None:
        color = colorchooser.askcolor(initialcolor="#%02x%02x%02x" % self.background, title="透明背景要填什麼顏色")
        if color and color[0]:
            self.background = tuple(int(v) for v in color[0])  # type: ignore
            self.bg_swatch.config(bg=color[1])
            self._invalidate_estimates()
            self.single.refresh_background()      # 單張細部比較的 JPG 預覽也換成新背景色

    # ------------------------------------------------------------------ 加入檔案
    def _in_single(self) -> bool:
        return self.tabs.select() == str(self.single)

    def _current_path(self) -> str | None:
        """目前圖片＝最後點選的那張（多選時也一樣）；沒有的話用選取中的第一張。"""
        if not hasattr(self, "tree"):
            return None
        sel = self.tree.selection()
        focus = self.tree.focus()
        iid = focus if focus in sel else (sel[0] if sel else None)
        return next((p for p, i in self.items.items() if i == iid), None) if iid else None

    def _open_in_single(self) -> None:
        path = self._current_path()
        if path:
            self.tabs.select(self.single)
            self.single.load(path)

    def _on_drop(self, event) -> None:
        paths = self.root.tk.splitlist(event.data)
        if self._in_single():
            if paths:
                self.single.load(paths[0])
        else:
            self._add(paths)

    def _pick_files(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(C.INPUT_EXTENSIONS))
        files = filedialog.askopenfilenames(title="選擇圖片", filetypes=[("圖片", exts), ("所有檔案", "*.*")])
        if files:
            self._add(files)

    def _pick_folder(self) -> None:
        d = filedialog.askdirectory(title="選擇資料夾（會包含子資料夾）")
        if d:
            self._add([d])

    def _add(self, paths) -> None:
        if self._busy():
            return
        files = C.collect_files_with_roots(list(paths))
        added = 0
        for p, root in files:
            key = str(p)
            if key in self.items:
                continue
            size = C.human_size(p.stat().st_size) if p.exists() else ""
            self.items[key] = self.tree.insert("", "end", values=(p.name, size, "", "", "等待中"))
            self.roots[key] = root
            added += 1
        self._update_empty_hint()
        if added and not self.tree.selection():      # 還沒選任何一張時，自動選第一張
            first = self.tree.get_children()[0]
            self.tree.selection_set(first)
            self.tree.focus(first)
        self.status.config(text=f"加入 {added} 個檔案，共 {len(self.items)} 個", foreground=GRAY)

    def _on_tree_select(self) -> None:
        path = self._current_path()
        self._show_current(path)
        self._update_size_preview()
        self._show_preview(path, len(self.tree.selection()))
        self._on_output_change()

    # ------------------------------------------------------------------ 框選
    def _drag_start(self, e) -> None:
        if self.tree.identify_region(e.x, e.y) not in ("cell", "tree"):
            self._drag_sel = None
            return
        row = self.tree.identify_row(e.y)
        ctrl = bool(e.state & 0x0004)
        keep = set(self.tree.selection()) if ctrl else set()
        self._drag_sel = (row, keep) if row else None

    def _drag_move(self, e) -> None:
        if not self._drag_sel:
            return
        anchor, keep = self._drag_sel
        h = self.tree.winfo_height()
        if e.y < 20:                         # 拖到上下邊緣時自動捲動
            self.tree.yview_scroll(-1, "units")
        elif e.y > h - 5:
            self.tree.yview_scroll(1, "units")
        row = self.tree.identify_row(min(max(e.y, 25), h - 5))
        if not row:
            return
        kids = self.tree.get_children()
        i, j = sorted((kids.index(anchor), kids.index(row)))
        self.tree.selection_set(list(keep | set(kids[i:j + 1])))
        self.tree.focus(row)

    def _remove_selected(self) -> None:
        """從清單移除選取的圖片（只是不處理，原始檔案完全不會被刪除）。"""
        if self._busy():
            return
        sel = list(self.tree.selection())
        if not sel:
            self.status.config(text="請先在清單選取要刪除的圖片", foreground=ORANGE)
            return
        kids = self.tree.get_children()
        after = kids.index(sel[-1]) + 1
        nxt = next((k for k in kids[after:] if k not in sel), None) or \
            next((k for k in reversed(kids[:after]) if k not in sel), None)
        by_iid = {iid: p for p, iid in self.items.items()}
        for iid in sel:
            p = by_iid.get(iid)
            if p:
                self.items.pop(p, None)
                self.roots.pop(p, None)
                self.results.pop(p, None)
                old = self.estimates.pop(p, None)
                if old and old[1] is not None:
                    self.est_bytes -= len(old[1].data)
            self.tree.delete(iid)
        if nxt:
            self.tree.selection_set(nxt)
            self.tree.focus(nxt)
        else:
            self._show_current(None)
            self._show_preview(None, 0)
        self._update_empty_hint()
        self.status.config(text=f"已從清單刪除 {len(sel)} 張（原始檔案不受影響），剩 {len(self.items)} 張",
                           foreground=GRAY)

    # ------------------------------------------------------------------ 預覽
    def _show_preview(self, path: str | None, count: int) -> None:
        self._thumb_gen += 1
        gen = self._thumb_gen
        self.preview_count.config(text=f"已選取 {count} 張" if count > 1 else "")
        if not path:
            self._set_preview_image(None)
            self.preview_name.config(text="")
            self.preview_info.config(text="在清單點選圖片，這裡會顯示預覽")
            return
        self.preview_name.config(text=Path(path).name)
        self.preview_info.config(text="")
        if path in self._thumbs:
            self._thumbs.move_to_end(path)
            self._set_preview_image(self._thumbs[path])
            return
        self.preview_info.config(text="載入中…")

        def work():
            thumb = make_thumbnail(path, 270, TH._rgba(TH.palette()["placeholder"])[:3])
            self.q.put(("thumb", gen, path, thumb))

        threading.Thread(target=work, daemon=True).start()

    def _msg_thumb(self, gen: int, path: str, thumb) -> None:
        if isinstance(thumb, str):              # 超大圖：不預覽
            if gen == self._thumb_gen:
                self._set_preview_image(None)
                self.preview_info.config(text="圖片超過約 8900 萬像素，為了不佔用大量記憶體不顯示預覽（仍可壓縮）")
            return
        if thumb is not None:
            self._thumbs[path] = thumb
            while len(self._thumbs) > 60:
                self._thumbs.popitem(last=False)
        if gen != self._thumb_gen:
            return
        self._set_preview_image(thumb)
        self.preview_info.config(text="" if thumb is not None else "無法預覽（檔案可能已損壞）")

    def _set_preview_image(self, thumb) -> None:
        # 沒有圖時放一張空白底圖，標籤大小才會固定是 270×270 像素
        img = thumb if thumb is not None else Image.new("RGB", (270, 270), TH._rgba(TH.palette()["placeholder"])[:3])
        self._preview_photo = ImageTk.PhotoImage(img)
        self.preview_img.config(image=self._preview_photo)

    PREVIEW_MIN_WIDTH = 1150

    def _on_window_resize(self, e) -> None:
        """視窗太窄時自動收起預覽，讓清單有空間；拉寬後再自動展開（使用者自己收起的不動）。"""
        if e.widget is not self.root:
            return
        w = self.root.winfo_width()
        if w < self.PREVIEW_MIN_WIDTH and self.preview_open:
            self._preview_auto = True
            self._set_preview_open(False)
        elif w >= self.PREVIEW_MIN_WIDTH + 60 and not self.preview_open and self._preview_auto \
                and not self._preview_user_closed:
            self._preview_auto = False
            self._set_preview_open(True)

    def _on_theme(self, name: str) -> None:
        """切換主題後：更新清單標籤顏色、預覽底色、縮圖快取、單張比較畫面。"""
        _sync_colors()
        p = TH.palette()
        for tag, col in (("ok", GREEN), ("warn", ORANGE), ("err", RED), ("est", BLUE), ("stale", GRAY)):
            self.tree.tag_configure(tag, foreground=col)
        self.preview_img.configure(bg=p["panel"])
        self._thumbs.clear()                     # 縮圖的底色跟著主題，重新產生
        self._on_tree_select()
        self.single.on_theme(name)
        self.bg_swatch.configure(highlightbackground=p["border"])

    def _toggle_preview(self) -> None:
        """三角箭頭：▶ 收起預覽（清單變寬），◀ 展開預覽。"""
        self._preview_user_closed = self.preview_open
        self._preview_auto = False
        self._set_preview_open(not self.preview_open)

    def _set_preview_open(self, open_: bool) -> None:
        if open_ == self.preview_open:
            return
        self.preview_open = open_
        if self.preview_open:
            self.preview_vlabel.pack_forget()
            self.preview_frame.pack(side="left", fill="y")
            self.preview_toggle.config(text="▶")
            self._on_tree_select()
        else:
            self.preview_frame.pack_forget()
            self.preview_vlabel.pack(side="top", pady=(8, 0))
            self.preview_toggle.config(text="◀")

    def _update_bg_visibility(self) -> None:
        """「透明轉 JPG 背景色」只有輸出 JPG 時才需要。"""
        if self._choice(self.fmt_combo).key == "jpg":
            self.bg_row.pack(fill="x", pady=(8, 0), before=self.info_frame)
        else:
            self.bg_row.pack_forget()

    def _show_current(self, path: str | None) -> None:
        """在「目前圖片」區塊顯示選取圖片的名稱、大小、格式、尺寸。"""
        if path is None:
            vals = {"name": "（在右邊清單點選一張圖片）", "size": "—", "fmt": "—", "dim": "—"}
        else:
            info = C.image_summary(path)
            if info.error:
                vals = {"name": info.name, "size": C.human_size(info.size), "fmt": info.error, "dim": "—"}
            else:
                vals = {"name": info.name, "size": C.human_size(info.size),
                        "fmt": f"{info.fmt}　{info.color}", "dim": f"{info.width} × {info.height} 像素"}
        for k, v in vals.items():
            self.cur_labels[k].config(text=v, foreground=(RED if path and k == "fmt" and "無法" in v else ""))

    def _clear(self) -> None:
        if self._busy():
            return
        self.tree.delete(*self.tree.get_children())
        self.items.clear()
        self.roots.clear()
        self.results.clear()
        self.estimates.clear()
        self.est_bytes = 0
        self._show_current(None)
        self._show_preview(None, 0)
        self.progress["value"] = 0
        self._update_empty_hint()
        self.status.config(text="清單已清除", foreground=GRAY)

    # ------------------------------------------------------------------ 壓縮
    def _options(self, check_output: bool = True) -> C.Options:
        """收集目前的設定。尺寸輸入有誤時丟出 ValueError（訊息直接給使用者看）。"""
        target = dict((c.key, v) for c, v in C.TARGET_CHOICES)[self._choice(self.target_combo).key]
        strip = dict((c.key, v) for c, v in C.EXIF_CHOICES)[self._choice(self.exif_combo).key]
        return C.Options(fmt=self._choice(self.fmt_combo).key, quality=int(self.quality.get()),
                         target_kb=target, strip_exif=strip, background=self.background,
                         **self._size_fields(), **self._output_fields(check=check_output))

    # ------------------------------------------------------------------ 輸入與輸出檔案管理
    SEQ_MODES = [("none", "（無）"), ("seq", "序號 01、02…"), ("mdate", "修改日期"), ("today", "今天日期")]

    def _build_output_panel(self, parent) -> None:
        # 標題列：點三角形或標題可以收合；收合時只留一行摘要，清單就能變大
        head = ttk.Frame(parent)
        head.pack(fill="x")
        self.io_toggle = ttk.Button(head, text="▼", width=2, style="Small.TButton", command=self._toggle_io)
        self.io_toggle.pack(side="left")
        title = ttk.Label(head, text="輸入與輸出檔案管理", font=FONT_B, cursor="hand2")
        title.pack(side="left", padx=(6, 0))
        title.bind("<Button-1>", lambda _e: self._toggle_io())
        self.io_summary = ttk.Label(head, text="", foreground=GRAY, cursor="hand2")
        self.io_summary.bind("<Button-1>", lambda _e: self._toggle_io())
        self.io_open = True
        box = ttk.Frame(parent, style="Panel.TFrame", padding=(10, 8, 10, 8))   # 圓角卡片（標題在上面那一列）
        box.pack(fill="x", pady=(4, 0))
        self.io_box = box
        box.columnconfigure(0, weight=1, uniform="io")
        box.columnconfigure(1, weight=1, uniform="io")

        # ── 左：輸出路徑（只有兩個選項）──
        outp = ttk.LabelFrame(box, text=" 輸出路徑 ", padding=(8, 4))
        outp.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        outp.columnconfigure(1, weight=1)
        self.out_mode = tk.StringVar(value="path")
        self.path_radio = ttk.Radiobutton(outp, value="path", variable=self.out_mode, command=self._on_output_change)
        self.path_radio.grid(row=0, column=0, sticky="w")
        self.out_dir = tk.StringVar(value=C.OUTPUT_DIR_NAME)
        self.dir_history: list[str] = [C.OUTPUT_DIR_NAME]
        self.out_dir_combo = ttk.Combobox(outp, textvariable=self.out_dir, values=self.dir_history)
        self.out_dir_combo.grid(row=0, column=1, sticky="ew")
        self.out_dir_combo.bind("<<ComboboxSelected>>", lambda _e: self._select_out_mode("path"))
        self.out_dir_combo.bind("<KeyRelease>", lambda _e: self._select_out_mode("path"))
        self.browse_btn = ttk.Button(outp, text="瀏覽", width=6, command=self._pick_out_dir)
        self.browse_btn.grid(row=0, column=2, padx=(6, 0))
        same_row = ttk.Frame(outp)
        same_row.grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.same_radio = ttk.Radiobutton(same_row, text="儲存至原資料夾", value="same", variable=self.out_mode,
                                          command=self._on_output_change)
        self.same_radio.pack(side="left")
        self.overwrite = tk.BooleanVar(value=False)
        self.keep_dates = tk.BooleanVar(value=False)      # 功能已取消，固定不保留
        ttk.Checkbutton(same_row, text="覆蓋原檔", variable=self.overwrite,
                        command=self._on_output_change).pack(side="left", padx=(24, 0))
        self.out_hint = ttk.Label(outp, text="", foreground=GRAY, justify="left")
        self.out_hint.grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        outp.bind("<Configure>", lambda e: self.out_hint.config(wraplength=max(e.width - 20, 150)))

        # ── 右：檔名變更與命名規則（最下面是覆蓋原檔、保留修改日期）──
        namep = ttk.LabelFrame(box, text=" 檔名變更與命名規則 ", padding=(8, 4))
        namep.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        for c in range(3):
            namep.columnconfigure(c, weight=1, uniform="nm")
        self.name_custom = tk.BooleanVar(value=False)
        rr = ttk.Frame(namep)
        rr.grid(row=0, column=0, columnspan=3, sticky="w")
        self.keep_name_radio = ttk.Radiobutton(rr, text="保留原檔名", value=False, variable=self.name_custom,
                                               command=self._on_output_change)
        self.keep_name_radio.pack(side="left")
        self.custom_name_radio = ttk.Radiobutton(rr, text="自訂命名規則", value=True, variable=self.name_custom,
                                                 command=self._on_output_change)
        self.custom_name_radio.pack(side="left", padx=(14, 0))
        for c, t in enumerate(("前綴", "後綴", "序號／日期")):
            ttk.Label(namep, text=t).grid(row=1, column=c, sticky="w", pady=(4, 0), padx=(0 if c == 0 else 6, 0))
        self.name_prefix = tk.StringVar(value="")
        self.name_suffix = tk.StringVar(value="_compressed")
        self.prefix_entry = ttk.Entry(namep, textvariable=self.name_prefix, width=8)
        self.prefix_entry.grid(row=2, column=0, sticky="ew")
        self.suffix_entry = ttk.Entry(namep, textvariable=self.name_suffix, width=8)
        self.suffix_entry.grid(row=2, column=1, sticky="ew", padx=(6, 0))
        self.seq_combo = ttk.Combobox(namep, state="readonly", width=10, values=[t for _, t in self.SEQ_MODES])
        self.seq_combo.current(0)
        self.seq_combo.grid(row=2, column=2, sticky="ew", padx=(6, 0))
        self.seq_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_output_change())
        seq_row = ttk.Frame(namep)
        seq_row.grid(row=3, column=2, sticky="w", padx=(6, 0), pady=(2, 0))
        self.seq_start = tk.StringVar(value="1")
        ttk.Label(seq_row, text="從").pack(side="left")
        self.seq_entry = ttk.Entry(seq_row, textvariable=self.seq_start, width=4)
        self.seq_entry.pack(side="left", padx=(2, 0))
        ttk.Label(seq_row, text="開始").pack(side="left", padx=(2, 0))
        self._seq_row = seq_row
        self.name_example = ttk.Label(namep, text="", foreground=BLUE, justify="left")
        self.name_example.grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))

        namep.bind("<Configure>", lambda e: self.name_example.config(wraplength=max(e.width - 20, 150)))
        for v in (self.name_prefix, self.name_suffix, self.seq_start, self.out_dir):
            v.trace_add("write", lambda *_: self._on_output_change())
        self._on_output_change()

    def _select_out_mode(self, mode: str) -> None:
        self.out_mode.set(mode)
        self._on_output_change()

    def _pick_out_dir(self) -> None:
        d = filedialog.askdirectory(title="選擇輸出資料夾")
        if d:
            self.out_dir.set(str(Path(d)))
            self._remember_dir(str(Path(d)))
            self._select_out_mode("path")

    def _remember_dir(self, d: str) -> None:
        """記住最近用過的輸出路徑（最多 10 個），路徑欄可以下拉選擇；compressed 永遠在最上面。"""
        d = d.strip()
        if not d or d == C.OUTPUT_DIR_NAME:
            return
        if d in self.dir_history:
            self.dir_history.remove(d)
        self.dir_history.insert(1, d)
        del self.dir_history[11:]
        self.out_dir_combo.config(values=self.dir_history)

    def _on_output_change(self) -> None:
        if not hasattr(self, "name_example"):
            return
        overwrite = bool(self.overwrite.get())
        custom_name = bool(self.name_custom.get()) and not overwrite
        # 勾了覆蓋原檔：輸出位置和檔名規則都用不到，先變灰
        for w in (self.path_radio, self.same_radio, self.browse_btn, self.keep_name_radio, self.custom_name_radio):
            w.state(["disabled"] if overwrite else ["!disabled"])
        self.out_dir_combo.state(["disabled"] if overwrite else ["!disabled"])
        for w in (self.prefix_entry, self.suffix_entry):
            w.state(["!disabled"] if custom_name else ["disabled"])
        self.seq_combo.state(["!disabled", "readonly"] if custom_name else ["disabled"])
        seq = self.SEQ_MODES[self.seq_combo.current()][0]
        if custom_name and seq == "seq":
            self._seq_row.grid()
        else:
            self._seq_row.grid_remove()

        d = self.out_dir.get().strip() or C.OUTPUT_DIR_NAME
        if overwrite:
            hint = "⚠覆蓋原檔：壓縮後的檔案會取代原圖。原圖會移到資源回收筒，需要時可以從回收筒還原。"
        elif self.out_mode.get() == "same":
            hint = "存在原圖旁邊；檔名相同時會自動加上 (1)、(2)，不會蓋掉原圖"
        elif Path(d).is_absolute():
            hint = f"全部存到 {d}（拖進資料夾時會保留子資料夾結構）"
        else:
            hint = f"存在每張圖所在資料夾裡的「{d}」資料夾"
        self.out_hint.config(text=hint, foreground=RED if overwrite else GRAY)

        # 範例
        try:
            fields = self._output_fields(check=False)
            cur = self._current_path()
            src = Path(cur) if cur else Path("image_01.jpg")
            fields["overwrite"] = False
            opts = C.Options(**fields)
            stem = C.output_target(src, opts, None, 0)[1] if src.exists() else self._example_stem(src, opts)
            fmt = self._choice(self.fmt_combo).key if hasattr(self, "fmt_combo") else "jpg"
            ext = C._EXT.get(fmt, src.suffix.lower() or ".jpg")
            if overwrite:
                self.name_example.config(text=f"範例：{src.name} → {src.stem}{ext}（取代原檔）", foreground=ORANGE)
            else:
                name = f"{stem}{ext}"
                if self.out_mode.get() == "same" and name.lower() == src.name.lower():
                    name = f"{stem} (1){ext}"
                self.name_example.config(text=f"範例：{src.name} → {name}", foreground=BLUE)
        except ValueError as e:
            self.name_example.config(text=f"⚠ {e}", foreground=RED)

        # 收合時顯示的一行摘要
        if overwrite:
            where = "⚠ 覆蓋原檔（原圖移到資源回收筒）"
        elif self.out_mode.get() == "same":
            where = "輸出：原資料夾"
        else:
            where = f"輸出：{d}" + ("" if Path(d).is_absolute() else " 資料夾")
        name = "" if overwrite else ("｜檔名：自訂規則" if custom_name else "｜檔名：保留原檔名")
        self.io_summary.config(text=where + name, foreground=RED if overwrite else GRAY)

    def _toggle_io(self) -> None:
        """收合／展開「輸入與輸出檔案管理」。"""
        self.io_open = not self.io_open
        if self.io_open:
            self.io_box.pack(fill="x", pady=(4, 0), after=self.io_toggle.master)
            self.io_summary.pack_forget()
            self.io_toggle.config(text="▼")
        else:
            self.io_box.pack_forget()
            self.io_summary.pack(side="left", padx=(14, 0))
            self.io_toggle.config(text="▶")

    def _confirm_overwrite(self, count: int) -> bool:
        """覆蓋原檔前的確認視窗（一次確認整批）。勾「不再提醒」後，這次開啟程式期間不再詢問。"""
        if getattr(self, "_skip_overwrite_confirm", False):
            return True
        dlg = tk.Toplevel(self.root)
        dlg.title("確認覆蓋原檔")
        dlg.transient(self.root)
        dlg.resizable(False, False)
        frm = ttk.Frame(dlg, padding=18)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=f"即將用壓縮後的檔案取代 {count} 張原圖。", font=FONT_B).pack(anchor="w")
        ttk.Label(frm, text="原圖會移到資源回收筒，需要時可以從回收筒還原。\n"
                            "無法移到回收筒的圖片（例如網路磁碟）會自動跳過，原圖不會被更動。",
                  justify="left").pack(anchor="w", pady=(8, 10))
        dont_ask = tk.BooleanVar(value=False)
        ttk.Checkbutton(frm, text="我了解，這次開啟程式期間不再提醒", variable=dont_ask).pack(anchor="w")
        result = {"ok": False}

        def done(ok: bool) -> None:
            result["ok"] = ok
            if ok and dont_ask.get():
                self._skip_overwrite_confirm = True
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.pack(fill="x", pady=(14, 0))
        ok_btn = ttk.Button(btns, text="確定覆蓋", command=lambda: done(True))
        ok_btn.pack(side="right")
        cancel = ttk.Button(btns, text="取消", command=lambda: done(False))
        cancel.pack(side="right", padx=(0, 8))
        dlg.protocol("WM_DELETE_WINDOW", lambda: done(False))
        dlg.bind("<Escape>", lambda _e: done(False))
        cancel.focus_set()                         # 預設停在「取消」，避免按 Enter 誤觸
        dlg.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dlg.winfo_width()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dlg.winfo_height()) // 3
        dlg.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self._overwrite_dialog = dlg
        dlg.configure(background=TH.palette()["bg"])
        self.theme.retheme(dlg)
        ok_btn.configure(style="Accent.TButton")
        dlg.grab_set()
        self.root.wait_window(dlg)
        return result["ok"]

    @staticmethod
    def _example_stem(src: Path, opts: C.Options) -> str:
        """清單沒有圖片時，用假的檔名示範命名規則。"""
        if not opts.name_custom:
            return src.stem
        extra = {"seq": f"_{opts.seq_start:02d}", "mdate": "_20261203", "today": "_20261203"}.get(opts.name_seq, "")
        return f"{C.safe_name(opts.name_prefix)}{src.stem}{C.safe_name(opts.name_suffix)}{extra}"

    def _output_fields(self, check: bool = True) -> dict:
        try:
            start = int(self.seq_start.get().strip() or "1")
        except ValueError:
            raise ValueError("序號起始請輸入整數")
        if start < 0:
            raise ValueError("序號起始不能是負數")
        overwrite = bool(self.overwrite.get())
        return {"output_mode": self.out_mode.get(),
                "output_dir": self.out_dir.get().strip() or C.OUTPUT_DIR_NAME,
                "keep_structure": True, "overwrite": overwrite,
                "name_custom": bool(self.name_custom.get()),
                "name_prefix": self.name_prefix.get(), "name_suffix": self.name_suffix.get(),
                "name_seq": self.SEQ_MODES[self.seq_combo.current()][0], "seq_start": start,
                "keep_dates": False}

    def _update_empty_hint(self) -> None:
        if not hasattr(self, "empty_hint"):
            return
        if self.items:
            self.empty_hint.place_forget()
        else:
            self.empty_hint.place(relx=0.5, rely=0.53, anchor="center", relwidth=0.86, relheight=0.74)

    # ------------------------------------------------------------------ Ctrl+V 貼上
    def _on_paste(self, _e=None):
        focus = self.root.focus_get()
        if isinstance(focus, (ttk.Entry, tk.Entry, ttk.Combobox, tk.Text)):
            return None          # 正在輸入文字時，Ctrl+V 照常貼文字
        if self._in_single():
            return None
        try:
            from PIL import ImageGrab
            data = ImageGrab.grabclipboard()
        except Exception as e:
            self.status.config(text=f"讀取剪貼簿失敗：{e}", foreground=ORANGE)
            return "break"
        self._paste_data(data)
        return "break"

    def _paste_data(self, data) -> None:
        if isinstance(data, list):           # 在檔案總管複製的檔案
            files = [p for p in data if Path(p).exists()]
            if files:
                self._add(files)
                return
        if isinstance(data, Image.Image):    # 截圖
            folder = clipboard_folder()
            folder.mkdir(parents=True, exist_ok=True)
            import datetime as _dt
            name = _dt.datetime.now().strftime("截圖_%Y%m%d_%H%M%S")
            buf = io.BytesIO()
            img = data if data.mode in ("RGB", "RGBA") else data.convert("RGBA")
            img.save(buf, "PNG")
            path = C.write_unique(folder, name, ".png", buf.getvalue())
            self._add([str(path)])
            self.status.config(text=f"已貼上截圖（暫存，關閉程式時自動清除）；壓縮結果會存到：{C.paste_output_dir()}",
                               foreground=GREEN)
            return
        self.status.config(text="剪貼簿裡沒有圖片（先截圖或複製圖片，再按 Ctrl+V）", foreground=ORANGE)

    # ------------------------------------------------------------------ 匯出報表
    def _export_report(self) -> None:
        if not self.items:
            messagebox.showinfo(APP_NAME, "清單是空的，沒有可以匯出的內容")
            return
        import datetime as _dt
        default = _dt.datetime.now().strftime("壓縮報表_%Y%m%d_%H%M.csv")
        f = filedialog.asksaveasfilename(title="匯出壓縮報表", defaultextension=".csv", initialfile=default,
                                         filetypes=[("CSV（Excel 可直接開啟）", "*.csv")])
        if not f:
            return
        rows = []
        for p in self.items:          # 依清單順序
            path = Path(p)
            row = {"name": path.name, "folder": str(path.parent)}
            kind, res = self.results.get(p, ("", None))
            if res is None:
                row.update(status="未處理", before=path.stat().st_size if path.exists() else 0)
            elif not res.ok:
                row.update(status="失敗", before=res.before, notes=res.error)
            else:
                fmt_label = next((c.label for c in C.FORMAT_CHOICES if c.key == res.out_fmt), res.out_fmt)
                row.update(status=kind, before=res.before, after=res.after, fmt=fmt_label,
                           quality=res.quality_used or "", dst=str(res.dst) if res.dst else "",
                           notes="；".join(res.notes))
            rows.append(row)
        try:
            C.write_csv_report(f, rows)
        except OSError as e:
            messagebox.showerror(APP_NAME, f"報表存檔失敗：{e}")
            return
        self.status.config(text=f"報表已匯出：{f}", foreground=GREEN)

    # ------------------------------------------------------------------ 尺寸
    def _build_size_inputs(self, parent) -> None:
        """自訂像素／百分比／列印尺寸的輸入欄（選到對應選項才出現）。"""
        self.size_box = ttk.Frame(parent)
        self.size_box.pack(fill="x")
        vcmd = lambda *_: (self._update_size_preview(), self._invalidate_estimates())

        self.custom_px = tk.StringVar(value="1500")
        self.custom_frame = ttk.Frame(self.size_box)
        ttk.Label(self.custom_frame, text="長邊").pack(side="left")
        ttk.Entry(self.custom_frame, textvariable=self.custom_px, width=7).pack(side="left", padx=4)
        ttk.Label(self.custom_frame, text="像素（較短的一邊會等比例縮小）").pack(side="left")

        self.percent = tk.StringVar(value="50")
        self.percent_frame = ttk.Frame(self.size_box)
        ttk.Label(self.percent_frame, text="縮成原本的").pack(side="left")
        ttk.Entry(self.percent_frame, textvariable=self.percent, width=5).pack(side="left", padx=4)
        ttk.Label(self.percent_frame, text="%（寬和高一起縮）").pack(side="left")

        self.print_w, self.print_h = tk.StringVar(value="10.2"), tk.StringVar(value="15.2")
        self.print_dpi = tk.StringVar(value="300")
        self.print_frame = ttk.Frame(self.size_box)
        self.print_preset = ttk.Combobox(self.print_frame, state="readonly", width=30,
                                         values=[n for n, _ in C.PRINT_PRESETS])
        self.print_preset.current(0)
        self.print_preset.pack(fill="x", pady=(2, 2))
        self.print_preset.bind("<<ComboboxSelected>>", lambda _e: self._on_print_preset())
        row = ttk.Frame(self.print_frame)
        row.pack(fill="x")
        ttk.Label(row, text="寬").pack(side="left")
        ttk.Entry(row, textvariable=self.print_w, width=5).pack(side="left", padx=2)
        ttk.Label(row, text="× 高").pack(side="left")
        ttk.Entry(row, textvariable=self.print_h, width=5).pack(side="left", padx=2)
        ttk.Label(row, text="cm").pack(side="left")
        row2 = ttk.Frame(self.print_frame)
        row2.pack(fill="x", pady=(2, 0))
        ttk.Label(row2, text="解析度").pack(side="left")
        ttk.Combobox(row2, textvariable=self.print_dpi, width=5,
                     values=["150", "200", "300", "350", "600"]).pack(side="left", padx=4)
        ttk.Label(row2, text="DPI（一般印刷 300）").pack(side="left")

        self.size_preview = ttk.Label(self.size_box, text="", foreground=BLUE, wraplength=300, justify="left")
        self.size_preview.pack(anchor="w")
        for v in (self.custom_px, self.percent, self.print_w, self.print_h, self.print_dpi):
            v.trace_add("write", vcmd)
        self._show_size_inputs()

    def _on_print_preset(self) -> None:
        size = C.PRINT_PRESETS[self.print_preset.current()][1]
        if size:
            self._setting_preset = True
            self.print_w.set(f"{size[0]:g}")
            self.print_h.set(f"{size[1]:g}")
            self._setting_preset = False

    def _show_size_inputs(self) -> None:
        key = self._choice(self.size_combo).key
        for k, f in (("custom", self.custom_frame), ("percent", self.percent_frame), ("print", self.print_frame)):
            if k == key:
                f.pack(fill="x", pady=(4, 0))
            else:
                f.pack_forget()
        self._update_size_preview()

    def _size_fields(self) -> dict:
        key = self._choice(self.size_combo).key
        fixed = dict((c.key, v) for c, v in C.SIZE_CHOICES)

        def num(var: tk.StringVar, name: str, lo: float, hi: float) -> float:
            try:
                v = float(var.get().strip())
            except ValueError:
                raise ValueError(f"{name}請輸入數字")
            if not lo <= v <= hi:
                raise ValueError(f"{name}要在 {lo:g}～{hi:g} 之間")
            return v

        if key == "custom":
            return {"max_long_edge": int(num(self.custom_px, "自訂長邊", 16, 20000))}
        if key == "percent":
            return {"scale_percent": num(self.percent, "百分比", 1, 100)}
        if key == "print":
            w = num(self.print_w, "列印寬度", 0.5, 300)
            h = num(self.print_h, "列印高度", 0.5, 300)
            dpi = int(num(self.print_dpi, "DPI", 72, 1200))
            return {"print_cm": (w, h), "print_dpi": dpi}
        return {"max_long_edge": fixed.get(key)}

    def _update_size_preview(self) -> None:
        """即時試算：目前選取的圖片縮放後會變成多大。"""
        if not hasattr(self, "size_preview"):
            return
        if not getattr(self, "_setting_preset", False) and self._choice(self.size_combo).key == "print":
            cur = (self.print_w.get(), self.print_h.get())
            match = next((i for i, (_, sz) in enumerate(C.PRINT_PRESETS)
                          if sz and (f"{sz[0]:g}", f"{sz[1]:g}") == cur), len(C.PRINT_PRESETS) - 1)
            self.print_preset.current(match)
        try:
            fields = self._size_fields()
        except ValueError as e:
            self.size_preview.config(text=f"⚠ {e}", foreground=RED)
            self.size_preview.pack_forget()
            self.size_preview.pack(anchor="w")    # 重新 pack，確保排在輸入欄下面
            return
        path = self._current_path()
        opts = C.Options(**fields)
        if not opts.resizes():
            self.size_preview.config(text="")
            self.size_preview.pack_forget()
            return
        self.size_preview.pack_forget()
        self.size_preview.pack(anchor="w")        # 重新 pack，確保排在輸入欄下面
        lines = []
        if opts.print_cm:
            w, h = opts.print_cm
            lines.append(f"最大 {round(w / 2.54 * opts.print_dpi)}×{round(h / 2.54 * opts.print_dpi)}像素"
                         f"（自動配合圖片直式／橫式）")
        if path:
            info = C.image_summary(path)
            if not info.error:
                new, notes = C.target_size(info.width, info.height, opts)
                if new:
                    lines.append(f"目前圖片：{info.width} × {info.height} → {new[0]} × {new[1]} 像素")
                else:
                    lines.append(f"目前圖片：{info.width} × {info.height}，已經夠小，不會放大")
                lines.extend(notes)
        color = ORANGE if any("不足" in l for l in lines) else BLUE
        self.size_preview.config(text="\n".join(lines), foreground=color)

    def _busy(self, quiet: bool = False) -> bool:
        if self.worker and self.worker.is_alive():
            if not quiet:
                self.status.config(text="正在處理中，請稍候或按取消", foreground=ORANGE)
            return True
        return False

    def _set_running(self, running: bool) -> None:
        state = "disabled" if running else "normal"
        self.start_btn.config(state=state)
        self.test_btn.config(state=state)
        self.compare_btn.config(state=state)
        self.report_btn.config(state=state)
        self.cancel_btn.config(state="normal" if running else "disabled")

    @staticmethod
    def _fingerprint(p: str, opts: C.Options) -> tuple:
        """設定指紋：設定或檔案（修改時間）有任何變化，舊的預估就不能用。"""
        try:
            mtime = Path(p).stat().st_mtime
        except OSError:
            mtime = 0
        return (mtime, opts.encode_key())

    def _invalidate_estimates(self) -> None:
        if not self.estimates or self._busy(quiet=True):
            return
        for p in self.estimates:
            if p in self.items:
                self.tree.item(self.items[p], values=self._row_values(p, status="設定已變更，請重新按「測試大小」"),
                               tags=("stale",))
        self.estimates.clear()
        self.est_bytes = 0
        self.status.config(text="設定已變更，預估大小已失效", foreground=GRAY)

    def _test_size(self, only: list[str] | None = None, allow_large: bool = False) -> None:
        self._launch("estimate", only, allow_large)

    def _start(self, only: list[str] | None = None, allow_large: bool = False) -> None:
        self._launch("compress", only, allow_large)

    def _launch(self, mode: str, only: list[str] | None, allow_large: bool) -> None:
        if self._busy():
            return
        paths = only or list(self.items)
        if not paths:
            messagebox.showinfo(APP_NAME, "請先拖入或選擇圖片")
            return
        try:
            opts = self._options(check_output=(mode == "compress"))
        except ValueError as e:
            messagebox.showwarning(APP_NAME, f"設定有誤：{e}")
            return
        cached: dict[str, C.Encoded] = {}
        if mode == "compress":
            for p in paths:
                est = self.estimates.get(p)
                if est and est[1] is not None and est[0] == self._fingerprint(p, opts):
                    cached[p] = est[1]
        else:
            for p in paths:
                old = self.estimates.pop(p, None)
                if old and old[1] is not None:
                    self.est_bytes -= len(old[1].data)
        if mode == "compress" and opts.overwrite and not self._confirm_overwrite(len(paths)):
            return
        if opts.output_mode == "path" and opts.output_dir:
            self._remember_dir(opts.output_dir)
        self.run_mode = mode
        self.cancel.clear()
        self._set_running(True)
        self.progress.config(maximum=len(paths), value=0)
        for p in paths:
            self.tree.item(self.items[p], values=self._row_values(p, status="等待中"), tags=())
        self.worker = threading.Thread(target=self._run_batch, args=(mode, paths, opts, allow_large, cached),
                                       daemon=True)
        self.worker.start()

    def _run_batch(self, mode: str, paths: list[str], opts: C.Options, allow_large: bool,
                   cached: dict[str, C.Encoded]) -> None:
        """背景執行緒：只做事、丟訊息，不碰介面。"""
        done = 0
        large: list[str] = []
        try:
            for i, p in enumerate(paths, 1):
                if self.cancel.is_set():
                    break
                self.q.put(("working", p, i, len(paths)))
                try:
                    if mode == "estimate":
                        res, enc = C.estimate_file(p, opts, allow_large=allow_large, cancel=self.cancel)
                        self.q.put(("est", p, res, enc, self._fingerprint(p, opts)))
                    else:
                        res = C.compress_file(p, opts, allow_large=allow_large, cancel=self.cancel,
                                              cached=cached.get(p), root=self.roots.get(p), index=i - 1)
                        self.q.put(("row", p, res))
                except C.Cancelled:
                    break
                if res.needs_large_confirm:
                    large.append(p)
                done = i
        finally:
            self.q.put(("done", done, len(paths), self.cancel.is_set(), large))

    def _row_values(self, p: str, res: C.Result | None = None, status: str = "", estimate: bool = False):
        path = Path(p)
        before = C.human_size(path.stat().st_size) if path.exists() else ""
        if res is None:
            return (path.name, before, "", "", status)
        if not res.ok:
            return (path.name, before, "", "", f"✖ {res.error}")
        q = f"品質 {res.quality_used}" if res.quality_used else ""
        head = "預估（尚未存檔）" if estimate else (f"→ {res.dst.name}" if res.dst else "")
        info = "；".join([x for x in [head, q, *res.notes] if x])
        mark = "≈ " if estimate else ""
        return (path.name, C.human_size(res.before), mark + C.human_size(res.after),
                f"{mark}{res.saved_ratio * 100:.0f}%", info)

    def _cancel(self) -> None:
        self.cancel.set()
        self.status.config(text="正在取消…", foreground=ORANGE)

    # ------------------------------------------------------------------ 訊息處理（主執行緒）
    def _poll(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                getattr(self, f"_msg_{msg[0]}")(*msg[1:])
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _msg_working(self, p: str, i: int, total: int) -> None:
        verb = "測試中" if self.run_mode == "estimate" else "處理中"
        self.tree.item(self.items[p], values=self._row_values(p, status=f"{verb}…"))
        self.tree.see(self.items[p])
        self.status.config(text=f"{verb} {i}/{total}：{Path(p).name}", foreground=GRAY)

    @staticmethod
    def _tag(res: C.Result) -> str:
        if not res.ok:
            return "err"
        return "warn" if any("⚠" in n or "最低" in n or "無損" in n for n in res.notes) else "ok"

    def _msg_est(self, p: str, res: C.Result, enc, fp: tuple) -> None:
        # 暫存壓好的資料，開始壓縮時直接寫檔；超過上限就只留大小
        if enc is not None and self.est_bytes + len(enc.data) <= self.EST_CACHE_LIMIT:
            self.est_bytes += len(enc.data)
        else:
            enc = None
        self.estimates[p] = (fp, enc, res)
        self.results[p] = ("預估", res)
        tag = "est" if self._tag(res) == "ok" else self._tag(res)
        self.tree.item(self.items[p], values=self._row_values(p, res, estimate=True), tags=(tag,))
        self.progress["value"] = self.progress["value"] + 1
        self._stats.append(res)

    def _msg_row(self, p: str, res: C.Result) -> None:
        self.estimates.pop(p, None)
        self.results[p] = ("已壓縮", res)
        self.tree.item(self.items[p], values=self._row_values(p, res), tags=(self._tag(res),))
        self.progress["value"] = self.progress["value"] + 1
        if res.ok and res.dst:
            self.last_out = res.dst.parent
            self.open_btn.config(state="normal")
        self._stats.append(res)

    def _msg_done(self, done: int, total: int, cancelled: bool, large: list[str]) -> None:
        self._set_running(False)
        mode = self.run_mode
        stats = self._stats
        self._stats = []
        ok = [r for r in stats if r.ok]
        fail = [r for r in stats if not r.ok and not r.needs_large_confirm]
        before = sum(r.before for r in ok)
        after = sum(r.after for r in ok)
        if mode == "estimate":
            text = f"預估：{len(ok)} 張　共 {C.human_size(before)} → {C.human_size(after)}"
            if before:
                text += f"（省 {(1 - after / before) * 100:.0f}%）"
            if fail:
                text += f"，{len(fail)} 張無法處理"
            color = BLUE
        else:
            text = f"完成 {len(ok)} 張"
            if fail:
                text += f"，失敗 {len(fail)} 張"
            if ok:
                text += f"，共省下 {C.human_size(max(before - after, 0))}"
            color = ORANGE if fail else GREEN
        if cancelled:
            text = "已取消。" + text
            color = ORANGE
        self.status.config(text=text, foreground=color)

        if large and not cancelled:
            if messagebox.askyesno(APP_NAME, f"有 {len(large)} 張圖片非常大（超過約 8900 萬像素）。\n"
                                             "處理會用到大量記憶體，確定要繼續嗎？"):
                self._launch(mode, large, True)

    def _open_out(self) -> None:
        if self.last_out and self.last_out.exists():
            if sys.platform == "win32":
                os.startfile(self.last_out)  # type: ignore[attr-defined]
            else:
                messagebox.showinfo(APP_NAME, str(self.last_out))

    # ------------------------------------------------------------------ 一鍵比較
    def _compare(self) -> None:
        if self._busy():
            return
        path = self._current_path()
        if not path and self.items:
            path = next(iter(self.items))
        if not path:
            exts = " ".join(f"*{e}" for e in sorted(C.INPUT_EXTENSIONS))
            path = filedialog.askopenfilename(title="選一張圖來比較", filetypes=[("圖片", exts)])
        if not path:
            return
        try:
            opts = self._options(check_output=False)
        except ValueError as e:
            messagebox.showwarning(APP_NAME, f"設定有誤：{e}")
            return
        CompareWindow(self, Path(path), opts)


class CompareWindow:
    """同一張圖用每種格式各壓一次，列出大小、耗時、相容性，可以挑一個儲存。"""

    def __init__(self, app: App, src: Path, opts: C.Options, allow_large: bool = False) -> None:
        self.app, self.src, self.opts = app, src, opts
        self.rows: list[C.CompareRow] = []
        self.q: queue.Queue = queue.Queue()
        self.cancel = threading.Event()

        self.win = tk.Toplevel(app.root)
        self.win.title(f"一鍵比較 — {src.name}")
        self.win.geometry("820x380")
        self.win.transient(app.root)
        self.win.protocol("WM_DELETE_WINDOW", self._close)

        frm = ttk.Frame(self.win, padding=10)
        frm.pack(fill="both", expand=True)
        self.head = ttk.Label(frm, text=f"{src.name}　原始大小 {C.human_size(src.stat().st_size)}　比較中…",
                              font=FONT_B)
        self.head.pack(anchor="w")
        settings = []
        if opts.print_cm:
            settings.append(f"列印 {opts.print_cm[0]:g}×{opts.print_cm[1]:g} cm、{opts.print_dpi} DPI")
        elif opts.scale_percent:
            settings.append(f"縮成 {opts.scale_percent:g}%")
        elif opts.max_long_edge:
            settings.append(f"長邊 {opts.max_long_edge}")
        settings.append(f"目標 {opts.target_kb} KB 以下" if opts.target_kb else f"品質 {opts.quality}")
        ttk.Label(frm, text="使用目前的設定：" + "、".join(settings), foreground=GRAY).pack(anchor="w")

        cols = ("fmt", "size", "saved", "q", "time", "compat", "note")
        self.tree = ttk.Treeview(frm, columns=cols, show="headings", height=6, selectmode="browse")
        for col, text, w, anchor in [("fmt", "格式", 110, "w"), ("size", "大小", 90, "e"),
                                     ("saved", "節省", 60, "e"), ("q", "品質", 50, "e"),
                                     ("time", "耗時", 70, "e"), ("compat", "相容性", 90, "center"),
                                     ("note", "說明", 300, "w")]:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=w, anchor=anchor, stretch=(col == "note"))
        self.tree.tag_configure("best", foreground=GREEN)
        self.tree.pack(fill="both", expand=True, pady=8)

        row = ttk.Frame(frm)
        row.pack(fill="x")
        self.save_btn = ttk.Button(row, text="儲存選取的版本", command=self._save, state="disabled")
        self.save_btn.pack(side="right")
        ttk.Label(row, text="綠色＝檔案最小。數字只在記憶體裡試算，按「儲存」才會寫檔。",
                  foreground=GRAY).pack(side="left")

        app.theme.retheme(self.win)
        self.win.configure(background=TH.palette()["bg"])
        threading.Thread(target=self._run, args=(allow_large,), daemon=True).start()
        self.win.after(100, self._poll)

    def _run(self, allow_large: bool) -> None:
        try:
            before, _ = C.compare_formats(self.src, self.opts, allow_large=allow_large, cancel=self.cancel,
                                          on_row=lambda r: self.q.put(("row", r)))
            self.q.put(("done", before))
        except C.Cancelled:
            pass
        except C.LargeImage:
            self.q.put(("large",))
        except Exception as e:
            self.q.put(("error", str(e)))

    def _poll(self) -> None:
        if not self.win.winfo_exists():
            return
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "row":
                    self._add_row(msg[1])
                elif msg[0] == "done":
                    self._finish(msg[1])
                elif msg[0] == "large":
                    self.win.destroy()
                    if messagebox.askyesno(APP_NAME, "這張圖非常大，比較會用到大量記憶體，確定要繼續嗎？"):
                        CompareWindow(self.app, self.src, self.opts, allow_large=True)
                    return
                elif msg[0] == "error":
                    self.head.config(text=f"比較失敗：{msg[1]}", foreground=RED)
        except queue.Empty:
            pass
        self.win.after(100, self._poll)

    def _add_row(self, r: C.CompareRow) -> None:
        self.rows.append(r)
        before = self.src.stat().st_size
        if r.ok:
            vals = (r.label, C.human_size(r.size), f"{(1 - r.size / before) * 100:.0f}%",
                    r.quality or "—", f"{r.seconds:.1f} 秒", stars(r.compat), r.note)
        else:
            vals = (r.label, "—", "—", "—", "—", stars(r.compat), r.note or "失敗")
        self.tree.insert("", "end", iid=r.fmt, values=vals)

    def _finish(self, before: int) -> None:
        ok = [r for r in self.rows if r.ok]
        if ok:
            best = min(ok, key=lambda r: r.size)
            self.tree.item(best.fmt, tags=("best",))
            self.tree.selection_set(best.fmt)
            self.save_btn.config(state="normal")
        self.head.config(text=f"{self.src.name}　原始大小 {C.human_size(before)}　比較完成")

    def _save(self) -> None:
        sel = self.tree.selection()
        row = next((r for r in self.rows if sel and r.fmt == sel[0] and r.ok), None)
        if not row:
            return
        dst = C.save_compare_row(self.src, row)
        self.app.last_out = dst.parent
        self.app.open_btn.config(state="normal")
        messagebox.showinfo(APP_NAME, f"已儲存：\n{dst}", parent=self.win)

    def _close(self) -> None:
        self.cancel.set()
        self.win.destroy()


if __name__ == "__main__":
    app = App()
    app.root.mainloop()
