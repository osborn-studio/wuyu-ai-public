(() => {
  "use strict";

  const form = document.getElementById("excelForm");
  const fileInput = document.getElementById("excelFile");
  const fileName = document.getElementById("fileName");
  const fileHint = document.getElementById("fileHint");
  const status = document.getElementById("submitStatus");

  function clearSelection() {
    fileName.textContent = "选择 Excel 文件";
    fileHint.textContent = ".xls / .xlsx";
  }

  function formatSize(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }

  fileInput.addEventListener("change", () => {
    status.textContent = "";
    status.classList.remove("is-error");
    const file = fileInput.files?.[0];
    if (!file) {
      clearSelection();
      return;
    }
    if (!/\.(xls|xlsx)$/i.test(file.name)) {
      fileInput.value = "";
      clearSelection();
      status.classList.add("is-error");
      status.textContent = "请选择 .xls 或 .xlsx 文件";
      return;
    }
    fileName.textContent = file.name;
    fileHint.textContent = formatSize(file.size);
  });

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    status.classList.remove("is-error");
    status.textContent = "提交成功";
  });
})();
