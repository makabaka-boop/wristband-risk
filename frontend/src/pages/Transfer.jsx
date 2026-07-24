import { useState, useEffect } from 'react';
import { transferAPI, batchAPI, colorRuleAPI, cabinetAPI, personAPI } from '../api.js';
import { useToast } from '../context/ToastContext.jsx';
import dayjs from 'dayjs';
import WristbandTimeline from '../components/WristbandTimeline.jsx';
import { renderTransferStatusBadge } from '../domainLabels.jsx';

export default function Transfer() {
  const [activeTab, setActiveTab] = useState('records');
  const [batches, setBatches] = useState([]);
  const [colors, setColors] = useState([]);
  const [cabinets, setCabinets] = useState([]);
  const [persons, setPersons] = useState([]);

  const [transferRecords, setTransferRecords] = useState([]);
  const [totalRecords, setTotalRecords] = useState(0);
  const [page, setPage] = useState(1);
  const [recordFilters, setRecordFilters] = useState({
    status: '',
    serial_number: '',
    from_cabinet_id: '',
    to_cabinet_id: '',
    date_from: '',
    date_to: ''
  });

  const [transferableWristbands, setTransferableWristbands] = useState([]);
  const [wristbandFilters, setWristbandFilters] = useState({
    serial_number: '',
    batch_id: '',
    color: '',
    cabinet_id: ''
  });
  const [selectedWristbandIds, setSelectedWristbandIds] = useState([]);
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [transferForm, setTransferForm] = useState({
    to_cabinet_id: '',
    to_responsible_person_id: '',
    transfer_reason: '',
    remark: ''
  });
  const [timelineSerial, setTimelineSerial] = useState(null);

  const { showToast } = useToast();

  useEffect(() => {
    loadBaseData();
  }, []);

  useEffect(() => {
    if (activeTab === 'records') {
      loadTransferRecords();
    } else {
      loadTransferableWristbands();
    }
  }, [activeTab, page, recordFilters, wristbandFilters]);

  const updateRecordFilters = (patch) => {
    setRecordFilters(prev => ({ ...prev, ...patch }));
    setPage(1);
  };

  const resetRecordFilters = () => {
    setRecordFilters({
      status: '', serial_number: '', from_cabinet_id: '', to_cabinet_id: '',
      date_from: '', date_to: ''
    });
    setPage(1);
  };

  const updateWristbandFilters = (patch) => {
    setWristbandFilters(prev => ({ ...prev, ...patch }));
  };

  const resetWristbandFilters = () => {
    setWristbandFilters({ serial_number: '', batch_id: '', color: '', cabinet_id: '' });
  };

  const loadBaseData = async () => {
    try {
      const [b, c, cab, p] = await Promise.all([
        batchAPI.list(), colorRuleAPI.list(), cabinetAPI.list(), personAPI.list()
      ]);
      setBatches(b.data);
      setColors(c.data);
      setCabinets(cab.data);
      setPersons(p.data);
    } catch (e) {
      console.error(e);
    }
  };

  const loadTransferRecords = async () => {
    try {
      const params = { ...recordFilters, page, page_size: 50 };
      Object.keys(params).forEach(k => {
        if (params[k] === '' || params[k] == null) delete params[k];
      });
      const res = await transferAPI.list(params);
      setTransferRecords(res.data.items);
      setTotalRecords(res.data.total);
    } catch (e) {
      console.error(e);
    }
  };

  const loadTransferableWristbands = async () => {
    try {
      const params = { ...wristbandFilters };
      Object.keys(params).forEach(k => {
        if (params[k] === '' || params[k] == null) delete params[k];
      });
      const res = await transferAPI.listTransferable(params);
      const items = res.data;
      setTransferableWristbands(items);
      const visibleIds = new Set(items.map(w => w.id));
      setSelectedWristbandIds(prev => {
        const filtered = prev.filter(id => visibleIds.has(id));
        if (filtered.length !== prev.length) {
          const removedCount = prev.length - filtered.length;
          showToast(`筛选条件变更，已自动移除 ${removedCount} 个不在当前列表中的已选手环`, 'info');
        }
        return filtered;
      });
    } catch (e) {
      console.error(e);
    }
  };

  const toggleSelectWristband = (id) => {
    setSelectedWristbandIds(prev =>
      prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]
    );
  };

  const toggleSelectAll = () => {
    const allIds = transferableWristbands.map(w => w.id);
    if (selectedWristbandIds.length === allIds.length) {
      setSelectedWristbandIds([]);
    } else {
      setSelectedWristbandIds(allIds);
    }
  };

  const handleOpenCreateModal = () => {
    if (selectedWristbandIds.length === 0) {
      showToast('请先选择要流转的凭证', 'warning');
      return;
    }
    setTransferForm({
      to_cabinet_id: '',
      to_responsible_person_id: '',
      transfer_reason: '',
      remark: ''
    });
    setShowCreateModal(true);
  };

  const handleCreateTransfer = async (e) => {
    e.preventDefault();
    if (!transferForm.to_cabinet_id) {
      showToast('请选择目标柜位', 'warning');
      return;
    }
    if (!transferForm.to_responsible_person_id) {
      showToast('请选择目标负责人', 'warning');
      return;
    }
    try {
      const res = await transferAPI.create({
        wristband_ids: selectedWristbandIds,
        to_cabinet_id: Number(transferForm.to_cabinet_id),
        to_responsible_person_id: Number(transferForm.to_responsible_person_id),
        transfer_reason: transferForm.transfer_reason || undefined,
        remark: transferForm.remark || undefined
      });
      showToast(`成功创建 ${res.data.created} 条点位流转记录`, 'success');
      setShowCreateModal(false);
      setSelectedWristbandIds([]);
      loadTransferableWristbands();
      setActiveTab('records');
    } catch (e) {
      showToast(e.response?.data?.detail || '创建流转申请失败', 'error');
    }
  };

  const handleConfirmTransfer = async (id) => {
    if (!confirm('确认执行此点位流转？确认后凭证所属点位和责任人会被更新。')) return;
    try {
      await transferAPI.confirm(id);
      showToast('点位流转已生效', 'success');
      loadTransferRecords();
    } catch (e) {
      showToast(e.response?.data?.detail || '确认失败', 'error');
    }
  };

  const handleCancelTransfer = async (id) => {
    if (!confirm('确定作废这条流转申请？')) return;
    try {
      await transferAPI.cancel(id);
      showToast('流转申请已作废', 'success');
      loadTransferRecords();
    } catch (e) {
      showToast(e.response?.data?.detail || '取消失败', 'error');
    }
  };

  const getColorHex = (c) => colors.find(x => x.color === c)?.color_hex || '#6B7280';

  const totalPages = Math.ceil(totalRecords / 50);

  return (
    <div>
      <div className="page-header">
        <h1>点位流转</h1>
        <p>在不同前置点位和值守责任人之间流转通行腕带，保留审批与追溯链路</p>
      </div>

      <div className="tabs">
        <button className={`tab ${activeTab === 'records' ? 'active' : ''}`} onClick={() => setActiveTab('records')}>
          📋 流转记录
        </button>
        <button className={`tab ${activeTab === 'create' ? 'active' : ''}`} onClick={() => setActiveTab('create')}>
          🔄 新建流转
        </button>
      </div>

      {activeTab === 'records' && (
        <>
          <div className="filter-bar" style={{ gridTemplateColumns: 'repeat(7, 1fr)' }}>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>状态</label>
              <select value={recordFilters.status} onChange={e => updateRecordFilters({ status: e.target.value })}>
                <option value="">全部</option>
                <option value="待确认">待确认</option>
                <option value="已确认">已确认</option>
                <option value="已取消">已取消</option>
              </select>
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>凭证编号</label>
              <input placeholder="输入编号" value={recordFilters.serial_number} onChange={e => updateRecordFilters({ serial_number: e.target.value })} />
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>原点位</label>
              <select value={recordFilters.from_cabinet_id} onChange={e => updateRecordFilters({ from_cabinet_id: e.target.value })}>
                <option value="">全部</option>
                {cabinets.map(c => <option key={c.id} value={c.id}>{c.code}</option>)}
              </select>
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>目标点位</label>
              <select value={recordFilters.to_cabinet_id} onChange={e => updateRecordFilters({ to_cabinet_id: e.target.value })}>
                <option value="">全部</option>
                {cabinets.map(c => <option key={c.id} value={c.id}>{c.code}</option>)}
              </select>
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>开始日期</label>
              <input type="date" value={recordFilters.date_from} onChange={e => updateRecordFilters({ date_from: e.target.value })} />
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>结束日期</label>
              <input type="date" value={recordFilters.date_to} onChange={e => updateRecordFilters({ date_to: e.target.value })} />
            </div>
            <div style={{ display: 'flex', alignItems: 'flex-end' }}>
              <button className="btn btn-secondary" onClick={resetRecordFilters}>重置</button>
            </div>
          </div>

          <div className="card">
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>流转单号</th>
                    <th>凭证编号</th>
                    <th>任务批次</th>
                    <th>颜色</th>
                    <th>原点位 / 责任人</th>
                    <th>目标点位 / 责任人</th>
                    <th>流转原因</th>
                    <th>状态</th>
                    <th>创建人</th>
                    <th>创建时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {transferRecords.map(t => (
                    <tr key={t.id}>
                      <td style={{ fontFamily: 'monospace', fontWeight: 600 }}>{t.transfer_code}</td>
                      <td style={{ fontFamily: 'monospace' }}>{t.serial_number}</td>
                      <td>{t.batch_code || '-'}</td>
                      <td>
                        {t.color && (
                          <span className="color-tag">
                            <span className="color-dot" style={{ background: getColorHex(t.color) }}></span>
                            {t.color}
                          </span>
                        )}
                      </td>
                      <td>
                        <div>{t.from_cabinet_code || '-'}</div>
                        <div style={{ fontSize: 12, color: 'var(--text-light)' }}>{t.from_responsible_person_name || '-'}</div>
                      </td>
                      <td>
                        <div>{t.to_cabinet_code || '-'}</div>
                        <div style={{ fontSize: 12, color: 'var(--text-light)' }}>{t.to_responsible_person_name || '-'}</div>
                      </td>
                      <td style={{ maxWidth: 150 }}>
                        <span title={t.transfer_reason}>{t.transfer_reason || '-'}</span>
                      </td>
                      <td>{renderTransferStatusBadge(t.status)}</td>
                      <td>
                        <div>{t.creator_name || '-'}</div>
                        {t.confirmer_name && (
                          <div style={{ fontSize: 12, color: 'var(--text-light)' }}>审批: {t.confirmer_name}</div>
                        )}
                      </td>
                      <td>
                        <div>{dayjs(t.created_at).format('MM-DD HH:mm')}</div>
                        {t.confirmed_at && (
                          <div style={{ fontSize: 12, color: 'var(--text-light)' }}>{dayjs(t.confirmed_at).format('MM-DD HH:mm')}</div>
                        )}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: 6, flexDirection: 'column' }}>
                          <button className="btn btn-sm btn-secondary" onClick={() => setTimelineSerial(t.serial_number)}>
                            📋 记录
                          </button>
                          {t.status === '待确认' && (
                            <div style={{ display: 'flex', gap: 6 }}>
                              <button className="btn btn-sm btn-success" onClick={() => handleConfirmTransfer(t.id)}>确认</button>
                              <button className="btn btn-sm btn-secondary" onClick={() => handleCancelTransfer(t.id)}>取消</button>
                            </div>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                  {transferRecords.length === 0 && (
                    <tr><td colSpan="11" className="empty"><div className="empty-icon">📋</div>暂无流转记录</td></tr>
                  )}
                </tbody>
              </table>
            </div>
            <div className="pagination">
              <div className="page-info">共 {totalRecords} 条，第 {page} / {totalPages || 1} 页</div>
              <div className="page-buttons">
                <button className="page-btn" disabled={page <= 1} onClick={() => setPage(p => Math.max(1, p - 1))}>上一页</button>
                {Array.from({ length: Math.min(5, totalPages) }, (_, i) => {
                  let p = Math.max(1, Math.min(page - 2 + i, totalPages));
                  return <button key={p} className={`page-btn ${p === page ? 'active' : ''}`} onClick={() => setPage(p)}>{p}</button>;
                })}
                <button className="page-btn" disabled={page >= totalPages} onClick={() => setPage(p => Math.min(totalPages || 1, p + 1))}>下一页</button>
              </div>
            </div>
          </div>
        </>
      )}

      {activeTab === 'create' && (
        <>
          <div className="filter-bar" style={{ gridTemplateColumns: 'repeat(5, 1fr)' }}>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>凭证编号</label>
              <input placeholder="输入编号搜索" value={wristbandFilters.serial_number} onChange={e => updateWristbandFilters({ serial_number: e.target.value })} />
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>批次</label>
              <select value={wristbandFilters.batch_id} onChange={e => updateWristbandFilters({ batch_id: e.target.value })}>
                <option value="">全部</option>
                {batches.map(b => <option key={b.id} value={b.id}>{b.batch_code}</option>)}
              </select>
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>颜色</label>
              <select value={wristbandFilters.color} onChange={e => updateWristbandFilters({ color: e.target.value })}>
                <option value="">全部</option>
                {colors.map(c => <option key={c.id} value={c.color}>{c.color}</option>)}
              </select>
            </div>
            <div className="form-group" style={{ marginBottom: 0 }}>
              <label>当前点位</label>
              <select value={wristbandFilters.cabinet_id} onChange={e => updateWristbandFilters({ cabinet_id: e.target.value })}>
                <option value="">全部</option>
                {cabinets.map(c => <option key={c.id} value={c.id}>{c.code}</option>)}
              </select>
            </div>
            <div style={{ display: 'flex', alignItems: 'flex-end' }}>
              <button className="btn btn-secondary" onClick={resetWristbandFilters}>重置</button>
            </div>
          </div>

          <div style={{ marginBottom: 16, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div style={{ fontSize: 13, color: 'var(--text-light)' }}>
              已选择 <span className="badge badge-blue">{selectedWristbandIds.length}</span> / {transferableWristbands.length} 个可流转凭证（仅显示待激活状态）
            </div>
            <div style={{ display: 'flex', gap: 10 }}>
              <button className="btn btn-secondary btn-sm" onClick={toggleSelectAll}>
                {selectedWristbandIds.length === transferableWristbands.length && transferableWristbands.length > 0 ? '取消全选' : '全选'}
              </button>
              <button className="btn" onClick={handleOpenCreateModal} disabled={selectedWristbandIds.length === 0}>
                🔄 创建流转申请
              </button>
            </div>
          </div>

          <div className="card">
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th style={{ width: 50 }}>
                      <input
                        type="checkbox"
                        style={{ width: 'auto' }}
                        checked={selectedWristbandIds.length === transferableWristbands.length && transferableWristbands.length > 0}
                        onChange={toggleSelectAll}
                      />
                    </th>
                    <th>凭证编号</th>
                    <th>任务批次</th>
                    <th>颜色</th>
                    <th>当前点位</th>
                    <th>责任人</th>
                    <th>状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {transferableWristbands.map(w => (
                    <tr key={w.id} style={selectedWristbandIds.includes(w.id) ? { background: '#eff6ff' } : {}}>
                      <td>
                        <input
                          type="checkbox"
                          style={{ width: 'auto' }}
                          checked={selectedWristbandIds.includes(w.id)}
                          onChange={() => toggleSelectWristband(w.id)}
                        />
                      </td>
                      <td style={{ fontFamily: 'monospace' }}>{w.serial_number}</td>
                      <td>{w.batch_code || '-'}</td>
                      <td>
                        <span className="color-tag">
                          <span className="color-dot" style={{ background: getColorHex(w.color) }}></span>
                          {w.color}
                        </span>
                      </td>
                      <td>{w.cabinet_code || '-'}</td>
                      <td>{w.responsible_person_name || '-'}</td>
                      <td>
                        <span className="badge status-待发放">待激活</span>
                      </td>
                      <td>
                        <button className="btn btn-sm btn-secondary" onClick={(e) => { e.stopPropagation(); setTimelineSerial(w.serial_number); }}>
                          📋 记录
                        </button>
                      </td>
                    </tr>
                  ))}
                  {transferableWristbands.length === 0 && (
                    <tr><td colSpan="8" className="empty"><div className="empty-icon">🎟️</div>暂无可流转的凭证（仅显示待激活状态）</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {showCreateModal && (
        <div className="modal-overlay" onClick={() => setShowCreateModal(false)}>
          <div className="modal" onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <h3>创建点位流转申请（{selectedWristbandIds.length} 个凭证）</h3>
              <button className="modal-close" onClick={() => setShowCreateModal(false)}>×</button>
            </div>
            <form onSubmit={handleCreateTransfer}>
              <div className="modal-body">
                <div className="alert alert-info">
                  ℹ️ 流转申请创建后状态为“待审批”，需要在记录页确认后才会更新凭证所属点位和责任人。
                </div>
                <div className="form-row">
                  <div className="form-group">
                    <label>目标点位 <span className="required">*</span></label>
                    <select value={transferForm.to_cabinet_id} onChange={e => setTransferForm({ ...transferForm, to_cabinet_id: e.target.value })}>
                      <option value="">请选择目标点位</option>
                      {cabinets.map(c => <option key={c.id} value={c.id}>{c.code} ({c.location})</option>)}
                    </select>
                  </div>
                  <div className="form-group">
                    <label>目标责任人 <span className="required">*</span></label>
                    <select value={transferForm.to_responsible_person_id} onChange={e => setTransferForm({ ...transferForm, to_responsible_person_id: e.target.value })}>
                      <option value="">请选择目标负责人</option>
                      {persons.map(p => <option key={p.id} value={p.id}>{p.name} ({p.department || '-'})</option>)}
                    </select>
                  </div>
                </div>
                <div className="form-group">
                  <label>流转原因</label>
                  <select value={transferForm.transfer_reason} onChange={e => setTransferForm({ ...transferForm, transfer_reason: e.target.value })}>
                    <option value="">请选择或在备注中自定义</option>
                    <option value="点位调整">点位调整</option>
                    <option value="班次交接">班次交接</option>
                    <option value="区域切换">区域切换</option>
                    <option value="临时补位">临时补位</option>
                    <option value="其他">其他</option>
                  </select>
                </div>
                <div className="form-group">
                  <label>说明</label>
                  <textarea value={transferForm.remark} onChange={e => setTransferForm({ ...transferForm, remark: e.target.value })} placeholder="可填写流转原因、应急背景、接收要求等"></textarea>
                </div>
              </div>
              <div className="modal-footer">
                <button type="button" className="btn btn-secondary" onClick={() => setShowCreateModal(false)}>取消</button>
                <button type="submit" className="btn">创建流转申请</button>
              </div>
            </form>
          </div>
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
