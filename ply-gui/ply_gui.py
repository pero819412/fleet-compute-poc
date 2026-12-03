"""PLY 色付け変換ツールの CustomTkinter 画面（v2.1、起動時の更新チェック付き）。"""

import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, font

import customtkinter as ctk

import convert_core
import update_check


TITLE = "PLY色付け変換ツール"
VERSION = "v2.1"
LOCAL_VERSION = "2.1.0"
# 起動時に1回だけ取りに行く版情報ファイルの置き場所。
# 案内先 URL はこのファイルの中身で切り替えるため、exe の作り直しは不要。
VERSION_INFO_URL = (
    "https://raw.githubusercontent.com/pero819412/fleet-compute-poc/main/ply-gui/version.json"
)
WAIT_MESSAGE = "変換中です。そのままお待ちください"
NO_SELECTION = "まだ選ばれていません"

BACKGROUND = "#F2F3F5"
CARD = "#FFFFFF"
TEXT = "#1B1E24"
MUTED = "#68707C"
ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
ACCENT_DISABLED = "#C3CCDB"
SECONDARY = "#E9EDF3"
SECONDARY_HOVER = "#D9E1EC"
SECONDARY_DISABLED_TEXT = "#9AA3B2"
DROPZONE_FILL = "#F8FAFC"
DROPZONE_BORDER = "#B9C6DA"
SUCCESS = "#178A4C"
SUCCESS_BG = "#EAF7EE"
WARNING = "#A15C05"
WARNING_BG = "#FFF3DC"

# 変換の工程が切り替わっても進捗がゼロに戻らないようにする。
# 最後の 5% は出力の保存が完了するまで残す。
PROGRESS_RANGES = {
    "texture_vertices": (0, 15),
    "texture_faces": (15, 75),
    "texture_colors": (75, 95),
}


class PlyGui:
    def __init__(self, root: ctk.CTk):
        self.root = root
        self.selection = None
        self.output_folder = None
        self.open_request = None

        root.title(TITLE)
        root.configure(fg_color=BACKGROUND)
        root.minsize(700, 0)

        families = set(font.families(root))
        default_family = font.nametofont("TkDefaultFont", root=root).actual("family")
        self.family = next(
            (family for family in ("Yu Gothic UI", "Meiryo UI", "Meiryo", "Hiragino Sans", "Noto Sans CJK JP")
             if family in families),
            default_family,
        )

        page = ctk.CTkFrame(root, fg_color="transparent")
        page.pack(fill="both", expand=True, padx=28, pady=24)

        header = ctk.CTkFrame(page, fg_color="transparent")
        header.pack(fill="x", pady=(0, 18))
        icon = ctk.CTkFrame(header, width=48, height=48, corner_radius=12, fg_color=ACCENT)
        icon.pack(side="left")
        icon.pack_propagate(False)
        ctk.CTkLabel(
            icon, text="PLY", text_color="#FFFFFF",
            font=ctk.CTkFont(self.family, 15, "bold"),
        ).place(relx=0.5, rely=0.5, anchor="center")
        headings = ctk.CTkFrame(header, fg_color="transparent")
        headings.pack(side="left", padx=(14, 0))
        ctk.CTkLabel(
            headings, text=TITLE, text_color=TEXT, anchor="w",
            font=ctk.CTkFont(self.family, 25, "bold"),
        ).pack(anchor="w")
        ctk.CTkLabel(
            headings, text="テクスチャ付きの PLY を、色付き PLY に変換します",
            text_color=MUTED, anchor="w", font=ctk.CTkFont(self.family, 14),
        ).pack(anchor="w", pady=(2, 0))

        card = ctk.CTkFrame(page, fg_color=CARD, corner_radius=16)
        card.pack(fill="x")
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", padx=24, pady=22)
        ctk.CTkLabel(
            inner, text="変換したい PLY ファイルを選んでください", text_color=TEXT,
            anchor="w", font=ctk.CTkFont(self.family, 17, "bold"),
        ).pack(anchor="w", pady=(0, 12))

        choices = ctk.CTkFrame(inner, fg_color="transparent")
        choices.pack(fill="x")
        choices.columnconfigure((0, 1), weight=1, uniform="choices")
        self.file_button = self._button(choices, "ファイルを選ぶ", self._choose_file)
        self.file_button.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.folder_button = self._button(
            choices, "フォルダを選ぶ（まとめて変換）", self._choose_folder
        )
        self.folder_button.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        self.dropzone = tk.Frame(inner, bg=CARD, height=92, highlightthickness=0, bd=0)
        self.dropzone.pack(fill="x", pady=(14, 16))
        self.dropzone.pack_propagate(False)
        self.drop_canvas = tk.Canvas(
            self.dropzone, bg=CARD, highlightthickness=0, bd=0
        )
        self.drop_canvas.pack(fill="both", expand=True)
        self.selection_label = tk.Label(
            self.dropzone, text=NO_SELECTION, bg=DROPZONE_FILL, fg=MUTED,
            font=(self.family, 16, "bold"), justify="center",
        )
        self.selection_label.place(relx=0.5, rely=0.5, anchor="center")
        self.dropzone.bind("<Configure>", self._draw_dropzone)

        self.start_button = ctk.CTkButton(
            inner, text="変換をはじめる", command=self._start_conversion,
            height=64, corner_radius=14, fg_color=ACCENT_DISABLED, hover_color=ACCENT_HOVER,
            text_color="#FFFFFF", text_color_disabled="#FFFFFF",
            font=ctk.CTkFont(self.family, 20, "bold"), state="disabled",
        )
        self.start_button.pack(fill="x")

        self.feedback = ctk.CTkFrame(page, fg_color=CARD, corner_radius=16)
        feedback_inner = ctk.CTkFrame(self.feedback, fg_color="transparent")
        feedback_inner.pack(fill="x", padx=24, pady=18)
        self.status_label = self._label(feedback_inner, "", size=18, bold=True)
        self._pack_wrapped(self.status_label, feedback_inner)

        self.progress_bar = ctk.CTkProgressBar(
            feedback_inner, height=14, corner_radius=7,
            progress_color=ACCENT, fg_color="#E1E7F0",
        )
        self.path_label = self._label(feedback_inner, "")
        self._pack_wrapped(self.path_label, feedback_inner, pady=(6, 0))

        self.result_actions = ctk.CTkFrame(feedback_inner, fg_color="transparent")
        self.result_actions.columnconfigure((0, 1), weight=1, uniform="actions")
        self.open_button = self._button(
            self.result_actions, "保存先のフォルダを開く", self._open_output_folder,
            fg_color="#FFFFFF", hover_color="#F2F5F9",
        )
        self.open_button.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.reset_button = self._button(
            self.result_actions, "もう1つ変換する", self._reset,
            fg_color="#FFFFFF", hover_color="#F2F5F9",
        )
        self.reset_button.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        self.open_error = self._label(
            feedback_inner,
            "保存先のフォルダを開けませんでした。上に表示された保存先を確認してください。",
            fg=WARNING,
        )
        self._pack_wrapped(self.open_error, feedback_inner, pady=(10, 0))
        self._clear_feedback()

        # 新しい版があるときだけ出す控えめな通知バー（通常は隠れている）。
        self.update_url = None
        self.update_bar = ctk.CTkFrame(page, fg_color="#EAF0FE", corner_radius=12)
        update_inner = ctk.CTkFrame(self.update_bar, fg_color="transparent")
        update_inner.pack(fill="x", padx=16, pady=10)
        ctk.CTkLabel(
            update_inner, text="新しい版があります", text_color=TEXT, anchor="w",
            font=ctk.CTkFont(self.family, 14, "bold"),
        ).pack(side="left")
        self.update_button = ctk.CTkButton(
            update_inner, text="ダウンロードページを開く", command=self._open_update_page,
            height=36, corner_radius=10, fg_color=ACCENT, hover_color=ACCENT_HOVER,
            text_color="#FFFFFF", font=ctk.CTkFont(self.family, 13, "bold"),
        )
        self.update_button.pack(side="right")

        self.version_label = ctk.CTkLabel(
            page, text=VERSION, text_color=MUTED, anchor="e",
            font=ctk.CTkFont(self.family, 12),
        )
        self.version_label.pack(anchor="e", pady=(10, 0))

        # 起動時の更新チェックは裏で1回だけ行い、失敗しても何も出さない。
        self.update_result = SimpleQueue()
        self.root.after(800, self._begin_update_check)

    def _draw_dropzone(self, event):
        canvas = self.drop_canvas
        canvas.delete("all")
        width, height = event.width, event.height
        if width < 10 or height < 10:
            return
        radius = 14
        x1, y1, x2, y2 = 2, 2, width - 2, height - 2
        points = [
            x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
            x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
            x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1,
        ]
        canvas.create_polygon(
            points, smooth=True, splinesteps=24,
            fill=DROPZONE_FILL, outline=DROPZONE_BORDER, width=2, dash=(7, 5),
        )
        self.selection_label.configure(wraplength=max(1, width - 40))

    def _label(self, parent, text, *, fg=TEXT, size=14, bold=False):
        return ctk.CTkLabel(
            parent, text=text, text_color=fg, anchor="w", justify="left",
            font=ctk.CTkFont(self.family, size, "bold" if bold else "normal"),
        )

    def _pack_wrapped(self, label, parent, **options):
        label.configure(wraplength=560)
        label.pack(fill="x", **options)

        def update_wrap(event):
            target = max(1, event.width - 48)
            if label.cget("wraplength") != target:
                label.configure(wraplength=target)

        parent.bind("<Configure>", update_wrap, add="+")

    def _button(self, parent, text, command, *, fg_color=SECONDARY, hover_color=SECONDARY_HOVER):
        return ctk.CTkButton(
            parent, text=text, command=command, height=56, corner_radius=12,
            fg_color=fg_color, hover_color=hover_color, text_color=TEXT,
            text_color_disabled=SECONDARY_DISABLED_TEXT,
            font=ctk.CTkFont(self.family, 15, "bold"),
        )

    def _choose_file(self):
        path = filedialog.askopenfilename(
            parent=self.root, title="ファイルを選ぶ", filetypes=[("PLY ファイル", "*.ply")]
        )
        if path:
            self._select("file", path)

    def _choose_folder(self):
        path = filedialog.askdirectory(
            parent=self.root, title="フォルダを選ぶ（まとめて変換）", mustexist=True
        )
        if path:
            self._select("folder", path)

    def _set_start_enabled(self, enabled):
        self.start_button.configure(
            state="normal" if enabled else "disabled",
            fg_color=ACCENT if enabled else ACCENT_DISABLED,
        )

    def _select(self, mode, path):
        self.selection = (mode, path)
        self._clear_feedback()
        self.selection_label.configure(text=Path(path).name or path, fg=TEXT)
        self._set_start_enabled(True)
        self.start_button.focus_set()

    def _clear_feedback(self):
        self.output_folder = None
        self.open_request = None
        self.progress_bar.stop()
        self.progress_bar.pack_forget()
        self.path_label.pack_forget()
        self.result_actions.pack_forget()
        self.open_error.pack_forget()
        self.feedback.pack_forget()

    def _reset(self):
        self.selection = None
        self._clear_feedback()
        self.selection_label.configure(text=NO_SELECTION, fg=MUTED)
        self._set_start_enabled(False)
        self.file_button.focus_set()

    def _set_feedback(self, message, *, bg=CARD, fg=TEXT):
        self.feedback.configure(fg_color=bg)
        self.status_label.configure(text=message, text_color=fg)
        self.feedback.pack(fill="x", pady=(14, 0))

    def _start_conversion(self):
        mode, path = self.selection
        self._clear_feedback()
        for button in (self.file_button, self.folder_button):
            button.configure(state="disabled")
        self._set_start_enabled(False)
        self._set_feedback(WAIT_MESSAGE)
        self.progress_bar.pack(fill="x", pady=(10, 0))
        if mode == "folder":
            self.progress_bar.configure(mode="indeterminate")
            self.progress_bar.start()
        else:
            self.progress_bar.configure(mode="determinate")
            self.progress_bar.set(0)

        events = SimpleQueue()
        # × で画面が閉じても、保存と元ファイルの退避は途中で打ち切らない。
        worker = threading.Thread(target=self._convert, args=(mode, path, events), daemon=False)
        worker.start()
        self.root.after(60, self._poll_conversion, events)

    @staticmethod
    def _convert(mode, path, events):
        last_value = -1

        def progress(stage, completed, total):
            nonlocal last_value
            start, end = PROGRESS_RANGES[stage]
            value = start + (end - start) * completed // total
            if value != last_value:
                last_value = value
                events.put(("progress", value))

        try:
            if mode == "folder":
                folder = Path(convert_core.convert_folder(path)["folder"])
                events.put(("done", (folder, folder)))
            else:
                output = Path(convert_core.convert_single(path, progress=progress))
                events.put(("done", (output, output.parent)))
        except Exception as error:
            events.put(("error", error))

    def _poll_conversion(self, events):
        # Tkinter の操作は after() から呼ばれる画面側の処理にまとめる。
        while True:
            try:
                event, value = events.get_nowait()
            except Empty:
                self.root.after(60, self._poll_conversion, events)
                return
            if event == "progress":
                self.progress_bar.set(value / 100)
            else:
                self._finish_conversion(event, value)
                return

    def _finish_conversion(self, event, value):
        self.progress_bar.stop()
        self.progress_bar.pack_forget()
        self.file_button.configure(state="normal")
        self.folder_button.configure(state="normal")
        if event == "error":
            self._set_feedback(convert_core.friendly_error_message(value), bg=WARNING_BG, fg=WARNING)
            self._set_start_enabled(True)
            self.file_button.focus_set()
            return

        saved_path, self.output_folder = value
        self._set_feedback("✓ 完了しました", bg=SUCCESS_BG, fg=SUCCESS)
        self.path_label.configure(text=f"保存先　{saved_path}")
        self.path_label.pack(fill="x", pady=(6, 0))
        self.result_actions.pack(fill="x", pady=(12, 0))
        self.open_button.configure(state="normal")
        self.open_button.focus_set()

    def _open_output_folder(self):
        result = SimpleQueue()
        self.open_request = result
        self.open_button.configure(state="disabled")
        self.open_error.pack_forget()

        def open_in_background(folder):
            result.put(convert_core.open_folder(folder))

        threading.Thread(target=open_in_background, args=(self.output_folder,), daemon=True).start()
        self.root.after(60, self._poll_folder_opened, result)

    def _poll_folder_opened(self, result):
        if result is not self.open_request:
            return
        try:
            opened = result.get_nowait()
        except Empty:
            self.root.after(60, self._poll_folder_opened, result)
            return
        self.open_request = None
        self.open_button.configure(state="normal")
        if not opened:
            self.open_error.pack(fill="x", pady=(10, 0))

    def _begin_update_check(self):
        def run_check():
            info = update_check.check_for_update(
                LOCAL_VERSION, update_check.fetch_version_info, VERSION_INFO_URL
            )
            self.update_result.put(info)

        threading.Thread(target=run_check, daemon=True).start()
        self.root.after(200, self._poll_update_check)

    def _poll_update_check(self):
        try:
            info = self.update_result.get_nowait()
        except Empty:
            self.root.after(200, self._poll_update_check)
            return
        if info:
            self.update_url = info["url"]
            self.update_bar.pack(fill="x", pady=(14, 0), before=self.version_label)

    def _open_update_page(self):
        if self.update_url:
            webbrowser.open(self.update_url)


def main():
    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    PlyGui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
