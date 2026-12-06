# 115 挂载为 WebDAV（飞牛备份 / 文件管理远程挂载）

把 115 网盘挂载成 WebDAV 服务，供飞牛（fnOS）自带的
「备份 → 选择备份目的地 → WebDAV」以及「文件管理 → 远程挂载」使用。
复用本仓库已验证的 `p115sync`（列目录/元数据/直链）与 `p115upload`（分片上传）能力。

## 实现方式（与 CD2 的 115 挂载对照）

- CD2 的 115 挂载是 FUSE 真实文件系统 + 本地写缓存；飞牛自己的备份走的是 **WebDAV 协议**
  （`文件管理 → 远程挂载 → WebDAV`，路径 `/dav`；`备份 → 通过协议连接远程设备 → WebDAV`）。
  因此本功能实现为 **WebDAV 服务**，由飞牛备份/文件管理主动连接，而不是抢占内核 FUSE。
- **读/元数据**：`webdav115.py` 经 `p115sync.P115FileSystem` 访问 115，实现
  `OPTIONS / PROPFIND / GET(含 Range) / HEAD`。
- **写（本地缓存分片上传）**：`PUT` 先把请求体流式写到本地缓存目录
  `<DATA_DIR>/webdav_cache/<uuid>/<目标文件名>`，再调用 `p115upload.upload_file`
  走 115 的秒传/OSS 分片上传（沿用其 gettoken/TLS 重试），**上传成功后才返回 2xx**；
  失败保留缓存文件并返回 502，交给客户端重试，绝不静默成功。
- 其它：`MKCOL / DELETE / MOVE` 映射到 115 的 mkdir / delete / rename+move。
  `COPY` 115 无原生服务端复制接口，返回 501。
- **认证**：HTTP Basic，使用独立的 `webdav_user / webdav_password`，与面板登录解耦。
- **挂载根**：`webdav_root_cid`（115 目录 CID，留空=115 根目录），可只把某个目录暴露给飞牛备份。

## 配置

在应用「设置 → 115 挂载（WebDAV）」填写：

| 项 | 说明 |
| --- | --- |
| 启用 WebDAV 挂载 | 打开后 `/dav` 生效 |
| 挂载根目录 CID | 留空 = 115 根目录；填某个目录 CID 则只暴露该目录 |
| WebDAV 用户名 / 密码 | 飞牛备份连接时填写 |

对应配置文件字段（`<DATA>/config.json`）：`webdav_enabled`、`webdav_user`、
`webdav_password`、`webdav_root_cid`。密码在 `/api/config` 返回中脱敏
（仅 `has_webdav_password`）。

## 飞牛备份 / 远程挂载连接地址

应用会同时监听 `0.0.0.0:8099`（`cmd/main` 里 `--bind 0.0.0.0:8099`），
WebDAV 直接走该端口最稳，绕开统一网关对 `/app/*` 的登录跳转：

- 服务器地址：`http://<NAS_IP>:8099`（NAS 本机可用 `http://127.0.0.1:8099`）
- 指定路径：`/dav`（挂子目录：`/dav/你的目录`）
- 用户名 / 密码：上面设置的 WebDAV 账号

> 说明：`/app/torrent115/dav` 经统一网关会被要求 NAS 登录态（302 跳登录），
> 飞牛备份这类非浏览器客户端用 `8099` 直连最省事。

## 文件

- `webdav115.py`：WebDAV Blueprint（在 `app.py` 中 `register_blueprint`，
  并在 `_require_login` 中放行 `/dav`）。
- `routes.py`：`/api/webdav/test`（校验 115 连接与挂载根）、`/api/secrets?name=webdav`、
  `/api/config` 增加 webdav 字段。
- `config.py`：默认配置与脱敏。
- 前端 `web/src/components/SettingsModals.jsx`、`web/src/App.jsx`：设置页「115 挂载（WebDAV）」区。

## 构建与本机安装说明

```bash
# 在 NAS 上构建（需要 fnpack、fnos-native/wheelhouse/{x86,arm}）
cd /vol1/1000/TorrentTo115
bash fnos-native/build.sh 0.30.0 x86
# 产物：artifacts/release/Torrent115-native-0.30.0-x86.fpk
```

本机（fnOS 6.18）的 `appcenter-cli install-fpk` 对**已安装**的 micro_app 升级不生效
（命令返回 installed 但不替换 `@appcenter/<app>/server`）。本机部署采用等价方式：
停止应用 → 用新 fpk 的 `server/`、`ui/` 覆盖 `@appcenter/torrent115/` →
清 `server/__pycache__` → 更新 `/var/apps/torrent115/manifest` 版本 → 启动。
全新安装仍使用 `appcenter-cli install-fpk`（或应用中心手动安装）。

> 用 rsync 覆盖 `.py` 后务必删除 `@appcenter/torrent115/server/__pycache__`：
> rsync 保留源文件旧 mtime，会让更早编译的 `.pyc` 显得“更新”而被误用。

## 前端升级注意（避免 iframe 空屏）

fnOS 应用窗口是 iframe，加载 `index.html` 后按其中带 hash 的 `assets/index-<hash>.js` 取资源。
若升级时**直接整体替换 `assets/` 目录**，旧的 `index-<hash>.js` 会被删掉：
浏览器/iframe 若缓存了旧 `index.html`，就会去请求已被删除的旧 hash → 404 → **整个页面空屏**。

对策（部署时二选一）：

1. **保留旧资源**：`cp -n` 合并而不是 `rm -rf assets`，让新旧 hash 的 chunk 同时存在；
2. 部署后让用户**重新打开窗口 / ⌘R 强刷**（`index.html` 已设 `Cache-Control: no-cache`，
   强刷后会拿到新 index 引用新 hash）。

诊断空屏是否为该原因：查 `/usr/trim/nginx/logs/access.log` 里
`/app/torrent115/static/assets/index-<旧hash>.js` 是否 404。
