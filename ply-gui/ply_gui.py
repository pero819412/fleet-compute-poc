"""PLY 色付け変換ツールの Tkinter 画面。"""

import threading
import tkinter as tk
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, font, ttk

import convert_core


TITLE = "PLY色付け変換ツール"
WAIT_MESSAGE = "変換中です。そのままお待ちください"
NO_SELECTION = "まだ選ばれていません"

BACKGROUND = "#ECF2EF"
WHITE = "#FFFFFF"
TEXT = "#20362F"
MUTED = "#485D54"
GREEN = "#206047"
GREEN_ACTIVE = "#184B38"
PALE_GREEN = "#E7F2EB"
WARNING = "#945100"
PALE_WARNING = "#FFF2DE"
FOCUS = "#43816B"

# 変換の工程が切り替わっても進捗がゼロに戻らないようにする。
# 最後の 5% は出力の保存が完了するまで残す。
PROGRESS_RANGES = {
    "texture_vertices": (0, 15),
    "texture_faces": (15, 75),
    "texture_colors": (75, 95),
}


class PlyGui:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.selection = None
        self.output_folder = None
        self.open_request = None

        root.title(TITLE)
        root.configure(bg=BACKGROUND)
        root.minsize(700, 0)

        families = set(font.families(root))
        default_family = font.nametofont("TkDefaultFont", root=root).actual("family")
        self.family = next(
            (family for family in ("Yu Gothic UI", "Meiryo", "Hiragino Sans", "Noto Sans CJK JP")
             if family in families),
            default_family,
        )
        self.button_font = (self.family, 15, "bold")

        style = ttk.Style(root)
        style.configure("Conversion.Horizontal.TProgressbar", thickness=12)

        page = tk.Frame(root, bg=BACKGROUND, padx=28, pady=24)
        page.pack(fill="both", expand=True)
        self._label(page, TITLE, bg=BACKGROUND, size=26, bold=True).pack(anchor="w")
        self._label(
            page, "テクスチャ付きの PLY を、色付き PLY に変換します", bg=BACKGROUND, fg=MUTED
        ).pack(anchor="w", pady=(2, 18))

        card = tk.Frame(page, bg=WHITE, padx=20, pady=20)
        card.pack(fill="x")
        self._label(card, "変換したい PLY ファイルを選んでください", size=17, bold=True).pack(
            anchor="w", pady=(0, 10)
        )

        choices = tk.Frame(card, bg=WHITE)
        choices.pack(fill="x")
        choices.rowconfigure(0, minsize=52)
        choices.columnconfigure((0, 1), weight=1)
        self.file_button = self._button(choices, "ファイルを選ぶ", self._choose_file)
        self.file_button.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        self.folder_button = self._button(
            choices, "フォルダを選ぶ（まとめて変換）", self._choose_folder
        )
        self.folder_button.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

        selection_box = tk.Frame(card, bg=BACKGROUND, padx=12, pady=8)
        selection_box.pack(fill="x", pady=(12, 14))
        self.selection_label = self._label(
            selection_box, NO_SELECTION, bg=BACKGROUND, fg=MUTED, size=16, bold=True
        )
        self._pack_wrapped(self.selection_label, selection_box)

        self.start_button = self._button(card, "変換をはじめる", self._start_conversion, primary=True)
        self.start_button.pack(fill="x", ipady=8)
        self.start_button.configure(state="disabled")

        self.feedback = tk.Frame(page, bg=WHITE, padx=20, pady=14)
        self.status_label = self._label(self.feedback, "", size=18, bold=True)
        self._pack_wrapped(self.status_label, self.feedback)

        self.progress_bar = ttk.Progressbar(
            self.feedback, maximum=100, style="Conversion.Horizontal.TProgressbar"
        )
        self.path_label = self._label(self.feedback, "", bg=PALE_GREEN, fg=TEXT)
        self._pack_wrapped(self.path_label, self.feedback, pady=(3, 0))

        self.result_actions = tk.Frame(self.feedback, bg=PALE_GREEN)
        self.result_actions.rowconfigure(0, minsize=52)
        self.result_actions.columnconfigure((0, 1), weight=1)
        self.open_button = self._button(
            self.result_actions, "保存先のフォルダを開く", self._open_output_folder, bg=WHITE
        )
        self.open_button.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        self.reset_button = self._button(
            self.result_actions, "もう1つ変換する", self._reset, bg=WHITE
        )
        self.reset_button.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

        self.open_error = self._label(
            self.feedback,
            "保存先のフォルダを開けませんでした。上に表示された保存先を確認してください。",
            bg=PALE_GREEN,
            fg=WARNING,
        )
        self._pack_wrapped(self.open_error, self.feedback, pady=(8, 0))
        self._clear_feedback()

    def _label(self, parent, text, *, bg=WHITE, fg=TEXT, size=14, bold=False):
        return tk.Label(
            parent, text=text, bg=bg, fg=fg, anchor="w", justify="left", padx=0, pady=0,
            font=(self.family, size, "bold" if bold else "normal"),
        )

    def _pack_wrapped(self, label, parent, **options):
        label.configure(wraplength=560)
        label.pack(fill="x", **options)

        def update_wrap(event):
            target = max(1, event.width - 2 * parent.winfo_pixels(parent.cget("padx")))
            if label.cget("wraplength") != target:
                label.configure(wraplength=target)

        parent.bind("<Configure>", update_wrap, add="+")

    def _button(self, parent, text, command, *, primary=False, bg=PALE_GREEN):
        return tk.Button(
            parent,
            text=text,
            command=command,
            font=(self.family, 18, "bold") if primary else self.button_font,
            bg=GREEN if primary else bg,
            fg=WHITE if primary else TEXT,
            activebackground=GREEN_ACTIVE if primary else "#D5E9DB",
            activeforeground=WHITE if primary else TEXT,
            disabledforeground="#C3D6CE" if primary else "#65786E",
            relief="flat",
            overrelief="flat",
            borderwidth=0,
            highlightthickness=2,
            highlightbackground=parent.cget("bg"),
            highlightcolor=FOCUS,
            padx=12,
            pady=6,
            takefocus=True,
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

    def _select(self, mode, path):
        self.selection = (mode, path)
        self._clear_feedback()
        self.selection_label.configure(text=Path(path).name or path, fg=TEXT)
        self.start_button.configure(state="normal")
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
        self.start_button.configure(state="disabled")
        self.file_button.focus_set()

    def _set_feedback(self, message, *, bg=WHITE, fg=TEXT):
        self.feedback.configure(bg=bg)
        self.status_label.configure(text=message, bg=bg, fg=fg)
        self.feedback.pack(fill="x", pady=(12, 0))

    def _start_conversion(self):
        mode, path = self.selection
        self._clear_feedback()
        for button in (self.file_button, self.folder_button, self.start_button):
            button.configure(state="disabled")
        self._set_feedback(WAIT_MESSAGE)
        self.progress_bar.pack(fill="x", pady=(8, 0))
        if mode == "folder":
            self.progress_bar.configure(mode="indeterminate", value=0)
            self.progress_bar.start(15)
        else:
            self.progress_bar.configure(mode="determinate", value=0)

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
                self.progress_bar.configure(value=value)
            else:
                self._finish_conversion(event, value)
                return

    def _finish_conversion(self, event, value):
        self.progress_bar.stop()
        self.progress_bar.pack_forget()
        self.file_button.configure(state="normal")
        self.folder_button.configure(state="normal")
        if event == "error":
            self._set_feedback(convert_core.friendly_error_message(value), bg=PALE_WARNING, fg=WARNING)
            self.start_button.configure(state="normal")
            self.file_button.focus_set()
            return

        saved_path, self.output_folder = value
        self._set_feedback("完了しました", bg=PALE_GREEN, fg=GREEN)
        self.path_label.configure(text=f"保存先　{saved_path}")
        self.path_label.pack(fill="x", pady=(3, 0))
        self.result_actions.pack(fill="x", pady=(10, 0))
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
            self.open_error.pack(fill="x", pady=(8, 0))


def main():
    root = tk.Tk()
    PlyGui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
