"""画面とテストから共通で使う変換処理。"""

import os
import subprocess
import sys
from pathlib import Path

import ply_texture_baker


def convert_single(ply_path, progress=None) -> str:
    """既定の名前で変換し、保存したファイルのパスを返す。"""
    result = ply_texture_baker.bake_texture_to_vertex_colors(ply_path, progress=progress)
    return result["output"]


def convert_folder(folder_path) -> dict:
    """フォルダをまとめて変換し、変換ツールの結果を返す。"""
    return ply_texture_baker.bake_textured_ply_folder(folder_path)


def friendly_error_message(error: Exception) -> str:
    details = str(error)
    normalized = details.casefold()
    if any(word in normalized for word in ("テクスチャ", "png/jpg", "画像", "texturefile")):
        return (
            "色の画像ファイルが見つかりませんでした。"
            "PLY と同じフォルダに画像ファイルがあるか確認してください。"
        )
    if "binary_little_endian" in normalized or "形式" in details:
        return (
            "このファイルは対応していない形式でした。"
            "スキャナの出力形式が PLY（バイナリ）になっているか確認してください。"
        )
    if isinstance(error, (FileNotFoundError, NotADirectoryError)) or any(
        word in normalized
        for word in (
            "ファイルが見つかりません", "ファイルが存在しません", "フォルダが見つかりません",
            "no such file", "file not found",
        )
    ):
        return (
            "ファイルが見つかりませんでした。"
            "ファイルの場所が変わっていないか確認してください。"
        )
    message = (
        "変換できませんでした。"
        "ファイルが壊れていないか、別のソフトで開いていないか確認してください。"
    )
    return f"{message}（{details}）"


def open_folder(path) -> bool:
    """ファイルマネージャでフォルダを開き、失敗したら False を返す。"""
    try:
        folder = Path(path).absolute()
        if not folder.is_dir():
            return False
        if os.name == "nt":
            os.startfile(folder)
            return True
        command = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.run(
            [command, str(folder)],
            check=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return False
