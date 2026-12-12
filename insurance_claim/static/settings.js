const $ = (id) => document.getElementById(id);
const status = (message, bad = false) => { $("status").textContent = message; $("status").classList.toggle("bad", bad); };
const post = async (url) => {
  const response = await fetch(url, { method: "POST" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
  return data;
};
document.addEventListener("DOMContentLoaded", () => {
  $("settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const payload = { base_url: $("base-url").value.trim(), model: $("model").value.trim(), api_key: $("api-key").value.trim() };
    try {
      const response = await fetch("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
      status(`已保存；Key 掩码 ${data.key_masked || "未设置"}`);
      $("api-key").value = "";
      location.reload();
    } catch (error) { status(`保存失败：${error.message}`, true); }
  });
  $("probe").addEventListener("click", async () => {
    status("探测中…");
    try { const data = await post("/api/settings/probe"); status(`连通：${data.model} @ ${data.host}`); }
    catch (error) { status(`探测失败：${error.message}`, true); }
  });
  $("clear").addEventListener("click", async () => {
    try { await post("/api/settings/clear"); status("Key 已清除。"); location.reload(); }
    catch (error) { status(`清除失败：${error.message}`, true); }
  });
});
