import { useState, useEffect, useRef } from 'react';
import { wristbandAPI, returnRecordAPI } from '../api.js';
import { useToast } from '../context/ToastContext.jsx';
import dayjs from 'dayjs';
import WristbandTimeline from '../components/WristbandTimeline.jsx';
import { getStatusLabel, renderStatusBadge } from '../domainLabels.jsx';

export default function ReturnConfirm() {
  const { showToast } = useToast();
  const [activeTab, setActiveTab] = useState('return');
  const [wristbandInfo, setWristbandInfo] = useState(null);
  const [checking, setChecking] = useState(false);
  const serialRef = useRef(null);
  const [pending, setPending] = useState([]);
  const [pendingOverdueMap, setPendingOverdueMap] = useState({});

  const [form, setForm] = useState({
    serial_number: '',
    condition: '完好',
    remark: '',
    return_location: '',
  });
  const [timelineSerial, setTimelineSerial] = useState(null);

  useEffect(() => {
    if (activeTab === 'confirm') loadPending();
  }, [activeTab]);

  const loadPending = async () => {
    try {
      const res = await returnRecordAPI.list({ confirmed: false });
      setPending(res.data);
      const overdueMap = {};
      for (const r of res.data) {
        if (r.serial_number) {
          try {
            const wbRes = await wristbandAPI.get(r.serial_number);
            if (wbRes.data.is_overdue) {
              overdueMap[r.id] = wbRes.data.days_overdue;
            }
          } catch (e) {}
        }
      }
      setPendingOverdueMap(overdueMap);
    } catch (e) { console.error(e); }
  };

  const handleSerialBlur = async () => {
    const sn = form.serial_number.trim();
    if (!sn) { setWristbandInfo(null); return; }
    setChecking(true);
    try {
      const res = await wristbandAPI.get(sn);
      setWristbandInfo(res.data);
    } catch (e) {
      setWristbandInfo({ error: e.response?.data?.detail || '凭证不存在' });
    } finally {
      setChecking(false);
    }
  };

  const canReturn = wristbandInfo && !wristbandInfo.error &&
    (wristbandInfo.status === '已发放' || wristbandInfo.status === '异常观察');

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!canReturn) {
      showToast(wristbandInfo?.error || `当前状态「${getStatusLabel(wristbandInfo?.status)}」无法执行离场复核`, 'error');
      return;
    }
    try {
      const data = { ...form };
      Object.keys(data).forEach(k => { if (data[k] === '') delete data[k]; });
      await wristbandAPI.return(data);
      showToast('离场登记成功，等待二次复核', 'success');
      setForm({ serial_number: '', condition: '完好', remark: '', return_location: form.return_location });
      setWristbandInfo(null);
      setTimeout(() => serialRef.current?.focus(), 100);
    } catch (e) {
      showToast(e.response?.data?.detail || '离场登记失败', 'error');
    }
  };

  const handleConfirm = async (record) => {
    const remark = prompt('请输入确认备注（可选）：');
    if (remark === null) return;
    try {
      await wristbandAPI.confirmReturn({ return_record_id: record.id, remark: remark || undefined });
      showToast('离场闭环确认完成', 'success');
      loadPending();
    } catch (e) {
      showToast(e.response?.data?.detail || '确认失败', 'error');
    }
  };

  const getConditionBadge = (c) => {
    const map = {
      '完好': 'badge-green', '轻微磨损': 'badge-yellow',
      '损坏': 'badge-orange', '遗失': 'badge-red'
    };
    return <span className={`badge ${map[c] || 'badge-gray'}`}>{c}</span>;
  };

  return (
    <div>
      <div className="page-header">
        <h1>离场复核</h1>
        <p>登记电子腕带离场状态，并由管理员完成二次复核与撤防闭环</p>
      </div>

      <div className="tabs">
        <button className={`tab ${activeTab === 'return' ? 'active' : ''}`} onClick={() => setActiveTab('return')}>🛰️ 离场登记</button>
        <button className={`tab ${activeTab === 'confirm' ? 'active' : ''}`} onClick={() => setActiveTab('confirm')}>
          ⏳ 待复核清单
          {pending.length > 0 && <span className="badge badge-red" style={{ marginLeft: 8 }}>{pending.length}</span>}
        </button>
      </div>

      {activeTab === 'return' && (
        <div className="grid grid-2">
          <div className="card">
            <div className="card-title"><span>电子腕带离场登记表</span></div>
            <form onSubmit={handleSubmit}>
              <div className="alert alert-info">
                ℹ️ 登记后状态会进入「待离场复核」，需要管理员确认后才算完成撤防。
                若腕带损坏或遗失，复核后会自动转入「风险观察」。
              </div>
              <div className="form-group">
                <label>凭证编号 <span className="required">*</span></label>
                <input
                  ref={serialRef}
                  value={form.serial_number}
                  onChange={e => { setForm({ ...form, serial_number: e.target.value }); setWristbandInfo(null); }}
                  onBlur={handleSerialBlur}
                  placeholder="扫描或输入凭证编号"
                  autoFocus
                />
                {checking && <div style={{ fontSize: 12, color: 'var(--text-light)', marginTop: 4 }}>正在校验...</div>}
                {wristbandInfo?.error && (
                  <div className="alert alert-error" style={{ marginTop: 10, padding: 10 }}>❌ {wristbandInfo.error}</div>
                )}
                {wristbandInfo && !wristbandInfo.error && (
                  <div className={`alert ${canReturn ? 'alert-success' : 'alert-warning'}`} style={{ marginTop: 10, padding: 10 }}>
                    <div style={{ marginBottom: 6, fontWeight: 600, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span>{canReturn ? '✅ 可以执行离场登记' : '⚠️ 当前不满足离场条件'}</span>
                      <button className="btn btn-sm btn-secondary" onClick={(e) => { e.preventDefault(); setTimelineSerial(wristbandInfo.serial_number); }}>
                        📋 查看记录
                      </button>
                    </div>
                    <div style={{ fontSize: 13, lineHeight: 1.8 }}>
                      任务：<strong>{wristbandInfo.batch_code}</strong><br />
                      当前持有人：<strong>{wristbandInfo.recipient_name || '未知'}</strong>
                      {wristbandInfo.recipient_phone && ` (${wristbandInfo.recipient_phone})`}<br />
                      状态：{renderStatusBadge(wristbandInfo.status)}
                      {wristbandInfo.abnormal_flag && <span className="badge badge-red" style={{ marginLeft: 6 }}>风险</span>}
                      <br />
                      授权时间：{wristbandInfo.issued_at ? dayjs(wristbandInfo.issued_at).format('YYYY-MM-DD HH:mm') : '-'}
                      &nbsp;&nbsp;计划撤防：{wristbandInfo.expected_return_date || '-'}
                      {wristbandInfo.is_overdue && (
                        <span className={`badge ${wristbandInfo.days_overdue > 7 ? 'badge-red' : 'badge-orange'}`} style={{ marginLeft: 6 }}>
                          逾期{wristbandInfo.days_overdue}天
                        </span>
                      )}
                      {!wristbandInfo.is_overdue && wristbandInfo.expected_return_date && dayjs(wristbandInfo.expected_return_date).isBefore(dayjs(), 'day') && (
                        <span className="badge badge-red" style={{ marginLeft: 6 }}>逾期</span>
                      )}
                    </div>
                  </div>
                )}
              </div>

              <div className="form-row">
                <div className="form-group">
                  <label>凭证状况 <span className="required">*</span></label>
                  <select value={form.condition} onChange={e => setForm({ ...form, condition: e.target.value })}>
                    <option value="完好">完好</option>
                    <option value="轻微磨损">轻微磨损</option>
                    <option value="损坏">损坏</option>
                    <option value="遗失">遗失（未归还）</option>
                  </select>
                </div>
                <div className="form-group">
                  <label>离场点位</label>
                  <input value={form.return_location} onChange={e => setForm({ ...form, return_location: e.target.value })} placeholder="如 西侧撤离通道" />
                </div>
              </div>

              <div className="form-group">
                <label>复核说明</label>
                <textarea value={form.remark} onChange={e => setForm({ ...form, remark: e.target.value })} placeholder="如 提前离场、腕带外观异常等"></textarea>
              </div>

              <button type="submit" className="btn btn-success btn-lg" style={{ width: '100%' }} disabled={!canReturn}>
                🛰️ 提交离场登记
              </button>
            </form>
          </div>

          <div className="card">
            <div className="card-title"><span>📌 离场闭环说明</span></div>
            <div style={{ lineHeight: 2, fontSize: 14 }}>
              <div className="alert alert-warning" style={{ marginTop: 0 }}>
                <strong>🔄 两阶段撤防机制：</strong>
              </div>
              <div style={{ marginTop: 16 }}>
                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, marginBottom: 20 }}>
                  <div style={{
                    width: 32, height: 32, borderRadius: '50%',
                    background: 'var(--primary)', color: 'white',
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    fontWeight: 700, flexShrink: 0
                  }}>1</div>
                  <div>
                    <div style={{ fontWeight: 600 }}>值守员提交离场登记</div>
                    <div style={{ color: 'var(--text-light)', fontSize: 13 }}>
                      扫描凭证并记录状况。系统状态进入「待离场复核」
                    </div>
                  </div>
                </div>
                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12 }}>
                  <div style={{
                    width: 32, height: 32, borderRadius: '50%',
                    background: 'var(--success)', color: 'white',
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    fontWeight: 700, flexShrink: 0
                  }}>2</div>
                  <div>
                    <div style={{ fontWeight: 600 }}>管理员完成撤防闭环</div>
                    <div style={{ color: 'var(--text-light)', fontSize: 13 }}>
                      核实离场记录。完好→「已撤防」；损坏/遗失→「风险观察」并追加风险类型
                    </div>
                  </div>
                </div>
              </div>

              <hr style={{ margin: '24px 0', borderColor: 'var(--border)' }} />

              <div className="alert alert-info" style={{ marginTop: 0 }}>
                <strong>💡 状况说明：</strong>
              </div>
              <ul style={{ paddingLeft: 20, marginTop: 12 }}>
                <li style={{ marginBottom: 6 }}><strong>完好：</strong>凭证正常撤防，状态变为「已撤防」</li>
                <li style={{ marginBottom: 6 }}><strong>轻微磨损：</strong>腕带有使用痕迹但仍可再次启用</li>
                <li style={{ marginBottom: 6 }}><strong>损坏：</strong>凭证无法继续使用，转入风险观察</li>
                <li style={{ marginBottom: 6 }}><strong>遗失：</strong>未完成实物回收，转入风险观察并记录缺失链路</li>
              </ul>
            </div>
          </div>
        </div>
      )}

      {activeTab === 'confirm' && (
        <div className="card">
          {pending.length === 0 ? (
            <div className="empty">
              <div className="empty-icon">🎉</div>
              <div>暂无待复核的离场记录，所有撤防流程已闭环</div>
            </div>
          ) : (
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>凭证编号</th>
                    <th>登记人</th>
                    <th>离场点位</th>
                    <th>状况</th>
                    <th>逾期状态</th>
                    <th>登记时间</th>
                    <th>备注</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {pending.map(r => (
                    <tr key={r.id} style={pendingOverdueMap[r.id] ? { background: '#fff7ed' } : {}}>
                      <td style={{ fontFamily: 'monospace', fontWeight: 500 }}>{r.serial_number}</td>
                      <td>{r.return_person_name || '-'}</td>
                      <td>{r.return_location || '-'}</td>
                      <td>{getConditionBadge(r.condition)}</td>
                      <td>
                        {pendingOverdueMap[r.id] ? (
                          <span className={`badge ${pendingOverdueMap[r.id] > 7 ? 'badge-red' : 'badge-orange'}`}>
                            逾期{pendingOverdueMap[r.id]}天
                          </span>
                        ) : (
                          <span style={{ color: 'var(--text-light)', fontSize: 12 }}>-</span>
                        )}
                      </td>
                      <td>{dayjs(r.returned_at).format('YYYY-MM-DD HH:mm')}</td>
                      <td style={{ fontSize: 12, color: 'var(--text-light)' }}>{r.remark || '-'}</td>
                      <td>
                        <div style={{ display: 'flex', gap: 6 }}>
                          <button className="btn btn-sm btn-secondary" onClick={() => setTimelineSerial(r.serial_number)}>
                            📋 记录
                          </button>
                          <button className="btn btn-sm btn-success" onClick={() => handleConfirm(r)}>
                            ✅ 完成复核
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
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
