const STATUS_CONFIG = {
  '待发放': { className: 'status-待发放', label: '待激活' },
  '已发放': { className: 'status-已发放', label: '已授权通行' },
  '待回收确认': { className: 'status-待回收确认', label: '待离场复核' },
  '已回收': { className: 'status-已回收', label: '已撤防' },
  '异常观察': { className: 'status-异常观察', label: '风险观察' },
  '停用': { className: 'status-停用', label: '冻结停用' },
};

const TRANSFER_STATUS_CONFIG = {
  '待确认': { className: 'status-待回收确认', label: '待审批' },
  '已确认': { className: 'status-已回收', label: '已生效' },
  '已取消': { className: 'status-停用', label: '已作废' },
};

export function getStatusLabel(status) {
  return STATUS_CONFIG[status]?.label || status;
}

export function getTransferStatusLabel(status) {
  return TRANSFER_STATUS_CONFIG[status]?.label || status;
}

export function renderStatusBadge(status) {
  const config = STATUS_CONFIG[status];
  return <span className={`badge ${config?.className || 'badge-gray'}`}>{config?.label || status}</span>;
}

export function renderTransferStatusBadge(status) {
  const config = TRANSFER_STATUS_CONFIG[status];
  return <span className={`badge ${config?.className || 'badge-gray'}`}>{config?.label || status}</span>;
}
