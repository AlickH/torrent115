#!/usr/bin/env python3
"""115 → 本地下载队列。

从 115 拉签名直链后流式写盘，支持并发上限与失败退避。
下载记录只保留本次运行期间（重启后清空），状态与进度供前端列表页轮询。
"""
import os
import threading
import time
import uuid

# 同时下载数上限的允许范围；实际值由配置项 download_concurrency 决定
MAX_CONCURRENCY_LIMIT = 4
DEFAULT_CONCURRENCY = 1

_TASKS = {}
_LOCK = threading.Lock()
_ACTIVE = 0
_COND = threading.Condition(_LOCK)
_CANCEL = set()


def _record(task_id, **fields):
    with _LOCK:
        task = _TASKS.get(task_id)
        if task is not None:
            task.update(fields)
            task["time"] = int(time.time())


def tasks():
    with _LOCK:
        return sorted((dict(t) for t in _TASKS.values()), key=lambda x: x["created"], reverse=True)


def cancel(task_id):
    with _LOCK:
        task = _TASKS.get(task_id)
        if not task or task["status"] in ("success", "failed", "canceled"):
            return False
        _CANCEL.add(task_id)
        task["status"] = "canceled"
        task["error"] = "已取消"
    return True


def _safe_name(name):
    return os.path.basename(str(name or "").replace("\\", "/")).strip() or "unnamed"


def _download_one(task_id, cfg, pickcode, dest_dir, name):
    """执行单个下载；所有异常都落到任务记录上，不向外抛。"""
    tmp_path = None
    try:
        import p115direct
        os.makedirs(dest_dir, exist_ok=True)
        final_path = os.path.join(dest_dir, _safe_name(name))
        # 大小未知时先写临时文件，成功后再改名，避免半截文件被当成完整文件
        tmp_path = final_path + ".part"

        ua = "Mozilla/5.0"
        url = p115direct.download_url(cfg, pickcode, user_agent=ua)
        started = time.time()
        _record(task_id, status="downloading")

        import httpx
        done = 0
        with httpx.Client(timeout=httpx.Timeout(connect=30.0, read=None, write=30.0, pool=30.0),
                          follow_redirects=True, headers={"User-Agent": ua}) as client:
            with client.stream("GET", url) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(f"115 返回 HTTP {resp.status_code}")
                total = int(resp.headers.get("Content-Length") or 0)
                _record(task_id, size=total)
                last_update = 0.0
                with open(tmp_path, "wb") as f:
                    for chunk in resp.iter_bytes(1024 * 256):
                        if task_id in _CANCEL:
                            raise RuntimeError("已取消")
                        f.write(chunk)
                        done += len(chunk)
                        now = time.time()
                        if now - last_update >= 1.0:
                            _record(task_id, downloaded=done,
                                    percent=round(done * 100.0 / total, 1) if total else 0,
                                    rate=int(done / max(now - started, 0.001)))
                            last_update = now
        os.replace(tmp_path, final_path)
        tmp_path = None
        _record(task_id, status="success", downloaded=done, percent=100, path=final_path,
                size=done, error="")
    except Exception as e:
        canceled = task_id in _CANCEL
        _record(task_id, status="canceled" if canceled else "failed", error=str(e)[:300])
        if not canceled:
            # 失败后短暂冷却，避免客户端立刻重试把 115 打成频控
            time.sleep(_backoff(1))
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    finally:
        with _LOCK:
            _ACTIVE -= 1
            _CANCEL.discard(task_id)
            _COND.notify_all()


def _worker(task_id, cfg, pickcode, dest_dir, name):
    global _ACTIVE
    # 等待并发名额；配置调小后不会挤掉已在跑的，只是新任务排队
    with _COND:
        limit = _concurrency(cfg)
        while _ACTIVE >= limit:
            _COND.wait(timeout=1.0)
            if task_id in _CANCEL:
                _TASKS[task_id]["status"] = "canceled"
                _TASKS[task_id]["error"] = "已取消"
                return
        _ACTIVE += 1
    _download_one(task_id, cfg, pickcode, dest_dir, name)


def _concurrency(cfg):
    try:
        n = int(cfg.get("download_concurrency") or DEFAULT_CONCURRENCY)
    except (TypeError, ValueError):
        return DEFAULT_CONCURRENCY
    return max(1, min(MAX_CONCURRENCY_LIMIT, n))


def _backoff(retries):
    """连续失败后的退避秒数，避免密集重试触发 115 风控。"""
    base = 5
    return min(base * (2 ** max(0, retries - 1)), 120)


def submit(cfg, items, dest_dir):
    """items: [{pickcode, name, size}]；返回已入队的任务 id 列表。"""
    if not (dest_dir or "").strip():
        raise RuntimeError("未设置下载目录")
    created = []
    for item in items:
        pickcode = str(item.get("pickcode") or "").strip()
        if not pickcode:
            continue
        task_id = uuid.uuid4().hex
        now = time.time()
        with _LOCK:
            _TASKS[task_id] = {
                "id": task_id,
                "name": _safe_name(item.get("name")),
                "pickcode": pickcode,
                "dest": dest_dir,
                "size": int(item.get("size") or 0),
                "downloaded": 0,
                "percent": 0,
                "rate": 0,
                "status": "queued",
                "error": "",
                "created": int(now),
                "time": int(now),
            }
        threading.Thread(target=_worker, args=(task_id, cfg, pickcode, dest_dir, item.get("name")),
                         daemon=True).start()
        created.append(task_id)
    return created
