"""Road topology annotation desktop app. Requires Python 3.10+ and Pillow."""

from __future__ import annotations

import json
import math
import os
import sys
import tkinter as tk
from copy import deepcopy
from pathlib import Path
from tkinter import filedialog, messagebox

from PIL import Image, ImageDraw, ImageTk, UnidentifiedImageError


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
COLORS = {"蓝": "#248BFF", "红": "#F04452", "黄": "#FFD23F"}
WIDTHS = {"细": 3, "中": 6, "粗": 10}
TOOLS = {"画笔": "freehand", "直线": "line", "曲线": "curve", "折线": "polyline", "橡皮": "eraser"}
BG = "#171B23"
PANEL = "#202632"
CARD = "#2A3240"
TEXT = "#F1F4FA"
MUTED = "#9FAABC"
ACCENT = "#418EF7"


def sample_shape(shape: dict, step: float = 3.0) -> list[tuple[float, float]]:
    """Return points along a shape, in original image coordinates."""
    pts = [tuple(p) for p in shape["points"]]
    if shape["kind"] != "curve" or len(pts) != 3:
        return pts
    start, end, control = pts
    length = math.dist(start, control) + math.dist(control, end)
    n = max(16, min(512, math.ceil(length / step)))
    return [
        (
            (1 - t) ** 2 * start[0] + 2 * (1 - t) * t * control[0] + t * t * end[0],
            (1 - t) ** 2 * start[1] + 2 * (1 - t) * t * control[1] + t * t * end[1],
        )
        for t in (i / n for i in range(n + 1))
    ]


def annotation_paths(output_dir: Path, relative_path: Path) -> tuple[Path, Path, Path]:
    stem = relative_path.with_suffix("")
    return (
        output_dir / "vectors" / stem.with_suffix(".json"),
        output_dir / "overlays" / stem.with_suffix(".png"),
        output_dir / "previews" / stem.with_suffix(".png"),
    )


def write_annotation(
    source_path: Path,
    relative_path: Path,
    output_dir: Path,
    shapes: list[dict],
    image: Image.Image | None = None,
) -> None:
    """Persist editable vectors plus transparent and composited PNGs."""
    if image is None:
        with Image.open(source_path) as opened:
            image = opened.convert("RGBA")
    else:
        image = image.convert("RGBA")
    vector_path, overlay_path, preview_path = annotation_paths(output_dir, relative_path)
    for path in (vector_path, overlay_path, preview_path):
        path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "format": "road-annotator-v1",
        "source": relative_path.as_posix(),
        "image_size": list(image.size),
        "shapes": shapes,
    }
    temporary_path = vector_path.with_suffix(".json.tmp")
    temporary_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary_path.replace(vector_path)

    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for shape in shapes:
        pts = sample_shape(shape)
        if not pts:
            continue
        width = int(shape["width"])
        color = shape["color"]
        if len(pts) > 1:
            draw.line(pts, fill=color, width=width, joint="curve")
        radius = width / 2
        for x, y in (pts[0], pts[-1]):
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)
    overlay.save(overlay_path)
    Image.alpha_composite(image, overlay).convert("RGB").save(preview_path)


def read_annotation(output_dir: Path, relative_path: Path) -> list[dict]:
    vector_path = annotation_paths(output_dir, relative_path)[0]
    if not vector_path.exists():
        return []
    data = json.loads(vector_path.read_text(encoding="utf-8"))
    if data.get("format") != "road-annotator-v1" or not isinstance(data.get("shapes"), list):
        raise ValueError(f"不支持的标注文件：{vector_path}")
    return data["shapes"]


def distance_to_segment(point, a, b) -> float:
    px, py = point
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.dist(point, a)
    t = max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.dist(point, (ax + t * dx, ay + t * dy))


class RoadAnnotator:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("路网拓扑标注工具")
        root.geometry("1440x860")
        root.minsize(1050, 620)
        root.configure(bg=BG)

        self.folder: Path | None = None
        self.output_dir: Path | None = None
        self.files: list[Path] = []
        self.index = -1
        self.image: Image.Image | None = None
        self.photo: ImageTk.PhotoImage | None = None
        self.photo_key = None
        self.shapes: list[dict] = []
        self.undo_stack: list[list[dict]] = []
        self.redo_stack: list[list[dict]] = []
        self.dirty = False
        self.tool = "freehand"
        self.color_name = "蓝"
        self.width_name = "中"
        self.snap_enabled = tk.BooleanVar(value=True)
        self.show_overlay = tk.BooleanVar(value=True)
        self.zoom = 1.0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.pending: list[tuple[float, float]] = []
        self.drag_points: list[tuple[float, float]] = []
        self.dragging = False
        self.panning = False
        self.pan_last = (0, 0)
        self.mouse_image = (0.0, 0.0)
        self.redraw_queued = False
        self.space_down = False
        self.tool_buttons = {}
        self.color_buttons = {}
        self.width_buttons = {}

        self.build_ui()
        self.bind_shortcuts()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(150, self.show_welcome)

    def label(self, parent, text, size=11, color=TEXT, bold=False, **kwargs):
        return tk.Label(
            parent, text=text, bg=parent.cget("bg"), fg=color,
            font=("Microsoft YaHei UI", size, "bold" if bold else "normal"), **kwargs
        )

    def button(self, parent, text, command, bg=CARD, fg=TEXT, **kwargs):
        return tk.Button(
            parent, text=text, command=command, bg=bg, fg=fg,
            activebackground=ACCENT, activeforeground="white", relief="flat",
            cursor="hand2", bd=0, font=("Microsoft YaHei UI", 10),
            padx=12, pady=8, **kwargs
        )

    def build_ui(self):
        header = tk.Frame(self.root, bg=PANEL, height=68)
        header.pack(fill="x")
        header.pack_propagate(False)
        self.label(header, "路网拓扑标注", 17, bold=True).pack(side="left", padx=(24, 10))
        self.label(header, "Road Network Annotator", 9, MUTED).pack(side="left", pady=(5, 0))
        self.button(header, "打开图片文件夹", self.open_folder, bg=ACCENT).pack(side="right", padx=20, pady=12)
        self.button(header, "打开保存位置", self.open_output_folder).pack(side="right", padx=(0, 8), pady=12)
        self.button(header, "保存当前", self.save_current).pack(side="right", pady=12)

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)

        left = tk.Frame(body, bg=PANEL, width=250)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        self.label(left, "图片列表", 12, bold=True).pack(anchor="w", padx=18, pady=(22, 3))
        self.folder_label = self.label(left, "尚未打开文件夹", 9, MUTED, wraplength=212, justify="left")
        self.folder_label.pack(anchor="w", padx=18, pady=(0, 14))
        list_frame = tk.Frame(left, bg=PANEL)
        list_frame.pack(fill="both", expand=True, padx=(12, 6))
        self.file_list = tk.Listbox(
            list_frame, bg=PANEL, fg=TEXT, selectbackground=ACCENT,
            selectforeground="white", activestyle="none", borderwidth=0,
            highlightthickness=0, font=("Microsoft YaHei UI", 9),
            exportselection=False, selectmode="browse"
        )
        self.file_list.pack(side="left", fill="both", expand=True)
        scrollbar = tk.Scrollbar(list_frame, command=self.file_list.yview, bg=PANEL)
        scrollbar.pack(side="right", fill="y")
        self.file_list.configure(yscrollcommand=scrollbar.set)
        self.file_list.bind("<<ListboxSelect>>", self.on_list_select)
        self.count_label = self.label(left, "0 张图片", 9, MUTED)
        self.count_label.pack(anchor="w", padx=18, pady=16)

        right = tk.Frame(body, bg=PANEL, width=236)
        right.pack(side="right", fill="y")
        right.pack_propagate(False)
        self.label(right, "绘制工具", 12, bold=True).pack(anchor="w", padx=18, pady=(22, 12))
        for name, value in TOOLS.items():
            b = self.button(right, name, lambda v=value: self.set_tool(v))
            b.pack(fill="x", padx=18, pady=3)
            self.tool_buttons[value] = b
        self.label(right, "画笔颜色", 11, bold=True).pack(anchor="w", padx=18, pady=(24, 10))
        color_row = tk.Frame(right, bg=PANEL)
        color_row.pack(fill="x", padx=18)
        for name, hex_color in COLORS.items():
            b = self.button(color_row, name, lambda n=name: self.set_color(n), bg=hex_color, fg="#111827")
            b.pack(side="left", expand=True, fill="x", padx=2)
            self.color_buttons[name] = b
        self.label(right, "线条宽度", 11, bold=True).pack(anchor="w", padx=18, pady=(24, 10))
        width_row = tk.Frame(right, bg=PANEL)
        width_row.pack(fill="x", padx=18)
        for name in WIDTHS:
            b = self.button(width_row, name, lambda n=name: self.set_width(n))
            b.pack(side="left", expand=True, fill="x", padx=2)
            self.width_buttons[name] = b
        self.checkbox(right, "端点吸附", self.snap_enabled).pack(anchor="w", padx=18, pady=(22, 2))
        self.checkbox(right, "显示标注", self.show_overlay, self.request_redraw).pack(anchor="w", padx=18, pady=2)
        self.label(
            right,
            "直线：拖动绘制\n曲线：依次点击起点、终点、弯曲控制点\n折线：逐点点击，双击或回车完成\n橡皮：点击线条删除\n滚轮缩放 · 中键拖动画布",
            9, MUTED, justify="left", wraplength=194
        ).pack(anchor="w", padx=18, pady=(24, 0))

        center = tk.Frame(body, bg=BG)
        center.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Canvas(center, bg=BG, bd=0, highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self.request_redraw())
        self.canvas.bind("<ButtonPress-1>", self.on_left_down)
        self.canvas.bind("<B1-Motion>", self.on_left_move)
        self.canvas.bind("<ButtonRelease-1>", self.on_left_up)
        self.canvas.bind("<Double-Button-1>", self.on_double_click)
        self.canvas.bind("<Motion>", self.on_motion)
        self.canvas.bind("<ButtonPress-2>", self.start_pan)
        self.canvas.bind("<B2-Motion>", self.move_pan)
        self.canvas.bind("<ButtonRelease-2>", self.end_pan)
        self.canvas.bind("<MouseWheel>", self.on_wheel)

        footer = tk.Frame(self.root, bg=PANEL, height=60)
        footer.pack(fill="x")
        footer.pack_propagate(False)
        self.button(footer, "← 上一张", self.previous_image).pack(side="left", padx=(18, 6), pady=9)
        self.button(footer, "下一张 →", self.next_image, bg=ACCENT).pack(side="left", pady=9)
        self.button(footer, "适应窗口", self.fit_image).pack(side="right", padx=(6, 18), pady=9)
        self.button(footer, "重做", self.redo).pack(side="right", padx=4, pady=9)
        self.button(footer, "撤销", self.undo).pack(side="right", padx=4, pady=9)
        self.status = self.label(footer, "请选择图片文件夹", 9, MUTED)
        self.status.pack(side="left", padx=18)
        self.refresh_controls()

    def checkbox(self, parent, text, variable, command=None):
        return tk.Checkbutton(
            parent, text=text, variable=variable, command=command, bg=PANEL, fg=TEXT,
            selectcolor=CARD, activebackground=PANEL, activeforeground=TEXT,
            font=("Microsoft YaHei UI", 10), bd=0, highlightthickness=0
        )

    def bind_shortcuts(self):
        self.root.bind("<Control-o>", lambda e: self.open_folder())
        self.root.bind("<Control-s>", lambda e: self.save_current())
        self.root.bind("<Control-z>", lambda e: self.undo())
        self.root.bind("<Control-y>", lambda e: self.redo())
        self.root.bind("<Return>", lambda e: self.finish_polyline())
        self.root.bind("<Escape>", lambda e: self.cancel_pending())
        self.root.bind("<KeyPress-space>", self.on_space_down)
        self.root.bind("<KeyRelease-space>", self.on_space_up)
        for key, tool in (("1", "freehand"), ("2", "line"), ("3", "curve"), ("4", "polyline"), ("5", "eraser")):
            self.root.bind(key, lambda e, t=tool: self.set_tool(t))

    def show_welcome(self):
        if not self.image:
            self.request_redraw()

    def set_tool(self, tool):
        if self.tool == "polyline" and self.pending:
            self.finish_polyline()
        else:
            self.cancel_pending()
        self.tool = tool
        self.refresh_controls()

    def set_color(self, name):
        self.color_name = name
        self.refresh_controls()

    def set_width(self, name):
        self.width_name = name
        self.refresh_controls()

    def refresh_controls(self):
        for value, button in self.tool_buttons.items():
            button.configure(bg=ACCENT if value == self.tool else CARD)
        for name, button in self.color_buttons.items():
            button.configure(relief="solid" if name == self.color_name else "flat", bd=2 if name == self.color_name else 0)
        for name, button in self.width_buttons.items():
            button.configure(bg=ACCENT if name == self.width_name else CARD)
        if self.image and self.index >= 0:
            self.status.configure(text=f"{self.index + 1} / {len(self.files)}  ·  {len(self.shapes)} 条线  ·  {round(self.zoom * 100)}%")

    def open_folder(self, path: str | Path | None = None):
        if path is None:
            path = filedialog.askdirectory(title="选择包含图片的文件夹")
        if not path:
            return
        folder = Path(path).resolve()
        files = sorted(
            (p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS),
            key=lambda p: str(p.relative_to(folder)).lower()
        )
        if not files:
            messagebox.showinfo("没有图片", "所选文件夹及其子文件夹中没有支持的图片。")
            return
        if self.image and not self.persist_current():
            return
        self.folder = folder
        self.output_dir = folder.parent / f"{folder.name}_标注结果"
        self.files = files
        self.index = -1
        self.image = None
        self.file_list.delete(0, "end")
        for p in files:
            rel = p.relative_to(folder)
            done = annotation_paths(self.output_dir, rel)[0].exists()
            self.file_list.insert("end", ("✓ " if done else "   ") + rel.as_posix())
        self.folder_label.configure(text=str(folder))
        self.count_label.configure(text=f"{len(files)} 张图片  ·  输出到 {self.output_dir.name}")
        self.load_image(0)

    def load_image(self, index: int):
        if not (0 <= index < len(self.files)) or self.folder is None or self.output_dir is None:
            return
        path = self.files[index]
        try:
            with Image.open(path) as opened:
                image = opened.convert("RGB")
            shapes = read_annotation(self.output_dir, path.relative_to(self.folder))
        except (OSError, ValueError, UnidentifiedImageError, json.JSONDecodeError) as exc:
            messagebox.showerror("无法打开图片或标注", f"{path}\n\n{exc}")
            return
        self.index = index
        self.image = image
        self.shapes = shapes
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.dirty = False
        self.pending.clear()
        self.drag_points.clear()
        self.photo_key = None
        self.fit_image()
        self.file_list.selection_clear(0, "end")
        self.file_list.selection_set(index)
        self.file_list.see(index)
        self.root.title(f"路网拓扑标注工具 — {path.name}")
        self.refresh_controls()

    def on_list_select(self, _event):
        selected = self.file_list.curselection()
        if not selected or selected[0] == self.index:
            return
        target = selected[0]
        if self.image and not self.persist_current():
            self.file_list.selection_clear(0, "end")
            self.file_list.selection_set(self.index)
            return
        self.load_image(target)

    def previous_image(self):
        if self.index > 0 and self.persist_current():
            self.load_image(self.index - 1)

    def next_image(self):
        if self.index < 0:
            return
        if not self.persist_current():
            return
        if self.index + 1 < len(self.files):
            self.load_image(self.index + 1)
        else:
            messagebox.showinfo("全部完成", "已到最后一张图片，当前标注已保存。")

    def persist_current(self) -> bool:
        if self.image is None or self.folder is None or self.output_dir is None:
            return True
        if self.tool == "polyline" and self.pending:
            self.finish_polyline()
        else:
            self.cancel_pending()
        path = self.files[self.index]
        rel = path.relative_to(self.folder)
        try:
            write_annotation(path, rel, self.output_dir, self.shapes, self.image)
        except OSError as exc:
            messagebox.showerror("保存失败", f"无法保存 {path.name}：\n{exc}")
            return False
        self.dirty = False
        self.file_list.delete(self.index)
        self.file_list.insert(self.index, "✓ " + rel.as_posix())
        self.file_list.selection_set(self.index)
        return True

    def save_current(self):
        if self.persist_current() and self.image:
            self.status.configure(text=f"已保存 · {self.files[self.index].name}")

    def open_output_folder(self):
        if self.output_dir is None:
            messagebox.showinfo("保存位置", "请先打开图片文件夹。")
            return
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(self.output_dir)
        else:
            messagebox.showinfo("保存位置", str(self.output_dir))

    def on_close(self):
        if self.persist_current():
            self.root.destroy()

    def fit_image(self):
        if not self.image:
            return
        self.root.update_idletasks()
        cw = max(self.canvas.winfo_width(), 300)
        ch = max(self.canvas.winfo_height(), 300)
        iw, ih = self.image.size
        self.zoom = min((cw - 48) / iw, (ch - 48) / ih, 3.0)
        self.offset_x = (cw - iw * self.zoom) / 2
        self.offset_y = (ch - ih * self.zoom) / 2
        self.photo_key = None
        self.request_redraw()
        self.refresh_controls()

    def image_to_canvas(self, point):
        return (self.offset_x + point[0] * self.zoom, self.offset_y + point[1] * self.zoom)

    def canvas_to_image(self, x, y, clamp=True):
        px = (x - self.offset_x) / self.zoom
        py = (y - self.offset_y) / self.zoom
        if clamp and self.image:
            px = max(0.0, min(self.image.width - 1.0, px))
            py = max(0.0, min(self.image.height - 1.0, py))
        return (round(px, 2), round(py, 2))

    def in_image(self, x, y):
        if not self.image:
            return False
        px, py = self.canvas_to_image(x, y, False)
        return 0 <= px < self.image.width and 0 <= py < self.image.height

    def snap(self, point):
        if not self.snap_enabled.get():
            return point
        candidates = []
        for shape in self.shapes:
            points = shape["points"]
            if points:
                candidates.extend((points[0], points[-1] if shape["kind"] != "curve" else points[1]))
                if shape["kind"] == "polyline":
                    candidates.extend(points[1:-1])
        candidates.extend(self.pending)
        radius = 12 / self.zoom
        near = [(math.dist(point, p), p) for p in candidates if math.dist(point, p) <= radius]
        return tuple(min(near)[1]) if near else point

    def request_redraw(self):
        if not self.redraw_queued:
            self.redraw_queued = True
            self.root.after_idle(self.render)

    def render(self):
        self.redraw_queued = False
        self.canvas.delete("all")
        if self.image is None:
            cx, cy = self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2
            self.canvas.create_text(cx, cy - 18, text="打开图片文件夹开始标注", fill=TEXT, font=("Microsoft YaHei UI", 17, "bold"))
            self.canvas.create_text(cx, cy + 20, text="支持 PNG、JPG、BMP、TIFF、WebP；自动读取子文件夹", fill=MUTED, font=("Microsoft YaHei UI", 10))
            return
        width = max(1, round(self.image.width * self.zoom))
        height = max(1, round(self.image.height * self.zoom))
        key = (self.index, width, height)
        if key != self.photo_key:
            scaled = self.image.resize((width, height), Image.Resampling.BILINEAR)
            self.photo = ImageTk.PhotoImage(scaled)
            self.photo_key = key
        self.canvas.create_rectangle(self.offset_x - 2, self.offset_y - 2,
                                     self.offset_x + width + 2, self.offset_y + height + 2,
                                     fill="#0E1118", outline="#3A4557", width=2)
        self.canvas.create_image(self.offset_x, self.offset_y, image=self.photo, anchor="nw")
        if self.show_overlay.get():
            for shape in self.shapes:
                self.draw_shape(shape)
        if self.drag_points:
            self.draw_shape(self.make_shape(self.tool, self.drag_points), preview=True)
        if self.pending:
            preview_points = list(self.pending)
            if self.tool == "polyline":
                preview_points.append(self.mouse_image)
                self.draw_shape(self.make_shape("polyline", preview_points), preview=True)
            elif self.tool == "curve":
                if len(preview_points) == 1:
                    preview_points.append(self.mouse_image)
                    self.draw_shape(self.make_shape("line", preview_points), preview=True)
                elif len(preview_points) == 2:
                    preview_points.append(self.mouse_image)
                    self.draw_shape(self.make_shape("curve", preview_points), preview=True)
            for p in self.pending:
                x, y = self.image_to_canvas(p)
                self.canvas.create_oval(x - 4, y - 4, x + 4, y + 4, fill="white", outline=COLORS[self.color_name], width=2)

    def draw_shape(self, shape, preview=False):
        pts = sample_shape(shape, step=max(1, 3 / self.zoom))
        if not pts:
            return
        coords = [v for p in pts for v in self.image_to_canvas(p)]
        width = max(1, shape["width"] * self.zoom)
        if len(pts) >= 2:
            self.canvas.create_line(*coords, fill=shape["color"], width=width,
                                    capstyle="round", joinstyle="round",
                                    dash=(7, 4) if preview else None)
        elif preview:
            x, y = coords
            self.canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=shape["color"], outline="")

    def make_shape(self, kind, points):
        return {"kind": kind, "points": [[round(x, 2), round(y, 2)] for x, y in points],
                "color": COLORS[self.color_name], "width": WIDTHS[self.width_name]}

    def push_undo(self):
        self.undo_stack.append(deepcopy(self.shapes))
        if len(self.undo_stack) > 100:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def add_shape(self, kind, points):
        if len(points) < 2:
            return
        self.push_undo()
        self.shapes.append(self.make_shape(kind, points))
        self.dirty = True
        self.request_redraw()
        self.refresh_controls()

    def undo(self):
        self.cancel_pending()
        if self.undo_stack:
            self.redo_stack.append(deepcopy(self.shapes))
            self.shapes = self.undo_stack.pop()
            self.dirty = True
            self.request_redraw()
            self.refresh_controls()

    def redo(self):
        self.cancel_pending()
        if self.redo_stack:
            self.undo_stack.append(deepcopy(self.shapes))
            self.shapes = self.redo_stack.pop()
            self.dirty = True
            self.request_redraw()
            self.refresh_controls()

    def cancel_pending(self):
        self.pending.clear()
        self.drag_points.clear()
        self.dragging = False
        self.request_redraw()

    def finish_polyline(self):
        if self.tool == "polyline" and len(self.pending) >= 2:
            points = list(self.pending)
            self.pending.clear()
            self.add_shape("polyline", points)
        else:
            self.cancel_pending()

    def on_left_down(self, event):
        if self.space_down:
            self.start_pan(event)
            return
        if not self.in_image(event.x, event.y):
            return
        point = self.snap(self.canvas_to_image(event.x, event.y))
        self.mouse_image = point
        if self.tool == "eraser":
            self.erase_at(point)
        elif self.tool in ("freehand", "line"):
            self.dragging = True
            self.drag_points = [point]
        elif self.tool == "curve":
            self.pending.append(point)
            if len(self.pending) == 3:
                self.add_shape("curve", self.pending)
                self.pending.clear()
            self.request_redraw()
        elif self.tool == "polyline":
            if not self.pending or math.dist(point, self.pending[-1]) > 1 / self.zoom:
                self.pending.append(point)
            self.request_redraw()

    def on_left_move(self, event):
        if self.space_down and self.panning:
            self.move_pan(event)
            return
        if not self.dragging or not self.image:
            return
        point = self.canvas_to_image(event.x, event.y)
        if self.tool == "line":
            self.drag_points = [self.drag_points[0], self.snap(point)]
        elif not self.drag_points or math.dist(point, self.drag_points[-1]) >= 1.5 / self.zoom:
            self.drag_points.append(point)
        self.request_redraw()

    def on_left_up(self, event):
        if self.panning:
            self.end_pan(event)
            return
        if not self.dragging or not self.image:
            return
        point = self.snap(self.canvas_to_image(event.x, event.y))
        if self.tool == "line":
            pts = [self.drag_points[0], point]
        else:
            pts = self.drag_points + ([point] if not self.drag_points or point != self.drag_points[-1] else [])
        self.drag_points = []
        self.dragging = False
        if len(pts) >= 2 and math.dist(pts[0], pts[-1]) >= 1:
            self.add_shape(self.tool, pts)
        self.request_redraw()

    def on_double_click(self, event):
        if self.tool == "polyline":
            self.finish_polyline()
            return "break"

    def on_motion(self, event):
        if self.image:
            self.mouse_image = self.canvas_to_image(event.x, event.y)
            if self.pending:
                self.request_redraw()

    def erase_at(self, point):
        radius = 10 / self.zoom
        for index in range(len(self.shapes) - 1, -1, -1):
            shape = self.shapes[index]
            pts = sample_shape(shape)
            hit = any(distance_to_segment(point, a, b) <= radius + shape["width"] / 2
                      for a, b in zip(pts, pts[1:]))
            if hit:
                self.push_undo()
                del self.shapes[index]
                self.dirty = True
                self.request_redraw()
                self.refresh_controls()
                return

    def start_pan(self, event):
        self.panning = True
        self.pan_last = (event.x, event.y)
        self.canvas.configure(cursor="fleur")

    def move_pan(self, event):
        if not self.panning:
            return
        self.offset_x += event.x - self.pan_last[0]
        self.offset_y += event.y - self.pan_last[1]
        self.pan_last = (event.x, event.y)
        self.request_redraw()

    def end_pan(self, _event):
        self.panning = False
        self.canvas.configure(cursor="crosshair")

    def on_space_down(self, _event):
        self.space_down = True

    def on_space_up(self, _event):
        self.space_down = False
        self.panning = False
        self.canvas.configure(cursor="crosshair")

    def on_wheel(self, event):
        if not self.image:
            return
        factor = 1.15 if event.delta > 0 else 1 / 1.15
        new_zoom = max(0.1, min(4.0, self.zoom * factor))
        image_point = self.canvas_to_image(event.x, event.y, False)
        self.zoom = new_zoom
        self.offset_x = event.x - image_point[0] * self.zoom
        self.offset_y = event.y - image_point[1] * self.zoom
        self.photo_key = None
        self.request_redraw()
        self.refresh_controls()


def main():
    root = tk.Tk()
    app = RoadAnnotator(root)
    if len(sys.argv) > 1:
        root.after(200, lambda: app.open_folder(sys.argv[1]))
    root.mainloop()


if __name__ == "__main__":
    main()

