"""
Bigder 圖片壓縮 — 主題（深色／淺色）

做法：
  - 所有顏色集中在 THEMES，介面只透過 palette() 取顏色。
  - 以 ttk 的 clam 為基底（Windows 預設的 vista 樣式不能改顏色）。
  - tkinter 沒有「圓角」設定，所以按鈕、輸入框、下拉選單、卡片、滑桿、進度條
    都用 Pillow 畫成「圓角圖片」，再做成 ttk 的圖片元件（九宮格縮放，不會變形）。
    圖片先用 4 倍解析度畫再縮小，邊緣才平滑沒有鋸齒。
  - 元件放在卡片（LabelFrame）裡面還是外面，底色不同；apply_theme 會自動判斷，
    幫每個元件套上正確的樣式（例如卡片裡的 Label 用 Card.TLabel）。
"""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#181C20",            # 主視窗底色
        "panel": "#20252B",         # 面板、卡片
        "border": "#3B4450",        # 1px 邊框（比原本 #2F363F 亮一點，卡片輪廓比較清楚）
        "input": "#282E36",         # 輸入框、下拉選單
        "text": "#F0F4F8",          # 主要文字
        "muted": "#8E9BAE",         # 次要說明文字
        "accent": "#0088FF",        # 強調色（滑桿、開始壓縮）
        "accent_hover": "#1A96FF",
        "accent_press": "#0073D9",
        "on_accent": "#FFFFFF",
        "good": "#34D399",          # 優勢
        "warn": "#FBBF24",          # 劣勢
        "info": "#60A5FA",          # 適合
        "danger": "#F87171",
        "hover": "#2C333C",         # 次要按鈕 hover
        "press": "#323A44",
        "disabled_bg": "#1C2126",
        "disabled_fg": "#4E5967",
        "disabled_border": "#2E353E",
        "heading": "#272D35",       # 清單標題列
        "select": "#173B63",        # 清單選取列
        "select_fg": "#F0F4F8",
        "canvas": "#14171B",        # 單張比較畫布
        "placeholder": "#282E36",   # 預覽空白底
    },
    "light": {
        "bg": "#F3F5F8",
        "panel": "#FFFFFF",
        "border": "#DCE1E7",
        "input": "#F8FAFC",
        "text": "#1E293B",
        "muted": "#64748B",
        "accent": "#0077E6",
        "accent_hover": "#0066CC",
        "accent_press": "#005BB8",
        "on_accent": "#FFFFFF",
        "good": "#059669",
        "warn": "#D97706",
        "info": "#2563EB",
        "danger": "#DC2626",
        "hover": "#EEF2F6",
        "press": "#E2E8F0",
        "disabled_bg": "#F1F5F9",
        "disabled_fg": "#A0AEC0",
        "disabled_border": "#E2E8F0",
        "heading": "#F1F5F9",
        "select": "#DBEAFE",
        "select_fg": "#1E293B",
        "canvas": "#E9EDF2",
        "placeholder": "#EEF2F6",
    },
}

# 介面舊程式用的顏色名稱 → 主題裡的角色（切換主題時，自動把文字顏色換成新主題的對應色）
ROLE_OF = {"GREEN": "good", "ORANGE": "warn", "BLUE": "info", "GRAY": "muted", "RED": "danger"}

FONT_FAMILY = "Microsoft JhengHei UI" if sys.platform == "win32" else "Noto Sans CJK TC"
RADIUS = 6           # 按鈕、輸入框的圓角
CARD_RADIUS = 8      # 卡片的圓角
_SS = 4              # 先放大幾倍畫，再縮小（抗鋸齒）

_current = "dark"


def palette(name: str | None = None) -> dict[str, str]:
    return THEMES[name or _current]


def current() -> str:
    return _current


def role_colors(name: str | None = None) -> dict[str, str]:
    """GREEN／ORANGE… 這些舊名稱在目前主題下的顏色。"""
    p = palette(name)
    return {k: p[v] for k, v in ROLE_OF.items()}


# ---------------------------------------------------------------------------
# 圓角圖片
# ---------------------------------------------------------------------------

def _rgba(c: str) -> tuple[int, int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), 255


def rounded(w: int, h: int, r: int, fill: str, outline: str | None, corner: str, bw: int = 1) -> Image.Image:
    """畫一個圓角矩形：fill 底色、outline 1px 邊框、corner 四個角外面的顏色（要跟父容器底色一樣）。"""
    W, H = w * _SS, h * _SS
    img = Image.new("RGBA", (W, H), _rgba(corner))
    d = ImageDraw.Draw(img)
    if outline:
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=r * _SS, fill=_rgba(outline))
        k = bw * _SS
        d.rounded_rectangle((k, k, W - 1 - k, H - 1 - k), radius=max(r - bw, 0) * _SS, fill=_rgba(fill))
    else:
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=r * _SS, fill=_rgba(fill))
    return img.resize((w, h), Image.Resampling.LANCZOS)


def circle(d: int, fill: str, ring: str | None, corner: str) -> Image.Image:
    D = d * _SS
    img = Image.new("RGBA", (D, D), _rgba(corner))
    dr = ImageDraw.Draw(img)
    if ring:
        dr.ellipse((0, 0, D - 1, D - 1), fill=_rgba(ring))
        k = 3 * _SS
        dr.ellipse((k, k, D - 1 - k, D - 1 - k), fill=_rgba(fill))
    else:
        dr.ellipse((0, 0, D - 1, D - 1), fill=_rgba(fill))
    return img.resize((d, d), Image.Resampling.LANCZOS)


def chevron(w: int, h: int, color: str, bg: str) -> Image.Image:
    """下拉選單右邊的小箭頭（▾ 的線條版）。"""
    W, H = w * _SS, h * _SS
    img = Image.new("RGBA", (W, H), _rgba(bg))
    d = ImageDraw.Draw(img)
    cx, cy, s = W // 2, H // 2, 3 * _SS
    d.line([(cx - s, cy - s // 2), (cx, cy + s // 2), (cx + s, cy - s // 2)], fill=_rgba(color), width=int(1.6 * _SS))
    return img.resize((w, h), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# 套用主題
# ---------------------------------------------------------------------------

class ThemeManager:
    """建立／切換 ttk 樣式。同一個主題的圖片只產生一次，切回來直接沿用。"""

    def __init__(self, root: tk.Misc, font_size: int = 10) -> None:
        self.root = root
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.font = (FONT_FAMILY, font_size)
        self.font_b = (FONT_FAMILY, font_size, "bold")
        self._images: dict[str, list] = {}       # 主題名稱 → PhotoImage（要留著，不然會被回收）
        self._made: set[str] = set()              # 已經建立過的元件名稱
        self.listeners: list = []                 # 切換主題後要通知的函式

    # -- 圖片元件 ---------------------------------------------------------
    def _photo(self, theme: str, img: Image.Image) -> ImageTk.PhotoImage:
        ph = ImageTk.PhotoImage(img, master=self.root)
        self._images.setdefault(theme, []).append(ph)
        return ph

    def _element(self, name: str, theme: str, images: dict[str, Image.Image], **kw) -> str:
        """建立圖片元件。images 的 key："" 一般、"active"、"pressed"、"disabled"、"focus"…"""
        full = f"bd{theme}.{name}"
        if full in self._made:
            return full
        normal = self._photo(theme, images[""])
        specs = []
        for state in ("disabled", "pressed", "focus", "active", "selected"):
            if state in images:
                specs.append((state, self._photo(theme, images[state])))
        self.style.element_create(full, "image", normal, *specs, **kw)
        self._made.add(full)
        return full

    # -- 主要入口 ---------------------------------------------------------
    def apply(self, name: str) -> None:
        global _current
        old = _current
        _current = name
        p = palette(name)
        s = self.style
        s.configure(".", background=p["bg"], foreground=p["text"], font=self.font,
                    bordercolor=p["border"], lightcolor=p["bg"], darkcolor=p["bg"],
                    troughcolor=p["input"], focuscolor=p["accent"], selectbackground=p["accent"],
                    selectforeground=p["on_accent"], fieldbackground=p["input"], insertcolor=p["text"])
        s.map(".", foreground=[("disabled", p["disabled_fg"])])

        for ctx, base in (("", p["bg"]), ("Card.", p["panel"])):
            self._frames_and_labels(name, ctx, base, p)
            self._buttons(name, ctx, base, p)
            self._fields(name, ctx, base, p)
            self._scale(name, ctx, base, p)
        self._cards(name, p)
        self._treeview(p)
        self._notebook(p)
        self._scrollbar(p)
        self._progress(name, p)
        self._dropdown_lists(p)
        self.root.configure(background=p["bg"])
        self._retheme_tree(self.root, old, name)
        set_titlebar(self.root, name == "dark")
        for fn in list(self.listeners):
            fn(name)

    # -- 各類元件 ---------------------------------------------------------
    def _frames_and_labels(self, theme, ctx, base, p):
        s = self.style
        s.configure(f"{ctx}TFrame", background=base)
        s.configure(f"{ctx}TLabel", background=base, foreground=p["text"])
        for w in ("TCheckbutton", "TRadiobutton"):
            s.configure(f"{ctx}{w}", background=base, foreground=p["text"], indicatorbackground=p["input"],
                        indicatorforeground=p["on_accent"], upperbordercolor=p["muted"],
                        lowerbordercolor=p["muted"], indicatormargin=(0, 0, 6, 0), focuscolor=base)
            s.map(f"{ctx}{w}",
                  background=[("active", base)],
                  indicatorbackground=[("disabled", p["disabled_bg"]), ("selected", p["accent"]),
                                       ("pressed", p["hover"])],
                  upperbordercolor=[("selected", p["accent"])], lowerbordercolor=[("selected", p["accent"])],
                  foreground=[("disabled", p["disabled_fg"])])

    def _buttons(self, theme, ctx, base, p):
        s = self.style
        R = RADIUS
        sec = {
            "": rounded(28, 28, R, p["panel"] if ctx == "" else p["input"], p["border"], base),
            "active": rounded(28, 28, R, p["hover"], p["border"], base),
            "pressed": rounded(28, 28, R, p["press"], p["border"], base),
            "disabled": rounded(28, 28, R, p["disabled_bg"], p["disabled_border"], base),
        }
        el = self._element(f"{ctx}btn", theme, sec, border=8, sticky="nsew")
        st = f"{ctx}TButton"
        s.layout(st, [(el, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})])
        # width=-4：最小 4 個字寬就好（clam 預設是 11 個字寬，按鈕會太寬）
        s.configure(st, padding=(12, 3), width=-4, foreground=p["text"], background=p["panel"], anchor="center")
        s.map(st, foreground=[("disabled", p["disabled_fg"])])

        acc = {
            "": rounded(28, 28, R, p["accent"], None, base),
            "active": rounded(28, 28, R, p["accent_hover"], None, base),
            "pressed": rounded(28, 28, R, p["accent_press"], None, base),
            "disabled": rounded(28, 28, R, p["disabled_bg"], p["disabled_border"], base),
        }
        el = self._element(f"{ctx}accent", theme, acc, border=8, sticky="nsew")
        st = f"{ctx}Accent.TButton"
        s.layout(st, [(el, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})])
        s.configure(st, padding=(16, 4), width=-4, foreground=p["on_accent"], font=self.font_b, anchor="center")
        s.map(st, foreground=[("disabled", p["disabled_fg"])])

        # 小方鈕（預覽收合箭頭等）
        s.configure(f"{ctx}Small.TButton", padding=(4, 2))
        s.layout(f"{ctx}Small.TButton", s.layout(f"{ctx}TButton"))

    def _fields(self, theme, ctx, base, p):
        s = self.style
        R = RADIUS
        imgs = {
            "": rounded(26, 26, R, p["input"], p["border"], base),
            "focus": rounded(26, 26, R, p["input"], p["accent"], base),
            "disabled": rounded(26, 26, R, p["disabled_bg"], p["disabled_border"], base),
        }
        field = self._element(f"{ctx}field", theme, imgs, border=8, sticky="nsew")
        st = f"{ctx}TEntry"
        s.layout(st, [(field, {"sticky": "nsew", "children": [
            ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})]})])
        s.configure(st, padding=(8, 2), foreground=p["text"], fieldbackground=p["input"])
        s.map(st, foreground=[("disabled", p["disabled_fg"])])

        if ctx == "":
            for role in ("text", "muted", "good", "warn", "info", "danger"):
                st_role = f"Status{role.capitalize()}.TEntry"
                s.layout(st_role, s.layout("TEntry"))
                s.configure(st_role, padding=(8, 1), foreground=p[role], fieldbackground=p["input"],
                            selectbackground=p["accent"], selectforeground=p["on_accent"])
                s.map(st_role, foreground=[("readonly", p[role])], fieldbackground=[("readonly", p["input"])])

        arrow = self._element(f"{ctx}combo.downarrow", theme, {
            "": chevron(22, 22, p["muted"], p["input"]),
            "disabled": chevron(22, 22, p["disabled_fg"], p["disabled_bg"]),
        }, sticky="")
        st = f"{ctx}TCombobox"
        s.layout(st, [(field, {"sticky": "nsew", "children": [
            (arrow, {"side": "right", "sticky": "ns"}),
            ("Combobox.padding", {"expand": "1", "sticky": "nsew", "children": [
                ("Combobox.textarea", {"sticky": "nsew"})]})]})])
        s.configure(st, padding=(8, 2, 2, 2), foreground=p["text"], fieldbackground=p["input"],
                    background=p["input"], arrowcolor=p["muted"], selectbackground=p["input"],
                    selectforeground=p["text"])
        s.map(st, foreground=[("disabled", p["disabled_fg"])], fieldbackground=[("readonly", p["input"])],
              selectbackground=[("readonly", p["input"])], selectforeground=[("readonly", p["text"])])

    def _scale(self, theme, ctx, base, p):
        s = self.style
        trough = self._element(f"{ctx}scale.trough", theme, {
            "": rounded(24, 6, 3, p["border"], None, base),
            "disabled": rounded(24, 6, 3, p["disabled_border"], None, base),
        }, border=(4, 0), sticky="ew")
        slider = self._element(f"{ctx}scale.slider", theme, {
            "": circle(16, p["accent"], None, base),
            "active": circle(16, p["accent_hover"], None, base),
            "disabled": circle(16, p["disabled_fg"], None, base),
        }, sticky="")
        st = f"{ctx}Horizontal.TScale"
        s.layout(st, [(trough, {"sticky": "ew", "children": [(slider, {"side": "left", "sticky": ""})]})])
        s.configure(st, background=base)

    def _cards(self, theme, p):
        s = self.style
        R = CARD_RADIUS
        for ctx, outside, fill in (("", p["bg"], p["panel"]), ("Inner.", p["panel"], p["panel"])):
            el = self._element(f"{ctx}card", theme, {"": rounded(28, 28, R, fill, p["border"], outside)},
                               border=10, sticky="nsew")
            st = f"{ctx}TLabelframe"
            s.layout(st, [(el, {"sticky": "nsew"})])
            s.configure(st, background=outside, labeloutside=True, labelmargins=(2, 0, 0, 6), borderwidth=0)
            s.configure(f"{st}.Label", background=outside, foreground=p["text"] if ctx == "" else p["muted"],
                        font=self.font_b)
        # 沒有標題的卡片（單張比較的設定面板）
        el = self._element("panelcard", theme, {"": rounded(28, 28, R, p["panel"], p["border"], p["bg"])},
                           border=10, sticky="nsew")
        s.layout("Panel.TFrame", [(el, {"sticky": "nsew"})])
        s.configure("Panel.TFrame", background=p["panel"])

    def _treeview(self, p):
        s = self.style
        s.configure("Treeview", background=p["panel"], fieldbackground=p["panel"], foreground=p["text"],
                    bordercolor=p["border"], lightcolor=p["panel"], darkcolor=p["panel"], rowheight=28,
                    borderwidth=1, relief="flat")
        s.map("Treeview", background=[("selected", p["select"])], foreground=[("selected", p["select_fg"])])
        s.configure("Treeview.Heading", background=p["heading"], foreground=p["muted"], font=self.font_b,
                    bordercolor=p["border"], lightcolor=p["heading"], darkcolor=p["heading"], relief="flat",
                    padding=(6, 5))
        s.map("Treeview.Heading", background=[("active", p["hover"])])

    def _notebook(self, p):
        """頁籤：每個頁籤都是有外框的圓角方塊；選取中的頁籤用強調色外框。"""
        s = self.style
        theme = _current

        def tab(fill, outline, width=1):
            # 左右各留 3px，讓相鄰的頁籤之間有間隔
            img = Image.new("RGBA", (40, 32), _rgba(p["bg"]))
            img.paste(rounded(34, 32, RADIUS, fill, outline, p["bg"], bw=width), (3, 0))
            return img

        el = self._element("tab", theme, {
            "": tab(p["bg"], p["border"]),
            "active": tab(p["hover"], p["muted"]),
            "selected": tab(p["panel"], p["accent"], 2),
        }, border=(10, 10), sticky="nsew")
        # tabmargins 上方留 8px：選取中的頁籤會往上、往左右「長大」（expand），沒選的看起來就比較小
        s.configure("TNotebook", background=p["bg"], bordercolor=p["bg"], lightcolor=p["bg"],
                    darkcolor=p["bg"], tabmargins=(4, 10, 4, 6), borderwidth=0)
        s.layout("TNotebook.Tab", [(el, {"sticky": "nswe", "children": [
            ("Notebook.padding", {"side": "top", "sticky": "nswe", "children": [
                ("Notebook.label", {"side": "top", "sticky": ""})]})]})])
        small = (self.font_b[0], max(self.font_b[1] - 1, 9))
        big = (self.font_b[0], self.font_b[1] + 2, "bold")
        s.configure("TNotebook.Tab", background=p["bg"], foreground=p["muted"], padding=(14, 4), font=small)
        s.map("TNotebook.Tab", background=[("selected", p["panel"]), ("active", p["hover"])],
              foreground=[("selected", p["text"]), ("active", p["text"])],
              font=[("selected", big)], padding=[("selected", (22, 4))],
              expand=[("selected", (4, 10, 4, 0))])

    def _scrollbar(self, p):
        s = self.style
        for o in ("Vertical", "Horizontal"):
            s.configure(f"{o}.TScrollbar", background=p["input"], troughcolor=p["panel"], bordercolor=p["panel"],
                        lightcolor=p["input"], darkcolor=p["input"], arrowcolor=p["muted"], gripcount=0,
                        arrowsize=12)
            s.map(f"{o}.TScrollbar", background=[("active", p["hover"])])

    def _progress(self, theme, p):
        s = self.style
        trough = self._element("pb.trough", theme, {"": rounded(24, 8, 4, p["input"], None, p["bg"])},
                               border=(5, 0), sticky="ew")
        bar = self._element("pb.pbar", theme, {"": rounded(24, 8, 4, p["accent"], None, p["input"])},
                            border=(5, 0), sticky="nsew")
        s.layout("Horizontal.TProgressbar", [(trough, {"sticky": "nsew", "children": [
            (bar, {"side": "left", "sticky": "ns"})]})])
        s.configure("Horizontal.TProgressbar", thickness=8)

    def _dropdown_lists(self, p):
        """下拉選單展開的清單是原生 Listbox，要另外上色（之後才建立的用 option，已建立的直接改）。"""
        r = self.root
        for k, v in (("background", p["input"]), ("foreground", p["text"]),
                     ("selectBackground", p["accent"]), ("selectForeground", p["on_accent"])):
            r.option_add(f"*TCombobox*Listbox.{k}", v)
        r.option_add("*TCombobox*Listbox.font", self.font)
        r.option_add("*TCombobox*Listbox.borderWidth", 0)

    # -- 依位置自動套樣式 ----------------------------------------------------
    _BASE_STYLE = {"TFrame": "TFrame", "TLabel": "TLabel", "TButton": "TButton", "TCheckbutton": "TCheckbutton",
                   "TRadiobutton": "TRadiobutton", "TEntry": "TEntry", "TCombobox": "TCombobox",
                   "TScale": "Horizontal.TScale"}

    def _retheme_tree(self, w: tk.Misc, old: str, new: str, in_card: bool = False) -> None:
        old_roles = {v.lower(): k for k, v in role_colors(old).items()}
        old_roles.update({palette(old)["text"].lower(): "TEXT"})
        self._walk(w, in_card, old_roles, role_colors(new), palette(new))

    def _walk(self, w, in_card, old_roles, new_roles, p):
        cls = w.winfo_class()
        if isinstance(w, ttk.Widget):
            cur = str(w.cget("style"))
            if cls == "TLabelframe":
                if not cur or cur.endswith("TLabelframe"):
                    w.configure(style="Inner.TLabelframe" if in_card else "TLabelframe")
            elif cls in self._BASE_STYLE:
                base = self._BASE_STYLE[cls]
                # 只改「預設」或「卡片」版本，特別指定的樣式（Accent、Panel…）保留
                plain = {base, f"Card.{base}", ""}
                acc = {f"Accent.{base}", f"Card.Accent.{base}"}
                small = {f"Small.{base}", f"Card.Small.{base}"}
                if cur in plain:
                    w.configure(style=f"Card.{base}" if in_card else base)
                elif cur in acc:
                    w.configure(style=f"Card.Accent.{base}" if in_card else f"Accent.{base}")
                elif cur in small:
                    w.configure(style=f"Card.Small.{base}" if in_card else f"Small.{base}")
            if cls in ("TLabel",):
                try:
                    fg = str(w.cget("foreground")).lower()
                except tk.TclError:
                    fg = ""
                if fg in old_roles and old_roles[fg] != "TEXT":
                    w.configure(foreground=new_roles[old_roles[fg]])
            if cls == "TCombobox":
                self._color_popdown(w, p)
        else:
            # 原生 tk 元件：Toplevel、Canvas 等由各自的 listener 處理；這裡只處理 Toplevel 底色
            if cls == "Toplevel":
                w.configure(background=p["bg"])
        card_here = cls == "TLabelframe" or (isinstance(w, ttk.Widget) and str(w.cget("style")) == "Panel.TFrame")
        for child in w.winfo_children():
            self._walk(child, in_card or card_here, old_roles, new_roles, p)

    @staticmethod
    def _color_popdown(combo: ttk.Combobox, p) -> None:
        try:
            pop = combo.tk.call("ttk::combobox::PopdownWindow", combo)
            lb = f"{pop}.f.l"
            combo.tk.call(lb, "configure", "-background", p["input"], "-foreground", p["text"],
                          "-selectbackground", p["accent"], "-selectforeground", p["on_accent"],
                          "-borderwidth", 0)
            combo.tk.call(f"{pop}.f", "configure", "-background", p["border"])
        except tk.TclError:
            pass

    def retheme(self, w: tk.Misc) -> None:
        """之後才建立的視窗（例如一鍵比較）用這個套樣式。"""
        in_card = False
        parent = w
        while parent is not None:
            if parent.winfo_class() == "TLabelframe":
                in_card = True
                break
            parent = parent.master
        self._walk(w, in_card, {}, role_colors(), palette())
        if isinstance(w, tk.Toplevel):
            set_titlebar(w, _current == "dark")


# ---------------------------------------------------------------------------
# Windows：深色標題列＋圓角視窗
# ---------------------------------------------------------------------------

def _colorref(hex_color: str) -> int:
    """#RRGGBB → Windows 用的 0x00BBGGRR。"""
    r, g, b, _ = _rgba(hex_color)
    return (b << 16) | (g << 8) | r


def windows_build() -> int:
    """Windows 的組建編號：22000 以上是 Windows 11。不是 Windows 時回傳 0。"""
    if sys.platform != "win32":
        return 0
    try:
        return int(sys.getwindowsversion().build)
    except Exception:
        return 0


def titlebar_color_supported() -> bool:
    return windows_build() >= 22000


def set_titlebar(win: tk.Misc, dark: bool) -> None:
    """Windows 標題列跟著主題變色，讓標題列和視窗看起來是一整塊。
    Windows 11：直接指定標題列底色、文字色、外框色（不受「在標題列顯示輔色」影響）。
    Windows 10：只能切換深色／淺色標題列。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        win.update_idletasks()
        dwm = ctypes.windll.dwmapi
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()

        def setattr_(attr: int, value: int) -> int:
            v = ctypes.c_int(value)
            return dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))

        for attr in (20, 19):                         # DWMWA_USE_IMMERSIVE_DARK_MODE（新舊版編號）
            if setattr_(attr, 1 if dark else 0) == 0:
                break
        p = palette("dark" if dark else "light")
        setattr_(35, _colorref(p["bg"]))              # DWMWA_CAPTION_COLOR：標題列底色
        setattr_(36, _colorref(p["text"]))            # DWMWA_TEXT_COLOR：標題文字
        setattr_(34, _colorref(p["border"]))          # DWMWA_BORDER_COLOR：視窗外框
        setattr_(33, 2)                               # DWMWA_WINDOW_CORNER_PREFERENCE：圓角
        # 通知 Windows 重畫外框，切換主題時標題列才會馬上變色
        SWP = 0x0001 | 0x0002 | 0x0004 | 0x0020       # NOSIZE | NOMOVE | NOZORDER | FRAMECHANGED
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 切換開關（膠囊形）
# ---------------------------------------------------------------------------

class ThemeToggle(tk.Frame):
    """頁籤列右側的「深色 ●○ 淺色」切換開關。"""

    W, H = 44, 24

    def __init__(self, master, manager: ThemeManager, on_change=None) -> None:
        super().__init__(master, bd=0, highlightthickness=0)
        self.manager, self.on_change = manager, on_change
        self.left = tk.Label(self, text="深色", bd=0)
        self.left.pack(side="left", padx=(0, 6))
        self.canvas = tk.Canvas(self, width=self.W, height=self.H, bd=0, highlightthickness=0, cursor="hand2")
        self.canvas.pack(side="left")
        self.right = tk.Label(self, text="淺色", bd=0)
        self.right.pack(side="left", padx=(6, 0))
        for w in (self.canvas, self.left, self.right):
            w.bind("<Button-1>", lambda _e: self.toggle())
        self._img = None
        manager.listeners.append(lambda _n: self.redraw())
        self.redraw()

    def toggle(self) -> None:
        new = "light" if current() == "dark" else "dark"
        self.manager.apply(new)
        if self.on_change:
            self.on_change(new)

    def redraw(self) -> None:
        p = palette()
        dark = current() == "dark"
        self.configure(background=p["bg"])
        f = self.manager.font
        self.left.configure(background=p["bg"], foreground=p["text"] if dark else p["muted"],
                            font=(f[0], f[1], "bold") if dark else f)
        self.right.configure(background=p["bg"], foreground=p["muted"] if dark else p["text"],
                             font=f if dark else (f[0], f[1], "bold"))
        self.canvas.configure(background=p["bg"])
        W, H = self.W, self.H
        track = rounded(W, H, H // 2, p["accent"] if not dark else p["input"], p["border"], p["bg"])
        knob = circle(H - 6, "#FFFFFF" if not dark else p["accent"], None, p["accent"] if not dark else p["input"])
        x = W - H + 3 if not dark else 3
        track.paste(knob, (x, 3))
        self._img = ImageTk.PhotoImage(track, master=self)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self._img)


# ---------------------------------------------------------------------------
# 虛線拖放框（清單空白時顯示）
# ---------------------------------------------------------------------------

class DropHint(tk.Canvas):
    def __init__(self, master, manager: ThemeManager, lines: list[str]) -> None:
        super().__init__(master, bd=0, highlightthickness=0)
        self.manager, self.lines = manager, lines
        self.bind("<Configure>", lambda _e: self.redraw())
        manager.listeners.append(lambda _n: self.redraw())

    def redraw(self) -> None:
        p = palette()
        self.configure(background=p["panel"])
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20 or h < 20:
            return
        r, m = 14, 2
        pts = [m + r, m, w - m - r, m, w - m, m, w - m, m + r, w - m, h - m - r, w - m, h - m,
               w - m - r, h - m, m + r, h - m, m, h - m, m, h - m - r, m, m + r, m, m]
        self.create_polygon(pts, smooth=True, fill=p["input"], outline=p["muted"], dash=(6, 4), width=1.5)
        f = self.manager.font
        cy = h / 2 - 34
        self.create_text(w / 2, cy, text="⬇", fill=p["accent"], font=(f[0], 20, "bold"))
        self.create_text(w / 2, cy + 36, text=self.lines[0], fill=p["text"], font=(f[0], 12, "bold"))
        for i, line in enumerate(self.lines[1:]):
            self.create_text(w / 2, cy + 62 + i * 22, text=line, fill=p["muted"], font=f)
