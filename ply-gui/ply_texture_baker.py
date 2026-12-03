"""テクスチャ付き PLY を「頂点カラー付き PLY」に焼き込む変換ツール。

■ これは何の面倒を潰すものか
  スキャナが出力する PLY には、色を「別ファイルの画像（外部テクスチャ）」または
  「PLY 末尾に埋め込んだ画像（埋め込みテクスチャ）」で持つものがあります。
  テクスチャを読めないソフトに渡すと色が消えるので、テクスチャの色を各頂点の
  RGB に焼き込んだ PLY を作ります。形状（座標の精度・頂点数・面の並び）は
  一切変えず、色だけを足します。共有頂点に複数の色サンプルが当たる場合は平均します。

■ 前提・使い方
  - Python 3.10 以上、追加依存は Pillow のみ（pip install Pillow）。
  - 同梱の ply_process_worker.py / ply_process_jobs.py / ply_auto_integrator.py と
    同じフォルダに置く前提です（worker がこのファイルを同階層 import します）。
    このファイル単体でも CLI として使えます。
  - 単体変換:   python ply_texture_baker.py input.ply [--output out.ply]
                （--output 省略時は input_vertexcolor.ply を同じフォルダに作成）
  - フォルダ一括変換（Python から）:
        from ply_texture_baker import bake_textured_ply_folder
        bake_textured_ply_folder("対象フォルダ")
    → 変換結果を元の PLY 名で置き、元の PLY とテクスチャは old/ に退避します。

■ 対応範囲
  - binary_little_endian 形式のみ。
  - 面プロパティは vertex_indices（uchar,int）＋ texcoord（uchar,float）＋
    texnumber（int）の組み合わせ（texcoord が無い場合は頂点 UV を使用）。
  - 外部テクスチャは「comment TextureFile <名前>」で参照される、PLY と同じ
    フォルダ内の PNG/JPG/JPEG のみ。
  - 埋め込みテクスチャは要素順 vertex / face / texture で、texture 要素が
    file_format と data の2リストを持つ形式（一部スキャナが使う形式）。

■ 安全設計（元の設計から引き継いだ要点）
  - テクスチャ参照は同一フォルダ内だけ。絶対パス・サブフォルダ・シンボリック
    リンク経由の参照は拒否します（PLY に書かれた名前を信用しない）。
  - 出力は一時ファイル → os.replace の原子的書き込み。入力と同じ出力先は拒否。
  - フォルダ一括変換は「全部ステージング → 変換中に元が変わっていないか署名で
    再確認 → 元を old/ に退避 → 結果を配置」の順。途中で失敗したら退避と
    ステージングを巻き戻します。変換対象でない別 PLY が参照している画像は
    退避しません（他のデータの依存を巻き込まない）。
  - フォルダ単位の排他ロック（.ply-baker-integration.lock）。自分が書いた
    トークンと一致する場合だけ解放します。異常終了でロックが残った場合は
    そのフォルダの処理を止めるので、中身を確認してから手で削除してください。

■ 元の設計からの割り切り
  - ASCII 形式・big endian 形式、上記以外の面プロパティ構成には対応しません
    （未対応の構成は推測で読まず、エラーで止めます）。
  - 出力は x/y/z と red/green/blue と vertex_indices だけを持つ最小構成です。
    法線・UV など、元の頂点の他のプロパティは出力に残しません。
"""

from __future__ import annotations

import argparse
import io
import math
import os
import stat
import struct
import sys
import time
import uuid
from array import array
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

from PIL import Image

TEXTURE_EXTENSIONS = {".png", ".jpg", ".jpeg"}
LOCK_NAME = ".ply-baker-integration.lock"
OUTPUT_SUFFIX = "_vertexcolor"

MAX_HEADER_BYTES = 1024 * 1024
MAX_EMBEDDED_IMAGE_BYTES = 64 * 1024 * 1024
MAX_EMBEDDED_IMAGE_PIXELS = 64_000_000
MAX_FACE_LIST = 1024
UV_TOLERANCE = 0.000001
PROGRESS_STEP = 4096

SCALAR_FORMATS = {
    "char": "b", "int8": "b",
    "uchar": "B", "uint8": "B",
    "short": "h", "int16": "h",
    "ushort": "H", "uint16": "H",
    "int": "i", "int32": "i",
    "uint": "I", "uint32": "I",
    "float": "f", "float32": "f",
    "double": "d", "float64": "d",
}
FLOAT_TYPES = {"float", "float32", "double", "float64"}

# 面プロパティの許容構成。型名の別名は正規化してから比べる（バイナリ配置は同じ）。
_FACE_INDICES = ("list", "uchar", "int", "vertex_indices")
_FACE_TEXCOORD = ("list", "uchar", "float", "texcoord")
_FACE_TEXNUMBER = ("scalar", "int", "texnumber")
_FACE_ALIASES = {"uint8": "uchar", "int32": "int", "float32": "float", "texnum": "texnumber"}

# 埋め込みテクスチャ要素の期待構成
_EMBEDDED_TEXTURE_LAYOUT = [
    ("list", "uint", "uchar", "file_format"),
    ("list", "uint", "uchar", "data"),
]
_EMBEDDED_ALIASES = {"uint32": "uint", "uint8": "uchar"}

_FACE_COUNT = struct.Struct("<B")
_TEXNUMBER = struct.Struct("<i")
_UINT32 = struct.Struct("<I")


class PlyTextureError(ValueError):
    """変換できない（または安全に変換できると確認できない）PLY を表す例外。"""


class _NoTextureReference(PlyTextureError):
    """テクスチャ参照を持たない普通の PLY。一括変換の診断には出さない。"""


# ---------------------------------------------------------------------------
# 共通の小道具
# ---------------------------------------------------------------------------

def _is_link_like(path):
    """シンボリックリンク、または Windows のジャンクション等の再解析ポイントか。

    Python 3.12 未満には os.path.isjunction が無いため、lstat の属性で判定する。
    """
    path = Path(path)
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        return isjunction(path)
    try:
        attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _read_exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise PlyTextureError("PLYデータが途中で終了しています。")
    return data


def _file_signature(path):
    info = Path(path).stat()
    return (info.st_size, info.st_mtime_ns)


def _expected_image_format(suffix_or_name):
    return "PNG" if suffix_or_name.casefold().lstrip(".") == "png" else "JPEG"


# ---------------------------------------------------------------------------
# ヘッダ解析と構成の検証
# ---------------------------------------------------------------------------

def _parse_header(stream):
    """ヘッダを読み、対応形式であることを確かめて要点を dict で返す。

    呼び出し後のストリーム位置はバイナリ本体の先頭（end_header の直後）。
    """
    if stream.readline().strip() != b"ply":
        raise PlyTextureError("PLYファイルではありません。")

    file_format = ""
    current = ""
    order = []
    counts = {}
    properties = {}
    texture_names = []
    consumed = 0

    while True:
        raw = stream.readline(MAX_HEADER_BYTES + 1)
        consumed += len(raw)
        if consumed > MAX_HEADER_BYTES:
            raise PlyTextureError("PLYヘッダーが大きすぎます。")
        if not raw:
            raise PlyTextureError("PLYヘッダーの終端が見つかりません。")
        try:
            line = raw.decode("ascii").strip()
        except UnicodeDecodeError as error:
            raise PlyTextureError("PLYヘッダーをASCIIとして読めません。") from error
        if not line:
            continue
        parts = line.split()
        keyword = parts[0].casefold()
        if keyword == "end_header":
            break
        if keyword == "format" and len(parts) >= 2:
            file_format = parts[1].casefold()
        elif keyword == "comment" and len(parts) >= 3 and parts[1].casefold() == "texturefile":
            texture_names.append(line.split(None, 2)[2].strip())
        elif keyword == "element" and len(parts) == 3:
            current = parts[1]
            order.append(current)
            try:
                counts[current] = int(parts[2])
            except ValueError as error:
                raise PlyTextureError("要素数が数値ではありません。") from error
            properties.setdefault(current, [])
        elif keyword == "property" and current:
            if len(parts) == 3:
                properties[current].append(("scalar", parts[1].casefold(), parts[2]))
            elif len(parts) == 5 and parts[1].casefold() == "list":
                properties[current].append(
                    ("list", parts[2].casefold(), parts[3].casefold(), parts[4])
                )

    if file_format != "binary_little_endian":
        raise PlyTextureError("現在対応しているのはbinary_little_endian形式のPLYです。")

    embedded = order == ["vertex", "face", "texture"]
    if embedded:
        layout = [
            tuple(_EMBEDDED_ALIASES.get(value, value) for value in item)
            for item in properties.get("texture", [])
        ]
        # 外部参照と埋め込みが両方ある・画像が複数ある等の曖昧な構成は扱わない。
        if texture_names or counts.get("texture") != 1 or layout != _EMBEDDED_TEXTURE_LAYOUT:
            raise PlyTextureError("埋め込み画像の形式・個数・外部参照の組み合わせが不明確です。")
    elif not texture_names:
        raise _NoTextureReference("PLYヘッダーにテクスチャ参照（TextureFile）がありません。")

    if order not in (["vertex", "face"], ["vertex", "face", "texture"]) or any(
        count <= 0 for count in counts.values()
    ):
        raise PlyTextureError("空の模型または未対応の要素順序です。")

    return {
        "vertex_count": counts["vertex"],
        "face_count": counts["face"],
        "vertex_properties": properties.get("vertex", []),
        "face_properties": properties.get("face", []),
        "texture_names": texture_names,
        "embedded_texture": embedded,
    }


def _vertex_layout(properties):
    """頂点レコードの struct と x/y/z・UV の位置を返す。"""
    if not properties or any(item[0] != "scalar" for item in properties):
        raise PlyTextureError("頂点に未対応のリスト型プロパティがあります。")
    try:
        record = struct.Struct("<" + "".join(SCALAR_FORMATS[item[1]] for item in properties))
    except KeyError as error:
        raise PlyTextureError(f"未対応の頂点型です: {error.args[0]}") from error
    names = [item[2].casefold() for item in properties]
    try:
        xyz = tuple(names.index(axis) for axis in ("x", "y", "z"))
    except ValueError as error:
        raise PlyTextureError("頂点のx/y/zプロパティが見つかりません。") from error
    uv = None
    for u_name, v_name in (("texture_u", "texture_v"), ("u", "v"), ("s", "t"),
                           ("texture_s", "texture_t")):
        if u_name in names and v_name in names:
            uv = (names.index(u_name), names.index(v_name))
            break
    xyz_types = [properties[index][1] for index in xyz]
    return record, xyz, uv, xyz_types


def _face_layout(properties, has_vertex_uv):
    """面プロパティ構成を検証し、(面UVあり, テクスチャ番号あり) を返す。"""
    normalized = [
        tuple(_FACE_ALIASES.get(str(value).casefold(), str(value).casefold()) for value in item)
        for item in properties
    ]
    accepted = [
        [_FACE_INDICES, _FACE_TEXCOORD, _FACE_TEXNUMBER],
        [_FACE_INDICES, _FACE_TEXCOORD],  # 1枚画像の PLY は texnumber を省くことがある
    ]
    if has_vertex_uv:
        accepted += [[_FACE_INDICES], [_FACE_INDICES, _FACE_TEXNUMBER]]
    if normalized not in accepted:
        raise PlyTextureError(
            "このPLYの面プロパティ構成にはまだ対応していません: " + repr(properties)
        )
    return _FACE_TEXCOORD in normalized, _FACE_TEXNUMBER in normalized


def _read_face(stream, has_face_uv, has_texnumber):
    """検証済み構成の面レコードを1つ読み、(頂点番号, 面UV or None, テクスチャ番号)。"""
    count = _FACE_COUNT.unpack(_read_exact(stream, 1))[0]
    indices = struct.unpack(f"<{count}i", _read_exact(stream, count * 4))
    texcoords = None
    if has_face_uv:
        uv_count = _FACE_COUNT.unpack(_read_exact(stream, 1))[0]
        texcoords = struct.unpack(f"<{uv_count}f", _read_exact(stream, uv_count * 4))
    texnumber = _TEXNUMBER.unpack(_read_exact(stream, 4))[0] if has_texnumber else 0
    return indices, texcoords, texnumber


def _inspect(stream):
    """ヘッダ解析＋頂点・面構成の検証をまとめて行う。"""
    header = _parse_header(stream)
    record, xyz, uv, xyz_types = _vertex_layout(header["vertex_properties"])
    has_face_uv, has_texnumber = _face_layout(header["face_properties"], uv is not None)
    header.update(
        vertex_record=record, xyz=xyz, vertex_uv=uv, xyz_types=xyz_types,
        has_face_uv=has_face_uv, has_texnumber=has_texnumber,
    )
    return header


# ---------------------------------------------------------------------------
# テクスチャの取得
# ---------------------------------------------------------------------------

def _texture_paths(ply_path, texture_names):
    """TextureFile の参照名を、PLY と同じフォルダ内の実在画像に限って解決する。"""
    folder = ply_path.parent.resolve()
    paths = []
    for name in texture_names:
        # Windows 形式としても解釈し、ドライブ指定やバックスラッシュ区切りも拒否する。
        as_windows = PureWindowsPath(name)
        if (name in {"", ".", ".."} or as_windows.is_absolute() or as_windows.drive
                or len(as_windows.parts) != 1 or "/" in name):
            raise PlyTextureError("テクスチャ参照が同じフォルダ内ではありません。")
        candidate = ply_path.parent / name
        if _is_link_like(candidate) or candidate.resolve().parent != folder:
            raise PlyTextureError("テクスチャ参照先を安全に確認できません。")
        if candidate.suffix.casefold() not in TEXTURE_EXTENSIONS or not candidate.is_file():
            raise PlyTextureError(f"参照するPNG/JPG/JPEGがありません: {name}")
        paths.append(candidate)
    return paths


def _load_external_textures(paths):
    textures = []
    for path in paths:
        with Image.open(path) as image:
            if (image.format != _expected_image_format(path.suffix)
                    or image.width <= 0 or image.height <= 0):
                raise PlyTextureError(f"画像の形式が拡張子と一致しません: {path.name}")
            image.seek(0)
            textures.append(image.convert("RGBA"))
    return textures


def _read_embedded_texture(stream, header):
    """PLY 末尾の埋め込み画像を読む。呼び出し元のストリーム位置は戻す。

    画像の推測探索・拡張子当て・外部プロセス・ネットワーク・元ファイルへの
    書き込みは一切しない。末尾に未知のデータがあれば拒否する。
    """
    start = stream.tell()
    try:
        vertex_bytes = header["vertex_record"].size * header["vertex_count"]
        end = stream.seek(0, os.SEEK_END)
        if start + vertex_bytes > end:
            raise PlyTextureError("埋め込み画像の手前で頂点データが終了しています。")
        stream.seek(start + vertex_bytes)
        for _ in range(header["face_count"]):
            indices, texcoords, _number = _read_face(
                stream, header["has_face_uv"], header["has_texnumber"]
            )
            if len(indices) > MAX_FACE_LIST or (texcoords and len(texcoords) > MAX_FACE_LIST):
                raise PlyTextureError("埋め込み画像PLYの面リストが大きすぎます。")

        name_size = _UINT32.unpack(_read_exact(stream, 4))[0]
        if not 1 <= name_size <= 16:
            raise PlyTextureError("埋め込み画像の形式名が不正です。")
        try:
            image_format = _read_exact(stream, name_size).decode("ascii").rstrip("\x00").casefold()
        except UnicodeDecodeError as error:
            raise PlyTextureError("埋め込み画像の形式名を読めません。") from error
        if image_format not in {"png", "jpg", "jpeg"}:
            raise PlyTextureError("埋め込み画像はPNG/JPG/JPEGのみ対応しています。")

        data_size = _UINT32.unpack(_read_exact(stream, 4))[0]
        if not 1 <= data_size <= MAX_EMBEDDED_IMAGE_BYTES:
            raise PlyTextureError("埋め込み画像のサイズが不正です。")
        encoded = _read_exact(stream, data_size)
        if stream.read(1):
            raise PlyTextureError("埋め込み画像の後ろに未対応データがあります。")

        with Image.open(io.BytesIO(encoded)) as image:
            if (image.format != _expected_image_format(image_format)
                    or image.width <= 0 or image.height <= 0):
                raise PlyTextureError("埋め込み画像の内容と形式名が一致しません。")
            if image.width * image.height > MAX_EMBEDDED_IMAGE_PIXELS:
                raise PlyTextureError("埋め込み画像の画素数が大きすぎます。")
            return image.convert("RGBA")
    finally:
        stream.seek(start)


def _preferred_color_texture_index(texture_names):
    """複数テクスチャのうち、色として使う1枚を選ぶ。

    スキャナのカラーマップ命名（名前の末尾が -1 / _1 / " 1"）を優先する。
    該当が無く複数枚ある場合は2枚目を選ぶ（1枚目が形状・補助用の画像である
    構成を想定した元の運用のヒューリスティクス）。1枚なら当然それを使う。
    """
    for index, name in enumerate(texture_names):
        if Path(name).stem.casefold().endswith(("-1", "_1", " 1")):
            return index
    return 1 if len(texture_names) > 1 else 0


# ---------------------------------------------------------------------------
# 色のサンプリング
# ---------------------------------------------------------------------------

class _Sampler:
    """RGBA 画像を UV でバイリニア補間し、透明部分は背景色と合成する。"""

    def __init__(self, image, background):
        self.width, self.height = image.size
        self.pixels = image.load()
        self.background = background

    def sample(self, u, v):
        if not (math.isfinite(u) and math.isfinite(v)):
            return self.background
        u = min(1.0, max(0.0, u))
        v = min(1.0, max(0.0, v))
        if self.width <= 1 and self.height <= 1:
            return self.pixels[0, 0][:3]
        # PLY の UV は左下原点、画像の行は左上から並ぶ。
        x = u * (self.width - 1)
        y = (1.0 - v) * (self.height - 1)
        x0, y0 = int(math.floor(x)), int(math.floor(y))
        x1, y1 = min(self.width - 1, x0 + 1), min(self.height - 1, y0 + 1)
        fx, fy = x - x0, y - y0
        weighted = (
            (self.pixels[x0, y0], (1.0 - fx) * (1.0 - fy)),
            (self.pixels[x1, y0], fx * (1.0 - fy)),
            (self.pixels[x0, y1], (1.0 - fx) * fy),
            (self.pixels[x1, y1], fx * fy),
        )
        totals = [0.0, 0.0, 0.0]
        for (red, green, blue, alpha), weight in weighted:
            opacity = alpha / 255.0
            for channel, value in enumerate((red, green, blue)):
                totals[channel] += (value * opacity
                                    + self.background[channel] * (1.0 - opacity)) * weight
        return tuple(min(255, max(0, int(round(total)))) for total in totals)


def _average_color(image):
    return image.resize((1, 1)).getpixel((0, 0))[:3]


# ---------------------------------------------------------------------------
# 単体変換
# ---------------------------------------------------------------------------

def _atomic_write(output_path, chunks):
    """一時ファイルに書いてから os.replace で置き換える（途中の壊れた出力を残さない）。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with temporary.open("wb") as destination:
            for chunk in chunks:
                destination.write(chunk)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, output_path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def bake_texture_to_vertex_colors(ply_path, output_path=None, *, progress=None):
    """テクスチャ付き PLY 1つを頂点カラー付き PLY に変換する。

    output_path 省略時は「元の名前_vertexcolor.ply」を同じフォルダに作る。
    progress を渡すと progress(stage, completed, total) が間引いて呼ばれる
    （stage は texture_vertices / texture_faces / texture_colors）。
    戻り値は変換結果の dict（パスは文字列、JSON 化可能）。
    """
    ply_path = Path(ply_path).resolve()
    if output_path is None:
        output_path = ply_path.with_name(f"{ply_path.stem}{OUTPUT_SUFFIX}.ply")
    else:
        output_path = Path(output_path).resolve()
    if output_path == ply_path:
        raise PlyTextureError("元のPLYと同じ出力先は指定できません。")

    def report(stage, completed, total):
        if progress and (completed in (0, total) or completed % PROGRESS_STEP == 0):
            progress(stage, completed, total)

    with ply_path.open("rb") as source:
        header = _inspect(source)
        vertex_count = header["vertex_count"]
        face_count = header["face_count"]
        xyz_types = header["xyz_types"]
        if any(kind not in FLOAT_TYPES for kind in xyz_types):
            raise PlyTextureError("座標型を変更せずに保存できないPLYです。")
        if header["embedded_texture"]:
            textures = [_read_embedded_texture(source, header)]
            labels = ["embedded_texture"]
        else:
            textures = _load_external_textures(_texture_paths(ply_path, header["texture_names"]))
            labels = header["texture_names"]
        if not header["has_texnumber"] and len(textures) != 1:
            raise PlyTextureError("複数画像のPLYにテクスチャ番号がありません。")

        # 頂点: 座標はそのままの値で保持（型も元と同じで書き戻す）
        record, xyz, uv = header["vertex_record"], header["xyz"], header["vertex_uv"]
        positions = []
        vertex_uvs = []
        report("texture_vertices", 0, vertex_count)
        for index in range(vertex_count):
            values = record.unpack(_read_exact(source, record.size))
            point = tuple(float(values[axis]) for axis in xyz)
            if not all(math.isfinite(value) for value in point):
                raise PlyTextureError("模型の座標に非有限値があります。")
            positions.append(point)
            if uv is not None:
                vertex_uvs.append((float(values[uv[0]]), float(values[uv[1]])))
            report("texture_vertices", index + 1, vertex_count)

        color_index = _preferred_color_texture_index(labels)
        background = _average_color(textures[color_index])
        samplers = [_Sampler(texture, background) for texture in textures]

        # 面: 並びをそのまま出力へ写しつつ、角ごとの色を頂点に積算する
        sums = [array("Q", [0]) * vertex_count for _ in range(3)]
        hits = array("I", [0]) * vertex_count
        faces_out = bytearray()
        faces_per_texture = [0] * len(textures)
        report("texture_faces", 0, face_count)
        for face_index in range(face_count):
            indices, texcoords, number = _read_face(
                source, header["has_face_uv"], header["has_texnumber"]
            )
            if any(not 0 <= vertex < vertex_count for vertex in indices):
                raise PlyTextureError("未定義の頂点番号です。")
            if texcoords is None:
                texcoords = tuple(value for vertex in indices for value in vertex_uvs[vertex])
            if len(indices) < 3 or len(texcoords) != len(indices) * 2:
                raise PlyTextureError("面の頂点数とUV座標数が一致していません。")
            if not 0 <= number < len(textures):
                raise PlyTextureError(f"未定義のテクスチャ番号です: {number}")
            if any(not math.isfinite(value) or not -UV_TOLERANCE <= value <= 1.0 + UV_TOLERANCE
                   for value in texcoords):
                raise PlyTextureError("UV座標が画像の有効範囲外です。")
            faces_per_texture[number] += 1
            faces_out += _FACE_COUNT.pack(len(indices))
            faces_out += struct.pack(f"<{len(indices)}i", *indices)
            sampler = samplers[number]
            for corner, vertex in enumerate(indices):
                color = sampler.sample(float(texcoords[corner * 2]),
                                       float(texcoords[corner * 2 + 1]))
                for channel in range(3):
                    sums[channel][vertex] += color[channel]
                hits[vertex] += 1
            report("texture_faces", face_index + 1, face_count)

    # 頂点色: 共有頂点のサンプルは平均。面に属さない頂点は背景色（画像の平均色）
    vertex_out_struct = struct.Struct(
        "<" + "".join(SCALAR_FORMATS[kind] for kind in xyz_types) + "BBB"
    )
    vertices_out = bytearray()
    colored = 0
    report("texture_colors", 0, vertex_count)
    for index, point in enumerate(positions):
        count = hits[index]
        if count:
            color = tuple(min(255, max(0, int(round(sums[channel][index] / count))))
                          for channel in range(3))
            colored += 1
        else:
            color = background
        vertices_out += vertex_out_struct.pack(*point, *color)
        report("texture_colors", index + 1, vertex_count)

    header_out = (
        "ply\n"
        "format binary_little_endian 1.0\n"
        f"comment Vertex colors baked from {ply_path.name}\n"
        f"comment ColorTexture {labels[color_index]}\n"
        f"element vertex {vertex_count}\n"
        f"property {xyz_types[0]} x\n"
        f"property {xyz_types[1]} y\n"
        f"property {xyz_types[2]} z\n"
        "property uchar red\n"
        "property uchar green\n"
        "property uchar blue\n"
        f"element face {face_count}\n"
        "property list uchar int vertex_indices\n"
        "end_header\n"
    ).encode("ascii", errors="replace")
    _atomic_write(output_path, (header_out, vertices_out, faces_out))

    return {
        "source": str(ply_path),
        "output": str(output_path),
        "source_vertices": vertex_count,
        "output_vertices": len(positions),
        "colored_vertices": colored,
        "faces": face_count,
        "color_texture": labels[color_index],
        "embedded_texture": header["embedded_texture"],
        "texture_face_counts": faces_per_texture,
    }


# ---------------------------------------------------------------------------
# フォルダ単位: 対象の検出
# ---------------------------------------------------------------------------

def find_textured_ply_pairs(folder_path, on_skip=None):
    """フォルダ直下（再帰しない）から、変換できる PLY とテクスチャの組を返す。

    各要素は {"ply", "textures", "embedded_texture", "vertex_count",
    "face_count", "signatures"} の dict（パスは文字列、署名は (サイズ, 更新時刻ns)）。
    on_skip(ply_path, reason) を渡すと、テクスチャ付きに見えるが変換できない
    PLY の理由を受け取れる（テクスチャ参照の無い普通の PLY は通知しない）。
    """
    folder = Path(folder_path).resolve()
    if not folder.is_dir():
        return []
    pairs = []
    for ply_path in sorted(folder.iterdir(), key=lambda item: item.name.casefold()):
        if (ply_path.suffix.casefold() != ".ply" or ply_path.name.startswith(".")
                or ply_path.stem.casefold().endswith(OUTPUT_SUFFIX)
                or _is_link_like(ply_path) or not ply_path.is_file()):
            continue
        try:
            with ply_path.open("rb") as source:
                header = _inspect(source)
                if header["embedded_texture"]:
                    texture_paths = []
                    _read_embedded_texture(source, header).close()
                else:
                    texture_paths = _texture_paths(ply_path, header["texture_names"])
            for path in texture_paths:
                with Image.open(path) as image:
                    if image.format != _expected_image_format(path.suffix):
                        raise PlyTextureError(f"画像の形式が拡張子と一致しません: {path.name}")
                    image.verify()
            signatures = {
                str(path): _file_signature(path) for path in (ply_path, *texture_paths)
            }
        except _NoTextureReference:
            continue  # 頂点カラー済み・無地の PLY は変換不要
        except (OSError, ValueError) as error:  # PlyTextureError は ValueError の子
            if on_skip is not None:
                on_skip(ply_path, str(error))
            continue
        pairs.append({
            "ply": str(ply_path),
            "textures": [str(path) for path in texture_paths],
            "embedded_texture": header["embedded_texture"],
            "vertex_count": header["vertex_count"],
            "face_count": header["face_count"],
            "signatures": signatures,
        })
    return pairs


# ---------------------------------------------------------------------------
# フォルダ単位: 排他ロックと一括変換
# ---------------------------------------------------------------------------

@contextmanager
def folder_bake_lock(folder):
    """自動・手動の一括変換で共有する、プロセスをまたいだフォルダ単位の排他。

    ロックファイルは新規作成（"x"）でしか取らない。解放は自分のトークンと
    一致するときだけ（他者のロックを消さない）。
    """
    lock_path = Path(folder) / LOCK_NAME
    token = uuid.uuid4().hex
    try:
        with lock_path.open("x", encoding="ascii") as stream:
            stream.write(token)
    except FileExistsError as error:
        raise PlyTextureError(
            "同じフォルダの変換処理中、または中断時のロックが残っています。"
        ) from error
    try:
        yield
    finally:
        try:
            if lock_path.read_text(encoding="ascii") == token:
                lock_path.unlink()
        except OSError:
            pass


def bake_textured_ply_folder(folder_path):
    """フォルダ内の変換可能な PLY をまとめて変換し、元を old/ に退避する。

    すべて成功したときだけ配置する。途中で失敗したら元の状態に巻き戻して例外を送出。
    """
    with folder_bake_lock(folder_path):
        return _bake_folder_locked(Path(folder_path).resolve())


def _unique_archive_path(old_folder, name):
    candidate = old_folder / name
    if not candidate.exists():
        return candidate
    stem, suffix = Path(name).stem, Path(name).suffix
    stamp = time.strftime("%Y%m%d_%H%M%S")
    for counter in range(1, 10000):
        candidate = old_folder / f"{stem}_{stamp}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
    raise PlyTextureError(f"old内の退避名を決定できません: {name}")


def _norm(path):
    return os.path.normcase(os.path.normpath(str(path)))


def _textures_used_by_others(folder, converted):
    """変換対象でない PLY が参照している画像を集める。

    戻り値 (参照されている画像の集合, 判定不能だったか)。判定不能なときは
    呼び出し側で「画像は一切退避しない」に倒す。
    """
    retained = set()
    uncertain = False
    for other in folder.iterdir():
        if other.suffix.casefold() != ".ply" or _norm(other) in converted:
            continue
        try:
            if not other.is_file():
                continue
            with other.open("rb") as stream:
                for _ in range(10000):
                    line = stream.readline(MAX_HEADER_BYTES)
                    if not line:
                        uncertain = True  # 終端の無いヘッダ
                        break
                    if line.strip() == b"end_header":
                        break
                    text = line.decode("ascii", errors="replace").strip()
                    if text.casefold().startswith("comment texturefile "):
                        retained.add(_norm(folder / text.split(None, 2)[2]))
                else:
                    uncertain = True
        except OSError:
            uncertain = True
    return retained, uncertain


def _bake_folder_locked(folder):
    pairs = find_textured_ply_pairs(folder)
    if not pairs:
        raise PlyTextureError("変換できるPLY＋PNG/JPG/JPEGが見つかりません。")
    old_folder = folder / "old"
    if _is_link_like(old_folder):
        raise PlyTextureError("old退避先が別の場所へのリンクのため変換しません。")

    retained, uncertain = _textures_used_by_others(folder, {_norm(p["ply"]) for p in pairs})
    operation = uuid.uuid4().hex
    staged = []      # ステージング出力
    archived = []    # (退避先, 元の場所)
    published = []  # 配置済みの結果
    results = []

    try:
        # 1) すべてステージング（この段階では元に一切触らない）
        for pair in pairs:
            source = Path(pair["ply"])
            staging = folder / f".{source.stem}.vertexcolor.{operation}.tmp.ply"
            staged.append(staging)
            results.append(bake_texture_to_vertex_colors(source, staging))

        # 2) 変換中に元が書き換わっていないか署名で再確認
        for pair in pairs:
            for path_text, expected in pair["signatures"].items():
                if _file_signature(path_text) != tuple(expected):
                    raise PlyTextureError(
                        f"変換中にファイルが更新されました: {Path(path_text).name}"
                    )

        # 3) 元を old/ に退避（重複は1回だけ。他の PLY が使う画像は残す）
        old_folder.mkdir(exist_ok=True)
        seen = set()
        for pair in pairs:
            for path_text in (pair["ply"], *pair["textures"]):
                source = Path(path_text)
                key = _norm(source)
                if key in seen:
                    continue
                seen.add(key)
                if source.suffix.casefold() in TEXTURE_EXTENSIONS and (
                        uncertain or key in retained):
                    continue
                destination = _unique_archive_path(old_folder, source.name)
                os.replace(source, destination)
                archived.append((destination, source))

        # 4) 結果を元の PLY 名で配置（その名前に新しいファイルが現れていたら中止）
        for pair, staging in zip(pairs, staged):
            destination = Path(pair["ply"])
            if destination.exists():
                raise PlyTextureError(
                    f"配置先に新しいファイルが作成されました: {destination.name}"
                )
            os.rename(staging, destination)
            published.append(destination)

    except BaseException:
        # 巻き戻し: 配置した結果を消し、退避を戻し、ステージングを掃除する
        for destination in reversed(published):
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
        for archive_path, original in reversed(archived):
            try:
                if archive_path.exists() and not original.exists():
                    os.rename(archive_path, original)
            except OSError:
                pass
        for staging in staged:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return {
        "folder": str(folder),
        "old_folder": str(old_folder),
        "converted": [str(path) for path in published],
        "archived": [str(path) for path, _source in archived],
        "results": results,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="テクスチャ付きPLY（外部/埋め込み画像）を頂点カラー付きPLYに変換します。"
    )
    parser.add_argument("ply", help="変換元のテクスチャ付きPLY")
    parser.add_argument("--output", help="出力先（省略時は <元の名前>_vertexcolor.ply）")
    arguments = parser.parse_args()
    try:
        result = bake_texture_to_vertex_colors(arguments.ply, arguments.output)
    except (OSError, PlyTextureError) as error:
        print(f"変換できません: {error}", file=sys.stderr)
        return 1
    for key, value in result.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
