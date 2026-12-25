"use strict";

const byId = (id) => document.getElementById(id);
const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
const parentOf = (path) => path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
const baseName = (path) => path.split("/").at(-1);
const joinPath = (prefix, name) => prefix ? prefix + "/" + name : name;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(className, text, handler) {
  const node = element("button", className, text);
  node.type = "button";
  node.addEventListener("click", handler);
  return node;
}

function stored(storage, key, fallback) {
  try { return storage.getItem(key) ?? fallback; } catch { return fallback; }
}

function persist(storage, key, value) {
  try { storage.setItem(key, value); } catch { /* Private browsing may disable storage. */ }
}

function initTheme() {
  const toggle = byId("theme-toggle");
  function apply(theme) {
    document.documentElement.dataset.bsTheme = theme;
    toggle.textContent = theme === "dark" ? "Light theme" : "Dark theme";
    toggle.setAttribute("aria-pressed", String(theme === "light"));
  }
  apply(stored(localStorage, "ovgme-theme", "dark") === "light" ? "light" : "dark");
  toggle.addEventListener("click", () => {
    const theme = document.documentElement.dataset.bsTheme === "dark" ? "light" : "dark";
    apply(theme);
    persist(localStorage, "ovgme-theme", theme);
  });
}

function openDialog(id) {
  const dialog = byId(id);
  if (dialog && !dialog.open) dialog.showModal();
}

document.querySelectorAll("[data-open-dialog]").forEach((trigger) => {
  trigger.addEventListener("click", () => openDialog(trigger.dataset.openDialog));
});
document.querySelectorAll("[data-close-dialog]").forEach((trigger) => {
  trigger.addEventListener("click", () => trigger.closest("dialog").close());
});
initTheme();
document.querySelectorAll("time[data-local-date]").forEach((node) => {
  const date = new Date(node.dateTime);
  if (!Number.isNaN(date.getTime())) {
    node.textContent = date.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  }
});

function prettySize(bytes) {
  if (bytes < 1024) return bytes + " B";
  const units = ["KiB", "MiB", "GiB"];
  let amount = bytes / 1024;
  let index = 0;
  while (amount >= 1024 && index < units.length - 1) {
    amount /= 1024;
    index += 1;
  }
  return amount.toFixed(amount < 10 ? 1 : 0) + " " + units[index];
}

/* Native multipart XHR streams files and exposes upload progress. */
function transfer(url, data, controls) {
  const { container, progress, label, cancel, error, busy, complete, working } = controls;
  const xhr = new XMLHttpRequest();
  container.hidden = false;
  progress.removeAttribute("value");
  label.textContent = working || "Uploading…";
  error.textContent = "";
  if (cancel) cancel.disabled = false;
  busy(true);
  let settled = false;
  function finish(message, location) {
    if (settled) return;
    settled = true;
    if (cancel) cancel.onclick = null;
    container.hidden = true;
    if (location) {
      // Completed forms stay locked even if navigation is slow or interrupted.
      // Dismiss the dialog and expose a safe GET link before navigating.
      complete?.(true);
      const notice = byId("operation-notice");
      const link = element("a", "alert-link", "View results");
      link.href = location;
      notice.replaceChildren(document.createTextNode("Operation completed. "), link);
      notice.hidden = false;
      window.location.assign(location);
    } else {
      busy(false);
      error.textContent = message;
      complete?.(false);
    }
  }
  try {
    xhr.open("POST", url);
    xhr.responseType = "json";
    xhr.setRequestHeader("Accept", "application/json");
    xhr.setRequestHeader("X-CSRF-Token", csrf);
    if (cancel) {
      progress.value = 0;
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) {
          progress.value = Math.round(100 * event.loaded / event.total);
          label.textContent = "Uploading " + progress.value + "%";
        } else {
          progress.removeAttribute("value");
        }
      };
      xhr.upload.onload = () => {
        progress.removeAttribute("value");
        label.textContent = "Validating and saving…";
        cancel.disabled = true;
      };
      cancel.onclick = () => xhr.abort();
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300 && xhr.response?.url) {
        const location = new URL(xhr.response.url, window.location.href);
        if (location.origin === window.location.origin) {
          finish("", location.href);
          return;
        }
      }
      finish(xhr.response?.error || "The request could not be completed (HTTP " + xhr.status + ").");
    };
    xhr.onerror = () => finish("Connection interrupted. Check Projects before retrying.");
    xhr.onabort = () => finish("Upload canceled. Check Projects before retrying if processing had started.");
    xhr.send(cancel ? data : new URLSearchParams(data));
  } catch {
    finish("Could not start the request. Check Projects before retrying.");
  }
}

function initOnceForms() {
  document.querySelectorAll("[data-once-form]").forEach((form) => {
    const ownDialog = form.closest("dialog");
    const progressDialog = form.dataset.progressDialog ? byId(form.dataset.progressDialog) : null;
    const container = (progressDialog || form).querySelector("[data-transfer-status]");
    const error = form.querySelector("[data-transfer-error]");
    const submit = form.querySelector('button[type="submit"]');
    const cancel = form.querySelector("[data-cancel-transfer]");
    const controls = Array.from(form.elements).filter((control) =>
      control !== cancel && !control.disabled && control.type !== "hidden");
    let active = false;
    let sent = false;
    const dialog = progressDialog || ownDialog;
    dialog?.addEventListener("cancel", (event) => {
      if (active) event.preventDefault();
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (active || sent) return;
      if (form.hasAttribute("data-upload-form")) {
        const archive = form.querySelector('input[name="archive"]').files[0];
        const maximum = Number(form.dataset.maxArchiveBytes);
        if (archive?.size > maximum) {
          error.textContent = "ZIP file is " + prettySize(archive.size) +
            "; maximum is " + prettySize(maximum) + ".";
          return;
        }
      }
      if (form.hasAttribute("data-legacy-import") &&
          !form.querySelector('input[name="archives"]:checked')) {
        error.textContent = "Select at least one archive to import.";
        return;
      }
      // Capture values before disabling any controls, and synchronously latch.
      const data = new FormData(form);
      sent = true;
      const originalLabel = submit.textContent;
      const originalClasses = submit.className;
      transfer(form.action, data, {
        container,
        progress: container.querySelector("progress"),
        label: container.querySelector('[role="status"]'),
        cancel,
        error,
        working: form.dataset.working,
        busy: (value) => {
          active = value;
          form.setAttribute("aria-busy", String(value));
          for (const control of controls) control.disabled = value;
          // A submitted form is one-shot, even if its outcome is uncertain.
          submit.disabled = true;
          submit.textContent = value ? form.dataset.working : originalLabel;
          submit.className = originalClasses;
          if (value) {
            submit.classList.remove("btn-primary", "btn-outline-secondary");
            submit.classList.add("btn-secondary");
          }
          if (progressDialog && value) openDialog(progressDialog.id);
        },
        complete: (success) => {
          active = false;
          form.setAttribute("aria-busy", "false");
          if (progressDialog?.open) progressDialog.close();
          if (success) {
            if (ownDialog?.open) ownDialog.close();
            submit.textContent = "Completed";
          } else {
            const reload = element("a", "alert-link", "Reload page");
            reload.href = window.location.pathname;
            error.append(document.createTextNode(" "), reload);
          }
        },
      });
    });
  });
}

function readEntryFile(entry) {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}

function readDirectory(reader) {
  return new Promise((resolve, reject) => reader.readEntries(resolve, reject));
}

async function gatherEntry(entry, prefix, batch) {
  const path = joinPath(prefix, entry.name);
  if (entry.isFile) {
    batch.files.push({ file: await readEntryFile(entry), path });
  } else if (entry.isDirectory) {
    batch.folders.push(path);
    const reader = entry.createReader();
    let children;
    while ((children = await readDirectory(reader)).length) {
      for (const child of children) {
        await gatherEntry(child, path, batch);
      }
    }
  }
}

async function dropBatch(dataTransfer) {
  const items = Array.from(dataTransfer.items || []).filter((item) => item.kind === "file");
  const entries = items.map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
  const files = Array.from(dataTransfer.files || []);
  if (entries.length && entries.length === items.length) {
    const batch = { files: [], folders: [] };
    for (const entry of entries) await gatherEntry(entry, "", batch);
    return batch;
  }
  return { files: files.map((file) => ({ file, path: file.name })), folders: [] };
}

function initResizers(layout) {
  document.querySelectorAll("[data-resize]").forEach((handle) => {
    const tree = handle.dataset.resize === "tree";
    const property = tree ? "--tree-width" : "--properties-width";
    const other = tree ? "--properties-width" : "--tree-width";
    const minimum = Number(handle.getAttribute("aria-valuemin"));
    const maximum = Number(handle.getAttribute("aria-valuemax"));
    function width(name) { return Number.parseFloat(getComputedStyle(layout).getPropertyValue(name)); }
    function apply(value) {
      const available = Math.max(minimum, layout.clientWidth - width(other) - 318);
      const next = Math.round(Math.min(maximum, available, Math.max(minimum, value)));
      layout.style.setProperty(property, next + "px");
      handle.setAttribute("aria-valuenow", String(next));
    }
    handle.addEventListener("keydown", (event) => {
      const direction = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
      if (!direction) return;
      event.preventDefault();
      apply(width(property) + direction * (tree ? 12 : -12));
    });
    handle.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      const start = event.clientX;
      const initial = width(property);
      handle.setPointerCapture(event.pointerId);
      const move = (next) => apply(initial + (next.clientX - start) * (tree ? 1 : -1));
      const stop = () => {
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("lostpointercapture", stop);
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("lostpointercapture", stop);
    });
  });
}

function initEditor() {
  const layout = byId("editor-layout");
  if (!layout) return;
  const entries = JSON.parse(byId("payload-data").textContent);
  const folders = new Set(entries.filter((entry) => entry.directory).map((entry) => entry.path));
  const groups = new Map();
  for (const entry of entries) {
    const parent = parentOf(entry.path);
    if (!groups.has(parent)) groups.set(parent, []);
    groups.get(parent).push(entry);
  }
  const key = "ovgme-folder-" + layout.dataset.projectId;
  let current = stored(sessionStorage, key, "");
  while (current && !folders.has(current)) current = parentOf(current);
  let uploading = false;
  const error = byId("workspace-error");
  const sizeNode = byId("total-size");
  const existingBytes = Number(sizeNode.dataset.bytes);
  sizeNode.textContent = prettySize(existingBytes);

  function navigate(path) {
    current = path;
    persist(sessionStorage, key, path);
    render();
  }

  function folderButton(path, name, depth) {
    const node = button("tree-button", undefined, () => navigate(path));
    node.style.paddingLeft = (8 + Math.min(depth, 12) * 12) + "px";
    node.append(element("span", "folder-icon"), element("span", "", name));
    if (current === path) node.setAttribute("aria-current", "page");
    node.title = path || "Package root";
    return node;
  }

  function renderTree() {
    const tree = byId("folder-tree");
    const content = document.createDocumentFragment();
    content.append(folderButton("", "Package root", 0));
    for (const path of Array.from(folders).sort()) {
      content.append(folderButton(path, baseName(path), path.split("/").length));
    }
    tree.replaceChildren(content);
  }

  function renderBreadcrumbs() {
    const nav = byId("breadcrumbs");
    const nodes = [button("crumb-button", "Package root", () => navigate(""))];
    const parts = current ? current.split("/") : [];
    let path = "";
    for (const part of parts) {
      path = joinPath(path, part);
      const target = path;
      nodes.push(element("span", "text-body-secondary", "/"),
        button("crumb-button", part, () => navigate(target)));
    }
    nav.replaceChildren(...nodes);
  }

  function rename(entry) {
    byId("rename-path").value = entry.path;
    byId("rename-name").value = baseName(entry.path);
    openDialog("rename-dialog");
    byId("rename-name").select();
  }

  function remove(entry) {
    byId("remove-path").value = entry.path;
    byId("remove-name").textContent = entry.path;
    byId("confirm-item").checked = false;
    openDialog("remove-dialog");
  }

  function renderRows() {
    const rows = byId("file-rows");
    const children = [...(groups.get(current) || [])].sort((a, b) =>
      Number(b.directory) - Number(a.directory) || a.path.localeCompare(b.path)
    );
    const fragment = document.createDocumentFragment();
    for (const entry of children) {
      const row = element("tr");
      const name = element("td");
      const title = entry.directory
        ? button("entry-name", undefined, () => navigate(entry.path))
        : element("span", "entry-name");
      title.append(element("span", entry.directory ? "folder-icon" : "file-icon"),
        element("span", "", baseName(entry.path)));
      name.append(title);
      const size = element("td", "text-body-secondary text-nowrap",
        entry.directory ? "—" : prettySize(entry.size));
      const action = element("td");
      const rowActions = element("div", "row-actions");
      const renameButton = button("row-action", "Rename", () => rename(entry));
      renameButton.setAttribute("aria-label", "Rename " + baseName(entry.path));
      const deleteButton = button("row-action", "Delete", () => remove(entry));
      deleteButton.setAttribute("aria-label", "Delete " + baseName(entry.path));
      rowActions.append(renameButton, deleteButton);
      action.append(rowActions);
      row.append(name, size, action);
      fragment.append(row);
    }
    rows.replaceChildren(fragment);
    byId("workspace-empty").hidden = children.length !== 0;
    byId("workspace-count").textContent = children.length + " item" + (children.length === 1 ? "" : "s");
  }

  function render() {
    renderTree();
    renderBreadcrumbs();
    renderRows();
  }

  function sendBatch(batch) {
    if (uploading) return;
    if (!batch.files.length && !batch.folders.length) {
      error.textContent = "No files or folders were selected.";
      return;
    }
    const maxFile = Number(layout.dataset.maxFileBytes);
    const maxTotal = Number(layout.dataset.maxTotalBytes);
    const maxEntries = Number(layout.dataset.maxEntries);
    const oversized = batch.files.find((item) => item.file.size > maxFile);
    const total = batch.files.reduce((sum, item) => sum + item.file.size, existingBytes);
    if (oversized) {
      error.textContent = oversized.file.name + " is " + prettySize(oversized.file.size) +
        "; maximum file size is " + prettySize(maxFile) + ".";
      return;
    }
    if (total > maxTotal) {
      error.textContent = "Project would contain " + prettySize(total) +
        "; maximum payload size is " + prettySize(maxTotal) + ". Reduce the selected files.";
      return;
    }
    if (batch.files.length + batch.folders.length > maxEntries) {
      error.textContent = "Selection exceeds the package limit of " +
        maxEntries.toLocaleString() + " files and folders.";
      return;
    }
    const data = new FormData();
    data.append("revision", layout.dataset.revision);
    for (const item of batch.files) {
      data.append("paths", joinPath(current, item.path));
      data.append("files", item.file, item.file.name);
    }
    for (const folder of batch.folders) data.append("folders", joinPath(current, folder));
    transfer(layout.dataset.uploadUrl, data, {
      container: byId("transfer-status"),
      progress: byId("transfer-progress"),
      label: byId("transfer-label"),
      cancel: byId("cancel-upload"),
      error,
      busy: (value) => {
        uploading = value;
        byId("pick-files").disabled = value;
        byId("pick-folder").disabled = value;
        layout.setAttribute("aria-busy", String(value));
      },
      complete: (success) => {
        if (success) layout.setAttribute("aria-busy", "false");
      }
    });
  }

  function pick(input, trigger, folder) {
    byId(trigger).addEventListener("click", () => byId(input).click());
    byId(input).addEventListener("change", (event) => {
      const batch = {
        files: Array.from(event.target.files).map((file) => ({
          file, path: folder ? (file.webkitRelativePath || file.name) : file.name
        })),
        folders: []
      };
      event.target.value = "";
      sendBatch(batch);
    });
  }
  pick("file-picker", "pick-files", false);
  pick("folder-picker", "pick-folder", true);

  const zone = byId("drop-zone");
  zone.addEventListener("dragover", (event) => {
    event.preventDefault();
    if (!uploading) zone.classList.add("dragging");
    event.dataTransfer.dropEffect = uploading ? "none" : "copy";
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("dragging"));
  zone.addEventListener("drop", async (event) => {
    event.preventDefault();
    zone.classList.remove("dragging");
    if (uploading) return;
    try { sendBatch(await dropBatch(event.dataTransfer)); }
    catch { error.textContent = "Unable to read the dropped folder. Try the folder picker."; }
  });
  document.querySelectorAll("[data-new-folder]").forEach((node) => {
    node.addEventListener("click", () => {
      byId("new-folder-name").value = "";
      openDialog("folder-dialog");
    });
  });
  byId("folder-form").addEventListener("submit", () => {
    byId("new-folder-path").value = joinPath(current, byId("new-folder-name").value);
  });
  document.querySelector("[data-export-form]").addEventListener("submit", () => {
    byId("export-status").textContent = "Building ZIP. Your browser will start the download when ready.";
  });
  initResizers(layout);
  render();
}

initOnceForms();
initEditor();

/* Browse local directories without uploading their contents or persisting a selection. */
function initLegacyFolderPicker() {
  const dialog = byId("legacy-folder-picker");
  if (!dialog) return;
  const input = byId("legacy-directory");
  const current = byId("folder-current");
  const list = byId("folder-list");
  const error = byId("folder-error");
  const up = byId("folder-up");
  const select = byId("folder-select");
  let location = null;
  let serial = 0;

  async function load(path) {
    const requestId = ++serial;
    select.disabled = true;
    up.disabled = true;
    list.replaceChildren(element("p", "text-body-secondary p-2 mb-0", "Loading…"));
    error.textContent = "";
    try {
      const response = await fetch(dialog.dataset.browseUrl, {
        method: "POST",
        headers: {"Accept": "application/json", "X-CSRF-Token": csrf},
        body: new URLSearchParams({path}),
      });
      const data = await response.json();
      if (requestId !== serial || !dialog.open) return;
      if (!response.ok) throw new Error(data.error || "Unable to browse this folder.");
      location = data;
      current.textContent = data.path || "Computer";
      list.replaceChildren();
      for (const folder of data.folders) {
        const entry = button("folder-entry", folder.name, () => load(folder.path));
        list.append(entry);
      }
      if (!data.folders.length) {
        list.append(element("p", "text-body-secondary p-2 mb-0", "No subfolders."));
      }
      select.disabled = !data.selectable;
      up.disabled = !data.path;
    } catch (failure) {
      if (requestId !== serial || !dialog.open) return;
      list.replaceChildren();
      error.textContent = failure.message || "Unable to browse this folder.";
      up.disabled = !location?.path;
    }
  }

  byId("legacy-browse").addEventListener("click", () => {
    location = null;
    current.textContent = "Computer";
    openDialog(dialog.id);
    load(input.value.trim());
  });
  byId("folder-computer").addEventListener("click", () => load(""));
  up.addEventListener("click", () => load(location?.parent || ""));
  select.addEventListener("click", () => {
    if (location?.selectable) {
      input.value = location.path;
      dialog.close();
      input.focus();
    }
  });
  dialog.addEventListener("close", () => { serial += 1; });
}

initLegacyFolderPicker();

/* Deployment and removal share the same progress and cancellation workflow. */
function initDeploymentProgress() {
  const dialog = byId("deployment-progress");
  if (!dialog) return;
  const meter = byId("deployment-meter");
  const phase = byId("deployment-phase");
  const bytes = byId("deployment-bytes");
  const file = byId("deployment-file");
  const message = byId("deployment-message");
  const cancel = byId("deployment-cancel");
  const back = byId("deployment-return");
  const reviewLink = byId("deployment-review");
  let reviewUrl;
  let statusUrl = dialog.dataset.statusUrl;
  let cancelUrl = dialog.dataset.cancelUrl;
  let finished = false;
  let cancelling = false;
  let operation = dialog.dataset.operation;

  function label() { return operation === "remove" ? "Removal" : "Deployment"; }

  function prepare(mode) {
    operation = mode;
    byId("deployment-progress-title").textContent = label() + " progress";
    meter.setAttribute("aria-label", label() + " progress");
    phase.textContent = "Preparing " + label().toLowerCase();
    message.textContent = mode === "remove"
      ? "Original files will be restored." : "Existing files are backed up before installation.";
  }

  function stop(title, detail, success = false, redirect = true) {
    finished = true;
    phase.textContent = title;
    message.textContent = detail;
    file.textContent = "";
    bytes.textContent = "";
    meter.value = success ? 100 : 0;
    cancel.hidden = true;
    cancel.disabled = true;
    back.hidden = false;
    if (!success && operation === "remove" && reviewUrl) {
      reviewLink.href = reviewUrl;
      reviewLink.hidden = false;
    }
    if (success && redirect) window.location.assign(dialog.dataset.homeUrl);
  }

  function update(job) {
    if (finished) return;
    if (job.state !== "running") {
      const title = label() + " " + {succeeded: "complete", cancelled: "cancelled",
        failed: "failed"}[job.state];
      stop(title, job.message, job.state === "succeeded", !job.recovery_path);
      return;
    }
    phase.textContent = job.phase;
    file.textContent = job.current_file;
    if (job.total === null) {
      meter.removeAttribute("value");
      bytes.textContent = "";
    } else {
      const percent = job.total ? Math.min(100, job.completed / job.total * 100) : 100;
      meter.value = percent;
      const amount = job.unit === "items"
        ? job.completed + " / " + job.total + " items"
        : prettySize(job.completed) + " / " + prettySize(job.total);
      bytes.textContent = amount + " (" + Math.floor(percent) + "%)";
    }
    cancel.disabled = cancelling || !job.can_cancel;
    message.textContent = job.cancel_requested
      ? "Cancellation requested. Waiting for safe cleanup or restoration…"
      : job.can_cancel ? "You may cancel before finalization." : "Finishing safely. Please wait.";
  }

  async function poll() {
    if (finished) return;
    try {
      const response = await fetch(statusUrl, {headers: {"Accept": "application/json"}});
      const data = await response.json();
      if (response.status === 404) {
        stop(label() + " status unavailable", data.error);
        return;
      }
      if (!response.ok) throw new Error(data.error);
      update(data);
    } catch {
      message.textContent = "Connection interrupted. Retrying operation status…";
    }
    if (!finished) window.setTimeout(poll, 350);
  }

  cancel.addEventListener("click", async () => {
    cancelling = true;
    cancel.disabled = true;
    message.textContent = "Requesting cancellation…";
    try {
      const response = await fetch(cancelUrl, {
        method: "POST", headers: {"Accept": "application/json", "X-CSRF-Token": csrf},
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error);
      update(data);
    } catch {
      message.textContent = "Could not confirm cancellation. Checking operation status…";
    } finally {
      cancelling = false;
    }
  });

  dialog.addEventListener("cancel", (event) => event.preventDefault());

  document.querySelectorAll("[data-mod-form]").forEach((form) => {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const review = form.querySelector('[name="review_token"]');
      if (review && !review.value) return;
      const body = new FormData(form);
      prepare(form.dataset.operation);
      reviewUrl = form.dataset.removalReview;
      const trigger = document.querySelector('[data-mod-trigger="' + form.dataset.modForm + '"]');
      for (const control of [trigger, form.querySelector('[type="submit"]')]) {
        if (!control) continue;
        control.disabled = true;
        control.classList.remove("btn-success", "btn-danger", "btn-outline-danger");
        control.classList.add("btn-secondary");
        control.textContent = operation === "remove" ? "Removing…" : "Deploying…";
      }
      form.closest("dialog")?.close();
      openDialog(dialog.id);
      try {
        const response = await fetch(form.action, {
          method: "POST", headers: {"Accept": "application/json", "X-CSRF-Token": csrf},
          body,
        });
        const data = await response.json();
        if (!response.ok) {
          stop(label() + " could not start", data.error);
          return;
        }
        statusUrl = data.status_url;
        cancelUrl = data.cancel_url;
        poll();
      } catch {
        stop("Connection interrupted", "Return to Projects to check whether the operation started.");
      }
    });
  });

  if (statusUrl) {
    openDialog(dialog.id);
    poll();
  }
}

initDeploymentProgress();

/* Read-only preflight and installed comparison share the same paged table. */
const comparisonChanges = {
  add: ["Add", "success"], replace: ["Replace", "warning"], identical: ["Identical", "secondary"],
  remove: ["Removed from project", "warning"], changed: ["Changed", "warning"],
  create_folder: ["Create folder", "success"], existing_folder: ["Existing folder", "secondary"],
};
const comparisonLive = {
  matches: ["Matches journal", "success"], modified: ["Modified", "danger"],
  missing: ["Missing", "danger"], unsafe: ["Cannot verify", "warning"],
};

function comparisonBadge(definition, count) {
  const [label, color] = definition;
  return element("span", "badge text-bg-" + color, count === undefined ? label : label + ": " + count);
}

function initComparison(panel) {
  const dialog = panel.closest("dialog");
  const installed = panel.dataset.comparisonMode === "installed";
  const content = panel.querySelector("[data-comparison-content]");
  const status = panel.querySelector("[data-comparison-status]");
  const blockers = panel.querySelector("[data-comparison-blockers]");
  const summary = panel.querySelector("[data-comparison-summary]");
  const filter = panel.querySelector("[data-comparison-filter]");
  const search = panel.querySelector("[data-comparison-search]");
  const rows = panel.querySelector("[data-comparison-rows]");
  const previous = panel.querySelector("[data-comparison-prev]");
  const next = panel.querySelector("[data-comparison-next]");
  const refresh = panel.querySelector("[data-comparison-refresh]");
  const submit = !installed ? dialog.querySelector('[type="submit"]') : null;
  const token = !installed ? dialog.querySelector('[name="review_token"]') : null;
  let data = [];
  let page = 0;
  let pending = false;
  const pageSize = 100;

  function render() {
    const term = search.value.toLowerCase().trim();
    const selected = data.filter(row =>
      (filter.value === "all" || row.change === filter.value ||
        (filter.value === "live" && row.live && row.live !== "matches")) &&
      (row.path.toLowerCase().includes(term) || row.detail.toLowerCase().includes(term))
    );
    page = Math.min(page, Math.max(0, Math.ceil(selected.length / pageSize) - 1));
    const start = page * pageSize;
    rows.replaceChildren(...selected.slice(start, start + pageSize).map(row => {
      const tr = element("tr");
      const path = element("td", "", row.path);
      if (row.detail) path.append(element("div", "text-body-secondary small", row.detail));
      const change = element("td");
      change.append(comparisonBadge(comparisonChanges[row.change]));
      tr.append(path, change);
      if (installed) {
        const live = element("td");
        if (row.live) live.append(comparisonBadge(comparisonLive[row.live]));
        else live.textContent = "—";
        tr.append(live);
      }
      return tr;
    }));
    panel.querySelector("[data-comparison-count]").textContent = selected.length ?
      (start + 1) + "–" + Math.min(start + pageSize, selected.length) + " of " + selected.length : "No matching paths";
    previous.disabled = page === 0;
    next.disabled = start + pageSize >= selected.length;
  }

  function show(result) {
    data = result.rows;
    const counts = new Map();
    data.forEach(row => counts.set(row.change, (counts.get(row.change) || 0) + 1));
    summary.replaceChildren(...Object.entries(comparisonChanges)
      .filter(([key]) => counts.has(key))
      .map(([key, definition]) => comparisonBadge(definition, counts.get(key))));
    const changedLive = data.filter(row => row.live && row.live !== "matches").length;
    if (changedLive) summary.append(comparisonBadge(["Live differences", "danger"], changedLive));
    filter.replaceChildren(element("option", "", "All paths"));
    filter.firstElementChild.value = "all";
    for (const [key, definition] of Object.entries(comparisonChanges)) {
      if (!counts.has(key)) continue;
      const option = element("option", "", definition[0]);
      option.value = key;
      filter.append(option);
    }
    if (installed) {
      const option = element("option", "", "Live differences");
      option.value = "live";
      filter.append(option);
    }
    const version = result.version || "unversioned";
    panel.querySelector("[data-comparison-version]").textContent = installed ?
      "Installed revision " + result.installed_revision + " · " + (result.installed_version || "unversioned") +
        " → Project revision " + result.revision + " · " + version :
      "Project revision " + result.revision + " · " + version;
    const warning = panel.querySelector("[data-comparison-warning]");
    warning.hidden = !result.destination_changed;
    warning.textContent = "Project destination changed. Live comparisons use the recorded installed root.";
    blockers.replaceChildren(...result.blockers.map(message => element("div", "", message)));
    blockers.hidden = !result.blockers.length;
    if (submit) {
      token.value = result.token || "";
      submit.disabled = !token.value || result.blockers.length > 0;
    }
    status.textContent = result.blockers.length ? "Deployment blocked" : "Review complete";
    search.value = "";
    page = 0;
    content.hidden = false;
    render();
  }

  async function load() {
    if (pending) return;
    pending = true;
    refresh.disabled = true;
    if (submit) { submit.disabled = true; token.value = ""; }
    status.textContent = "Analyzing files…";
    content.hidden = true;
    blockers.hidden = true;
    try {
      const response = await fetch(panel.dataset.comparisonUrl, {
        method: "POST", headers: {"Accept": "application/json", "X-CSRF-Token": csrf},
        body: new URLSearchParams({revision: panel.dataset.comparisonRevision, mode: panel.dataset.comparisonMode}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Unable to review files.");
      if (dialog.open) show(result);
    } catch (error) {
      if (dialog.open) {
        status.textContent = "Review unavailable";
        blockers.textContent = error.message || "Unable to review files.";
        blockers.hidden = false;
      }
    } finally {
      pending = false;
      refresh.disabled = false;
    }
  }

  const trigger = document.querySelector('[data-comparison-trigger][data-open-dialog="' + dialog.id + '"]');
  if (trigger) trigger.addEventListener("click", load);
  refresh.addEventListener("click", load);
  for (const control of [filter, search]) {
    control.addEventListener(control === filter ? "change" : "input", () => { page = 0; render(); });
  }
  search.addEventListener("keydown", event => { if (event.key === "Enter") event.preventDefault(); });
  previous.addEventListener("click", () => { page -= 1; render(); });
  next.addEventListener("click", () => { page += 1; render(); });
  dialog.addEventListener("close", () => { if (!dialog.open && submit) { submit.disabled = true; token.value = ""; } });
}
document.querySelectorAll("[data-comparison-url]").forEach(initComparison);

/* Merge updates use a private stage, with a server-side cancellation checkpoint. */
function initMerge(form) {
  const stage = form.id === "merge-stage";
  const applying = form.id === "merge-apply";
  const publishing = applying || form.id === "repair-apply";
  const uploadForm = stage || form.id === "repair-stage";
  const submit = form.querySelector('[type="submit"]');
  const container = form.querySelector("[data-merge-progress]");
  const meter = container.querySelector("progress");
  const label = container.querySelector("[data-merge-label]");
  const cancel = container.querySelector("[data-merge-cancel]");
  const error = form.querySelector("[data-merge-error]");
  let batch = {files: [], folders: []};
  let busy = false;
  let xhr;
  let timer;
  let uploading = false;
  let cancelRequested = false;
  const headers = {"Accept": "application/json", "X-CSRF-Token": csrf};

  async function discard() {
    const response = await fetch(form.dataset.cancel, {method: "POST", headers});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Unable to cancel update.");
    return result.url;
  }

  async function poll() {
    try {
      const response = await fetch(form.dataset.status, {headers});
      if (!response.ok || !busy || uploading) return;
      const result = await response.json();
      label.textContent = result.phase;
      if (result.total > 0) meter.value = Math.min(100, result.done * 100 / result.total);
      else meter.removeAttribute("value");
      cancel.disabled = !result.cancelable || cancelRequested;
    } catch { /* The operation response reports failures. */ }
  }

  if (stage) {
    const mode = byId("merge-mode");
    const files = byId("merge-files");
    const folders = byId("merge-folders");
    function choose(next, kind) {
      batch = next;
      mode.value = kind;
      byId("merge-selection").textContent = batch.files.length + " files · " +
        batch.folders.length + " folders" +
        (batch.files.length === 1 ? " · " + batch.files[0].path : "");
    }
    byId("merge-pick").onclick = () => files.click();
    byId("merge-folder").onclick = () => folders.click();
    files.onchange = () => choose({files: Array.from(files.files).map(file => ({
      file, path: file.name
    })), folders: []}, files.files.length === 1 && files.files[0].name.toLowerCase().endsWith(".zip") ? "zip" : "files");
    folders.onchange = () => choose({files: Array.from(folders.files).map(file => ({
      file, path: file.webkitRelativePath
    })), folders: []}, "files");
    const zone = byId("merge-drop");
    zone.ondragover = event => { event.preventDefault(); };
    zone.ondrop = async event => {
      event.preventDefault();
      if (busy) return;
      try {
        const next = await dropBatch(event.dataTransfer);
        choose(next, next.files.length === 1 && !next.folders.length &&
          next.files[0].path.toLowerCase().endsWith(".zip") ? "zip" : "files");
      } catch { error.textContent = "Unable to read the dropped update."; }
    };
  } else if (applying) {
    const replacements = Array.from(form.querySelectorAll('[name="replace"]'));
    const removals = Array.from(form.querySelectorAll('[name="remove"]'));
    const treeRows = new Map(Array.from(byId("merge-tree").children).map(row => [row.dataset.path, row]));
    function refreshTree() {
      for (const checkbox of removals) treeRows.get(checkbox.value).hidden = checkbox.checked;
      byId("merge-count").textContent = "(" + (treeRows.size -
        removals.filter(box => box.checked).length) + " entries)";
    }
    removals.forEach(box => box.onchange = refreshTree);
    refreshTree();
    byId("replace-all").onclick = () => {
      const checked = replacements.some(box => !box.checked);
      replacements.forEach(box => { box.checked = checked; });
      byId("replace-all").textContent = checked ? "Keep all changed files" : "Select all replacements";
    };
  }
  if (!uploadForm) {
    byId("discard-merge").onclick = async () => {
      if (busy) return;
      try { window.location.assign(await discard()); }
      catch (problem) { error.textContent = problem.message; }
    };
  }

  if (!submit) return; // Unresolved layout reviews only support revising or discarding.
  cancel.onclick = async () => {
    if (uploading) { xhr.abort(); return; }
    cancelRequested = true;
    cancel.disabled = true;
    try { await discard(); label.textContent = "Canceling…"; }
    catch (problem) { error.textContent = problem.message; cancelRequested = false; }
  };
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (busy) return;
    if (stage && !batch.files.length && !batch.folders.length) {
      error.textContent = "Choose an update first.";
      return;
    }
    const data = new FormData(form);
    if (stage) {
      batch.files.forEach(({file, path}) => { data.append("files", file); data.append("paths", path); });
      batch.folders.forEach(path => data.append("folders", path));
    }
    busy = true;
    cancelRequested = false;
    for (const control of form.querySelectorAll("input, textarea, select, button")) control.disabled = true;
    submit.classList.add("disabled");
    container.hidden = false;
    cancel.disabled = false;
    error.textContent = "";
    meter.removeAttribute("value");
    label.textContent = uploadForm ? "Uploading…" : publishing ? "Writing package…" : "Preparing preview…";
    xhr = new XMLHttpRequest();
    xhr.open("POST", form.action);
    xhr.responseType = "json";
    for (const [name, value] of Object.entries(headers)) xhr.setRequestHeader(name, value);
    uploading = uploadForm;
    if (uploadForm) {
      xhr.upload.onprogress = event => {
        if (event.lengthComputable) meter.value = event.loaded / event.total * 100;
      };
      xhr.upload.onload = () => {
        uploading = false;
        meter.removeAttribute("value");
        label.textContent = "Validating update…";
      };
    }
    timer = setInterval(poll, 350);
    function finish(message) {
      clearInterval(timer);
      if (xhr.status >= 200 && xhr.status < 300 && xhr.response?.url) {
        window.location.assign(xhr.response.url);
        return;
      }
      busy = false;
      uploading = false;
      container.hidden = true;
      error.textContent = message;
      for (const control of form.querySelectorAll("input, textarea, select, button")) control.disabled = false;
      submit.classList.remove("disabled");
      if (publishing) {
        submit.disabled = true;
        byId("discard-merge").disabled = true;
        error.textContent += " Start a new review before retrying.";
      }
    }
    xhr.onload = () => finish(xhr.response?.error || "Update could not be completed.");
    xhr.onerror = () => finish("Connection interrupted. Check the project before retrying.");
    xhr.onabort = () => finish("Upload canceled. No package was published.");
    xhr.send(data);
  });
}
document.querySelectorAll("[data-merge-operation]").forEach(initMerge);

// Batch progress uses the server's immutable snapshot; completed results are rendered by Flask.
const batchProgress = document.querySelector("[data-batch-status]");
if (batchProgress) {
  const pollBatch = async () => {
    try {
      const response = await fetch(batchProgress.dataset.batchStatus, { cache: "no-store" });
      if (!response.ok) throw new Error("Status unavailable");
      const status = await response.json();
      if (status.state === "complete") {
        window.location.reload();
        return;
      }
      batchProgress.querySelector("progress").value = status.finished;
      batchProgress.querySelector("[data-batch-label]").textContent =
        `${status.finished} of ${status.total} finished`;
      document.querySelectorAll("[data-batch-item]").forEach((item, index) => {
        item.textContent = status.items[index];
      });
    } catch {
      batchProgress.querySelector("[data-batch-label]").textContent =
        "Status unavailable. Retrying…";
    }
    window.setTimeout(pollBatch, 1000);
  };
  window.setTimeout(pollBatch, 500);
}

// Choosing a layout schema explicitly chooses its destination profile, not a base directory.
const repairSchema = document.getElementById("repair-schema");
if (repairSchema) {
  repairSchema.addEventListener("change", () => {
    const target = repairSchema.selectedOptions[0]?.dataset.target;
    if (target) document.getElementById("repair-target").value = target;
  });
}

const layoutSuggestion = document.getElementById("use-layout-suggestion");
if (layoutSuggestion) {
  layoutSuggestion.addEventListener("click", () => {
    document.getElementById("layout-rules").value = Array.from(
      document.querySelectorAll("[data-suggested-rule]"), item => item.textContent
    ).join("\n");
  });
}
