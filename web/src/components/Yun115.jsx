import React, { useEffect, useState } from 'react';
import { Breadcrumb, Button, Empty, Form, Input, Modal, Progress, Space, Switch, Table, Tabs, Tag, Tooltip, Typography, message } from 'antd';
import { ApiOutlined, CopyOutlined, DownloadOutlined, FileOutlined, FolderOutlined, FontSizeOutlined, PlayCircleOutlined, ReloadOutlined } from '@ant-design/icons';
import { api, APP_BASE } from '../api.js';
import { pickFolder } from '../lib/host.js';

function size(n) {
  if (!n) return '-';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0, v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i += 1; }
  return `${v.toFixed(i ? 1 : 0)} ${u[i]}`;
}
function when(ts) {
  if (!ts) return '-';
  if (typeof ts === 'string') return ts;
  return new Date(ts * 1000).toLocaleString();
}

const EMPTY_WEBDAV = { enabled: false, user: 'fnos', root_cid: '', port: 8099, upload_conc: 1, download_conc: 1, download_dir: '' };

function WebdavMountModal({ open, onClose }) {
  const [form, setForm] = useState(EMPTY_WEBDAV);
  const [password, setPassword] = useState('');
  const [hasPassword, setHasPassword] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [davUrl, setDavUrl] = useState('');
  const [savedPort, setSavedPort] = useState(8099);

  useEffect(() => {
    if (!open) return;
    setPassword('');
    api('/api/config').then(cfg => {
      setForm({
        enabled: !!cfg.webdav_enabled, user: cfg.webdav_user || 'fnos',
        root_cid: cfg.webdav_root_cid || '', port: cfg.webdav_port || 8099,
        upload_conc: cfg.upload_concurrency || 1, download_conc: cfg.download_concurrency || 1,
        download_dir: cfg.download_dir || '',
      });
      setSavedPort(cfg.webdav_port || 8099);
      setHasPassword(!!cfg.has_webdav_password);
    }).catch(e => message.error(e.message || '读取配置失败'));
    api('/api/webdav/info').then(r => setDavUrl(r.url || '')).catch(() => setDavUrl(''));
  }, [open]);

  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));
  const davHost = davUrl ? davUrl.replace(/^https?:\/\//, '').replace(/:\d+\/.*$/, '') : '';
  const previewUrl = davHost ? `http://${davHost}:${form.port || 8099}/dav` : '';
  const save = async () => {
    if (!/^\d+$/.test(String(form.port)) || +form.port < 1 || +form.port > 65535) {
      message.error('端口必须是 1–65535 的数字'); return;
    }
    setSaving(true);
    try {
      const body = {
        webdav_enabled: form.enabled, webdav_user: form.user, webdav_root_cid: form.root_cid,
        webdav_port: +form.port, upload_concurrency: +form.upload_conc,
        download_concurrency: +form.download_conc, download_dir: form.download_dir,
      };
      if (password) body.webdav_password = password;
      await api('/api/config', { method: 'POST', body });
      setHasPassword(hasPassword || !!password);
      setPassword('');
      message.success(form.port !== savedPort
        ? `已保存。端口改为 ${form.port}，需重启应用后生效`
        : 'WebDAV 挂载配置已保存');
      onClose();
    } catch (e) { message.error(e.message || '保存失败'); }
    setSaving(false);
  };
  const test = async () => {
    setTesting(true);
    try {
      const r = await api('/api/webdav/test');
      if (r.ok) message.success(`WebDAV 正常，根目录「${r.root_name}」共 ${r.children} 项`);
      else message.error(r.error || '测试失败');
    } catch (e) { message.error(e.message || '测试失败'); }
    setTesting(false);
  };
  const copyUrl = () => {
    if (!previewUrl) { message.warning('地址尚未加载'); return; }
    navigator.clipboard?.writeText(previewUrl).then(() => message.success('已复制地址'))
      .catch(() => message.info(previewUrl));
  };

  return (
    <Modal open={open} onCancel={onClose} title="115 挂载为 WebDAV" width={560}
      okText="保存" confirmLoading={saving} onOk={save}>
      <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
        把 115 网盘挂载为 WebDAV，供飞牛「备份 → 选择备份目的地 → WebDAV」或「文件管理 → 远程挂载」使用。
      </Typography.Paragraph>
      <Form layout="vertical">
        <Form.Item label="启用 WebDAV 挂载">
          <Switch checked={form.enabled} onChange={v => set('enabled', v)} />
        </Form.Item>
        <Form.Item label="挂载根目录 CID（留空 = 115 根目录；填某个目录 CID 则只暴露该目录）">
          <Input value={form.root_cid} onChange={e => set('root_cid', e.target.value)} placeholder="留空 = 根目录" />
        </Form.Item>
        <Form.Item label="端口（修改后需重启应用生效）" extra="飞牛备份/远程挂载时，服务器地址填 http://NAS的IP:此端口">
          <Input value={form.port} onChange={e => set('port', e.target.value)} placeholder="8099" />
        </Form.Item>
        <Form.Item label="WebDAV 用户名">
          <Input value={form.user} onChange={e => set('user', e.target.value)} placeholder="fnos" />
        </Form.Item>
        <Form.Item label={`WebDAV 密码${hasPassword ? '（已配置，留空＝不修改）' : ''}`}>
          <Input.Password value={password} onChange={e => setPassword(e.target.value)}
            placeholder={hasPassword ? '已配置，留空＝不修改' : '为飞牛备份连接设置密码'}
            visibilityToggle={{
              visible: !!password,
              onVisibleChange: async visible => {
                if (!visible) { setPassword(''); return; }
                // 配置接口只返回 has_webdav_password，明文按需从 secrets 拉取
                const r = await api('/api/secrets?name=webdav');
                setPassword(r.value || '');
              },
            }} />
        </Form.Item>
        <Form.Item label="上传并发（1–4，默认 1；调大更快但更易触发 115 频控）">
          <Input value={form.upload_conc} onChange={e => set('upload_conc', e.target.value)} placeholder="1" />
        </Form.Item>
        <Form.Item label="下载并发（1–4，默认 1）">
          <Input value={form.download_conc} onChange={e => set('download_conc', e.target.value)} placeholder="1" />
        </Form.Item>
        <Form.Item label="默认下载目录（「下载到本地」的保存位置）">
          <Space.Compact style={{ width: '100%' }}>
            <Input value={form.download_dir} onChange={e => set('download_dir', e.target.value)} placeholder="/vol1/1000/Downloads" />
            <Button onClick={async () => { const r = await pickFolder('选择下载目录'); if (r.path) set('download_dir', r.path); else if (r.error) message.warning(r.error); }}>选择</Button>
          </Space.Compact>
        </Form.Item>
        <Form.Item label="连接地址（飞牛备份 / 远程挂载填写）">
          <Space.Compact style={{ width: '100%' }}>
            <Input value={previewUrl} readOnly />
            <Button icon={<CopyOutlined />} onClick={copyUrl}>复制</Button>
          </Space.Compact>
        </Form.Item>
        <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
          飞牛里：服务器地址填 <Typography.Text code>{davHost}:{form.port || 8099}</Typography.Text>，
          路径填 <Typography.Text code>/dav</Typography.Text>，用户名 / 密码用上面设置的。
          写入会先落本地缓存，再分片上传到 115。
        </Typography.Paragraph>
        <Button icon={<ApiOutlined />} onClick={test} loading={testing}>测试连接</Button>
      </Form>
    </Modal>
  );
}

export default function Yun115() {
  const [tab, setTab] = useState('files');
  const [files, setFiles] = useState([]);
  const [stack, setStack] = useState([{ cid: '0', name: '根目录' }]);
  const [tasks, setTasks] = useState([]);
  const [uploads, setUploads] = useState([]);
  const [renameOpen, setRenameOpen] = useState(false);
  const [renameItems, setRenameItems] = useState([]);
  const [renaming, setRenaming] = useState(false);
  const [loading, setLoading] = useState(false);
  const [webdavOpen, setWebdavOpen] = useState(false);
  const [downloads, setDownloads] = useState([]);
  const [selected, setSelected] = useState([]);
  const [dlOpen, setDlOpen] = useState(false);
  const [dlDest, setDlDest] = useState('');
  const [dlDirCfg, setDlDirCfg] = useState('');

  const loadFiles = async cid => {
    setLoading(true);
    try {
      const r = await api('/api/115/files?cid=' + encodeURIComponent(cid));
      if (!r.ok) throw new Error(r.error || '读取失败');
      setFiles(r.files || []);
    } catch (e) { message.error(e.message || '读取 115 文件失败'); }
    setLoading(false);
  };
  const loadOffline = async () => {
    setLoading(true);
    try {
      const r = await api('/api/115/offline');
      if (!r.ok) throw new Error(r.error || '读取失败');
      setTasks(r.tasks || []);
    } catch (e) { message.error(e.message || '读取离线任务失败'); }
    setLoading(false);
  };
  useEffect(() => { loadFiles('0'); }, []);
  const loadUploads = async () => {
    try {
      const r = await api('/api/115/uploads');
      setUploads(r.uploads || []);
    } catch { /* ignore */ }
  };
  useEffect(() => { if (tab === 'offline') loadOffline(); }, [tab]);
  useEffect(() => { if (tab !== 'uploads') return; loadUploads(); const t = setInterval(loadUploads, 2000); return () => clearInterval(t); }, [tab]);

  const loadDownloads = async () => {
    try {
      const r = await api('/api/115/downloads');
      setDownloads(r.tasks || []);
      if (r.dest !== undefined) setDlDirCfg(r.dest || '');
    } catch { /* ignore */ }
  };
  useEffect(() => {
    if (tab !== 'downloads') return;
    loadDownloads();
    const t = setInterval(loadDownloads, 2000);
    return () => clearInterval(t);
  }, [tab]);

  const openDownloadDialog = () => {
    if (!selected.length) { message.warning('先在文件列表勾选要下载的文件'); return; }
    setDlDest(dlDirCfg);
    setDlOpen(true);
  };
  const submitDownloads = async () => {
    if (!dlDest.trim()) { message.error('请填写下载目录'); return; }
    try {
      const items = selected.map(f => ({ pickcode: f.pick_code, name: f.name, size: f.size, is_dir: f.is_dir }));
      const r = await api('/api/115/downloads', { method: 'POST', body: { items, dest: dlDest.trim() } });
      if (!r.ok) { message.error(r.error || '提交失败'); return; }
      message.success(`已加入 ${r.ids.length} 个下载任务`);
      setSelected([]);
      setDlOpen(false);
      setTab('downloads');
    } catch (e) { message.error(e.message || '提交失败'); }
  };
  const cancelDownload = async id => {
    try { await api('/api/115/downloads/cancel', { method: 'POST', body: { id } }); loadDownloads(); }
    catch (e) { message.error(e.message || '取消失败'); }
  };

  const enter = row => {
    if (!row.is_dir) return;
    const next = [...stack, { cid: row.id, name: row.name }];
    setStack(next); loadFiles(row.id);
  };
  const jump = i => {
    const next = stack.slice(0, i + 1);
    setStack(next); loadFiles(next[next.length - 1].cid);
  };

  const VIDEO_EXT = /\.(mkv|mp4|avi|ts|m2ts|mov|wmv|flv|webm)$/i;
  const playable = r => !r.is_dir && VIDEO_EXT.test(r.name || '') && r.pick_code;
  const play = r => window.open(`${APP_BASE}/api/115/play?pc=${encodeURIComponent(r.pick_code)}`, '_blank');
  const fixSubs = async r => {
    const hide = message.loading('检测字幕中…', 0);
    try {
      const res = await api('/api/subs/fix', { method: 'POST', body: {
        pickcode: r.pick_code, cid: stack[stack.length - 1].cid, name: r.name,
        meta: { title: r.name.replace(VIDEO_EXT, '') },
      } });
      hide();
      const item = (res.results || [])[0];
      if (!res.ok) message.error(res.error || '处理失败');
      else if (item) message.info(item.detail);
    } catch (e) { hide(); message.error(e.message || '处理失败'); }
  };

  const planRename = async () => {
    setRenaming(true);
    try {
      const r = await api('/api/rename/cloud/plan', { method: 'POST', body: { cid: stack[stack.length - 1].cid } });
      if (!r.ok) message.error(r.error || '读取失败');
      else { setRenameItems(r.items || []); setRenameOpen(true); }
    } catch (e) { message.error(e.message || '读取失败'); }
    setRenaming(false);
  };

  const applyRename = async () => {
    setRenaming(true);
    try {
      const r = await api('/api/rename/cloud/apply', { method: 'POST', body: {
        cid: stack[stack.length - 1].cid, items: renameItems,
      } });
      if (!r.ok) message.error(r.error || '失败');
      else {
        const ok = (r.results || []).filter(x => x.ok).length;
        const bad = (r.results || []).filter(x => !x.ok);
        message.success(`已整理 ${ok} 个文件`);
        bad.forEach(b => message.error(`${b.src}: ${b.error}`));
        setRenameOpen(false);
        loadFiles(stack[stack.length - 1].cid);
      }
    } catch (e) { message.error(e.message || '失败'); }
    setRenaming(false);
  };

  const fileCols = [
    { title: '名称', render: (_, r) => (
      <Space>
        {r.is_dir ? <FolderOutlined style={{ color: '#faad14' }} /> : <FileOutlined />}
        <a onClick={() => enter(r)} style={{ cursor: r.is_dir ? 'pointer' : 'default' }}>{r.name}</a>
      </Space>
    ) },
    { title: '大小', width: 120, render: (_, r) => r.is_dir ? '-' : size(r.size) },
    { title: '时间', width: 190, render: (_, r) => when(r.mtime) },
    { title: '操作', width: 150, render: (_, r) => r.is_dir ? '-' : (
      <Space size={4}>
        {playable(r) ? (
          <Tooltip title="播放"><Button size="small" icon={<PlayCircleOutlined />} onClick={() => play(r)} /></Tooltip>
        ) : null}
        {playable(r) ? (
          <Tooltip title="补中文字幕"><Button size="small" icon={<FontSizeOutlined />} onClick={() => fixSubs(r)} /></Tooltip>
        ) : null}
      </Space>
    ) },
  ];
  const taskCols = [
    { title: '任务', dataIndex: 'name', ellipsis: true, render: (v, r) => (
      <div style={{ minWidth: 0 }}>
        <Typography.Text ellipsis={{ tooltip: v }} style={{ maxWidth: '100%' }}>{v}</Typography.Text>
        <div style={{ marginTop: 4 }}><Tag bordered={false}>{r.status_text || r.status}</Tag></div>
      </div>
    ) },
    { title: '进度', width: 200, render: (_, r) => <Progress percent={Math.min(100, r.percent)} size="small" /> },
    { title: '大小', width: 110, render: (_, r) => size(r.size) },
    { title: '速度', width: 110, render: (_, r) => r.rate ? size(r.rate) + '/s' : '-' },
    { title: '添加时间', width: 180, render: (_, r) => when(r.add_time) },
  ];

  const downloadCols = [
    { title: '文件', dataIndex: 'name', ellipsis: true, render: (v, r) => (
      <div style={{ minWidth: 0 }}>
        <Typography.Text ellipsis={{ tooltip: v }} style={{ maxWidth: '100%' }}>{v}</Typography.Text>
        <div style={{ marginTop: 4 }}>
          <Tag bordered={false} color={r.status === 'success' ? 'green' : r.status === 'failed' ? 'red' : r.status === 'canceled' ? 'default' : 'blue'}>
            {r.status === 'success' ? '已完成' : r.status === 'failed' ? '失败' : r.status === 'canceled' ? '已取消' : r.status === 'downloading' ? '下载中' : '排队中'}
          </Tag>
        </div>
      </div>
    ) },
    { title: '进度', width: 200, render: (_, r) => <Progress percent={Math.min(100, r.percent || 0)} size="small" /> },
    { title: '大小', width: 120, render: (_, r) => size(r.size) },
    { title: '速度', width: 110, render: (_, r) => r.status === 'downloading' && r.rate ? size(r.rate) + '/s' : '-' },
    { title: '保存位置', dataIndex: 'path', ellipsis: true, render: (v, r) => v || r.dest || '-' },
    { title: '操作', width: 90, render: (_, r) => (
      ['queued', 'downloading'].includes(r.status)
        ? <Button size="small" onClick={() => cancelDownload(r.id)}>取消</Button> : '-'
    ) },
  ];

  const uploadCols = [
    { title: '文件', dataIndex: 'name', ellipsis: true, render: (v, r) => (
      <div style={{ minWidth: 0 }}>
        <Typography.Text ellipsis={{ tooltip: v }} style={{ maxWidth: '100%' }}>{v}</Typography.Text>
        <div style={{ marginTop: 4 }}>
          <Tag bordered={false} color={r.status === 'success' ? 'green' : r.status === 'failed' ? 'red' : 'blue'}>
            {r.status === 'success' ? '上传成功' : r.status === 'failed' ? '上传失败' : '上传中'}
          </Tag>
        </div>
      </div>
    ) },
    { title: '大小', width: 120, render: (_, r) => size(r.size) },
    { title: '时间', width: 180, render: (_, r) => when(r.time) },
    { title: '错误', dataIndex: 'error', ellipsis: true, render: v => v || '-' },
  ];

  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column', padding: '16px 20px' }}>
      <Tabs activeKey={tab} onChange={setTab}
        items={[{ key: 'files', label: '文件列表' }, { key: 'offline', label: '离线下载' }, { key: 'uploads', label: '本地上传' }, { key: 'downloads', label: '下载到本地' }]}
        tabBarExtraContent={<Space>
          {tab === 'files' ? <Button onClick={planRename} loading={renaming}>整理命名</Button> : null}
          {tab === 'files' ? <Button icon={<DownloadOutlined />} onClick={openDownloadDialog} disabled={!selected.length}>下载到本地{selected.length ? `(${selected.length})` : ''}</Button> : null}
          <Button icon={<ApiOutlined />} onClick={() => setWebdavOpen(true)}>WebDAV 挂载</Button>
          <Button icon={<ReloadOutlined />} onClick={() => tab === 'files' ? loadFiles(stack[stack.length - 1].cid) : tab === 'offline' ? loadOffline() : tab === 'uploads' ? loadUploads() : loadDownloads()}>刷新</Button>
        </Space>} />
      {tab === 'files' ? (
        <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
          <Breadcrumb style={{ marginBottom: 10 }} items={stack.map((s, i) => ({
            title: <a onClick={() => jump(i)}>{s.name}</a>,
          }))} />
          <div style={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
            <Table rowKey="id" size="middle" columns={fileCols} dataSource={files} loading={loading} pagination={false}
              rowSelection={{ selectedRowKeys: selected.map(f => f.id), onChange: (_, rows) => setSelected(rows),
                getCheckboxProps: r => ({ disabled: r.is_dir }) }}
              locale={{ emptyText: <Empty description="空目录" /> }} />
          </div>
        </div>
      ) : tab === 'offline' ? (
        <div style={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
          <Table rowKey="hash" size="middle" columns={taskCols} dataSource={tasks} loading={loading} pagination={false}
            locale={{ emptyText: <Empty description="没有离线任务" /> }} />
        </div>
      ) : tab === 'uploads' ? (
        <div style={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
          <Table rowKey="name" size="middle" columns={uploadCols} dataSource={uploads} loading={loading} pagination={false}
            locale={{ emptyText: <Empty description="还没有本地上传记录" /> }} />
        </div>
      ) : (
        <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
          <div style={{ marginBottom: 10, color: '#888', fontSize: 12 }}>
            下载目录：{dlDirCfg || '未设置（提交时会提示）'}　·　同时下载数由设置里的「下载并发」控制
          </div>
          <div style={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
            <Table rowKey="id" size="middle" columns={downloadCols} dataSource={downloads} loading={loading} pagination={false}
              locale={{ emptyText: <Empty description="还没有下载任务" /> }} />
          </div>
        </div>
      )}
      <WebdavMountModal open={webdavOpen} onClose={() => setWebdavOpen(false)} />
      <Modal open={dlOpen} onCancel={() => setDlOpen(false)} title="下载到本地" width={560}
        okText="开始下载" onOk={submitDownloads}>
        <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
          已选 {selected.length} 个文件，将从 115 下载到 NAS 本地目录。
        </Typography.Paragraph>
        <Form layout="vertical">
          <Form.Item label="本地保存目录">
            <Space.Compact style={{ width: '100%' }}>
              <Input value={dlDest} onChange={e => setDlDest(e.target.value)} placeholder="/vol1/1000/Downloads" />
              <Button onClick={async () => { const r = await pickFolder('选择下载目录'); if (r.path) setDlDest(r.path); else if (r.error) message.warning(r.error); }}>选择</Button>
            </Space.Compact>
          </Form.Item>
        </Form>
      </Modal>
      <Modal open={renameOpen} onCancel={() => setRenameOpen(false)} title="整理命名（115 云端）" width={920}
        okText="应用" confirmLoading={renaming} onOk={applyRename}>
        <Table rowKey={r => r.fid} size="small" pagination={false} dataSource={renameItems}
          columns={[
            { title: '原文件', dataIndex: 'src', ellipsis: true },
            { title: '目标', dataIndex: 'dst', ellipsis: true },
            { title: '识别', width: 110, render: (_, r) => r.kind === 'tv' ? (r.season ? `${r.season} E${r.episode}` : `E${r.episode}`) : (r.year || '-') },
          ]} />
      </Modal>
    </div>
  );
}
