(() => {
  "use strict";
  const surface = document.getElementById("payrollContent");
  if (surface) setup(surface);
  const entry = document.getElementById("openPayroll");
  if (entry && typeof HTMLDialogElement !== "undefined") {
    const dialog = document.createElement("dialog");
    dialog.id = "payrollDialog";
    dialog.className = "payroll-dialog";
    dialog.setAttribute("aria-labelledby", "payrollTitle");
    document.body.append(dialog);
    let loading;
    entry.addEventListener("click", async event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      try {
        loading ||= fetch(entry.href, {cache:"no-store"})
          .then(response => {
            if (!response.ok) throw new Error("无法载入算薪");
            return response.text();
          })
          .then(html => {
            const page = new DOMParser().parseFromString(html, "text/html");
            const content = document.importNode(page.getElementById("payrollContent"), true);
            content.querySelector(".return-link").hidden = true;
            const close = content.querySelector(".payroll-close");
            close.hidden = false;
            close.addEventListener("click", () => dialog.close());
            dialog.append(content);
            setup(content);
          });
        await loading;
        if (!dialog.open) dialog.showModal();
        dialog.firstElementChild.dispatchEvent(new Event("payroll-open"));
      } catch {
        window.location.assign(entry.href);
      }
    });
    dialog.addEventListener("click", event => {
      if (event.target === dialog) dialog.close();
    });
    dialog.addEventListener("close", () => { dialog.firstElementChild?.dispatchEvent(new Event("payroll-lock")); entry.focus(); });
  }

  function setup(container) {
    const el = id => container.querySelector("#"+id);
    const form = el("payrollForm");
    if (!form) return;
    const status = el("payrollStatus");
    const result = el("payrollResult");
    const access = el("accessCode");
    const fileQueues = Array.from(form.querySelectorAll(".file-field input[multiple]"), input => {
      const notice = append(input.parentElement, "small", "已选 0 份");
      notice.className = "file-notice";
      notice.setAttribute("role", "status");
      const list = append(input.parentElement, "ul", "");
      list.className = "selected-files";
      list.hidden = true;
      return {input, notice, list, files: []};
    });
    const fmt = new Intl.NumberFormat("zh-HK", {minimumFractionDigits:2,maximumFractionDigits:2});
    const currency = value => value == null ? "—" : fmt.format(value);
    let downloadUrl = "";
    let busy = false;
    let unlocked = false;
    let unlocking = false;
    let historyVersion = 0;
    let historyRuns = [];
    let historyRequest = Promise.resolve();
    let currentRun = null;
    let expiryTimer;
    let restoreTimer;
    const retentionDate = new Intl.DateTimeFormat("zh-CN", {timeZone:"Asia/Shanghai",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
    const headers = () => access.value ? {"Authorization":"Bearer " + access.value} : {};
    const signal = (message, error = false) => {
      status.textContent = message;
      status.classList.toggle("error", error);
    };
    function clearResult() {
      historyVersion += 1;
      currentRun = null;
      result.hidden = true;
      el("payrollFileList").replaceChildren();
      el("confirmedMaster").value = "";
      downloadUrl = "";
      el("payrollRetention").textContent = "结果生成后保留 7 天，到期自动清理。";
      signal("");
    }
    let defaultPeriod = "";
    function refreshDefaultPeriod() {
      const parts = new Intl.DateTimeFormat("en-US", {timeZone:"Asia/Shanghai",year:"numeric",month:"numeric"}).formatToParts(new Date());
      let year = Number(parts.find(part => part.type === "year").value);
      let month = Number(parts.find(part => part.type === "month").value) - 1;
      if (month === 0) { year -= 1; month = 12; }
      const next = year+"-"+String(month).padStart(2,"0");
      if (!form.elements.period.value || form.elements.period.value === defaultPeriod) form.elements.period.value = next;
      defaultPeriod = next;
    }
    refreshDefaultPeriod();

    function append(parent, tag, text) {
      const node = document.createElement(tag);
      node.textContent = text;
      parent.append(node);
      return node;
    }

    const fileKey = file => JSON.stringify([file.name, file.size]);
    const queuedKeys = () => new Set(fileQueues.flatMap(queue => queue.files.map(fileKey)));

    function renderFiles(queue, duplicates = new Set()) {
      const {input, notice, list, files} = queue;
      notice.textContent = "已选 "+files.length+" 份";
      if (duplicates.size) {
        notice.textContent += "。文件名和大小相同，已跳过："+[...duplicates].join("、");
      }
      notice.classList.toggle("warning", duplicates.size > 0);
      list.hidden = files.length === 0;
      list.replaceChildren();
      files.forEach((file, index) => {
        const row = append(list, "li", "");
        const size = file.size.toLocaleString("zh-HK")+" 字节";
        append(append(row, "span", file.name), "small", size);
        const remove = append(row, "button", "移除");
        remove.type = "button";
        remove.setAttribute("aria-label", "移除 "+file.name+"（"+size+"）");
        remove.addEventListener("click", () => {
          files.splice(index, 1);
          renderFiles(queue);
          const next = list.children[Math.min(index, files.length - 1)]?.lastElementChild;
          (next || input).focus();
        });
      });
    }

    function addFiles(queue) {
      const keys = queuedKeys();
      const duplicates = new Set();
      for (const file of queue.input.files) {
        const key = fileKey(file);
        if (keys.has(key)) {
          duplicates.add(file.name);
        } else {
          keys.add(key);
          queue.files.push(file);
        }
      }
      queue.input.value = "";
      renderFiles(queue, duplicates);
    }

    function readList(section, list, items) {
      section.hidden = !items.length;
      list.replaceChildren();
      items.forEach(item => append(list, "li", item));
    }

    async function readConfig() {

      const modelStatus = el("payrollModelStatus");
      modelStatus.hidden = true;
      const period = form.elements.period.value;
      const credential = access.value;
      try {
        const config = await requestJSON("/api/payroll/config?period="+encodeURIComponent(period));
        if (period !== form.elements.period.value || credential !== access.value) return;

        const templateStatus = period && config.systemTemplate === false ? "所选工资期尚未配置工资母版。" : "";
        el("payrollTemplateStatus").textContent = config.formulaPeriod
          ? "当前使用 "+config.formulaPeriod+" 起生效的人事公式。"
          : config.templatePeriod ? "当前使用 "+config.templatePeriod+" 母版公式。" : templateStatus;
        modelStatus.textContent = templateStatus || config.modelStatus || "";
        modelStatus.hidden = !modelStatus.textContent;
        return config;
      } catch (error) {
        if (credential === access.value) signal(error.message, true);
      }
    }

    async function requestJSON(url, options = {}) {
      const credential = access.value;
      let response;
      try {
        response = await fetch(url, {cache:"no-store", ...options, headers:headers()});
      } catch {
        throw new Error("无法连接本地算薪服务，请检查服务是否启动后重试。");
      }
      if (response.status === 401 && credential === access.value) {
        lock();
        signal("请输入正确的算薪访问码。", true);
      }
      let data;
      try {
        data = await response.json();
      } catch {
        throw new Error("算薪服务返回异常（"+response.status+"），请稍后重试。");
      }
      if (!response.ok) {
        const detail = typeof data.detail === "string" ? data.detail : "提交未完成，请检查上传资料。";
        const error = new Error(detail);
        error.status = response.status;
        throw error;
      }
      return data;
    }

    function setBusy(value) {
      busy = value;
      const controls = [...form.querySelectorAll("input, button"),
        ...el("payrollFileList").querySelectorAll("button"), el("clearPayroll"), el("downloadPayroll"),
        el("splitPayroll"), el("confirmedMaster"), el("payrollTemplateFile"),
        el("payrollTemplateDownload"), el("payrollTemplateUpload")];
      for (const input of controls) input.disabled = value;
    }

    function refreshRetention() {
      clearTimeout(expiryTimer);
      const now = Date.now();
      historyRuns = historyRuns.filter(run => Date.parse(run.expiresAt) > now);
      if (currentRun && Date.parse(currentRun.expiresAt) <= now) {
        clearResult();
        signal("本次结果已保留满 7 天并到期清理，请重新计算。");
      }
      if (historyRuns.length) {
        const next = Math.min(...historyRuns.map(run => Date.parse(run.expiresAt)));
        expiryTimer = setTimeout(refreshRetention, Math.max(1, next - now));
      }
    }

    async function loadHistory(restore = false) {
      if (busy || !unlocked) return;
      clearTimeout(restoreTimer);
      const version = ++historyVersion;
      // Opening the dialog and unlocking may overlap. Queue history reads so
      // they cannot contend for the server's payroll operation lock.
      historyRequest = historyRequest.then(async () => {
        if (version !== historyVersion || busy) return;
        try {
          const data = await requestJSON("/api/payroll/runs");
          if (version !== historyVersion || busy) return;
          historyRuns = data.runs;
          refreshRetention();
          if (restore && historyRuns.length) {
            const latest = await requestJSON("/api/payroll/runs/"+historyRuns[0].runId);
            if (version === historyVersion && !busy) { render(latest); signal(""); }
          } else if (restore && !historyRuns.length && currentRun) {
            clearResult();
          }
        } catch (error) {
          if (version === historyVersion) {
            if (error.status === 409 && unlocked) {
              signal("后台正在处理算薪，完成后将自动显示保存的结果。");
              restoreTimer = setTimeout(() => loadHistory(true), 5000);
            } else signal(error.message, true);
          }
        }
      });
      return historyRequest;
    }

    function renderSettlements(settlements) {
      el("settlementSection").hidden = !settlements.length;
      const rows = el("settlementRows");
      rows.replaceChildren();
      for (const item of settlements) {
        const row = append(rows, "tr", "");
        const name = append(row, "td", item.name);
        append(name, "small", item.department).className = "source-meta";
        append(row, "td", item.mode);
        for (const key of ["gross", "net", "paid", "remaining", "cost"]) append(row, "td", currency(item[key]));
        const details = append(append(row, "td", ""), "details", "");
        append(details, "summary", item.payments.length+" 笔");
        if (item.end) append(details, "p", "离职日期 "+item.end);
        if (item.employerMpf != null || item.employeeMpf != null) {
          append(details, "p", "雇主 MPF "+currency(item.employerMpf)+" · 员工 MPF "+currency(item.employeeMpf));
        }
        for (const payment of item.payments) {
          append(details, "p", [payment.date, currency(payment.amount), payment.source, payment.reference, payment.note].filter(Boolean).join(" · "));
        }
      }
    }

    function render(data, reveal = false) {
      if (Date.parse(data.expiresAt) <= Date.now()) {
        refreshRetention();
        return;
      }
      if (!unlocked) return;
      currentRun = data;
      const isSplit = data.stage === "split";
      const retained = isSplit ? "上传原件及门店文件"
        : data.stage === "confirmed" ? "本次回传原件、确认总表及门店文件" : "本次结果";
      el("resultTitle").textContent = isSplit ? "门店拆分结果" : "工资计算结果";
      el("payrollAttentionTitle").textContent = isSplit ? "门店拆分待核" : "未计入本次工资表的员工及发薪前待办";
      el("payrollRetention").textContent = retained+"将于 "+retentionDate.format(new Date(data.expiresAt))+" 自动清理（北京时间）。到期前重新打开并解锁即可查看；点击全部清除数据可提前删除。";
      const attention = data.attentionItems || data.pending || [];
      readList(el("payrollAttention"), el("attentionItems"), attention);
      el("attentionSummary").textContent = isSplit ? "待核项目已标注在对应门店文件中。" : data.apiAudit
        ? "已核对 "+data.apiAudit.people+" 人的工资金额，"+(data.apiAudit.discrepancies ? data.apiAudit.discrepancies+" 人的金额需要人工检查。" : "金额核对未发现差异。")+(data.excludedEmployees?.length ? "另有 "+data.excludedEmployees.length+" 条员工记录未计入本次工资表，请按下方名单补齐资料后重新计算。" : "")+(attention.length ? "发薪前请逐项处理以下提醒。" : "当前无未处理提醒。")
        : data.stage === "needs_input" ? "本次没有资料完整的可计薪员工，尚未生成工资表。请按下方名单补齐资料后重新计算。" : "此记录尚未完成工资金额核对，请重新计算后核对。";
      el("payrollAttention").hidden = isSplit && !attention.length;
      renderDelivery(data);
      el("resultMeta").textContent = isSplit
        ? (data.period ? data.period+" 工资期｜" : "")+"已拆分 "+data.people+" 条明细｜"+data.departments.length+" 份门店文件"
        : data.period+" 工资期｜已计算 "+data.people+" 人｜收到 "+data.attendancePeople+" 人的考勤"+(data.excludedEmployees?.length ? "｜未计入工资表的记录 "+data.excludedEmployees.length+" 条，原因见下方提醒" : "")
          +(data.formulaTemplatePeriod ? "｜公式版本 "+data.formulaTemplatePeriod : "")+"｜金额单位为港元";
      downloadUrl = data.downloadUrl || "";
      el("downloadPayroll").hidden = !downloadUrl;
      const metrics = el("metrics");
      metrics.hidden = !data.totals;
      metrics.replaceChildren();
      if (data.totals) {
        const values = [
          ["总收入",currency(data.totals["收入"])],
          ["应付净薪",currency(data.totals["应付净薪"])],
          ["工资成本",currency(data.totals["工资成本"])],
          ["已确认支付",data.totals["已确认支付"] == null ? "待人事核对" : currency(data.totals["已确认支付"])],
          ["扣除已支付后的待发金额",data.totals["扣已确认后待发"] == null ? "待人事核对" : currency(data.totals["扣已确认后待发"])],
          ["法定假日工资",currency(data.totals["法定假日工资"])],
          ...(!isSplit ? [["强积金（MPF）重点核对",String(data.mpfReviewPeople)+" 人"]] : []),
        ];
        for (const [name,value] of values) {
          const card=append(metrics,"dl","");
          card.className="metric";
          append(card,"dt",name);
          append(card,"dd",value);
        }
      }
      renderSettlements(data.settlements || []);
      result.hidden=false;
      if (reveal) {
        el("resultTitle").focus({preventScroll:true});
        result.scrollIntoView({block:"start", inline:"nearest"});
      }
    }

    el("payrollTemplateDownload").addEventListener("click", async () => {
      if (busy || !unlocked) return;
      const period = form.elements.period.value;
      if (!period) {
        signal("请先选择工资期。", true);
        form.elements.period.focus();
        return;
      }
      setBusy(true);
      try {
        await downloadFile("/api/payroll/templates/formulas?period="+encodeURIComponent(period), "香港薪酬公式-"+period+".xlsx");
      } catch (error) {
        signal(error.message, true);
      } finally {
        setBusy(false);
      }
    });

    el("payrollTemplateForm").addEventListener("submit", async event => {
      event.preventDefault();
      if (busy || !unlocked) return;
      const period = form.elements.period.value;
      const input = el("payrollTemplateFile");
      const file = input.files?.[0];
      if (!period || !file || !/\.(xlsx|xlsm)$/i.test(file.name)) {
        signal("请选择工资期，并上传 .xlsx 或 .xlsm 公式模板。", true);
        (!period ? form.elements.period : input).focus();
        return;
      }
      const body = new FormData();
      body.append("period", period);
      body.append("template", file);
      setBusy(true);
      signal("正在校验并覆盖薪酬公式…");
      try {
        const result = await requestJSON("/api/payroll/templates/formulas", {method:"POST", body});
        input.value = "";
        if (unlocked) {
          el("payrollTemplateStatus").textContent = "当前使用 "+result.formulaPeriod+" 起生效的人事公式。";
          signal(result.formulaPeriod+" 的薪酬公式已更新，可重新计算并生成总表。");
        }
      } catch (error) {
        signal(error.message, true);
      } finally {
        setBusy(false);
      }
    });

    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (busy || !unlocked) return;
      const hasFiles = name => fileQueues.some(queue => queue.input.name === name && queue.files.length);
      if (!hasFiles("roster")) {
        signal("请至少选择一份花名册。", true);
        el("payrollRoster").focus();
        return;
      }
      const body = new FormData(form);
      for (const {input, files} of fileQueues) {
        body.delete(input.name);
        for (const file of files) body.append(input.name, file);
      }
      setBusy(true);
      signal("正在逐人计算并核对工资。资料不完整的员工会列入提醒，其他员工继续计算。请保持页面打开。");
      try {
        const data = await requestJSON("/api/payroll/runs", {method:"POST",body});
        historyRuns.unshift(data);
        refreshRetention();
        signal("");
        render(data, true);
      } catch (error) {
        signal(error.message||"请求未完成，请检查服务状态。",true);
      } finally {
        setBusy(false);
      }
    });

    el("clearPayroll").addEventListener("click", async () => {
      if (busy || !unlocked) return;
      if (!window.confirm("确定清除全部算薪数据吗？\n页面已选资料和全部保存的算薪结果将被清除，无法恢复。")) return;
      historyVersion += 1;
      clearTimeout(restoreTimer);
      setBusy(true);
      try {
        await requestJSON("/api/payroll/runs", {method:"DELETE"});
        form.reset();
        el("payrollTemplateFile").value = "";
        refreshDefaultPeriod();
        await readConfig();
        for (const queue of fileQueues) {
          queue.files.length = 0;
          queue.input.value = "";
          renderFiles(queue);
        }
        historyRuns = [];
        clearResult();
        refreshRetention();
        signal("已清除上传资料及全部保存的算薪结果。");
      } catch (error) {
        signal(error.message, true);
      } finally {
        setBusy(false);
      }
    });

    el("downloadPayroll").addEventListener("click",async () => {
      if (!/^\/api\/payroll\/runs\/[0-9a-f]{32}\/download$/.test(downloadUrl)) return;
      try {
        const response=await fetch(downloadUrl,{headers:headers()});
        if(!response.ok) throw new Error("下载未完成，文件可能已经过期。");
        const url=URL.createObjectURL(await response.blob());
        const a=document.createElement("a");
        const month = currentRun?.period?.replace("-", "");
        a.href=url;a.download=month ? "香港工资"+month+".zip" : "香港工资.zip";a.click();
        setTimeout(()=>URL.revokeObjectURL(url),1000);
      } catch (error) {
        signal(error.message,true);
      }
    });
    async function downloadFile(url, name) {
      const response = await fetch(url, {headers:headers(), cache:"no-store"});
      if (!response.ok) throw new Error("下载未完成，请检查密码或记录是否过期。");
      const objectUrl = URL.createObjectURL(await response.blob());
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = name;
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    }

    function renderDelivery(data) {
      el("deliveryStage").textContent = data.stage === "split"
        ? "可下载上传原件及各门店的工资明细与汇总。"
        : data.stage === "needs_input"
        ? "本次仅生成核验说明，可下载 ZIP 查看全部提醒；补充资料后重新计算工资。"
        : data.stage === "confirmed"
        ? "已按确认总表生成门店文件。请完成内部发薪复核后使用。"
        : "下载总表并在 Excel 中核对，完成后可通过上方入口拆分门店。";
      const list = el("payrollFileList");
      list.replaceChildren();
      (data.files || []).forEach((name, index) => {
        const row = append(list, "li", "");
        append(row, "span", name);
        const button = append(row, "button", "下载");
        button.type = "button";
        button.addEventListener("click", async () => {
          try { await downloadFile("/api/payroll/runs/"+data.runId+"/files/"+index, name.split("/").pop()); }
          catch (error) { signal(error.message, true); }
        });
      });
    }

    el("confirmPayrollForm").addEventListener("submit", async event => {
      event.preventDefault();
      if (busy || !unlocked) return;
      const input = el("confirmedMaster");
      const file = input.files?.[0];
      if (!file || !/\.(xlsx|xlsm)$/i.test(file.name)) {
        signal("请选择 .xlsx 或 .xlsm 工资总表。",true);
        input.focus();
        return;
      }
      const body = new FormData();
      body.append("master",file);
      if (form.elements.period.value) body.append("period", form.elements.period.value);
      setBusy(true);
      signal("正在读取总表并按门店生成文件…");
      try {
        const data = await requestJSON("/api/payroll/split",{method:"POST",body});
        input.value = "";
        historyRuns.unshift(data);
        refreshRetention();
        render(data,true);
        signal("已生成 "+data.departments.length+" 份门店文件，上传原件和门店文件保留 7 天。");
      } catch (error) { signal(error.message,true); }
      finally { setBusy(false); }
    });
    function lock() {
      unlocked = false;
      el("payrollTemplateFile").value = "";
      clearTimeout(restoreTimer);
      access.value = "";
      el("payrollWorkspace").hidden = true;
      el("accessRow").hidden = false;
      clearResult();
      historyRuns = [];
      refreshRetention();
    }
    async function unlock(event) {
      event?.preventDefault();
      if (unlocking || !access.value.trim()) return;
      unlocking = true;
      el("unlockPayroll").disabled = true;
      refreshDefaultPeriod();
      const credential = access.value;
      signal("正在验证算薪密码…");
      const config = await readConfig();
      if (config && credential === access.value) {
        unlocked = true;
        el("accessRow").hidden = true;
        el("payrollWorkspace").hidden = false;
        signal("");
        await loadHistory(true);
      }
      unlocking = false;
      el("unlockPayroll").disabled = false;
    }
    access.addEventListener("input", () => signal(""));
    el("accessRow").addEventListener("submit", unlock);
    form.elements.period.addEventListener("change",readConfig);
    form.addEventListener("change", event => {
      if (event.target === access) return;
      const queue = fileQueues.find(item => item.input === event.target);
      if (queue) addFiles(queue);
    });
    container.addEventListener("payroll-lock", lock);
    container.addEventListener("payroll-open", () => { refreshDefaultPeriod(); if (unlocked) return loadHistory(true); access.focus(); });
    lock();
  }
})();
