import { useState, useEffect, useRef } from 'react';
import { wristbandAPI, abnormalRecordAPI } from '../api.js';
import { useToast } from '../context/ToastContext.jsx';
import dayjs from 'dayjs';
import WristbandTimeline from '../components/WristbandTimeline.jsx';
import { renderStatusBadge } from '../domainLabels.jsx';

const ABNORMAL_TYPES = [
  { value: '遗失', label: '遗失' },
  { value: '损坏', label: '损坏' },
  { value: '超时未归还', label: '超时未撤防' },
  { value: '信息异常', label: '信息异常' },
  { value: '重复使用', label: '重复使用嫌疑' },
  { value: '其他', label: '其他风险' },
];

// 风险处置仅允许将凭证置为以下终态；其他状态（已发放/待回收确认/已回收）必须通过标准授权或离场复核流程流转
const STATUS_OPTIONS = ['待发放', '异常观察', '停用'];

export default function Abnormal() {
  const { showToast } = useToast();
  const [activeTab, setActiveTab] = useState('report');
  const [filterHandled, setFilterHandled] = useState('');
  const [filterOverdue, setFilterOverdue] = useState(false);
  const [records, setRecords] = useState([]);
  const [wristbandInfo, setWristbandInfo] = useState(null);
  const [checking, setChecking] = useState(false);
  const serialRef = useRef(null);

  const [reportForm, setReportForm] = useState({
    serial_number: '', abnormal_type: '遗失', description: '', missing_explanation: '',
  });
  const [timelineSerial, setTimelineSerial] = useState(null);

  useEffect(() => {
    if (activeTab === 'list') loadRecords();
  }, [activeTab, filterHandled, filterOverdue]);

  const loadRecords = async () => {
    try {
      const params = {};
      if (filterHandled !== '') params.handled = filterHandled === 'true';
      if (filterOverdue) params.overdue_only = true;
      const res = await abnormalRecordAPI.list(params);
      setRecords(res.data);
    } catch (e) { console.error(e); }
  };

  const handleSerialBlur = async () => {
    const sn = reportForm.serial_number.trim();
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

  const canReport = wristbandInfo && !wristbandInfo.error;

  const handleReportSubmit = async (e) => {
    e.preventDefault();
    if (!canReport) {
      showToast(wristbandInfo?.error || '请先输入有效的凭证编号', 'error');
      return;
    }
    if (!reportForm.description) {
      showToast('请输入事件描述', 'warning');
      return;
    }
    if (reportForm.abnormal_type === '遗失' && !reportForm.missing_explanation?.trim()) {
      showToast('遗失类型必须填写缺失说明', 'warning');
      return;
    }
    try {
      const data = { ...reportForm };
      Object.keys(data).forEach(k => { if (data[k] === '') delete data[k]; });
      await wristbandAPI.reportAbnormal(data);
      showToast('风险事件已记录，凭证已转入风险观察', 'success');
      setReportForm({ serial_number: '', abnormal_type: '遗失', description: '', missing_explanation: '' });
      setWristbandInfo(null);
      setTimeout(() => serialRef.current?.focus(), 100);
    } catch (e) {
      showToast(e.response?.data?.detail || '上报失败', 'error');
    }
  };

  const handleProcess = async (record) => {
    const result = prompt('请输入处置结论：');
    if (result === null || !result.trim()) {
      if (result !== null) showToast('请输入处置结论', 'warning');
      return;
    }
    const changeTo = prompt(
      '请选择处置后凭证状态（留空则保持风险观察）：\n' +
      STATUS_OPTIONS.map((s, i) => `${i + 1}. ${s}`).join('\n') +
      '\n\n注意：已发放/待回收确认/已回收等状态须通过准入授权或离场复核等标准流程流转。\n\n请输入数字序号或状态名称：'
    );
    if (changeTo === null) return;

    let changeStatus = null;
    if (changeTo.trim()) {
      const idx = parseInt(changeTo);
      if (idx >= 1 && idx <= STATUS_OPTIONS.length) {
        changeStatus = STATUS_OPTIONS[idx - 1];
      } else if (STATUS_OPTIONS.includes(changeTo.trim())) {
        changeStatus = changeTo.trim();
      } else {
        showToast('无效的状态选项', 'error');
        return;
      }
    }

    try {
      await wristbandAPI.handleAbnormal({
        abnormal_record_id: record.id,
        handling_result: result,
        change_status_to: changeStatus || undefined,
      });
      showToast('风险事件已完成处置', 'success');
      loadRecords();
    } catch (e) {
      showToast(e.response?.data?.detail || '处置失败', 'error');
    }
  };

  const getTypeBadge = (t) => {
    const map = {
      '遗失': 'badge-red', '损坏': 'badge-orange',
      '超时未归还': 'badge-yellow', '信息异常': 'badge-purple',
      '重复使用': 'badge-red', '其他': 'badge-gray',
      '回收损坏': 'badge-orange', '回收遗失': 'badge-red',
    };
    return <span className={`badge ${map[t] || 'badge-gray'}`}>{t}</span>;
  };

  const pendingCount = records.filter(r => !r.handled).length;

  return (
    <div>
      <div className="page-header">
        <h1>风险事件</h1>
        <p>上报高敏区域通行风险，补充缺失说明，并跟踪事件闭环</p>
      </div>

      <div className="tabs">
        <button className={`tab ${activeTab === 'report' ? 'active' : ''}`} onClick={() => setActiveTab('report')}>⚠️ 风险上报</button>
        <button className={`tab ${activeTab === 'list' ? 'active' : ''}`} onClick={() => setActiveTab('list')}>
          📋 风险事件记录
          {pendingCount > 0 && <span className="badge badge-red" style={{ marginLeft: 8 }}>{pendingCount}待处理</span>}
        </button>
      </div>

      {activeTab === 'report' && (
        <div className="grid grid-2">
          <div className="card">
            <div className="card-title"><span>风险事件上报表</span></div>
            <form onSubmit={handleReportSubmit}>
              <div className="alert alert-warning">
                ⚠️ 上报后，凭证将自动进入「风险观察」状态，<strong>在此期间不得再次授权进入核心区</strong>。
              </div>
              <div className="form-group">
                <label>凭证编号 <span className="required">*</span></label>
                <input
                  ref={serialRef}
                  value={reportForm.serial_number}
                  onChange={e => { setReportForm({ ...reportForm, serial_number: e.target.value }); setWristbandInfo(null); }}
                  onBlur={handleSerialBlur}
                  placeholder="扫描或输入异常凭证编号"
                  autoFocus
                />
                {checking && <div style={{ fontSize: 12, color: 'var(--text-light)', marginTop: 4 }}>正在查询...</div>}
                {wristbandInfo?.error && (
                  <div className="alert alert-error" style={{ marginTop: 10, padding: 10 }}>❌ {wristbandInfo.error}</div>
                )}
                {wristbandInfo && !wristbandInfo.error && (
                  <div className="alert alert-info" style={{ marginTop: 10, padding: 10 }}>
                    <div style={{ fontWeight: 600, marginBottom: 4, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span>🔍 凭证信息</span>
                      <button className="btn btn-sm btn-secondary" onClick={(e) => { e.preventDefault(); setTimelineSerial(wristbandInfo.serial_number); }}>
                        📋 查看记录
                      </button>
                    </div>
                    <div style={{ fontSize: 13, lineHeight: 1.8 }}>
                      任务：<strong>{wristbandInfo.batch_code}</strong><br />
                      当前状态：{renderStatusBadge(wristbandInfo.status)}
                      {wristbandInfo.abnormal_flag && <span className="badge badge-red" style={{ marginLeft: 6 }}>已标记风险</span>}
                      {wristbandInfo.is_overdue && (
                        <span className={`badge ${wristbandInfo.days_overdue > 7 ? 'badge-red' : 'badge-orange'}`} style={{ marginLeft: 6 }}>
                          逾期{wristbandInfo.days_overdue}天
                        </span>
                      )}
                      <br />
                      当前持有人：{wristbandInfo.recipient_name || '未知'}
                      {wristbandInfo.recipient_phone && ` (${wristbandInfo.recipient_phone})`}
                      <br />
                      授权时间：{wristbandInfo.issued_at ? dayjs(wristbandInfo.issued_at).format('YYYY-MM-DD HH:mm') : '-'}
                      &nbsp;&nbsp;计划撤防：{wristbandInfo.expected_return_date || '-'}
                    </div>
                  </div>
                )}
              </div>

              <div className="form-group">
                <label>风险类型 <span className="required">*</span></label>
                <select value={reportForm.abnormal_type} onChange={e => setReportForm({ ...reportForm, abnormal_type: e.target.value })}>
                  {ABNORMAL_TYPES.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
                </select>
              </div>

              <div className="form-group">
                <label>事件描述 <span className="required">*</span></label>
                <textarea
                  value={reportForm.description}
                  onChange={e => setReportForm({ ...reportForm, description: e.target.value })}
                  placeholder="请描述风险发生的时间、区域、人员和触发原因..."
                  rows="4"
                />
              </div>

              <div className="form-group">
                <label>缺失说明
                  {reportForm.abnormal_type === '遗失' && <span className="required"> *</span>}
                </label>
                <textarea
                  value={reportForm.missing_explanation}
                  onChange={e => setReportForm({ ...reportForm, missing_explanation: e.target.value })}
                  placeholder={reportForm.abnormal_type === '遗失' ? '请详细说明凭证遗失的原因、查找过程、责任归属等' : '若涉及凭证或配套物料缺失，填写缺失链路说明'}
                  rows="3"
                />
              </div>

              <button type="submit" className="btn btn-danger btn-lg" style={{ width: '100%' }} disabled={!canReport}>
                ⚠️ 提交风险上报
              </button>
            </form>
          </div>

          <div className="card">
            <div className="card-title"><span>📌 风险闭环流程</span></div>
            <div style={{ lineHeight: 2, fontSize: 14 }}>
              <div className="alert alert-error" style={{ marginTop: 0 }}>
                <strong>🚫 风险观察期间：</strong>凭证禁止再次授权进入，系统会自动拦截。
              </div>

              <div style={{ marginTop: 20 }}>
                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, marginBottom: 20 }}>
                  <div style={{
                    width: 32, height: 32, borderRadius: '50%',
                    background: 'var(--danger)', color: 'white',
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    fontWeight: 700, flexShrink: 0
                  }}>1</div>
                  <div>
                    <div style={{ fontWeight: 600 }}>发现并上报风险事件</div>
                    <div style={{ color: 'var(--text-light)', fontSize: 13 }}>
                      值守员登记风险类型、现场描述及缺失链路说明
                    </div>
                  </div>
                </div>

                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, marginBottom: 20 }}>
                  <div style={{
                    width: 32, height: 32, borderRadius: '50%',
                    background: 'var(--warning)', color: 'white',
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    fontWeight: 700, flexShrink: 0
                  }}>2</div>
                  <div>
                    <div style={{ fontWeight: 600 }}>凭证进入风险观察</div>
                    <div style={{ color: 'var(--text-light)', fontSize: 13 }}>
                      状态自动变更，授权流程拦截，避免二次穿透
                    </div>
                  </div>
                </div>

                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12 }}>
                  <div style={{
                    width: 32, height: 32, borderRadius: '50%',
                    background: 'var(--success)', color: 'white',
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    fontWeight: 700, flexShrink: 0
                  }}>3</div>
                  <div>
                    <div style={{ fontWeight: 600 }}>管理员处理并闭环</div>
                    <div style={{ color: 'var(--text-light)', fontSize: 13 }}>
                      记录处理结论，并根据调查结果调整凭证状态
                    </div>
                  </div>
                </div>
              </div>

              <hr style={{ margin: '24px 0', borderColor: 'var(--border)' }} />

              <div className="alert alert-info" style={{ marginTop: 0 }}>
                <strong>📊 智能识别功能：</strong>
              </div>
              <ul style={{ paddingLeft: 20, marginTop: 12 }}>
                <li style={{ marginBottom: 6 }}>
                <strong>高频缺失识别：</strong>系统自动标记 2 次以上出现遗失的持有人
                </li>
                <li style={{ marginBottom: 6 }}>
                <strong>撤防滞后识别：</strong>标记超过计划撤防日期仍未完成离场闭环的凭证
                </li>
                <li style={{ marginBottom: 6 }}>
                <strong>闭环不完整识别：</strong>跟踪长时间未处理的风险工单
                </li>
              </ul>
            </div>
          </div>
        </div>
      )}

      {activeTab === 'list' && (
        <>
          <div className="filter-bar">
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>处理状态</label>
              <select value={filterHandled} onChange={e => setFilterHandled(e.target.value)}>
                <option value="">全部</option>
                <option value="false">待处理</option>
                <option value="true">已处理</option>
              </select>
            </div>
            <div style={{ display: 'flex', alignItems: 'flex-end', gap: 16 }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, whiteSpace: 'nowrap', marginBottom: 16 }}>
                <input type="checkbox" style={{ width: 'auto' }} checked={filterOverdue} onChange={e => setFilterOverdue(e.target.checked)} />
                仅逾期手环
              </label>
              <button className="btn btn-secondary" onClick={() => { setFilterHandled(''); setFilterOverdue(false); }}>重置</button>
            </div>
          </div>
          <div className="card">
            {records.length === 0 ? (
              <div className="empty">
                <div className="empty-icon">🎉</div>
                <div>暂无异常记录，运营状况良好</div>
              </div>
            ) : (
              <div className="table-wrapper">
                <table>
                  <thead>
                    <tr>
                      <th>手环编号</th>
                      <th>异常类型</th>
                      <th>描述</th>
                      <th>缺失说明</th>
                      <th>逾期状态</th>
                      <th>上报人</th>
                      <th>上报时间</th>
                      <th>处理状态</th>
                      <th>处理结果</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {records.map(r => (
                      <tr key={r.id} style={r.handled ? { opacity: 0.7 } : {}}>
                        <td style={{ fontFamily: 'monospace', fontWeight: 500 }}>{r.serial_number}</td>
                        <td>{getTypeBadge(r.abnormal_type)}</td>
                        <td style={{ maxWidth: 200, fontSize: 13 }}>{r.description}</td>
                        <td style={{ maxWidth: 180, fontSize: 12, color: 'var(--text-light)' }}>
                          {r.missing_explanation || '-'}
                        </td>
                        <td>
                          {r.is_overdue ? (
                            <span className={`badge ${r.days_overdue > 7 ? 'badge-red' : 'badge-orange'}`}>
                              逾期{r.days_overdue}天
                            </span>
                          ) : (
                            <span style={{ color: 'var(--text-light)', fontSize: 12 }}>-</span>
                          )}
                        </td>
                        <td>{r.reporter_name || '-'}</td>
                        <td style={{ whiteSpace: 'nowrap' }}>{dayjs(r.reported_at).format('MM-DD HH:mm')}</td>
                        <td>
                          {r.handled
                            ? <span className="badge badge-green">已闭环</span>
                            : <span className="badge badge-red">待处理
                                {r.reported_at && dayjs().diff(dayjs(r.reported_at), 'hour') > 24 && (
                                  <span style={{ marginLeft: 4 }}>超时</span>
                                )}
                              </span>}
                        </td>
                        <td style={{ maxWidth: 180, fontSize: 12 }}>{r.handling_result || '-'}</td>
                        <td>
                          <div style={{ display: 'flex', gap: 6, flexDirection: 'column' }}>
                            <button className="btn btn-sm btn-secondary" onClick={() => setTimelineSerial(r.serial_number)}>
                              📋 查看记录
                            </button>
                            {!r.handled ? (
                              <button className="btn btn-sm" onClick={() => handleProcess(r)}>
                                处理闭环
                              </button>
                            ) : (
                              <span style={{ fontSize: 12, color: 'var(--text-light)' }}>
                                {r.handler_name}<br />
                                {r.handled_at && dayjs(r.handled_at).format('MM-DD HH:mm')}
                              </span>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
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
