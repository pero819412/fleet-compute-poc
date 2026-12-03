"""起動時の更新チェック。

小さな版情報ファイル（JSON）を GET で1回だけ取りに行き、ローカルより
新しい版があれば案内情報を返す。取得に失敗した場合は例外を出さず
None を返す（オフラインでも通常どおり使えることが前提）。
送信するのは通常の GET リクエストだけで、識別子や利用データは送らない。
"""

import json
import urllib.request

FETCH_TIMEOUT_SECONDS = 3


def fetch_version_info(url):
    """版情報ファイルの本文（文字列）を取得する。失敗時は例外を送出する。"""
    request = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        return response.read().decode("utf-8")


def parse_version(text):
    """ "2.1.0" のような版番号を比較用の数値タプルにする。不正なら None。"""
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    if not cleaned:
        return None
    parts = []
    for piece in cleaned.split("."):
        if not piece.isdigit():
            return None
        parts.append(int(piece))
    return tuple(parts)


def is_newer(remote_version, local_version):
    """remote が local より新しければ True。どちらか不正なら False。"""
    remote = parse_version(remote_version)
    local = parse_version(local_version)
    if remote is None or local is None:
        return False
    length = max(len(remote), len(local))
    remote = remote + (0,) * (length - len(remote))
    local = local + (0,) * (length - len(local))
    return remote > local


def check_for_update(local_version, fetch, url):
    """新しい版があれば {"version": ..., "url": ...} を、なければ None を返す。

    fetch は URL を受け取り本文（文字列）を返す呼び出し可能オブジェクト。
    取得失敗・JSON 不正・項目不足のいずれでも例外を出さず None を返す。
    """
    try:
        data = json.loads(fetch(url))
        if not isinstance(data, dict):
            return None
        remote_version = data.get("version")
        page_url = data.get("url")
        if not isinstance(page_url, str) or not page_url.startswith(("http://", "https://")):
            return None
        if not is_newer(remote_version, local_version):
            return None
        return {"version": remote_version, "url": page_url}
    except Exception:
        return None
