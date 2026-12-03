import struct
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from convert_core import convert_folder, convert_single, friendly_error_message
from ply_texture_baker import PlyTextureError


def make_textured_ply(folder):
    image_path = folder / "texture.png"
    with Image.new("RGB", (4, 4), (255, 0, 0)) as image:
        image.paste((0, 0, 255), (2, 0, 4, 4))
        image.save(image_path)

    source = folder / "sample.ply"
    header = (
        "ply\n"
        "format binary_little_endian 1.0\n"
        "comment TextureFile texture.png\n"
        "element vertex 4\n"
        "property float x\n"
        "property float y\n"
        "property float z\n"
        "element face 2\n"
        "property list uchar int vertex_indices\n"
        "property list uchar float texcoord\n"
        "property int texnumber\n"
        "end_header\n"
    ).encode("ascii")
    positions = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0))
    uvs = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
    with source.open("wb") as ply:
        ply.write(header)
        for position in positions:
            ply.write(struct.pack("<3f", *position))
        for face in ((0, 1, 2), (0, 2, 3)):
            coords = [coord for vertex in face for coord in uvs[vertex]]
            ply.write(struct.pack("<B3iB6fi", 3, *face, 6, *coords, 0))
    return source, image_path


class ConversionTests(unittest.TestCase):
    def test_single_writes_texture_colors_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source, _ = make_textured_ply(folder)
            original = source.read_bytes()
            progress = []
            output = convert_single(source, progress=lambda *event: progress.append(event))

            expected = folder.resolve() / "sample_vertexcolor.ply"
            self.assertIsInstance(output, str)
            self.assertEqual(Path(output), expected)
            self.assertTrue(expected.is_file())
            header, marker, payload = expected.read_bytes().partition(b"end_header\n")
            self.assertEqual(marker, b"end_header\n")
            self.assertIn(b"element vertex 4", header.splitlines())
            for channel in (b"red", b"green", b"blue"):
                self.assertIn(b"property uchar " + channel, header.splitlines())

            vertex_record = struct.Struct("<3f3B")
            vertex_data = payload[: 4 * vertex_record.size]
            colors = [vertex[3:] for vertex in vertex_record.iter_unpack(vertex_data)]
            self.assertEqual(colors, [(255, 0, 0), (0, 0, 255), (0, 0, 255), (255, 0, 0)])
            self.assertEqual(source.read_bytes(), original)
            self.assertIn(("texture_vertices", 0, 4), progress)
            self.assertIn(("texture_colors", 4, 4), progress)

    def test_folder_saves_under_original_name_and_archives_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory).resolve()
            source, image = make_textured_ply(folder)
            original_ply, original_image = source.read_bytes(), image.read_bytes()

            result = convert_folder(folder)

            self.assertEqual(result["folder"], str(folder))
            self.assertEqual(result["converted"], [str(source)])
            self.assertIn(b"property uchar red\n", source.read_bytes())
            self.assertEqual((folder / "old" / source.name).read_bytes(), original_ply)
            self.assertEqual((folder / "old" / image.name).read_bytes(), original_image)
            self.assertFalse(image.exists())


class ErrorMessageTests(unittest.TestCase):
    def test_unsupported_format(self):
        message = friendly_error_message(PlyTextureError("binary_little_endian形式のPLYのみ対応"))
        self.assertEqual(
            message,
            "このファイルは対応していない形式でした。"
            "スキャナの出力形式が PLY（バイナリ）になっているか確認してください。",
        )

    def test_missing_image(self):
        for details in (
            "テクスチャ参照がありません。",
            "参照するPNG/JPG/JPEGがありません: texture.png",
            "参照画像がありません。",
        ):
            with self.subTest(details=details):
                self.assertEqual(
                    friendly_error_message(PlyTextureError(details)),
                    "色の画像ファイルが見つかりませんでした。"
                    "PLY と同じフォルダに画像ファイルがあるか確認してください。",
                )

    def test_missing_file(self):
        self.assertEqual(
            friendly_error_message(FileNotFoundError("sample.ply")),
            "ファイルが見つかりませんでした。"
            "ファイルの場所が変わっていないか確認してください。",
        )

    def test_damaged_file_keeps_error_details(self):
        details = "PLYヘッダーの終端が見つかりません。"
        self.assertEqual(
            friendly_error_message(PlyTextureError(details)),
            "変換できませんでした。"
            "ファイルが壊れていないか、別のソフトで開いていないか確認してください。"
            f"（{details}）",
        )


if __name__ == "__main__":
    unittest.main()
