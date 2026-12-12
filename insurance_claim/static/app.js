const $ = (id) => document.getElementById(id);
const api = async (url, options = {}) => {
  const response = await fetch(url, options);
  const text = await response.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { detail: text }; }
  if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
  return data;
};
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const show = (id, message, bad = false) => { const el = $(id); if (!el) return; el.textContent = message; el.classList.toggle("bad", bad); };
let bundle = null;

const renderFacts = (draft) => {
  const counts = draft.counts || (draft.hard_facts && draft.hard_facts.counts);
  if ($("kpi-items")) $("kpi-items").textContent = `${counts.items_total} / ${counts.items_self_pay}`;
  if ($("kpi-docs")) $("kpi-docs").textContent = `${counts.documents_total} / ${counts.documents_missing}`;
  if ($("kpi-gaps")) $("kpi-gaps").textContent = `${counts.gaps_total} / ${counts.gaps_blocking}`;
  const table = $("facts");
  if (table) {
    const facts = draft.hard_facts;
    const rows = [["申报总额", facts.totals.invoice_total], ["计入基数", facts.totals.includable_base],
      ["预计报销", facts.settlement.reimbursement], ["个人负担", facts.settlement.patient_share],
      ["勾稽失败", counts.checks_failed], ["阻断缺口", counts.gaps_blocking]];
    const body = table.querySelector("tbody"); body.innerHTML = "";
    rows.forEach(([label, value]) => { const row = document.createElement("tr"); row.innerHTML = `<td data-label="指标">${label}</td><td data-label="数值">${value}</td>`; body.appendChild(row); });
  }
  if ($("facts-json")) $("facts-json").textContent = JSON.stringify(draft.hard_facts, null, 2);
};

const renderCandidates = (draft) => {
  const table = $("candidates"); if (!table) return;
  const body = table.querySelector("tbody"); body.innerHTML = "";
  draft.candidates.forEach((item) => {
    const row = document.createElement("tr");
    row.innerHTML = `<td data-label="候选"><code>${item.candidate_id}</code> ${item.label}</td><td data-label="分档">${item.band_label}</td><td data-label="金额">${item.amount ?? "—"}</td><td data-label="重点">${item.critical ? "关键" : "常规"}</td>`;
    body.appendChild(row);
  });
};

const renderPlan = (data) => {
  const box = $("plan-box"); if (!box) return;
  box.innerHTML = "";
  const head = document.createElement("p"); head.className = "muted";
  head.textContent = `工具 v${data.plan.summary.tool_version} · ${data.plan.summary.step_count} 步 · 成功调用 ${data.plan.summary.tool_calls} 次`;
  box.appendChild(head);
  data.plan.trace.forEach((step) => { const line = document.createElement("p"); line.className = "refs"; line.textContent = `第 ${step.step} 步 ${step.action}${step.tool ? " · " + step.tool : ""} · ${step.ok ? "成功" : "失败"} · ${step.reason || ""}`; box.appendChild(line); });
  if ($("memo-box")) $("memo-box").innerHTML = `<p>${data.review.summary}</p><p class="muted">逐笔 ${data.review.item_notes.length} · 缺口 ${data.review.gap_notes.length} · 行动 ${data.review.actions.length}</p>`;
};

const loadSample = async () => { const sample = await api("/api/sample"); $("case-json").value = JSON.stringify(sample, null, 2); return sample; };

const runAgent = async () => {
  const button = $("run-agent"); button.disabled = true;
  show("status", "规则层重算核算，运行时模型开始逐轮查项目、缺口与待遇…");
  try {
    if (!$("case-json").value.trim()) await loadSample();
    bundle = await post("/api/agent", JSON.parse($("case-json").value));
    if ($("bundle-panel")) $("bundle-panel").hidden = false;
    if ($("bundle-json")) $("bundle-json").textContent = JSON.stringify(bundle, null, 2);
    renderPlan(bundle);
    show("status", `完成：${bundle.plan.summary.step_count} 步、${bundle.plan.summary.tool_calls} 次工具调用，已通过金额、分档、缺口覆盖与措辞门禁。`);
  } catch (error) { show("status", `运行失败：${error.message}`, true); } finally { button.disabled = false; }
};

const confirmBundle = async () => {
  if (!bundle) return;
  show("status", "确认中：重算核算、规划轨迹与三段 SHA…");
  try {
    const record = await post("/api/confirm", { case: bundle.case, bundle, action_edits: {} });
    $("download-json").href = `/export.json?review_id=${record.review_id}`;
    $("download-md").href = `/export.md?review_id=${record.review_id}`;
    $("download-json").hidden = false; $("download-md").hidden = false;
    show("status", `已保存，正式说明单 ${record.review_id}。`);
  } catch (error) { show("status", `确认失败：${error.message}`, true); }
};

const refresh = async () => {
  if (!$("case-json") || $("case-json").value.trim()) return;
  try {
    const sample = await api("/api/sample");
    $("case-json").value = JSON.stringify(sample, null, 2);
    const draft = await post("/api/intake", sample);
    renderFacts(draft); renderCandidates(draft);
    show("status", "已载入样例，可直接运行模型。");
  } catch (error) { show("status", `载入样例失败：${error.message}`, true); }
};

document.addEventListener("DOMContentLoaded", () => {
  if ($("load-sample")) $("load-sample").addEventListener("click", async () => {
    try { const sample = await loadSample(); const draft = await post("/api/intake", sample); renderFacts(draft); renderCandidates(draft); show("status", "样例已载入。"); } catch (error) { show("status", `载入失败：${error.message}`, true); }
  });
  if ($("run-agent")) $("run-agent").addEventListener("click", runAgent);
  if ($("confirm")) $("confirm").addEventListener("click", confirmBundle);
  if ($("case-json")) refresh();
  const model = $("kpi-model");
  if (model) api("/api/model-status").then((data) => { model.textContent = data.configured ? data.model : "未配置"; }).catch(() => { model.textContent = "未配置"; });
});
