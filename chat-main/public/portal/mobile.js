(() => {
  "use strict";

  const modal = document.getElementById("uploadModal");
  const uploadTitle = document.getElementById("uploadTitle");
  const closeButton = document.getElementById("closeUpload");
  const fileInput = document.getElementById("fileInput");
  const fileHint = document.getElementById("fileHint");
  const fileList = document.getElementById("fileList");
  const sendButton = document.getElementById("sendFiles");
  const toast = document.getElementById("toast");
  const modalTip = document.querySelector(".modal-tip");
  const procurementFields = document.querySelector("[data-procurement-fields]");
  const procurementStart = procurementFields?.querySelector("[data-procurement-start]");
  const procurementEnd = procurementFields?.querySelector("[data-procurement-end]");
  const auditPanel = document.querySelector("[data-procurement-audit]");
  const summaryLink = auditPanel?.querySelector("[data-procurement-summary]");
  const previewLink = auditPanel?.querySelector("[data-procurement-preview]");
  const auditStatus = auditPanel?.querySelector("[data-procurement-status]");
  const approveButton = auditPanel?.querySelector("[data-procurement-approve]");
  const pushStatus = auditPanel?.querySelector("[data-procurement-push]");
  const receiptsLink = auditPanel?.querySelector("[data-procurement-receipts]");
  const reviewHint = auditPanel?.querySelector("[data-procurement-review-hint]");
  const ownerReport = auditPanel?.querySelector("[data-procurement-owner-report]");
  const ownerCounts = ownerReport?.querySelector("[data-procurement-owner-counts]");
  const ownerIssues = ownerReport?.querySelector("[data-procurement-owner-issues]");
  const procurementTabs = document.querySelector("[data-procurement-tabs]");
  const procurementUploadPanel = document.querySelector("[data-procurement-upload-panel]");
  const storeMaintenance = document.querySelector("[data-procurement-maintenance]");
  const storeForm = document.querySelector("[data-store-form]");
  const storeIdInput = storeForm?.querySelector("[data-store-id]");
  const storeNameInput = storeForm?.querySelector("[data-store-name]");
  const storeReconciliationNameInput = storeForm?.querySelector("[data-store-reconciliation-name]");
  const storeRegionInput = storeForm?.querySelector("[data-store-region]");
  const storeUserIdInput = storeForm?.querySelector("[data-store-user-id]");
  const storeMobileInput = storeForm?.querySelector("[data-store-mobile]");
  const storeSaveButton = storeForm?.querySelector("[data-store-save]");
  const storeCancelButton = storeForm?.querySelector("[data-store-cancel]");
  const storeSearchInput = document.querySelector("[data-store-search]");
  const storeShowInactive = document.querySelector("[data-store-show-inactive]");
  const storeList = document.querySelector("[data-store-list]");
  let storeItems = [];
  let currentBatchId = null;
  let currentBatch = null;
  const downloadedBatches = new Set();
  const procurementReports = new Map();
  const background = document.querySelector(".page");
  const excelSettings = { action: "提交", accept: ".xlsx,.xls", hint: "支持 Excel (.xlsx / .xls)" };
  const profiles = {
    procurement: { ...excelSettings, action: "提交并计算", title: "采购对账", hint: "请按顺序选择：供应商甲送货、供应商乙送货、系统应付明细" },
    reviews: { ...excelSettings, title: "点评分析" },
    payroll: { ...excelSettings, title: "人事算薪" },
  };
  const states = new Map(Object.entries(profiles).map(([kind, profile]) => [
    kind, { ...profile, files: [], busy: false },
  ]));
  let current = null;
  let activeTrigger = null;
  let previousOverflow = "";
  let previousInert = false;
  let previousAriaHidden = null;
  let toastTimer = null;

  function openModal(trigger) {
    const state = states.get(trigger.dataset.upload);
    if (!state || !modal.hidden) return;
    current = state;
    activeTrigger = trigger;
    uploadTitle.textContent = state.title;
    fileInput.accept = state.accept;
    fileInput.value = "";
    fileHint.textContent = state.hint;
    if (procurementFields) procurementFields.hidden = state !== states.get("procurement");
    if (auditPanel) auditPanel.hidden = state !== states.get("procurement") || !currentBatchId;
    if (state === states.get("procurement") && currentBatchId) pollBatch(currentBatchId);
    if (procurementTabs) procurementTabs.hidden = state !== states.get("procurement");
    setProcurementTab("upload");
    renderFiles();
    previousOverflow = document.body.style.overflow;
    previousInert = background.inert;
    previousAriaHidden = background.getAttribute("aria-hidden");
    document.body.style.overflow = "hidden";
    trigger.setAttribute("aria-expanded", "true");
    modal.hidden = false;
    modal.classList.add("show");
    closeButton.focus({ preventScroll: true });
    background.inert = true;
    background.setAttribute("aria-hidden", "true");
  }

  function closeModal() {
    if (modal.hidden) return;
    modal.classList.remove("show");
    modal.hidden = true;
    document.body.style.overflow = previousOverflow;
    background.inert = previousInert;
    if (previousAriaHidden === null) background.removeAttribute("aria-hidden");
    else background.setAttribute("aria-hidden", previousAriaHidden);
    activeTrigger.setAttribute("aria-expanded", "false");
    activeTrigger.focus({ preventScroll: true });
  }

  function formatSize(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }

  function renderFiles() {
    const rows = current.files.map((file, index) => {
      const row = document.createElement("li");
      row.className = "file-item";
      const type = document.createElement("span");
      type.className = "file-type";
      type.textContent = (file.name.split(".").pop() || "文件").slice(0, 4).toUpperCase();
      const info = document.createElement("div");
      info.className = "file-info";
      const name = document.createElement("div");
      name.className = "file-name";
      name.textContent = file.name;
      name.title = file.name;
      const size = document.createElement("div");
      size.className = "file-size";
      size.textContent = formatSize(file.size);
      info.append(name, size);
      const remove = document.createElement("button");
      remove.className = "remove-file";
      remove.type = "button";
      remove.dataset.index = String(index);
      remove.disabled = current.busy;
      remove.setAttribute("aria-label", `删除 ${file.name}`);
      remove.title = "删除文件";
      const icon = document.createElement("span");
      icon.className = "portal-icon icon-close";
      icon.setAttribute("aria-hidden", "true");
      remove.append(icon);
      row.append(type, info, remove);
      return row;
    });
    fileList.replaceChildren(...rows);
    fileInput.disabled = current.busy;
    sendButton.disabled = current.busy || current.files.length === 0;
    sendButton.textContent = current.busy ? `${current.action}中...`
      : current.files.length ? `${current.action} ${current.files.length} 个文件` : `${current.action}文件`;
    if (current === states.get("procurement")) {
      sendButton.textContent = current.busy ? "正在提交表格..." : "提交表格并计算差异";
    }
    modal.setAttribute("aria-busy", String(current.busy));
  }

  function setProcurementTab(tab) {
    const isStores = tab === "stores" && current === states.get("procurement");
    if (modalTip) modalTip.textContent = isStores
      ? "维护新增门店的区域和钉钉 UserId，保存后下一次文件推送立即生效。"
      : "提交表格后计算差异并提醒；请下载表格逐店核查，确认无误后点击“创建并推送待办”。";
    if (procurementUploadPanel) procurementUploadPanel.hidden = isStores;
    if (storeMaintenance) storeMaintenance.hidden = !isStores;
    if (sendButton) sendButton.hidden = isStores;
    procurementTabs?.querySelectorAll("[data-procurement-tab]").forEach((button) => {
      const active = button.dataset.procurementTab === (isStores ? "stores" : "upload");
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", String(active));
    });
    if (isStores) loadStoreMaintenance();
  }

  function maintenanceHeaders() {
    return { "Content-Type": "application/json" };
  }

  async function readApiError(response, fallback) {
    try {
      const data = await response.json();
      return data.detail || fallback;
    } catch (error) {
      return fallback;
    }
  }

  function resetStoreForm() {
    storeForm?.reset();
    if (storeIdInput) storeIdInput.value = "";
    if (storeSaveButton) storeSaveButton.textContent = "新增门店";
    if (storeCancelButton) storeCancelButton.hidden = true;
  }

  function renderStoreList() {
    if (!storeList) return;
    const needle = (storeSearchInput?.value || "").trim().toLocaleLowerCase();
    const rows = storeItems.filter((item) => !needle || item.store_name.toLocaleLowerCase().includes(needle) || (item.reconciliation_name || "").toLocaleLowerCase().includes(needle) || item.dingtalk_user_id.toLocaleLowerCase().includes(needle));
    storeList.replaceChildren(...rows.map((item) => {
      const row = document.createElement("article");
      row.className = `store-row${item.active ? "" : " is-inactive"}`;
      const info = document.createElement("div");
      info.className = "store-row-info";
      const name = document.createElement("strong");
      name.textContent = item.store_name;
      const meta = document.createElement("span");
      meta.textContent = `${item.region || "未设置"} · ${item.dingtalk_user_id}${item.reconciliation_name ? ` · 对账表：${item.reconciliation_name}` : ""}`;
      info.append(name, meta);
      const actions = document.createElement("div");
      actions.className = "store-row-actions";
      const edit = document.createElement("button");
      edit.type = "button";
      edit.className = "store-action";
      edit.textContent = "编辑";
      edit.addEventListener("click", () => {
        if (storeIdInput) storeIdInput.value = String(item.id);
        if (storeNameInput) storeNameInput.value = item.store_name;
        if (storeReconciliationNameInput) storeReconciliationNameInput.value = item.reconciliation_name || "";
        if (storeRegionInput) storeRegionInput.value = item.region || "";
        if (storeUserIdInput) storeUserIdInput.value = item.dingtalk_user_id;
        if (storeMobileInput) storeMobileInput.value = item.dingtalk_mobile || "";
        if (storeSaveButton) storeSaveButton.textContent = "保存修改";
        if (storeCancelButton) storeCancelButton.hidden = false;
        storeNameInput?.focus();
      });
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "store-action";
      toggle.textContent = item.active ? "停用" : "启用";
      toggle.addEventListener("click", async () => {
        const response = await window.fetch(`/api/procurement/reconciliation/stores/${item.id}/${item.active ? "disable" : "enable"}`, { method: "POST", headers: maintenanceHeaders() });
        if (!response.ok) { showToast(await readApiError(response, "状态更新失败")); return; }
        showToast(item.active ? "门店已停用" : "门店已启用");
        loadStoreMaintenance();
      });
      actions.append(edit, toggle);
      row.append(info, actions);
      return row;
    }));
    if (!rows.length) {
      const empty = document.createElement("p");
      empty.className = "store-empty";
      empty.textContent = "暂无门店记录";
      storeList.append(empty);
    }
  }

  async function loadStoreMaintenance() {
    if (!storeList) return;
    try {
      const query = new URLSearchParams({ include_inactive: storeShowInactive?.checked ? "true" : "false" });
      const [storesResponse, regionsResponse] = await Promise.all([
        window.fetch(`/api/procurement/reconciliation/stores?${query}`, { headers: maintenanceHeaders() }),
        window.fetch("/api/procurement/reconciliation/stores/regions", { headers: maintenanceHeaders() }),
      ]);
      if (!storesResponse.ok) throw new Error(await readApiError(storesResponse, "门店列表加载失败"));
      if (!regionsResponse.ok) throw new Error(await readApiError(regionsResponse, "区域列表加载失败"));
      storeItems = (await storesResponse.json()).stores || [];
      const regions = (await regionsResponse.json()).regions || [];
      if (storeRegionInput) {
        const currentRegion = storeRegionInput.value;
        storeRegionInput.replaceChildren(new Option("请选择区域", ""), ...regions.map((region) => new Option(region, region)));
        storeRegionInput.value = currentRegion;
      }
      renderStoreList();
    } catch (error) {
      storeList.textContent = error.message || "门店列表加载失败";
    }
  }

  function showToast(message) {
    window.clearTimeout(toastTimer);
    toast.textContent = message;
    toast.classList.add("show");
    toastTimer = window.setTimeout(() => toast.classList.remove("show"), 2200);
  }

  document.querySelectorAll("[data-upload]").forEach((trigger) => {
    trigger.addEventListener("click", () => openModal(trigger));
  });
  procurementTabs?.querySelectorAll("[data-procurement-tab]").forEach((button) => {
    button.addEventListener("click", () => setProcurementTab(button.dataset.procurementTab));
  });
  storeSearchInput?.addEventListener("input", renderStoreList);
  storeShowInactive?.addEventListener("change", loadStoreMaintenance);
  storeCancelButton?.addEventListener("click", resetStoreForm);
  storeForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!storeNameInput?.value.trim()) {
      showToast("请填写门店名称");
      storeNameInput?.focus();
      return;
    }
    if (!storeRegionInput?.value.trim() || storeRegionInput.value === "未设置") {
      showToast("请选择门店所属区域");
      storeRegionInput?.focus();
      return;
    }
    if (!storeUserIdInput?.value.trim()) return;
    storeSaveButton.disabled = true;
    const payload = {
      storeName: storeNameInput.value.trim(),
      reconciliationName: storeReconciliationNameInput?.value.trim() || "",
      region: storeRegionInput.value.trim(),
      dingTalkUserId: storeUserIdInput.value.trim(),
      dingTalkMobile: storeMobileInput?.value.trim() || "",
    };
    const id = storeIdInput?.value;
    const response = await window.fetch(`/api/procurement/reconciliation/stores${id ? `/${id}` : ""}`, {
      method: id ? "PATCH" : "POST", headers: maintenanceHeaders(), body: JSON.stringify(payload),
    });
    storeSaveButton.disabled = false;
    if (!response.ok) { showToast(await readApiError(response, "保存门店失败")); return; }
    showToast(id ? "门店已更新" : "门店已新增");
    resetStoreForm();
    loadStoreMaintenance();
  });
  closeButton.addEventListener("click", closeModal);
  modal.addEventListener("click", (event) => {
    if (event.target === modal) closeModal();
  });
  document.addEventListener("keydown", (event) => {
    if (modal.hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeModal();
    } else if (event.key === "Tab") {
      const controls = modal.querySelectorAll("button:not(:disabled), input:not(:disabled), select:not(:disabled)");
      const first = controls[0];
      const last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  });

  fileInput.addEventListener("change", () => {
    if (!current || current.busy) return;
    let rejected = false;
    for (const file of Array.from(fileInput.files || [])) {
      if (!/\.(xlsx|xls)$/i.test(file.name)) {
        rejected = true;
        continue;
      }
      const duplicate = current.files.some((item) => item.name === file.name
        && item.size === file.size && item.lastModified === file.lastModified);
      if (!duplicate) current.files.push(file);
    }
    fileInput.value = "";
    renderFiles();
    if (rejected) showToast("请选择 .xls 或 .xlsx 文件");
  });

  fileList.addEventListener("click", (event) => {
    const button = event.target.closest(".remove-file");
    if (!button || !current || current.busy) return;
    const index = Number(button.dataset.index);
    if (!Number.isInteger(index) || index < 0 || index >= current.files.length) return;
    current.files.splice(index, 1);
    renderFiles();
    const remaining = fileList.querySelectorAll(".remove-file");
    (remaining[Math.min(index, remaining.length - 1)] || fileInput).focus();
  });

  sendButton.addEventListener("click", async () => {
    if (!current || current.busy || !current.files.length) return;
    // A submission must not clear or close another entry opened during the wait.
    const submitted = current;
    submitted.busy = true;
    renderFiles();
    if (submitted === states.get("procurement") && procurementFields) {
      if (submitted.files.length !== 3 || !procurementStart.value || !procurementEnd.value
        || procurementStart.value > procurementEnd.value) {
        submitted.busy = false;
        renderFiles();
        showToast("请填写日期并选择两份送货明细和一份系统应付");
        return;
      }
      try {
        const body = new FormData();
        body.append("start_date", procurementStart.value);
        body.append("end_date", procurementEnd.value);
        body.append("delivery_file", submitted.files[0]);
        body.append("delivery_file", submitted.files[1]);
        body.append("payable_file", submitted.files[2]);
        const createdResponse = await window.fetch("/api/procurement/reconciliation/batches", { method: "POST", body });
        if (!createdResponse.ok) {
          let detail = "采购对账提交失败";
          try { detail = (await createdResponse.json()).detail || detail; } catch (error) { /* ignore malformed errors */ }
          throw new Error(detail);
        }
        const created = await createdResponse.json();
        const reconcileResponse = await window.fetch(`/api/procurement/reconciliation/batches/${created.batchId}/reconcile`, { method: "POST" });
        if (!reconcileResponse.ok && reconcileResponse.status !== 409) throw new Error("reconcile start failed");
        currentBatchId = created.batchId;
        currentBatch = null;
        if (summaryLink) summaryLink.hidden = true;
        if (ownerReport) ownerReport.hidden = true;
        if (previewLink) previewLink.hidden = true;
        if (receiptsLink) receiptsLink.hidden = true;
        if (pushStatus) pushStatus.textContent = "";
        if (reviewHint) reviewHint.hidden = true;
        if (approveButton) { approveButton.hidden = true; approveButton.disabled = true; }
        if (auditStatus) auditStatus.textContent = "正在计算采购差异...";
        if (auditPanel) auditPanel.hidden = false;
        submitted.files = [];
        submitted.busy = false;
        if (current === submitted) renderFiles();
        showToast("表格已提交，正在计算采购差异");
        pollBatch(currentBatchId);
      } catch (error) {
        submitted.busy = false;
        renderFiles();
        showToast(`采购对账提交失败：${error.message || "请稍后重试"}`);
      }
      return;
    }
    await new Promise((resolve) => window.setTimeout(resolve, 650));
    submitted.files = [];
    submitted.busy = false;
    if (current === submitted) {
      renderFiles();
      closeModal();
    }
    showToast("提交成功");
  });

  async function pollBatch(batchId) {
    for (let attempt = 0; attempt < 180; attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 2000));
      if (currentBatchId !== batchId) return;
      try {
        const response = await window.fetch(`/api/procurement/reconciliation/batches/${batchId}`);
        if (!response.ok) throw new Error("status failed");
        const batch = await response.json();
        if (currentBatchId !== batchId) return;
        currentBatch = { ...batch, batchId };
        if (["AUDIT_PENDING", "AUDIT_APPROVED", "DISPATCHING", "DISPATCHED"].includes(batch.status)) {
          const result = await window.fetch(`/api/procurement/reconciliation/batches/${batchId}/result`, { method: "HEAD" });
          if (!result.ok) throw new Error("result not ready");
          if (summaryLink) { summaryLink.href = `/api/procurement/reconciliation/batches/${batchId}/result`; summaryLink.hidden = false; }
          if (previewLink) { previewLink.href = `/api/procurement/reconciliation/batches/${batchId}/preview`; previewLink.hidden = false; }
          await refreshOwnerReport(batchId);
          if (currentBatchId !== batchId) return;
          if (["AUDIT_PENDING", "AUDIT_APPROVED"].includes(batch.status)) {
            renderReviewState(currentBatch);
          } else if (batch.status === "DISPATCHING") {
            await pollPush(batchId);
          } else {
            renderDispatchState(currentBatch);
            await refreshReceipts(batchId);
          }
          return;
        }
        if (["FAILED", "CANCELLED"].includes(batch.status)) {
          if (batch.resultPath) {
            if (summaryLink) { summaryLink.href = `/api/procurement/reconciliation/batches/${batchId}/result`; summaryLink.hidden = false; }
            if (previewLink) { previewLink.href = `/api/procurement/reconciliation/batches/${batchId}/preview`; previewLink.hidden = false; }
          }
          await refreshOwnerReport(batchId);
          renderDispatchState(batch);
          return;
        }
        if (auditStatus) auditStatus.textContent = "正在计算采购差异...";
      } catch (error) {
        if (auditStatus) auditStatus.textContent = "正在等待计算结果...";
      }
    }
    if (auditStatus) auditStatus.textContent = "计算超时，请稍后刷新批次状态";
  }

  function renderOwnerReport(report) {
    if (!ownerReport || !ownerCounts || !ownerIssues) return;
    ownerCounts.replaceChildren();
    ownerIssues.replaceChildren();
    ownerCounts.textContent = formatProcurementSummary(report);
    for (const [category, heading] of [
      ["candidate", "预计需待办门店及具体问题"],
      ["offset", "有逐项差异、期间净额抵消（仅提示，不派发）"],
    ]) {
      const stores = (report.stores || []).filter((store) => store.category === category);
      const section = document.createElement("section");
      const title = document.createElement("h4");
      title.textContent = `${heading}：${stores.length} 家`;
      section.append(title);
      for (const store of stores) {
        const detail = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = `${store.name} · 期间净差异 ${(store.netDifferenceCents / 100).toFixed(2)} 元 · ${store.itemCount} 项`;
        detail.append(summary);
        const list = document.createElement("ul");
        for (const issue of store.issues || []) {
          const item = document.createElement("li");
          item.textContent = `${issue.date || "日期未注明"} · ${issue.product || "商品未注明"} · 差异 ${(issue.differenceCents / 100).toFixed(2)} 元`;
          list.append(item);
        }
        detail.append(list);
        section.append(detail);
      }
      ownerIssues.append(section);
    }
    ownerReport.hidden = false;
  }

  async function refreshOwnerReport(batchId) {
    if (ownerReport) ownerReport.hidden = true;
    try {
      const response = await window.fetch(`/api/procurement/reconciliation/batches/${batchId}/report`);
      if (response.ok) {
        const report = await response.json();
        procurementReports.set(batchId, report);
        if (currentBatchId === batchId) renderOwnerReport(report);
      }
    } catch (error) {
      // 报告不可用不应遮蔽批次自身状态；下次打开时重新读取。
    }
  }

  function renderReviewState(batch) {
    const downloaded = downloadedBatches.has(batch.batchId);
    const message = downloaded
      ? "请逐店核对下载的表格，确认无误后点击“创建并推送待办”。"
      : "计算完成，差异提醒已生成。请下载表格逐店核查。";
    if (auditStatus) auditStatus.textContent = message;
    if (pushStatus) pushStatus.textContent = "";
    if (reviewHint) {
      reviewHint.hidden = false;
      reviewHint.textContent = downloaded
        ? "核查无误后，由你点击下方按钮创建并推送待办。"
        : "请先下载对账表格，逐店核对差异与负责人信息，再确认推送。";
    }
    setPushButton("确认无误，创建并推送待办", {
      disabled: !downloaded, approved: batch.status === "AUDIT_APPROVED",
    });
  }

  summaryLink?.addEventListener("click", () => {
    if (!currentBatch || !["AUDIT_PENDING", "AUDIT_APPROVED"].includes(currentBatch.status)) return;
    downloadedBatches.add(currentBatch.batchId);
    renderReviewState(currentBatch);
  });

  document.addEventListener("procurement:open-batch", (event) => {
    const batchId = event.detail?.batchId;
    const trigger = document.querySelector('[data-upload="procurement"]');
    if (!batchId || !trigger) return;
    currentBatchId = batchId;
    currentBatch = null;
    if (modal.hidden) openModal(trigger);
    else pollBatch(batchId);
  });

  approveButton?.addEventListener("click", async () => {
    if (!currentBatchId || approveButton.disabled) return;
    const batchId = currentBatchId;
    if (approveButton.dataset.action === "refresh") {
      await pollBatch(batchId);
      return;
    }
    approveButton.disabled = true;
    try {
      if (approveButton.dataset.approved !== "true") {
        const approved = await window.fetch(`/api/procurement/reconciliation/batches/${batchId}/approve`, { method: "POST" });
        if (!approved.ok) throw new Error("approval failed");
        if (currentBatchId !== batchId) return;
        approveButton.dataset.approved = "true";
      }
      const pushed = await window.fetch(`/api/procurement/reconciliation/batches/${batchId}/dispatch`, {
        method: "POST", body: new URLSearchParams({ confirm: "true" }),
      });
      if (!pushed.ok) throw new Error("dispatch failed");
      if (currentBatchId !== batchId) return;
      showToast("正在创建并推送待办...");
      await pollPush(batchId, { notify: true });
    } catch (error) {
      if (currentBatchId !== batchId) return;
      showPushRefresh("创建及推送请求未确认，请刷新状态查看结果");
      showToast("请刷新推送状态，确认结果后再操作");
    }
  });

  function dispatchCounts(info) {
    return {
      successful: (info?.createdTodos ?? 0) + (info?.alreadyCreatedTodos ?? 0),
      unsuccessful: new Set([...(info?.unmappedStores || []), ...(info?.failedStores || [])]).size,
    };
  }

  function formatProcurementSummary(report, info = null) {
    const parts = [];
    if (report) parts.push(`参与对账${report.totalStores}家`);
    if (info) {
      parts.push(`成功下发${dispatchCounts(info).successful}家`);
    }
    if (report) {
      parts.push(`预计需待办${report.candidateStores}家`);
      parts.push(`无需待办${report.noDifferenceStores + report.offsetStores}家`);
    }
    if (info) {
      parts.push(`未成功${dispatchCounts(info).unsuccessful}家`);
    }
    return parts.join("，");
  }

  function renderPushSummary(batch) {
    if (!pushStatus) return [];
    const info = batch?.dispatch || null;
    if (!info) {
      pushStatus.textContent = "";
      return [];
    }
    const report = procurementReports.get(batch.batchId || currentBatchId);
    const summary = formatProcurementSummary(report, info);
    const showInOwnerReport = report && ownerCounts && ownerReport && !ownerReport.hidden;
    if (showInOwnerReport) ownerCounts.textContent = summary;
    const warnings = [];
    if (info.unmappedStores?.length) {
      warnings.push(`未匹配到责任人的门店 ${info.unmappedStores.length} 家：${info.unmappedStores.join("、")}`);
    }
    if (info.failedStores?.length) {
      const reasons = new Map((info.failureDetails || []).map((item) => [item.store, item.reason]));
      warnings.push(`推送失败 ${info.failedStores.length} 家：${info.failedStores.map((item) => `${item}${reasons.has(item) ? `（${reasons.get(item)}）` : ""}`).join("、")}`);
    }
    pushStatus.textContent = [showInOwnerReport ? "" : summary, ...warnings].filter(Boolean).join("；");
    pushStatus.className = warnings.length ? "push-summary is-warning" : "push-summary";
    return warnings;
  }

  function setPushButton(label, { disabled = true, approved = false, action = "dispatch" } = {}) {
    if (!approveButton) return;
    approveButton.hidden = false;
    approveButton.disabled = disabled;
    approveButton.textContent = label;
    approveButton.dataset.approved = String(approved);
    approveButton.dataset.action = action;
  }

  function showPushRefresh(message) {
    if (auditStatus) auditStatus.textContent = message;
    setPushButton("刷新推送状态", { disabled: false, action: "refresh" });
  }

  function renderDispatchState(batch, { notify = false } = {}) {
    if (reviewHint) reviewHint.hidden = true;
    if (batch.status === "DISPATCHING") {
      if (auditStatus) auditStatus.textContent = "正在创建并推送待办...";
      setPushButton("正在创建并推送待办...");
      return false;
    }
    if (batch.status === "CANCELLED") {
      if (auditStatus) auditStatus.textContent = "已取消";
      setPushButton("已取消");
      return true;
    }
    if (!["DISPATCHED", "FAILED"].includes(batch.status)) return false;
    const warnings = renderPushSummary(batch);
    const info = batch.dispatch;
    const counts = dispatchCounts(info);
    let message;
    if (batch.status === "DISPATCHED") {
      message = warnings.length ? "待办创建及推送结束，部分门店未成功" : "待办创建成功，推送完成";
      setPushButton(message);
    } else if (!batch.resultPath && !info) {
      message = `计算失败：${batch.errorMessage || "请检查上传文件"}`;
      setPushButton("计算失败，请重新提交文件");
    } else {
      message = counts.successful > 0 && counts.unsuccessful > 0
        ? "待办创建及推送结束，部分门店未成功" : "待办创建及推送失败";
      if (info && counts.unsuccessful > 0) {
        message += `（成功${counts.successful}家，未成功${counts.unsuccessful}家）`;
      } else if (batch.errorMessage) {
        message += `：${batch.errorMessage}`;
      }
      if (batch.resultPath && info) {
        setPushButton("重试未成功门店", { disabled: false, approved: true });
      } else {
        setPushButton("刷新推送状态", { disabled: false, action: "refresh" });
      }
    }
    if (auditStatus) auditStatus.textContent = message;
    if (notify) showToast(message);
    return true;
  }

  async function refreshReceipts(batchId) {
    try {
      const response = await window.fetch(`/api/procurement/reconciliation/batches/${batchId}/receipts`);
      if (!response.ok) return;
      const data = await response.json();
      const summary = data.summary || {};
      const completed = summary.completedStores ?? 0;
      const pending = summary.uncompletedStores ?? 0;
      if (pushStatus) {
        const line = `门店处理回执：已处理 ${completed} 家 / 待处理 ${pending} 家`;
        pushStatus.textContent = pushStatus.textContent ? `${pushStatus.textContent}；${line}` : line;
      }
      if (receiptsLink && data.receiptReportReady) {
        receiptsLink.href = `/api/procurement/reconciliation/batches/${batchId}/receipt-report`;
        receiptsLink.hidden = false;
      }
    } catch (error) {
      // 回执稍后由定时任务更新，这里失败不影响推送结果展示
    }
  }

  async function pollPush(batchId, { notify = false } = {}) {
    if (!batchId || currentBatchId !== batchId) return;
    renderDispatchState({ status: "DISPATCHING" });
    for (let attempt = 0; attempt < 100; attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 3000));
      if (currentBatchId !== batchId) return;
      try {
        const response = await window.fetch(`/api/procurement/reconciliation/batches/${batchId}`);
        if (!response.ok) throw new Error("status request failed");
        const batch = await response.json();
        if (currentBatchId !== batchId) return;
        currentBatch = { ...batch, batchId };
        if (renderDispatchState(batch, { notify })) {
          if (batch.status === "DISPATCHED") await refreshReceipts(batchId);
          return;
        }
      } catch (error) {
        if (currentBatchId !== batchId) return;
        if (auditStatus) auditStatus.textContent = "正在等待待办创建结果...";
        setPushButton("正在确认创建结果...");
      }
    }
    showPushRefresh("暂未确认待办创建结果，请刷新状态查看");
  }
})();
