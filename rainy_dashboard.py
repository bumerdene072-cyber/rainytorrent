"""Paint the landing dashboard and map its controls to the desktop client."""
import base64
from functools import lru_cache
from io import BytesIO
import os
import sys
from pathlib import Path
from time import monotonic
import tkinter as tk

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageTk, ImageColor

WIDTH, HEIGHT = 1536, 1000
INK, MUTED, BLUE, GREEN = "#0a1835", "#526686", "#076fff", "#02bf53"


@lru_cache(maxsize=64)
def font(size, bold=False):
    if os.name == "nt":
        folder = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        return ImageFont.truetype(str(folder / ("segoeuib.ttf" if bold else "segoeui.ttf")), size)
    if sys.platform == "darwin":
        directory = Path("/System/Library/Fonts")
        path = directory / "Helvetica.ttc"
        if path.is_file():
            return ImageFont.truetype(str(path), size, index=int(bold))
    return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", size)


def gradient(size, top, bottom):
    width, height = size
    layer = Image.new("RGB", (1, height))
    start, finish = ImageColor.getrgb(top), ImageColor.getrgb(bottom)
    layer.putdata([tuple(round(a + (b - a) * y / max(1, height - 1)) for a, b in zip(start, finish))
                   for y in range(height)])
    return layer.resize((width, height))


@lru_cache(maxsize=100)
def glyph_image(name, size, color):
    """Rasterize a consistent 24-point icon set without relying on installed symbol fonts."""
    image = Image.new("RGBA", (96, 96))
    pen = ImageDraw.Draw(image)
    def line(points, width=2.1):
        coords = [(round(x * 4), round(y * 4)) for x, y in points]
        stroke = max(1, round(width * 4))
        pen.line(coords, fill=color, width=stroke, joint="curve")
        r = stroke / 2
        for x, y in (coords[0], coords[-1]):
            pen.ellipse((x - r, y - r, x + r, y + r), fill=color)
    def arc(box, start, end, width=2.1):
        pen.arc(tuple(v * 4 for v in box), start, end, fill=color, width=round(width * 4))
    def polygon(points):
        pen.polygon([(x * 4, y * 4) for x, y in points], fill=color)
    if name in ("download", "upload"):
        top, bottom = (3, 15) if name == "download" else (14, 3)
        line([(12, top), (12, bottom)], 2.5)
        delta = -4 if name == "download" else 4
        line([(7, bottom + delta), (12, bottom), (17, bottom + delta)], 2.4)
        if name == "download":
            line([(4, 16), (4, 21), (20, 21), (20, 16)], 2.3)
        else:
            line([(5, 16), (5, 20)], 2.3)
            line([(19, 16), (19, 20)], 2.3)
    elif name == "search":
        arc((3, 3, 16.5, 16.5), 0, 360, 2.2)
        line([(15, 15), (21, 21)], 2.4)
    elif name == "globe":
        arc((3, 3, 21, 21), 0, 360)
        arc((8, 3, 16, 21), 0, 360, 1.7)
        line([(4, 12), (20, 12)], 1.7)
    elif name == "chart":
        for x, h in ((4, 7), (11, 15), (18, 11)):
            pen.rounded_rectangle((x * 4, (21 - h) * 4, (x + 3) * 4, 84), 3, fill=color)
    elif name == "stack":
        for y in (5, 10, 15):
            arc((3, y - 3, 21, y + 4), 7, 173, 2.7)
            line([(3, y), (3, y + 1)], 2.4)
            line([(21, y), (21, y + 1)], 2.4)
    elif name == "check":
        line([(5, 12), (10, 17), (19, 7)], 2.8)
    elif name == "pause":
        line([(8, 5), (8, 19)], 3)
        line([(16, 5), (16, 19)], 3)
    elif name == "play":
        polygon([(7, 4), (20, 12), (7, 20)])
    elif name == "trash":
        line([(5, 6), (19, 6)])
        line([(9, 4), (15, 4)])
        line([(7, 7), (8, 20), (16, 20), (17, 7)])
        line([(11, 10), (11, 17)], 1.5)
        line([(13, 10), (13, 17)], 1.5)
    elif name in ("plus", "close"):
        line([(5, 12), (19, 12)] if name == "plus" else [(6, 6), (18, 18)], 2.3)
        line([(12, 5), (12, 19)] if name == "plus" else [(18, 6), (6, 18)], 2.3)
    elif name == "more":
        for x in (5, 12, 19):
            pen.ellipse(((x-1.7)*4, 41, (x+1.7)*4, 55), fill=color)
    elif name == "clock":
        arc((3, 3, 21, 21), 0, 360)
        line([(12, 7), (12, 12), (16, 14)])
    elif name == "help":
        arc((3, 3, 21, 21), 0, 360)
        arc((8, 7, 16, 13), 185, 413, 1.5)
        line([(13, 12), (12, 14)], 1.5)
        pen.ellipse((45, 66, 51, 72), fill=color)
    elif name == "settings":
        arc((5, 5, 19, 19), 0, 360, 3)
        arc((10, 10, 14, 14), 0, 360, 2)
        for a, b in (((12, 3), (12, 6)), ((12, 18), (12, 21)),
                     ((3, 12), (6, 12)), ((18, 12), (21, 12)),
                     ((5, 5), (7, 7)), ((17, 17), (19, 19)),
                     ((5, 19), (7, 17)), ((17, 7), (19, 5))):
            line([a,b], 2.4)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def glyph(image, point, name, size=22, color="#39557b"):
    icon = glyph_image(name, size, color)
    image.paste(icon, (int(point[0] - size/2), int(point[1] - size/2)), icon)


@lru_cache(maxsize=48)
def round_mask(size, radius):
    width, height = size
    drawing = Image.new("L", (width * 3, height * 3))
    ImageDraw.Draw(drawing).rounded_rectangle((0, 0, width * 3 - 1, height * 3 - 1),
                                             radius * 3, fill=255)
    return drawing.resize(size, Image.Resampling.LANCZOS)

def rounded(image, box, top, bottom=None, radius=14, border=None):
    x0, y0, x1, y1 = box
    size = (x1 - x0 + 1, y1 - y0 + 1)
    dimensions = (size[0] - 2, size[1] - 2)
    if border:
        image.paste(border, box=(x0, y0, x1 + 1, y1 + 1), mask=round_mask(size, radius))
        image.paste(gradient(dimensions, top, bottom or top), (x0 + 1, y0 + 1),
                    round_mask(dimensions, max(0, radius - 1)))
    else:
        image.paste(gradient(size, top, bottom or top), (x0, y0), round_mask(size, radius))


def label(draw, point, value, size=15, bold=False, color=INK, anchor="lm", limit=None):
    face = font(size, bold)
    value = str(value)
    if limit and draw.textlength(value, font=face) > limit:
        while value and draw.textlength(value + "…", font=face) > limit:
            value = value[:-1]
        value += "…"
    draw.text(point, value, fill=color, font=face, anchor=anchor)


def poly_wave(draw, y, color):
    points = []
    for x in range(0, 240, 3):
        t = x / 239
        points.append((x, round(y - 153 * (t * t * (3 - 2 * t)) + 19 * t)))
    draw.polygon(points + [(239, 974), (0, 974)], fill=color)
    draw.line(points, fill="#e7f4ff", width=1)


def line_chart(image, box, values, peak, color, fill, grid=False):
    draw = ImageDraw.Draw(image)
    x0, y0, x1, y1 = box
    if grid:
        for x in range(x0, x1 + 1, 46):
            draw.line((x, y0, x, y1), fill="#e4edf9")
        for y in range(y0, y1 + 1, 28):
            draw.line((x0, y, x1, y), fill="#ddeafd")
    if len(values) < 2:
        return
    points = [(x0 + round(i * (x1 - x0) / (len(values) - 1)),
               y1 - round(max(0, min(value / peak, 1)) * (y1 - y0)))
              for i, value in enumerate(values)]
    width, height = x1 - x0 + 1, y1 - y0 + 1
    mask = Image.new("L", (width, height))
    ImageDraw.Draw(mask).polygon([(0, height - 1),
                                 *((x - x0, y - y0) for x, y in points),
                                 (width - 1, height - 1)], fill=255)
    tone = ImageColor.getrgb(fill)
    light = "#" + bytes(round(channel * .24 + 255 * .76) for channel in tone).hex()
    image.paste(gradient((width, height), fill, light), (x0, y0), mask)
    draw.line(points, fill=color, width=2, joint="curve")


def format_bytes(count):
    value = max(0, count)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if value < 1024 or unit == "ТБ":
            return f"{value:.1f} {unit}"
        value /= 1024


class Dashboard:
    def __init__(self, root, app):
        self.root, self.app = root, app
        self.canvas = tk.Canvas(root, bg="#eef3fb", highlightthickness=0, takefocus=True)
        self.canvas.bind("<Configure>", lambda _event: self.schedule())
        self.canvas.bind("<Button-1>", self.click)
        self.canvas.bind("<Up>", lambda _event: self.move_selection(-1))
        self.canvas.bind("<Down>", lambda _event: self.move_selection(1))
        self.canvas.bind("<Return>", lambda _event: self.app.toggle())
        self.canvas.bind("<Motion>", self.hover)
        self.canvas.bind("<MouseWheel>", lambda event: self.scroll(-1 if event.delta > 0 else 1))
        self.canvas.bind("<Button-4>", lambda _event: self.scroll(-1))
        self.canvas.bind("<Button-5>", lambda _event: self.scroll(1))
        self.entry = tk.Entry(self.canvas, bd=0, highlightthickness=0, relief="flat",
                              bg="#f6f9fd", fg=INK, insertbackground=BLUE,
                              textvariable=app.query)
        self.entry.bind("<Return>", lambda _event: app.navigate_search())
        self.entry.bind("<FocusIn>", lambda _event: self.position_search())
        self.entry.bind("<FocusOut>", lambda _event: self.position_search())
        self.query_trace = app.query.trace_add("write", lambda *_args: self.position_search())
        self.rows = []
        self.selected = None
        self.offset = 0
        self.pending = None
        self.counts = {}
        self.hits = []
        source = Path(__file__).with_name("rainy-icon.png.b64").read_text(encoding="ascii")
        self.logo = Image.open(BytesIO(base64.b64decode(source))).convert("RGBA")
        try:
            artwork = Path(__file__).with_name("rainy-reference-art.png.b64")
            atlas = Image.open(BytesIO(base64.b64decode(artwork.read_text(encoding="ascii"))))
            self.wave = atlas.crop((100, 0, 338, 171)).convert("RGB")
            self.bottom_wave = atlas.crop((100, 172, 338, 249)).convert("RGB")
            self.banner = atlas.crop((340, 0, 567, 112)).convert("RGB")
        except (OSError, ValueError):
            self.wave = self.bottom_wave = self.banner = None
        self.base = self.make_base()
        self.canvas_entry = self.canvas.create_window(0, 0, window=self.entry, anchor="nw")
        ghost = tk.Label(self.canvas, text="Программ, тоглоом, файл хайх…", bg="#f6f9fd",
                         fg=MUTED, anchor="w", font=("Segoe UI", 11), cursor="xterm")
        self.placeholder = self.canvas.create_window(0, 0, window=ghost, anchor="nw")
        ghost.bind("<Button-1>", lambda _event: self.entry.focus_set())

    def show(self):
        self.canvas.pack(fill="both", expand=True)
        self.schedule()

    def hide(self):
        self.canvas.pack_forget()

    def update(self, rows, counts, selected):
        self.rows, self.counts, self.selected = rows, counts, selected
        self.offset = min(self.offset, max(0, len(rows) - 8))
        self.schedule()

    def schedule(self):
        if self.pending is None and self.canvas.winfo_manager():
            self.pending = self.root.after(30, self.paint)

    def scroll(self, amount):
        self.offset = min(max(0, len(self.rows) - 8), max(0, self.offset + amount))
        self.schedule()

    def position_search(self):
        if not hasattr(self, "canvas_entry"):
            return
        sx = self.canvas.winfo_width() / WIDTH
        sy = self.canvas.winfo_height() / HEIGHT
        self.canvas.coords(self.canvas_entry, round(331 * sx), round(30 * sy))
        self.canvas.itemconfigure(self.canvas_entry, width=round(705 * sx), height=max(1, round(35 * sy)))
        self.entry.configure(font=("Segoe UI", max(9, round(12 * sy))))
        self.canvas.coords(self.placeholder, round(331 * sx), round(30 * sy))
        self.canvas.itemconfigure(self.placeholder, width=round(705 * sx), height=max(1, round(35 * sy)))
        self.canvas.itemconfigure(self.placeholder, state="hidden" if self.app.query.get()
                                  or self.root.focus_get() == self.entry else "normal")

    def click(self, event):
        x = event.x * WIDTH / max(1, self.canvas.winfo_width())
        y = event.y * HEIGHT / max(1, self.canvas.winfo_height())
        for (x0, y0, x1, y1), action in reversed(self.hits):
            if x0 <= x <= x1 and y0 <= y <= y1:
                action()
                return

    def hover(self, event):
        x = event.x * WIDTH / max(1, self.canvas.winfo_width())
        y = event.y * HEIGHT / max(1, self.canvas.winfo_height())
        self.canvas.configure(cursor="hand2" if any(a <= x <= c and b <= y <= d
                                                    for (a, b, c, d), _ in self.hits) else "")

    def hit(self, box, action):
        self.hits.append((box, action))

    def move_selection(self, step):
        if not self.rows:
            return
        index = next((i for i, row in enumerate(self.rows) if row["key"] == self.selected), -1)
        index = min(len(self.rows) - 1, max(0, index + step))
        self.offset = max(self.offset, index - 7) if index >= self.offset else index
        self.select(self.rows[index]["key"])

    def select(self, key, action=None):
        if self.app.downloads.exists(key):
            self.canvas.focus_set()
            self.app.downloads.selection_set(key)
            self.app.render_transfers()
            if action:
                action()

    def filter(self, name):
        self.offset = 0
        self.app.filter_transfers(name)

    def button(self, image, box, title, action, primary=False, size=15, icon=None):
        top, bottom, border = ("#33bafb", "#0067ef", "#57baff") if primary else (
            "#ffffff", "#edf2fa", "#d3deef")
        rounded(image, box, top, bottom, 13, border)
        x0, y0, x1, y1 = box
        center = ((x0 + x1) // 2, (y0 + y1) // 2)
        color = "white" if primary else "#1b355a"
        if icon:
            glyph(image, (x0 + 20, center[1]) if title else center, icon, 20, color)
        if title:
            label(ImageDraw.Draw(image), (center[0] + (9 if icon else 0), center[1]),
                  title, size, primary, color, anchor="mm")
        self.hit(box, action)

    def make_base(self):
        image = gradient((WIDTH, HEIGHT), "#e8eef9", "#f8faff")
        rounded(image, (240, 1, 1533, 951), "#f3f6fd", "#eaf0fa", 17, "#ffffff")
        rounded(image, (1, 1, 239, 951), "#f4f7fc", "#e2ecfb", 17, "#b9cce8")
        shadow = Image.new("RGBA", image.size)
        pen = ImageDraw.Draw(shadow)
        shadow_boxes = [(263, 199, 1512, 373), (263, 439, 1250, 790),
                        (1260, 439, 1512, 927), (263, 803, 1250, 927)]
        shadow_boxes.extend((263 + i * 314, 89, 564 + i * 314, 184) for i in range(4))
        for x0, y0, x1, y1 in shadow_boxes:
            pen.rounded_rectangle((x0, y0 + 3, x1, y1 + 4), 17, fill=(63, 101, 164, 38))
        shadow = shadow.filter(ImageFilter.GaussianBlur(7))
        image.paste(shadow, (0, 0), shadow.getchannel("A"))
        draw = ImageDraw.Draw(image)
        if self.wave is not None:
            image.paste(self.wave, (1, 548))
            image.paste(self.bottom_wave, (1, 830))
        else:
            for i, color in enumerate(("#f2f7ff", "#daeaff", "#b1d6ff", "#65b9fe", "#b8ddff")):
                poly_wave(draw, 614 + 21 * i, color)
        rounded(image, (263, 27, 1191, 72), "#ffffff", "#edf3fc", 20, "#dce7f7")
        rounded(image, (276, 33, 1042, 66), "#f6f9fd", "#f6f9fd", 15)
        draw = ImageDraw.Draw(image)
        draw.ellipse((283, 40, 300, 57), outline="#526b91", width=3)
        draw.line((298, 55, 306, 63), fill="#526b91", width=3)
        logo = self.logo.resize((108, 108), Image.Resampling.LANCZOS)
        image.paste(logo, (66, 30), logo)
        label(draw, (120, 157), "RAINY", 29, True, "#0a2458", "mm")
        label(draw, (120, 185), "TORRENT", 26, True, "#0741aa", "mm")
        label(draw, (119, 214), "Download More. Faster.", 13, color="#345079", anchor="mm")
        for box in ((263, 199, 1512, 373), (263, 439, 1250, 790), (1260, 439, 1512, 927),
                    (263, 803, 1250, 927), (1, 952, 1533, 998)):
            rounded(image, box, "#fbfcff", "#f3f6fc", 15, "#d8e4f6")
        return image

    def paint(self):
        self.pending = None
        if not self.canvas.winfo_manager() or self.canvas.winfo_width() < 20:
            return
        image = self.render_image()
        shot = image.resize((self.canvas.winfo_width(), self.canvas.winfo_height()), Image.Resampling.LANCZOS)
        self.photo = ImageTk.PhotoImage(shot)
        if not hasattr(self, "backdrop"):
            self.backdrop = self.canvas.create_image(0, 0, image=self.photo, anchor="nw")
            self.canvas.tag_lower(self.backdrop)
        else:
            self.canvas.itemconfigure(self.backdrop, image=self.photo)
        self.position_search()
        self.frame_image = shot

    def render_image(self):
        app = self.app
        image = self.base.copy()
        draw = ImageDraw.Draw(image)
        self.hits.clear()
        self.button(image, (1202, 28, 1306, 73), "Хайх", app.navigate_search, True, icon="search")
        self.button(image, (1391, 31, 1439, 72), "", app.add_magnet, icon="plus")
        self.button(image, (1463, 31, 1511, 72), "", lambda: app.show_page("Тохиргоо"), icon="settings")
        label(draw, (1063, 49), app.format_filter.get(), 15, limit=98)
        label(draw, (1167, 48), "⌄", 18, True)
        self.hit((1045, 29, 1188, 71), self.search_formats)
        for index, (symbol, name) in enumerate((
            ("download", "Таталтууд"), ("search", "Хайлт"), ("globe", "Эх сурвалж"),
            ("chart", "Статистик"), ("settings", "Тохиргоо"), ("help", "Тусламж"),
        )):
            y = 258 + 49 * index
            box = (20, y, 220, y + 45)
            if index == 0:
                rounded(image, box, "#3bc5ff", "#0069ef", 15, "#56b8ff")
            self.hit(box, lambda page=name: app.show_page(page))
            color = "#ffffff" if index == 0 else "#344c73"
            glyph(image, (49, y + 22), symbol, 25, color)
            label(draw, (81, y + 23), name, 16, index == 0, color)
        self.button(image, (20, 750, 220, 821), "Тохиргоо", lambda: app.show_page("Тохиргоо"), icon="settings")
        label(draw, (30, 905), "RAINY STUDIO  v4.3", 13, color="#284572")
        label(draw, (30, 927), app.source_count.get(), 13, color=MUTED)
        self.draw_metrics(image)
        self.draw_graph(image)
        self.draw_transfers(image)
        label(draw, (33, 975), "●", 15, color=GREEN, anchor="mm")
        label(draw, (53, 975), app.download_count.get(), 14)
        label(draw, (1510, 975), app.transfer_stats.get(), 15, True, "#0757c4", "rm")
        return image

    def search_formats(self):
        values = ("Бүх төрөл", "Суулгац", "Portable", "Repack", "ISO", "Эх код")
        menu = tk.Menu(self.canvas, tearoff=False)
        def choose(value):
            self.app.format_filter.set(value)
            self.schedule()
        for value in values:
            menu.add_command(label=value, command=lambda current=value: choose(current))
        menu.tk_popup(self.canvas.winfo_pointerx(), self.canvas.winfo_pointery())

    def draw_metrics(self, image):
        styles = (
            ("download", "Таталт", "#009dff", "#d1efff"),
            ("upload", "Илгээх", "#00ae76", "#d5f7e9"),
            ("stack", "Нийт таталт", "#5f31f6", "#ece3ff"),
            ("check", "Дууссан", "#7d90b4", "#e5edf8"),
        )
        draw = ImageDraw.Draw(image)
        samples = list(self.app.samples)[-40:]
        for index, (symbol, title, color, pale) in enumerate(styles):
            x = 263 + index * 314
            rounded(image, (x, 89, x + 301, 184), "#fcfdff", "#edf3fc", 17, "#d7e3f6")
            draw.ellipse((x + 16, 104, x + 76, 164), fill=pale, outline="#d6e7fd")
            draw.ellipse((x + 24, 112, x + 68, 156), fill=color)
            glyph(image, (x + 46, 135), symbol, 29, "#ffffff")
            label(draw, (x + 100, 126), self.app.metrics[index].get(), 25, True)
            label(draw, (x + 100, 153), title, 15, color=MUTED)
            if index < 2:
                values = [row[index + 1] for row in samples]
                line_chart(image, (x + 196, 144, x + 291, 176), values,
                           max(1, max(values, default=0) * 1.15), color, pale)

    def draw_graph(self, image):
        draw = ImageDraw.Draw(image)
        glyph(image, (287, 222), "chart", 20, "#19407b")
        label(draw, (306, 222), "Хурдны график", 18, True)
        label(draw, (1008, 224), "● Таталт", 14, color=BLUE)
        label(draw, (1096, 224), "● Илгээх", 14, color="#008e5d")
        choices = ("1 цаг", "15 мин", "5 мин", "1 мин")
        for index, span_text in enumerate(choices):
            x = 1201 + index * 75
            self.button(image, (x, 207, x + 70, 241), span_text,
                        lambda value=span_text: self.choose_span(value),
                        self.app.graph_span.get() == span_text, 13)
        span = {"1 цаг": 3600, "15 мин": 900, "5 мин": 300, "1 мин": 60}[self.app.graph_span.get()]
        samples = [p for p in self.app.samples if monotonic() - p[0] <= span]
        jump = max(1, len(samples) // 300)
        samples = samples[::jump]
        down, up = [p[1] for p in samples], [p[2] for p in samples]
        peak = max(1024, max(down + up, default=0) * 1.13)
        for fraction in (0, .5, 1):
            label(draw, (338, round(356 - 104 * fraction)), format_bytes(peak * fraction) + "/с",
                  13, color=MUTED, anchor="rm")
        box = (350, 248, 1502, 356)
        line_chart(image, box, down, peak, BLUE, "#bddefe", True)
        line_chart(image, box, up, peak, "#00b954", "#d1f3e5")

    def choose_span(self, value):
        self.app.graph_span.set(value)
        self.schedule()

    def draw_transfers(self, image):
        app = self.app
        draw = ImageDraw.Draw(image)
        x = 264
        for name, glyph, width in (("Бүгд", "↓", 112), ("Идэвхтэй", "▶", 153), ("Дууссан", "✓", 154),
                                   ("Зогссон", "Ⅱ", 151), ("Алдаа", "×", 124)):
            self.button(image, (x, 389, x + width, 428), f"{glyph}  {name} ({self.counts.get(name, 0)})",
                        lambda value=name: self.filter(value), app.transfer_filter == name, 14)
            x += width + 9
        actions = (("play", lambda: self.set_paused(False)), ("pause", lambda: self.set_paused(True)),
                   ("plus", app.add_magnet), ("trash", app.remove_download), ("more", self.file_menu))
        for i, (glyph, action) in enumerate(actions):
            x = 1248 + i * 55
            self.button(image, (x, 389, x + 45, 428), "", action, icon=glyph)
        rounded(image, (264, 440, 1249, 480), "#f8fafd", "#eef3fa", 13, "#e0e9f7")
        for (x, title) in ((328, "Нэр"), (579, "Хэмжээ"), (648, "Явц"), (781, "Таталт"),
                           (858, "Илгээх"), (932, "Үлдсэн"), (1009, "Төлөв"), (1164, "Үйлдэл")):
            label(draw, (x, 461), title, 14)
        colors = ("#1d8eff", "#7042e0", "#ff9a27", "#f44369", "#149c8f")
        for i, row in enumerate(self.rows[self.offset:self.offset + 8]):
            y = 482 + i * 38
            chosen = row["key"] == self.selected
            draw.rectangle((265, y, 1248, y + 37), fill="#e0edff" if chosen else "#ffffff" if i % 2 == 0 else "#f1f5fc")
            draw.rounded_rectangle((282, y + 10, 300, y + 28), 4, fill=BLUE if chosen else "white",
                                   outline="#8ea8c9" if not chosen else BLUE, width=2)
            if chosen:
                label(draw, (291, y + 19), "✓", 13, True, "white", "mm")
            draw.rounded_rectangle((327, y + 6, 354, y + 32), 5, fill=colors[(self.offset + i) % len(colors)])
            suffix = Path(row["title"]).suffix.lstrip(".").upper()[:3] or "BT"
            label(draw, (340, y + 19), suffix, 9, True, "white", "mm")
            for x, value, width in ((369, row["title"], 201), (579, row["size"], 65),
                                    (781, row["down"], 74), (858, row["up"], 70), (932, row["eta"], 72)):
                label(draw, (x, y + 19), value, 14 if x == 369 else 13, limit=width)
            self.progress(draw, 648, y + 14, 78, row["progress"])
            label(draw, (733, y + 19), f"{row['progress']:.0%}", 13)
            complete = row["group"] == "Дууссан"
            palette = {"Дууссан": ("#deedff", BLUE), "Алдаа": ("#ffe3e9", "#b32e51"),
                       "Зогссон": ("#e5eaf3", MUTED), "Идэвхтэй": ("#cdf8e0", "#087248")}
            fill, color = palette[row["group"]]
            draw.rounded_rectangle((1008, y + 7, 1147, y + 31), 12, fill=fill)
            label(draw, (1016, y + 19), ("✓ " if complete else "● ") + row["state"], 12, color=color, limit=127)
            self.hit((265, y, 1248, y + 37), lambda key=row["key"]: self.select(key))
            self.button(image, (1165, y + 4, 1195, y + 33), "",
                        lambda key=row["key"]: self.select(key, app.toggle), icon="play" if row["paused"] else "pause")
            self.button(image, (1201, y + 4, 1231, y + 33), "",
                        lambda key=row["key"]: self.select(key, self.file_menu), icon="more")
        if not self.rows:
            label(draw, (755, 590), "Таталт байхгүй", 20, True, anchor="mm")
            label(draw, (755, 623), "Нэрээр хайх эсвэл Magnet холбоос нэмнэ үү.", 15, color=MUTED, anchor="mm")
        row = next((r for r in self.rows if r["key"] == self.selected), None)
        self.draw_details(image, row)

    def progress(self, draw, x, y, width, value):
        draw.rounded_rectangle((x, y, x + width, y + 10), 5, fill="#e0e8f4")
        end = round(width * max(0, min(value, 1)))
        if end > 0:
            draw.rounded_rectangle((x, y, x + end, y + 10), 5, fill=BLUE)

    def draw_details(self, image, row):
        draw = ImageDraw.Draw(image)
        label(draw, (1274, 461), "Дэлгэрэнгүй", 17, True)
        rounded(image, (1273, 485, 1500, 599), "#122f63", "#1966ca", 10, "#477ecf")
        draw.polygon([(1275, 587), (1358, 544), (1436, 553), (1499, 504), (1499, 598), (1275, 598)],
                     fill="#236fdb")
        draw.polygon([(1275, 595), (1372, 562), (1440, 574), (1499, 542), (1499, 598), (1275, 598)],
                     fill="#439bf9")
        if self.banner is not None:
            mask = Image.new("L", self.banner.size)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, 226, 111), 8, fill=255)
            image.paste(self.banner, (1273, 486), mask)
        else:
            mark = self.logo.resize((63, 63), Image.Resampling.LANCZOS)
            image.paste(mark, (1356, 509), mark)
        if row:
            label(draw, (1273, 620), row["title"], 15, True, limit=225)
            label(draw, (1273, 641), row["size"], 14, color=MUTED)
            self.progress(draw, 1273, 656, 179, row["progress"])
            label(draw, (1500, 661), f"{row['progress']:.0%}", 14, True, anchor="rm")
            for i, (symbol, heading, value, color) in enumerate((
                ("download", "Таталт хурд", row["down"], BLUE),
                ("upload", "Илгээх хурд", row["up"], GREEN),
                ("clock", "Үлдсэн хугацаа", row["eta"], "#404f73"),
            )):
                y = 690 + i * 44
                glyph(image, (1287, y + 7), symbol, 25, color)
                label(draw, (1317, y), heading, 13, color=MUTED)
                label(draw, (1317, y + 18), value, 14, True)
            label(draw, (1273, 834), f"Түгээгч {row['seeds']}  ·  Холболт {row['peers']}", 13, color=MUTED)
            self.button(image, (1272, 865, 1500, 902), "Хавтас нээх", self.app.open_folder)
        else:
            label(draw, (1274, 626), "Таталт сонгоно уу", 15, True)

        label(draw, (276, 827), "⊕  Эх сурвалжийн жагсаалт", 16, True)
        self.button(image, (1105, 811, 1234, 842), "+ Эх сурвалж", self.app.configure_sources, size=13)
        trackers = self.app.tracker_text.get().splitlines()[:3]
        for index, tracker in enumerate(trackers):
            y = 853 + index * 20
            label(draw, (282, y), "•", 15, True, "#0087e9", "mm")
            label(draw, (297, y), tracker, 13, color=MUTED, limit=845)

    def set_paused(self, paused):
        row = next((item for item in self.rows if item["key"] == self.selected), None)
        if row and row["paused"] != paused:
            self.app.toggle()

    def file_menu(self):
        menu = tk.Menu(self.canvas, tearoff=False)
        for title, action in (("Magnet нэмэх", self.app.add_magnet), (".torrent нээх", self.app.add_file),
                              ("Хавтас нээх", self.app.open_folder)):
            menu.add_command(label=title, command=action)
        menu.tk_popup(self.canvas.winfo_pointerx(), self.canvas.winfo_pointery())
