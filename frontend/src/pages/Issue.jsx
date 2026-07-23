import { useState, useEffect, useRef } from 'react';
import { wristbandAPI, batchAPI, colorRuleAPI, issueRecordAPI } from '../api.js';
import { useToast } from '../context/ToastContext.jsx';
import dayjs from 'dayjs';
import WristbandTimeline from '../components/WristbandTimeline.jsx';
import { renderStatusBadge } from '../domainLabels.jsx';

export default function Issue() {
  const { showToast } = useToast();
  const [activeTab, setActiveTab] = useState('issue');
  const [batches, setBatches] = useState([]);
  const [colors, setColors] = useState([]);
  const [wristbandInfo, setWristbandInfo] = useState(null);
  const [checking, setChecking] = useState(false);
  const serialRef = useRef(null);

  const [form, setForm] = useState({
    serial_number: '',
    recipient_name: '',
    recipient_phone: '',
    recipient_id_card: '',
    expected_return_date: '',
    remark: '',
    issue_location: '',
  });

  const [records, setRecords] = useState([]);
  const [filterBatch, setFilterBatch] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [timelineSerial, setTimelineSerial] = useState(null);

  useEffect(() => {
    loadSelectData();
  }, []);

  useEffect(() => {
    if (activeTab === 'history') loadRecords();
  }, [activeTab, filterBatch, dateFrom, dateTo]);

  const loadSelectData = async () => {
    const [b, c] = await Promise.all([batchAPI.list(), colorRuleAPI.list()]);
    setBatches(b.data);
    setColors(c.data);
  };

  const loadRecords = async () => {
    try {
      const params = {};
      if (filterBatch) params.batch_id = filterBatch;
      if (dateFrom) params.date_from = dateFrom;
      if (dateTo) params.date_to = dateTo;
      const res = await issueRecordAPI.list(params);
      setRecords(res.data);
    } catch (e) { console.error(e); }
  };

  const handleSerialBlur = async () => {
    const sn = form.serial_number.trim();
    if (!sn) {
      setWristbandInfo(null);
      return;
    }
    setChecking(true);
    try {
      const res = await wristbandAPI.get(sn);
      setWristbandInfo(res.data);
      if (res.data.expected_return_date && !form.expected_return_date) {
        setForm(f => ({ ...f, expected_return_date: res.data.expected_return_date }));
      }
    } catch (e) {
      setWristbandInfo({ error: e.response?.data?.detail || '凭证不存在' });
    } finally {
      setChecking(false);
    }
  };

  const canIssue = wristbandInfo && !wristbandInfo.error && wristbandInfo.status !== '已发放' &&
    wristbandInfo.status !== '异常观察' && wristbandInfo.status !== '停用';

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!canIssue) {
      showToast(wristbandInfo?.error || '该凭证当前不可执行授权', 'error');
      return;
    }
    if (!form.recipient_name) {
      showToast('请输入当前持有人姓名', 'warning');
      return;
    }
    try {
      const data = { ...form };
      Object.keys(data).forEach(k => { if (data[k] === '') delete data[k]; });
      await wristbandAPI.issue(data);
      showToast(`授权成功！凭证 ${form.serial_number} 已进入通行状态`, 'success');
      setForm({ serial_number: '', recipient_name: '', recipient_phone: '', recipient_id_card: '', expected_return_date: form.expected_return_date, remark: '', issue_location: form.issue_location });
      setWristbandInfo(null);
      setTimeout(() => serialRef.current?.focus(), 100);
    } catch (e) {
      showToast(e.response?.data?.detail || '授权失败', 'error');
    }
  };

  const getColorHex = (c) => colors.find(x => x.color === c)?.color_hex || '#6B7280';

  return (
    <div>
      <div className="page-header">
        <h1>准入授权</h1>
        <p>扫描电子腕带并登记当前持有人，完成高敏区域通行授权</p>
      </div>

      <div className="tabs">
        <button className={`tab ${activeTab === 'issue' ? 'active' : ''}`} onClick={() => setActiveTab('issue')}>🛂 授权登记</button>
        <button className={`tab ${activeTab === 'history' ? 'active' : ''}`} onClick={() => setActiveTab('history')}>📋 授权记录</button>
      </div>

      {activeTab === 'issue' && (
        <div className="grid grid-2">
          <div className="card">
            <div className="card-title"><span>电子腕带授权登记表</span></div>
            <form onSubmit={handleSubmit}>
              <div className="alert alert-info">
                ℹ️ 输入凭证编号后将自动校验：是否存在、是否重复授权、是否处于风险观察、权限颜色是否与任务规则匹配
              </div>
              <div className="form-group">
                <label>凭证编号 <span className="required">*</span></label>
                <input
                  ref={serialRef}
                  value={form.serial_number}
                  onChange={e => { setForm({ ...form, serial_number: e.target.value }); setWristbandInfo(null); }}
                  onBlur={handleSerialBlur}
                  placeholder="扫描或输入凭证编号，如 WB000001"
                  autoFocus
                />
                {checking && <div style={{ fontSize: 12, color: 'var(--text-light)', marginTop: 4 }}>正在校验...</div>}
                {wristbandInfo?.error && (
                  <div className="alert alert-error" style={{ marginTop: 10, padding: 10 }}>❌ {wristbandInfo.error}</div>
                )}
                {wristbandInfo && !wristbandInfo.error && (
                  <div className={`alert ${canIssue ? 'alert-success' : 'alert-warning'}`} style={{ marginTop: 10, padding: 10 }}>
                    <div style={{ marginBottom: 6, fontWeight: 600, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span>{canIssue ? '✅ 校验通过，可以授权' : '⚠️ 校验不通过'}</span>
                      <button className="btn btn-sm btn-secondary" onClick={(e) => { e.preventDefault(); setTimelineSerial(wristbandInfo.serial_number); }}>
                        📋 查看记录
                      </button>
                    </div>
                    <div style={{ fontSize: 13, lineHeight: 1.8 }}>
                      任务：<strong>{wristbandInfo.batch_code}</strong> {wristbandInfo.batch_name && `(${wristbandInfo.batch_name})`}<br />
                      颜色：<span className="color-tag"><span className="color-dot" style={{ background: getColorHex(wristbandInfo.color) }}></span>{wristbandInfo.color}</span>
                      &nbsp;&nbsp;状态：{renderStatusBadge(wristbandInfo.status)}<br />
                      点位：{wristbandInfo.cabinet_code || '-'} &nbsp;&nbsp; 责任人：{wristbandInfo.responsible_person_name || '-'}
                    </div>
                  </div>
                )}
              </div>

              <div className="form-row">
                <div className="form-group">
                  <label>当前持有人 <span className="required">*</span></label>
                  <input value={form.recipient_name} onChange={e => setForm({ ...form, recipient_name: e.target.value })} placeholder="请输入姓名" />
                </div>
                <div className="form-group">
                  <label>联系电话</label>
                  <input value={form.recipient_phone} onChange={e => setForm({ ...form, recipient_phone: e.target.value })} placeholder="手机号" />
                </div>
              </div>
              <div className="form-row">
                <div className="form-group">
                  <label>证件号</label>
                  <input value={form.recipient_id_card} onChange={e => setForm({ ...form, recipient_id_card: e.target.value })} placeholder="可选" />
                </div>
                <div className="form-group">
                  <label>计划撤防日期</label>
                  <input type="date" value={form.expected_return_date} onChange={e => setForm({ ...form, expected_return_date: e.target.value })} />
                </div>
              </div>
              <div className="form-row">
                <div className="form-group">
                  <label>授权点位</label>
                  <input value={form.issue_location} onChange={e => setForm({ ...form, issue_location: e.target.value })} placeholder="如 北门一号闸机" />
                </div>
                <div className="form-group">
                  <label>风控备注</label>
                  <input value={form.remark} onChange={e => setForm({ ...form, remark: e.target.value })} placeholder="如 陪同进入、临时放行等" />
                </div>
              </div>

              <button type="submit" className="btn btn-success btn-lg" style={{ width: '100%' }} disabled={!canIssue}>
                🛂 确认通行授权
              </button>
            </form>
          </div>

          <div className="card">
            <div className="card-title"><span>📌 授权规则说明</span></div>
            <div style={{ lineHeight: 2, fontSize: 14, color: 'var(--text)' }}>
              <div className="alert alert-warning" style={{ marginTop: 0 }}>
                <strong>🔒 系统校验规则：</strong>
              </div>
              <ul style={{ paddingLeft: 20, marginTop: 12 }}>
                <li style={{ marginBottom: 8 }}>
                  <strong>重复授权拦截：</strong>
                  已处于通行状态的腕带不能重复授权
                </li>
                <li style={{ marginBottom: 8 }}>
                  <strong>颜色权限校验：</strong>
                  若任务指定了颜色规则，腕带颜色必须匹配
                </li>
                <li style={{ marginBottom: 8 }}>
                  <strong>风险观察拦截：</strong>
                  处于风险观察的凭证不得再次授权进入核心区
                </li>
                <li style={{ marginBottom: 8 }}>
                  <strong>停用拦截：</strong>
                  冻结停用状态的凭证无法授权
                </li>
              </ul>
              <hr style={{ margin: '20px 0', borderColor: 'var(--border)' }} />
              <div className="alert alert-info" style={{ marginTop: 0 }}>
                <strong>💡 操作建议：</strong>
              </div>
              <ul style={{ paddingLeft: 20, marginTop: 12 }}>
                <li style={{ marginBottom: 8 }}>使用扫码枪扫描凭证编号效率更高</li>
                <li style={{ marginBottom: 8 }}>必填项：凭证编号 + 当前持有人</li>
                <li style={{ marginBottom: 8 }}>计划撤防日期为空时使用任务默认值</li>
                <li style={{ marginBottom: 8 }}>授权完成后系统自动跳回编号输入框</li>
              </ul>
            </div>

            <div style={{ marginTop: 24 }}>
              <div className="card-title" style={{ marginBottom: 12, fontSize: 16 }}><span>🏷️ 通行颜色含义速查</span></div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                {colors.map(c => (
                  <span key={c.id} className="chip" style={{ background: getColorHex(c.color) + '20', color: c.color_hex, border: `1px solid ${c.color_hex}40` }}>
                    <span className="color-dot" style={{ background: c.color_hex }}></span>
                    &nbsp;{c.color}{c.meaning && ` - ${c.meaning}`}
                  </span>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}

      {activeTab === 'history' && (
        <>
          <div className="filter-bar">
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>任务批次</label>
              <select value={filterBatch} onChange={e => setFilterBatch(e.target.value)}>
                <option value="">全部</option>
                {batches.map(b => <option key={b.id} value={b.id}>{b.batch_code}</option>)}
              </select>
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>开始日期</label>
              <input type="date" value={dateFrom} onChange={e => setDateFrom(e.target.value)} />
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>结束日期</label>
              <input type="date" value={dateTo} onChange={e => setDateTo(e.target.value)} />
            </div>
            <button className="btn btn-secondary" onClick={() => { setFilterBatch(''); setDateFrom(''); setDateTo(''); }}>重置</button>
          </div>
          <div className="card">
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>凭证编号</th>
                    <th>当前持有人</th>
                    <th>联系电话</th>
                    <th>授权人</th>
                    <th>授权点位</th>
                    <th>授权时间</th>
                    <th>计划撤防</th>
                    <th>风控备注</th>
                  </tr>
                </thead>
                <tbody>
                  {records.map(r => (
                    <tr key={r.id}>
                      <td style={{ fontFamily: 'monospace' }}>{r.serial_number}</td>
                      <td style={{ fontWeight: 500 }}>{r.recipient_name}</td>
                      <td>{r.recipient_phone || '-'}</td>
                      <td>{r.issue_person_name || '-'}</td>
                      <td>{r.issue_location || '-'}</td>
                      <td>{dayjs(r.issued_at).format('YYYY-MM-DD HH:mm')}</td>
                      <td>{r.expected_return_date || '-'}</td>
                      <td style={{ fontSize: 12, color: 'var(--text-light)' }}>{r.remark || '-'}</td>
                    </tr>
                  ))}
                  {records.length === 0 && (
                    <tr><td colSpan="8" className="empty"><div className="empty-icon">📋</div>暂无授权记录</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {timelineSerial && (
        <WristbandTimeline
          serialNumber={timelineSerial}
          onClose={() => setTimelineSerial(null)}
        />
      )}
    </div>
  );
}
