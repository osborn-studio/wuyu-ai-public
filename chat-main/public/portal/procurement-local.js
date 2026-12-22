(() => {
  const notice = document.querySelector('#localNotice');
  const api = '/api/procurement/reconciliation/batches/';
  const labels = {UPLOADED:'已提交',VALIDATING:'正在校验表格',RECONCILING:'正在计算差异',RECONCILED:'差异计算完成',AUDIT_PENDING:'差异已生成，待下载核查',AUDIT_APPROVED:'待确认创建待办',DISPATCHING:'正在创建并推送待办',DISPATCHED:'待办创建成功，推送完成',FAILED:'未完成，请查看明细',CANCELLED:'已取消'};
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  async function request(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) { let message = `请求失败 (${response.status})`; try { message = (await response.json()).detail || message; } catch {} throw new Error(message); }
    return response;
  }
  async function refresh() {
    try {
      const {batches} = await (await request('/local/batches')).json();
      document.querySelector('#localBatches').innerHTML = batches.length ? batches.map(batch => {
        const id = encodeURIComponent(batch.id);
        const links = ['AUDIT_PENDING','AUDIT_APPROVED','DISPATCHING','DISPATCHED','FAILED'].includes(batch.status)
          ? `<a href="${api}${id}/preview" target="_blank" rel="noopener">预览汇总</a><a href="${api}${id}/result">下载汇总</a>` : '';
        const review = ['AUDIT_PENDING','AUDIT_APPROVED','DISPATCHING','DISPATCHED','FAILED'].includes(batch.status)
          ? `<button class="mini" data-open-batch="${escape(batch.id)}">查看差异与核查结果</button>` : '';
        const packages = ['DISPATCHED','FAILED'].includes(batch.status) ? `<a href="/local/batches/${id}/files">逐店文件包</a><button class="mini" data-receipts="${escape(batch.id)}">生成回执报表</button>` : '';
        const error = batch.error_message?.startsWith('派发未完成：本次成功')
          ? '存在未成功门店，请查看门店明细。' : batch.error_message;
        return `<tr><td>${escape(batch.start_date)} 至 ${escape(batch.end_date)}<div class="batch-id">${escape(batch.id)}</div></td><td>${escape(labels[batch.status] || batch.status)}${error ? `<div class="local-error">${escape(error)}</div>` : ''}</td><td>${links}${review}${packages}</td></tr>`;
      }).join('') : '<tr><td colspan="3">暂无对账批次，请上传对账文件。</td></tr>';
    } catch (error) { notice.textContent = error.message; }
  }
  document.querySelector('#refreshLocal').addEventListener('click', refresh);
  document.querySelector('#loadSample').addEventListener('click', async event => {
    const button = event.currentTarget;
    button.disabled = true;
    notice.textContent = '正在读取对账文件…';
    try {
      const items = [['shimei','供应商甲送货.xlsx'],['songhesheng','供应商乙送货.xlsx'],['payable','系统应付.xlsx']];
      const transfer = new DataTransfer();
      for (const [kind, name] of items) { const response = await request(`/local/samples/${kind}`); transfer.items.add(new File([await response.blob()], name, {type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'})); }
      document.querySelector('#openProcurement').click();
      document.querySelector('[data-procurement-start]').value = '2026-08-17';
      document.querySelector('[data-procurement-end]').value = '2026-08-23';
      const input = document.querySelector('#fileInput');
      input.files = transfer.files;
      input.dispatchEvent(new Event('change', {bubbles:true}));
      notice.textContent = '已载入 8 月 17—23 日样例。请点击“提交表格并计算差异”，计算完成后下载核查。';
    } catch (error) { notice.textContent = error.message; }
    finally { button.disabled = false; }
  });
  document.querySelector('#localBatches').addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button) return;
    button.disabled = true;
    try {
      if (button.dataset.openBatch) {
        document.dispatchEvent(new CustomEvent('procurement:open-batch', {detail:{batchId:button.dataset.openBatch}}));
        notice.textContent = '请查看差异，下载表格逐店核查后再确认推送。';
      } else if (button.dataset.receipts) {
        const id = encodeURIComponent(button.dataset.receipts);
        await request(`${api}${id}/receipts/sync`, {method:'POST'});
        notice.textContent = '正在生成回执报表…';
        for (let i = 0; i < 30; i++) {
          await new Promise(resolve => setTimeout(resolve, 1000));
          const data = await (await request(`${api}${id}/receipts`)).json();
          if (data.receiptReportReady) { location.href = `${api}${id}/receipt-report`; notice.textContent = '回执报表已生成。'; break; }
          if (i === 29) notice.textContent = '回执尚未生成，请稍后重试。';
        }
      }
      await refresh();
    } catch (error) { notice.textContent = error.message; }
    finally { button.disabled = false; }
  });
  refresh();
  setInterval(refresh, 5000);
})();
