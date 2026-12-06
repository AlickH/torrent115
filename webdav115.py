#!/usr/bin/env python3
"""把 115 网盘暴露成 WebDAV，供飞牛「备份 → WebDAV」与文件管理远程挂载使用。

设计要点：
- 读/元数据：直接经 p115sync 的 P115FileSystem 访问 115，路径以配置的挂载根 CID 为 /
  的命名空间，逐段按目录 id 解析，避免依赖库内部的路径缓存一致性。
- 写（PUT）：先把请求体流式落到本地缓存目录，再走 p115sync 的分片上传（OSS 单次/分片），
  成功后才返回 201。缓存是「本地缓存分片上传」的落盘位：大文件不整块进内存，
  上传失败时数据仍在本地可重试，不会静默丢失。
- 挂载根：配置项 webdav_root_cid（115 目录 CID，留空=115 根目录）。所有 WebDAV 路径
  都相对这个根，用户可以把某个 115 目录单独暴露给飞牛备份。
- 认证：HTTP Basic，用独立的 webdav_user / webdav_password，不与面板登录耦合。
"""
import base64
import hashlib
import os
import threading
import time
import urllib.parse
import uuid
from xml.sax.saxutils import escape

import httpx
from flask import Blueprint, Response, request

from config import load_config

bp = Blueprint("webdav115", __name__)

CACHE_SUBDIR = "webdav_cache"

# 上传并发由配置项 upload_concurrency 控制（默认 1，上限 4）。
# 115 对并发上传与请求速率都有限制，默认串行最稳；调大能提速但更容易撞频控。
_UPLOAD_SEM = threading.BoundedSemaphore(1)
_UPLOAD_SEM_LIMIT = 1
_UPLOAD_SEM_LOCK = threading.Lock()
# 连续失败次数，用于失败退避，避免密集重试触发 115 风控
_UPLOAD_FAILS = 0


def _upload_concurrency(cfg):
    try:
        return max(1, min(4, int(cfg.get("upload_concurrency") or 1)))
    except (TypeError, ValueError):
        return 1


def _upload_sem(cfg):
    """按配置返回上传信号量；配置变化时重建（不影响已在传的任务）。"""
    global _UPLOAD_SEM, _UPLOAD_SEM_LIMIT
    limit = _upload_concurrency(cfg)
    with _UPLOAD_SEM_LOCK:
        if limit != _UPLOAD_SEM_LIMIT:
            _UPLOAD_SEM = threading.BoundedSemaphore(limit)
            _UPLOAD_SEM_LIMIT = limit
        return _UPLOAD_SEM


def _upload_backoff():
    """失败后的冷却秒数：按连续失败次数指数增长，封顶 120s。"""
    return min(5 * (2 ** max(0, _UPLOAD_FAILS - 1)), 120)


def _cache_dir(cfg):
    d = os.path.join(os.environ.get("DATA_DIR", "/data"), CACHE_SUBDIR)
    os.makedirs(d, exist_ok=True)
    return d


def _make_client(cfg):
    """按当前配置构造 115 客户端；每次请求独立，避免跨线程共享连接状态。"""
    from p115sync import P115Client
    cookie = (cfg.get("p115_cookie") or "").strip()
    if not cookie:
        raise RuntimeError("未配置 115 Cookie")
    proxy = (cfg.get("outbound_proxy") or "").strip() or None
    client = P115Client(cookie, timeout=60)
    if proxy:
        client.session = httpx.Client(proxy=proxy, follow_redirects=True, timeout=60)
        client.session.cookies.update(client.cookies)
    return client


def _root_id(cfg):
    cid = str(cfg.get("webdav_root_cid") or "").strip()
    return int(cid) if cid.isdigit() else 0


# ── 路径解析（相对挂载根，按 id 逐段下钻） ─────────────────────────────

def _split_path(path):
    segs = [seg for seg in urllib.parse.unquote(path or "/").split("/") if seg]
    # 所有 WebDAV 路径都挂在 /dav 前缀下，去掉它才是相对挂载根的路径
    if segs and segs[0] == "dav":
        segs = segs[1:]
    return segs


def _find_child(fs, parent_attr, name):
    for entry in fs.iter_entries(parent_attr):
        if str(entry.get("name") or "") == name:
            return entry
    return None


def _resolve(fs, root_id, segments):
    """返回 (target_attr|None, parent_attr|None, name)。

    target 为目标节点（不存在则 None）；parent 为目标父目录（供 PUT/MKCOL 定位）。
    """
    root_attr = fs.attr(int(root_id))
    if not segments:
        return root_attr, None, ""
    parent = root_attr
    for idx, name in enumerate(segments):
        child = _find_child(fs, parent, name)
        if idx == len(segments) - 1:
            return child, parent, name
        if child is None or not child.get("is_dir"):
            return None, None, ""
        parent = child
    return None, None, ""


# ── WebDAV 响应构造 ───────────────────────────────────────────────────

def _rfc1123(ts):
    return time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(ts))


def _iso8601(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _multistatus(entries):
    parts = ['<?xml version="1.0" encoding="utf-8"?>',
             '<D:multistatus xmlns:D="DAV:">']
    for e in entries:
        parts.append("<D:response>")
        parts.append(f"<D:href>{escape(e['href'])}</D:href>")
        parts.append("<D:propstat><D:prop>")
        parts.append(f"<D:displayname>{escape(e['display_name'])}</D:displayname>")
        if e["is_dir"]:
            parts.append("<D:resourcetype><D:collection/></D:resourcetype>")
        else:
            parts.append("<D:resourcetype/>")
            parts.append(f"<D:getcontentlength>{e['size']}</D:getcontentlength>")
        parts.append(f"<D:getlastmodified>{_rfc1123(e['mtime'])}</D:getlastmodified>")
        parts.append(f"<D:creationdate>{_iso8601(e['mtime'])}</D:creationdate>")
        parts.append("</D:prop></D:propstat></D:response>")
    parts.append("</D:multistatus>")
    return "".join(parts)


def _entry_from_attr(attr, parent_segments):
    name = str(attr.get("name") or "")
    href = _base_href() + "/" + "/".join(urllib.parse.quote(s) for s in parent_segments + [name])
    if attr.get("is_dir"):
        href += "/"
    mtime = int(attr.get("mtime") or attr.get("ctime") or time.time())
    return {
        "href": href,
        "is_dir": bool(attr.get("is_dir")),
        "size": int(attr.get("size") or 0),
        "mtime": mtime,
        "display_name": name or "/",
    }


def _dav_auth_ok(cfg):
    if not cfg.get("webdav_enabled"):
        return False
    header = request.headers.get("Authorization") or ""
    if not header.startswith("Basic "):
        return False
    try:
        raw = base64.b64decode(header[6:]).decode("utf-8")
    except Exception:
        return False
    user, _, pwd = raw.partition(":")
    import hmac
    return (hmac.compare_digest(user, str(cfg.get("webdav_user") or ""))
            and hmac.compare_digest(pwd, str(cfg.get("webdav_password") or "")))


def _unauthorized():
    return Response("Unauthorized", 401,
                    {"WWW-Authenticate": 'Basic realm="115 WebDAV"'})


def _base_href():
    prefix = request.environ.get("SCRIPT_NAME") or ""
    return prefix + "/dav"


# ── 方法实现 ─────────────────────────────────────────────────────────

def _handle_propfind(fs, root_id):
    segments = _split_path(request.path)
    depth = (request.headers.get("Depth") or "1").lower()
    target, _, _ = _resolve(fs, root_id, segments)
    if target is None:
        return Response("Not Found", 404)
    entries = [_entry_from_attr(target, segments[:-1]) if segments
               else {"href": _base_href() + "/", "is_dir": True, "size": 0,
                     "mtime": int(time.time()), "display_name": "/"}]
    if target.get("is_dir") and depth != "0":
        for child in fs.iter_entries(target):
            entries.append(_entry_from_attr(child, segments))
    return Response(_multistatus(entries), 207,
                    {"Content-Type": "application/xml; charset=utf-8"})


def _handle_get(client, fs, root_id):
    segments = _split_path(request.path)
    if not segments:
        return Response("Not Found", 404)
    target, _, _ = _resolve(fs, root_id, segments)
    if target is None:
        return Response("Not Found", 404)
    if target.get("is_dir"):
        return Response("Method Not Allowed", 405)
    ua = "Mozilla/5.0"
    url = str(fs.get_url(target, user_agent=ua))
    if not url:
        return Response("Bad Gateway", 502)
    headers = {"User-Agent": ua}
    rng = request.headers.get("Range")
    if rng:
        headers["Range"] = rng
    # 115 CDN 下载大文件耗时长，且中途读超时偶发；用不设读超时的独立连接流式转发，
    # 避免沿用 p115 客户端 60s 超时把长下载掐断。
    dl_client = httpx.Client(
        follow_redirects=True,
        timeout=httpx.Timeout(connect=30.0, read=None, write=30.0, pool=30.0),
    )
    req = dl_client.build_request("GET", url, headers=headers)
    upstream = dl_client.send(req, stream=True)
    out_headers = {}
    for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "Last-Modified"):
        if h in upstream.headers:
            out_headers[h] = upstream.headers[h]
    out_headers.setdefault("Accept-Ranges", "bytes")

    def generate():
        try:
            for chunk in upstream.iter_bytes(65536):
                yield chunk
        finally:
            upstream.close()
            dl_client.close()

    return Response(generate(), status=upstream.status_code, headers=out_headers)


def _handle_put(cfg, client, fs, root_id):
    segments = _split_path(request.path)
    if not segments:
        return Response("Method Not Allowed", 405)
    name = segments[-1]
    parent_segments = segments[:-1]
    parent = fs.attr(int(root_id)) if not parent_segments else _resolve(fs, root_id, parent_segments)[0]
    if parent is None or not parent.get("is_dir"):
        return Response("Conflict", 409)

    # 本地缓存：每个上传单独一个目录，缓存文件就用目标文件名落盘，
    # 这样复用 p115upload 的分片上传时，上传落点文件名天然正确。
    cache_root = _cache_dir(cfg)
    workdir = os.path.join(cache_root, uuid.uuid4().hex)
    os.makedirs(workdir, exist_ok=True)
    tmp_path = os.path.join(workdir, name)
    with open(tmp_path, "wb") as f:
        while True:
            chunk = request.stream.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)

    existed = _find_child(fs, parent, name) is not None
    global _UPLOAD_FAILS
    sem = _upload_sem(cfg)
    sem.acquire()
    try:
        import p115upload
        p115upload.upload_file(cfg, tmp_path, cid=int(parent["id"]))
        _UPLOAD_FAILS = 0
    except Exception as e:
        _UPLOAD_FAILS += 1
        # 缓存文件保留以便排查/重试；明确返回失败，交给客户端重试，绝不静默成功。
        # 连续失败时先冷却再返回，避免客户端立刻重试把 115 打成频控。
        time.sleep(_upload_backoff())
        return Response("Upload Failed: %s" % e, 502)
    finally:
        sem.release()
    try:
        os.remove(tmp_path)
        os.rmdir(workdir)
    except OSError:
        pass
    return Response("", 204 if existed else 201)


def _handle_mkcol(fs, root_id):
    segments = _split_path(request.path)
    if not segments:
        return Response("Method Not Allowed", 405)
    name = segments[-1]
    parent_segments = segments[:-1]
    parent = fs.attr(int(root_id)) if not parent_segments else _resolve(fs, root_id, parent_segments)[0]
    if parent is None or not parent.get("is_dir"):
        return Response("Conflict", 409)
    from p115sync import check_response
    if _find_child(fs, parent, name) is not None:
        return Response("Method Not Allowed", 405)
    check_response(fs.client.fs_mkdir(name, int(parent["id"])))
    return Response("", 201)


def _handle_delete(client, fs, root_id):
    segments = _split_path(request.path)
    if not segments:
        return Response("Forbidden", 403)
    target, _, _ = _resolve(fs, root_id, segments)
    if target is None:
        return Response("Not Found", 404)
    from p115sync import check_response
    check_response(client.fs_delete(int(target["id"])))
    return Response("", 204)


def _handle_move(client, fs, root_id):
    src_segments = _split_path(request.path)
    if not src_segments:
        return Response("Forbidden", 403)
    dest = request.headers.get("Destination") or ""
    if not dest:
        return Response("Bad Request", 400)
    parsed = urllib.parse.urlparse(dest)
    dest_path = parsed.path
    base = _base_href()
    if dest_path.startswith(base):
        dest_path = dest_path[len(base):]
    dest_segments = _split_path(dest_path)
    if not dest_segments:
        return Response("Forbidden", 403)

    src_attr, _, _ = _resolve(fs, root_id, src_segments)
    if src_attr is None:
        return Response("Not Found", 404)

    dest_name = dest_segments[-1]
    dest_parent_segments = dest_segments[:-1]
    dest_parent = fs.attr(int(root_id)) if not dest_parent_segments else _resolve(fs, root_id, dest_parent_segments)[0]
    if dest_parent is None or not dest_parent.get("is_dir"):
        return Response("Conflict", 409)

    from p115sync import check_response
    if src_attr.get("name") != dest_name:
        check_response(client.fs_rename([(int(src_attr["id"]), dest_name)]))
    if int(src_attr.get("parent_id") or 0) != int(dest_parent["id"]):
        check_response(client.fs_move([int(src_attr["id"])], int(dest_parent["id"])))
    overwrite = request.headers.get("Overwrite", "T").upper() != "F"
    return Response("", 204 if overwrite else 201)


@bp.route("/dav/", defaults={"subpath": ""},
          methods=["OPTIONS", "PROPFIND", "GET", "HEAD", "PUT", "MKCOL",
                   "DELETE", "MOVE", "COPY", "PROPPATCH", "LOCK", "UNLOCK"],
          strict_slashes=False)
@bp.route("/dav/<path:subpath>",
          methods=["OPTIONS", "PROPFIND", "GET", "HEAD", "PUT", "MKCOL",
                   "DELETE", "MOVE", "COPY", "PROPPATCH", "LOCK", "UNLOCK"])
def dav(subpath):
    cfg = load_config()
    method = request.method
    # OPTIONS 是客户端能力探测，先于认证返回，避免部分客户端拿不到 200 就放弃
    if method == "OPTIONS":
        return Response("", 200, {
            "DAV": "1, 2",
            "Allow": "OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, MKCOL, MOVE",
            "MS-Author-Via": "DAV",
        })

    if not _dav_auth_ok(cfg):
        return _unauthorized()

    client = _make_client(cfg)
    try:
        from p115sync import P115FileSystem
        fs = P115FileSystem(client)
        root_id = _root_id(cfg)
        if method == "PROPFIND":
            return _handle_propfind(fs, root_id)
        if method in ("GET", "HEAD"):
            resp = _handle_get(client, fs, root_id)
            if method == "HEAD":
                resp = Response("", resp.status, resp.headers)
            return resp
        if method == "PUT":
            return _handle_put(cfg, client, fs, root_id)
        if method == "MKCOL":
            return _handle_mkcol(fs, root_id)
        if method == "DELETE":
            return _handle_delete(client, fs, root_id)
        if method == "MOVE":
            return _handle_move(client, fs, root_id)
        if method == "COPY":
            return Response("Copy Not Supported", 501)
        if method == "PROPPATCH":
            return Response("", 207, {"Content-Type": "application/xml"})
        if method in ("LOCK", "UNLOCK"):
            return Response("", 200, {"Content-Type": "application/xml",
                                      "Lock-Token": "<opaquelocktoken:%s>" % uuid.uuid4().hex})
        return Response("Method Not Allowed", 405)
    finally:
        client.close()
