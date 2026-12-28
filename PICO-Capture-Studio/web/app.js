(() => {
  "use strict";

  const HAND_EDGES = [
    [1,0],[1,2],[2,3],[3,4],[4,5],[1,6],[6,7],[7,8],[8,9],[9,10],
    [1,11],[11,12],[12,13],[13,14],[14,15],[1,16],[16,17],[17,18],[18,19],[19,20],
    [1,21],[21,22],[22,23],[23,24],[24,25]
  ];

  const state = {
    config: null,
    batches: [],
    devices: [],
    live: null,
    studio: null,
    streamMode: 2, // 0 raw, 1 fused, 2 overlay
    batchArmed: false,
    countdownEnd: 0,
    countdownKind: "episode", // episode | calibration
    lastSpokenSec: -1,
    activeTicket: null,
    ownedTickets: {},
    rejectedSessions: new Set(),
    watchedSession: null,
    exportedSessions: new Set(),
    autoStopSent: false,
    lastBatchResult: null,
    // 3D camera & trails
    yaw: 0.65,
    pitch: 0.42,
    dist: 0.88,
    center: { x: 0, y: 1.0, z: 0 },
    centeredOnce: false,
    trails: [[], [], [], []],
    // Review tab
    reviewData: null,
    reviewFilter: "all",
    selectedEp: null,
    // Align polling
    alignTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function toast(msg, isErr = false) {
    const el = $("toast");
    el.textContent = msg;
    el.style.borderColor = isErr ? "#ef4444" : "#22d3ee";
    el.classList.remove("hidden");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.add("hidden"), 4000);
  }

  function speak(text) {
    if (!$("voiceChk").checked || !("speechSynthesis" in window)) return;
    try {
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      u.lang = "zh-CN";
      u.rate = 1.05;
      window.speechSynthesis.speak(u);
    } catch (_) {}
  }

  async function apiGet(url) {
    const res = await fetch(url, { cache: "no-store" });
    return await res.json();
  }

  async function apiPost(url, body = {}) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || `请求失败 (${res.status})`);
    }
    return data;
  }

  // ---------------- Tabs ----------------
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $("tab-" + btn.dataset.tab).classList.add("active");
      if (btn.dataset.tab === "review") loadReviewEpisodes();
      if (btn.dataset.tab === "align") loadBatches();
    });
  });

  // ---------------- Config & Batches ----------------
  async function loadConfig() {
    const data = await apiGet("/api/config");
    state.config = data;
    $("sysSub").textContent = `${data.system} · USB · QC · 3D 骨架 · 一键时间对齐`;
    $("prepSelect").value = String(data.settings.prep_seconds ?? 10);
    $("durSelect").value = String(data.settings.duration_seconds ?? 10);
    $("autoLoopChk").checked = Boolean(data.settings.auto_loop ?? true);
    $("autoExportChk").checked = Boolean(data.settings.auto_export ?? true);
    $("voiceChk").checked = Boolean(data.settings.voice_enabled ?? true);
    $("installApkBtn").disabled = !data.apk_available;
    if (!data.apk_available) $("installApkBtn").title = "未检测到 APK 文件";

    renderGroupSelect();
    await loadBatches();
  }

  function renderGroupSelect() {
    if (!state.config) return;
    const sel = $("captureGroupSelect");
    const prev = sel.value;
    sel.innerHTML = "";
    for (const gp of state.config.group_progress || []) {
      const opt = document.createElement("option");
      opt.value = gp.id;
      opt.textContent = `${gp.condition} · ${gp.hand_cn} (${gp.done}/${gp.quota})`;
      sel.appendChild(opt);
    }
    if (prev && Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
    updateGroupBadge();
  }

  function currentGroupProg() {
    if (!state.config) return null;
    const gid = $("captureGroupSelect").value;
    return (state.config.group_progress || []).find((g) => g.id === gid) || (state.config.group_progress || [])[0] || null;
  }

  function updateGroupBadge() {
    const gp = currentGroupProg();
    if (!gp) {
      $("groupProgressBadge").textContent = "无组别配置";
      return;
    }
    $("groupProgressBadge").textContent = `已保存 ${gp.done}/${gp.quota} · 下条 ${gp.next_trial}`;
  }

  async function loadBatches() {
    const data = await apiGet("/api/batches");
    state.batches = data.batches || [];
    const activeName = state.config?.settings?.active_batch || "";
    for (const selId of ["captureBatchSelect", "reviewBatchSelect", "alignBatchSelect"]) {
      const sel = $(selId);
      const prev = sel.value || activeName;
      sel.innerHTML = "";
      for (const b of state.batches) {
        const opt = document.createElement("option");
        opt.value = b.batch_name;
        const alignTag = b.aligned_exists ? " [已对齐]" : "";
        opt.textContent = `${b.batch_name} (${b.episode_count}条)${alignTag}`;
        sel.appendChild(opt);
      }
      if (prev && Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
      else if (activeName && Array.from(sel.options).some((o) => o.value === activeName)) sel.value = activeName;
    }
  }

  // ---------------- ADB Devices & Connection ----------------
  async function refreshDevices() {
    const info = await apiGet("/api/adb/devices");
    state.devices = info.devices || [];
    const sel = $("deviceSelect");
    const prev = sel.value;
    sel.innerHTML = "";
    if (!state.devices.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = info.adb_found ? "未检测到 PICO (请解锁头显)" : "未找到 ADB 工具";
      sel.appendChild(opt);
    } else {
      for (const d of state.devices) {
        const opt = document.createElement("option");
        opt.value = d.serial;
        const tag = d.state === "device" ? "在线" : d.state;
        opt.textContent = `${d.model} · ${d.serial} (${tag})`;
        sel.appendChild(opt);
      }
      if (prev && Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
    }
    if (info.hint && !state.studio?.online) {
      $("trackerInfo").textContent = info.hint;
    }
  }

  $("refreshDevicesBtn").addEventListener("click", refreshDevices);

  $("connectBtn").addEventListener("click", async () => {
    $("connectBtn").disabled = true;
    try {
      const res = await apiPost("/api/adb/connect", { serial: $("deviceSelect").value });
      $("demoBtn").classList.remove("active");
      toast(`已连接 ${res.model || "PICO"} (${res.serial})，等待设备画面…`);
      await refreshDevices();
    } catch (err) {
      toast(err.message, true);
    } finally {
      $("connectBtn").disabled = false;
    }
  });

  $("installApkBtn").addEventListener("click", async () => {
    $("installApkBtn").disabled = true;
    toast("正在向头显推送并安装采集 App，请稍候…");
    try {
      const res = await apiPost("/api/adb/install_apk", { serial: $("deviceSelect").value });
      toast(`✓ APK 已安装到 ${res.serial}`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      $("installApkBtn").disabled = false;
    }
  });

  $("wakeBtn").addEventListener("click", async () => {
    $("wakeBtn").disabled = true;
    try {
      await apiPost("/api/adb/wake", { serial: $("deviceSelect").value });
      $("demoBtn").classList.remove("active");
      toast("✓ 已发送唤醒与 USB 防息屏指令");
      await refreshDevices();
    } catch (err) {
      toast(err.message, true);
    } finally {
      $("wakeBtn").disabled = false;
    }
  });

  $("restartAppBtn").addEventListener("click", async () => {
    $("restartAppBtn").disabled = true;
    try {
      await apiPost("/api/adb/restart_app", { serial: $("deviceSelect").value });
      $("demoBtn").classList.remove("active");
      toast("✓ 已重启 PICO 采集 App 并重新转发端口");
      await refreshDevices();
    } catch (err) {
      toast(err.message, true);
    } finally {
      $("restartAppBtn").disabled = false;
    }
  });

  $("demoBtn").addEventListener("click", async () => {
    const next = !$("demoBtn").classList.contains("active");
    await apiPost("/api/demo", { enabled: next });
    $("demoBtn").classList.toggle("active", next);
    state.centeredOnce = false;
    state.trails = [[], [], [], []];
    toast(next ? "已开启离线模拟预览（无头显可演示/测试全部功能）" : "已关闭模拟预览");
  });

  // ---------------- Settings Modal & Task Templates ----------------
  let deleteConfirmArmed = false;

  function todayTag() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}`;
  }

  function renderGroupsEditor(groups) {
    const wrap = $("groupsEditor");
    wrap.innerHTML = "";
    groups.forEach((g) => {
      const row = document.createElement("div");
      row.className = "group-row";
      row.innerHTML = `
        <input type="text" class="ctrl-input g-cond" placeholder="组别条件(如 双手协同)" />
        <select class="ctrl-select g-hand">
          <option value="left">左手</option>
          <option value="right">右手</option>
          <option value="both">双手</option>
        </select>
        <input type="number" class="ctrl-input g-quota" min="1" max="500" title="目标条数" />
        <input type="text" class="ctrl-input g-desc" placeholder="任务描述(写入metadata)" />
        <button class="btn btn-ghost g-del" type="button">删除</button>
      `;
      row.querySelector(".g-cond").value = g.condition || "";
      row.querySelector(".g-hand").value = ["left", "right", "both"].includes(g.hand) ? g.hand : "both";
      row.querySelector(".g-quota").value = String(g.quota || 25);
      row.querySelector(".g-desc").value = g.description || "";
      row.querySelector(".g-del").addEventListener("click", () => row.remove());
      wrap.appendChild(row);
    });
  }

  function resetDeleteBtn() {
    deleteConfirmArmed = false;
    $("deletePresetBtn").textContent = "删除当前任务模板";
  }

  function fillModalFromBatch(bcfg, isBlank = false) {
    const s = state.config.settings;
    $("setOutRoot").value = s.output_root || "";
    $("setOperator").value = s.operator_name || "";
    $("setBatchName").value = bcfg.batch_name || "";
    $("setTaskPrefix").value = bcfg.task_prefix || "task";
    $("setDefDur").value = String(bcfg.default_duration_s ?? 10);
    $("setReqTracker").checked = bcfg.require_tracker !== false;
    $("setReqDrop").checked = bcfg.require_frame_drop_qc !== false;
    renderGroupsEditor(bcfg.groups || []);
    resetDeleteBtn();
    $("deletePresetBtn").disabled = isBlank;
  }

  function openSettingsModal(isBlank = false) {
    if (!state.config) return;
    if (isBlank) {
      fillModalFromBatch({
        batch_name: `新采集任务_${todayTag()}`,
        task_prefix: "task",
        default_duration_s: 15,
        require_tracker: true,
        require_frame_drop_qc: true,
        groups: [
          { id: "g0", condition: "双手协同", hand: "both", quota: 50, description: "完成一次动作后松手并收回视野" },
        ],
      }, true);
    } else {
      fillModalFromBatch(state.config.active_batch_cfg, false);
    }
    $("settingsModal").classList.remove("hidden");
    if (isBlank) $("setBatchName").focus();
  }

  $("settingsBtn").addEventListener("click", () => openSettingsModal(false));
  $("newTaskBtn").addEventListener("click", () => openSettingsModal(true));
  $("newBlankTaskBtn").addEventListener("click", () => openSettingsModal(true));
  $("closeSettingsBtn").addEventListener("click", () => {
    resetDeleteBtn();
    $("settingsModal").classList.add("hidden");
  });

  $("presetBimanualBtn").addEventListener("click", () => {
    renderGroupsEditor([
      { id: "g0", condition: "双手协同", hand: "both", quota: 50, description: "双手协同完成动作后松手收回" },
    ]);
  });
  $("presetLRBtn").addEventListener("click", () => {
    renderGroupsEditor([
      { id: "g0", condition: "正常抓取", hand: "left", quota: 25, description: "左手完成动作后松手收回" },
      { id: "g1", condition: "正常抓取", hand: "right", quota: 25, description: "右手完成动作后松手收回" },
    ]);
  });
  $("presetPosNegBtn").addEventListener("click", () => {
    renderGroupsEditor([
      { id: "g0", condition: "正确", hand: "left", quota: 25, description: "正确示范（左手）" },
      { id: "g1", condition: "正确", hand: "right", quota: 25, description: "正确示范（右手）" },
      { id: "g2", condition: "错误", hand: "left", quota: 25, description: "错误/负样本（左手）" },
      { id: "g3", condition: "错误", hand: "right", quota: 25, description: "错误/负样本（右手）" },
    ]);
  });

  $("addGroupBtn").addEventListener("click", () => {
    const current = collectGroupsFromEditor();
    current.push({ id: "g" + current.length, condition: "新条件", hand: "both", quota: 25, description: "" });
    renderGroupsEditor(current);
  });

  $("exportTplBtn").addEventListener("click", () => {
    const bname = $("setBatchName").value.trim() || state.config?.settings?.active_batch || "";
    window.location.href = `/api/batches/export_template?batch=${encodeURIComponent(bname)}`;
  });
  $("importTplBtn").addEventListener("click", () => $("importTplFile").click());
  $("importTplFile").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    try {
      const text = await file.text();
      const tpl = JSON.parse(text);
      const res = await apiPost("/api/batches/import_template", { template: tpl });
      await loadConfig();
      fillModalFromBatch(res.batch_cfg, false);
      toast(`✓ 已导入并切换至任务模板「${res.batch_cfg.batch_name}」`);
    } catch (err) {
      toast(`导入模板失败：${err.message}`, true);
    }
  });

  $("deletePresetBtn").addEventListener("click", async () => {
    const bname = $("setBatchName").value.trim() || state.config?.settings?.active_batch || "";
    if (!deleteConfirmArmed) {
      deleteConfirmArmed = true;
      $("deletePresetBtn").textContent = "确认删除模板(不删数据)";
      setTimeout(() => { if (deleteConfirmArmed) resetDeleteBtn(); }, 4000);
      return;
    }
    try {
      await apiPost("/api/batches/delete_preset", { batch_name: bname });
      resetDeleteBtn();
      await loadConfig();
      fillModalFromBatch(state.config.active_batch_cfg, false);
      toast(`✓ 已移除模板「${bname}」（磁盘已录数据不受影响）`);
    } catch (err) {
      resetDeleteBtn();
      toast(err.message, true);
    }
  });

  function collectGroupsFromEditor() {
    return Array.from($("groupsEditor").querySelectorAll(".group-row")).map((row, idx) => {
      const hand = row.querySelector(".g-hand").value;
      const prefix = hand === "left" ? "L" : (hand === "right" ? "R" : "B");
      return {
        id: "g" + idx,
        condition: row.querySelector(".g-cond").value.trim() || `组${idx + 1}`,
        hand,
        prefix,
        quota: Math.max(1, parseInt(row.querySelector(".g-quota").value || "25", 10)),
        description: row.querySelector(".g-desc").value.trim(),
      };
    });
  }

  $("saveSettingsBtn").addEventListener("click", async () => {
    const bname = $("setBatchName").value.trim();
    if (!bname) return toast("请输入任务批次名称", true);
    const groups = collectGroupsFromEditor();
    if (!groups.length) return toast("至少保留 1 个采集组别", true);
    const defDur = parseInt($("setDefDur").value || "10", 10);
    try {
      await apiPost("/api/config", {
        output_root: $("setOutRoot").value.trim(),
        operator_name: $("setOperator").value.trim(),
        active_batch: bname,
        duration_seconds: defDur,
        batch_cfg: {
          batch_name: bname,
          task_prefix: $("setTaskPrefix").value.trim() || "task",
          default_duration_s: defDur,
          require_tracker: $("setReqTracker").checked,
          require_frame_drop_qc: $("setReqDrop").checked,
          groups,
        },
      });
      $("settingsModal").classList.add("hidden");
      await loadConfig();
      toast("✓ 配置已保存并应用");
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("captureBatchSelect").addEventListener("change", async () => {
    const bname = $("captureBatchSelect").value;
    const bobj = state.batches.find((b) => b.batch_name === bname);
    const payload = { active_batch: bname };
    if (bobj?.config?.default_duration_s !== undefined) {
      payload.duration_seconds = bobj.config.default_duration_s;
    }
    await apiPost("/api/config", payload);
    await loadConfig();
  });
  $("captureGroupSelect").addEventListener("change", updateGroupBadge);
  for (const [id, key, getter] of [
    ["prepSelect", "prep_seconds", (e) => parseInt(e.value, 10)],
    ["durSelect", "duration_seconds", (e) => parseInt(e.value, 10)],
    ["autoLoopChk", "auto_loop", (e) => e.checked],
    ["autoExportChk", "auto_export", (e) => e.checked],
    ["voiceChk", "voice_enabled", (e) => e.checked],
  ]) {
    $(id).addEventListener("change", () => apiPost("/api/config", { [key]: getter($(id)) }).catch(() => {}));
  }

  // ---------------- Recording Workflow ----------------
  function cancelCountdown(announce = false) {
    state.countdownEnd = 0;
    state.lastSpokenSec = -1;
    $("countdownOverlay").classList.add("hidden");
    if (announce) speak("准备已取消");
  }

  function startCountdown(kind) {
    const dev = state.live;
    if (!dev || !state.studio?.online || dev.recording) return;
    if (kind === "episode") {
      const gp = currentGroupProg();
      if (!gp || !gp.next_ticket) {
        state.batchArmed = false;
        return toast("当前组别已完成目标条数，请切换组别或调整配额。");
      }
      state.activeTicket = gp.next_ticket;
      state.batchArmed = $("autoLoopChk").checked;
    } else {
      state.activeTicket = null;
      state.batchArmed = false;
    }
    state.countdownKind = kind;
    const prepSec = kind === "calibration" ? 10 : parseInt($("prepSelect").value, 10);
    if (prepSec <= 0) {
      triggerStartCommand(kind);
      return;
    }
    state.countdownEnd = Date.now() + prepSec * 1000;
    state.lastSpokenSec = -1;
    if (kind === "calibration") speak("十秒后开始三十秒标定，请将双手分开放入视野");
    else speak(`${state.activeTicket.condition}，${state.activeTicket.hand_cn}，${state.activeTicket.trial}，${prepSec}秒后开始录制`);
  }

  async function triggerStartCommand(kind) {
    try {
      const action = kind === "calibration" ? "calibrate" : "start";
      await apiPost("/api/command", {
        action,
        ticket: state.activeTicket,
        push_config: Boolean(state.activeTicket),
        note: ($("takeNoteInput")?.value || "").trim(),
      });
    } catch (err) {
      state.batchArmed = false;
      toast(err.message, true);
    }
  }

  async function stopRecordingNow() {
    if (state.countdownEnd > 0) {
      state.batchArmed = false;
      cancelCountdown(true);
      return;
    }
    try {
      await apiPost("/api/command", { action: "stop" });
    } catch (err) {
      toast(err.message, true);
    }
  }

  $("startRecBtn").addEventListener("click", () => startCountdown("episode"));
  $("calibBtn").addEventListener("click", () => startCountdown("calibration"));
  $("stopRecBtn").addEventListener("click", stopRecordingNow);
  $("goAlignBtn").addEventListener("click", () => {
    const curBatch = $("captureBatchSelect").value;
    document.querySelector('.tab-btn[data-tab="align"]')?.click();
    if (curBatch && Array.from($("alignBatchSelect").options).some((o) => o.value === curBatch)) {
      $("alignBatchSelect").value = curBatch;
    }
  });
  $("openFolderBtn").addEventListener("click", () => apiPost("/api/open_folder", {}).catch(() => {}));
  $("openReviewFolderBtn").addEventListener("click", () => apiPost("/api/open_folder", { sub: $("reviewBatchSelect").value }).catch(() => {}));

  $("pauseLoopBtn").addEventListener("click", () => {
    if (state.batchArmed || state.countdownEnd > 0) {
      state.batchArmed = false;
      cancelCountdown(false);
      speak("循环已暂停");
      toast("批量循环已暂停（本条录完保存后不再自动开始）");
    } else {
      state.batchArmed = true;
      if (!state.live?.recording) startCountdown("episode");
    }
  });

  $("retryBtn").addEventListener("click", async () => {
    const dev = state.live;
    if (dev?.recording && state.ownedTickets[dev.session]) {
      state.rejectedSessions.add(dev.session);
      state.batchArmed = true;
      await apiPost("/api/command", { action: "stop" }).catch((e) => toast(e.message, true));
      toast("已标记本条重录（保存后移至待复核，不计有效条数）");
      return;
    }
    if (state.lastBatchResult && state.lastBatchResult.accepted) {
      try {
        await apiPost("/api/undo", {
          folder: state.lastBatchResult.folder,
          batch_name: $("captureBatchSelect").value,
        });
        state.lastBatchResult = null;
        speak("本条已移入待复核，重新准备");
        await loadConfig();
        if ($("autoLoopChk").checked) startCountdown("episode");
      } catch (err) {
        toast(err.message, true);
      }
    } else if (state.countdownEnd > 0) {
      cancelCountdown(false);
      startCountdown("episode");
    }
  });

  window.addEventListener("keydown", (e) => {
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
    if (!$("tab-capture").classList.contains("active")) return;
    if (e.key === "r" || e.key === "R") {
      e.preventDefault();
      $("retryBtn").click();
    } else if (e.code === "Space") {
      e.preventDefault();
      $("pauseLoopBtn").click();
    }
  });

  // ---------------- Telemetry Polling ----------------
  function handSummary(title, h) {
    if (!h) return `${title} · 等待数据`;
    const map = { preview_pico: "PICO 预览", pico_only: "PICO 原始", tracker_root_pico_fingers: "融合已锁定", pico_calibrating: "正在标定", no_hand_pose: "未检测到手" };
    const tid = h.tracker_id === "0" ? "未绑定" : h.tracker_id;
    let s = `${title} · ${h.valid_count}/26 有效 · Tracker ${tid}\n${map[h.source] || h.source} · 样本 ${h.calibration_samples}`;
    if (h.raw && h.raw[1] && h.raw[1].valid) {
      const w = h.raw[1];
      s += `\n腕 XYZ ${w.x >= 0 ? "+" : ""}${w.x.toFixed(3)}  ${w.y >= 0 ? "+" : ""}${w.y.toFixed(3)}  ${w.z >= 0 ? "+" : ""}${w.z.toFixed(3)} m`;
    } else {
      s += "\n腕 XYZ 暂不可见";
    }
    return s;
  }

  function updateStepper(dev, studio) {
    const online = studio?.online;
    const calOk = dev?.calibration_ready === true;
    const hasData = (state.config?.group_progress || []).some((g) => g.done > 0);
    const hasAligned = (state.batches || []).some((b) => b.batch_name === $("captureBatchSelect").value && b.aligned_exists);
    $("step1").className = "card step-card " + (online ? "done" : "active");
    $("step2").className = "card step-card " + (calOk ? "done" : online ? "active" : "");
    $("step3").className = "card step-card control-bar " + (hasData ? "done" : calOk ? "active" : "");
    $("step4").className = "step4-shortcut " + (hasAligned ? "done" : hasData ? "active" : "");
  }

  async function pollStatus() {
    try {
      const data = await apiGet("/api/status");
      const dev = data.device;
      const st = data.studio;
      state.live = dev;
      state.studio = st;

      const pill = $("connPill");
      if (st.demo_mode) {
        pill.textContent = "● 模拟演示模式";
        pill.className = "conn-pill demo";
      } else if (st.online && dev) {
        pill.textContent = `● ${st.model || "PICO"} 在线 · Build ${dev.build_code}`;
        pill.className = "conn-pill online";
      } else if (st.reconnecting) {
        pill.textContent = `● 自动重连中 (${st.reconnect_count || 1})…`;
        pill.className = "conn-pill demo";
      } else {
        pill.textContent = st.active ? "● 等待设备响应…" : "● 未连接设备";
        pill.className = "conn-pill";
      }

      if (dev && st.online) {
        const stateNames = { ready: "准备就绪", recording: "正在录制", saving: "正在封装视频", starting: "相机启动中", paused: "设备休眠暂停", error: "录制异常" };
        const sp = $("statePill");
        sp.textContent = state.countdownEnd > 0 ? "准备倒计时" : (stateNames[dev.state] || dev.state);
        sp.className = "state-pill " + (dev.recording ? "recording" : state.countdownEnd > 0 ? "prep" : dev.ready ? "ready" : "");

        const sec = Math.max(0, Math.floor(dev.seconds || 0));
        $("timerDisplay").textContent = `${String(Math.floor(sec / 60)).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}`;
        $("frameCounts").textContent = `视频 ${dev.video_frames || 0} 帧 · 位姿 ${dev.pose_frames || 0} 帧`;
        $("rgbFpsChip").textContent = `RGB ${st.rgb_fps_est || "--"} fps`;
        $("eefChip").textContent = `CAM EEF ${dev.camera_eef_valid ? "OK" : "INVALID"}`;
        $("eefChip").className = "chip " + (dev.camera_eef_valid ? "ok" : "bad");
        const healthParts = [`B${dev.build_code || "--"}`];
        if (typeof dev.battery_percent === "number" && dev.battery_percent >= 0) {
          healthParts.push(`${dev.battery_percent}%${dev.is_charging ? "⚡" : ""}`);
        }
        if (typeof dev.battery_temp_c === "number" && dev.battery_temp_c > 0) {
          healthParts.push(`${dev.battery_temp_c.toFixed(1)}°C`);
        }
        $("hudHealthChip").textContent = healthParts.join(" · ");
        const healthBad = (typeof dev.battery_percent === "number" && dev.battery_percent >= 0 && dev.battery_percent < 20)
          || (typeof dev.battery_temp_c === "number" && dev.battery_temp_c >= 42.0);
        $("hudHealthChip").className = "chip " + (healthBad ? "bad" : "ok");
        $("camNameChip").textContent = dev.camera || "RGB Left";

        $("leftHandInfo").textContent = handSummary("左手", dev.left);
        $("rightHandInfo").textContent = handSummary("右手", dev.right);
        const tList = (dev.trackers || []).map((t) => `#${t.id} ${t.pose?.valid ? "有效" : "丢失"}`).join("   ");
        $("trackerInfo").textContent = `Tracker ${(dev.trackers || []).length} 个 · ${tList || "未检测到"}\n设备目录：${dev.session || "待开始"}`;

        const calTxt = $("calibStatusText");
        calTxt.textContent = dev.calibration_ready ? "腕带标定：已锁定，可正常采" : `腕带标定：${dev.calibration_status || "未标定，请先录 30s 标定视频"}`;
        calTxt.className = "calib-status" + (dev.calibration_ready ? " ok" : "");

        // Countdown tick
        if (state.countdownEnd > 0) {
          if (dev.recording) {
            cancelCountdown(false);
          } else {
            const rem = Math.max(0, Math.ceil((state.countdownEnd - Date.now()) / 1000));
            $("countdownOverlay").classList.remove("hidden");
            $("cdNum").textContent = rem;
            $("cdDesc").textContent = state.countdownKind === "calibration" ? "请保持双手分开放入视野" : "拿好物体，听到“开始录制”后再动作";
            if (rem <= 3 && rem > 0 && rem !== state.lastSpokenSec) {
              state.lastSpokenSec = rem;
              speak(String(rem));
            }
            if (rem === 0) {
              const k = state.countdownKind;
              cancelCountdown(false);
              triggerStartCommand(k);
            }
          }
        }

        // Own recorded session & auto-stop
        if (dev.recording && dev.session) {
          if (state.activeTicket && !state.ownedTickets[dev.session]) {
            state.ownedTickets[dev.session] = { ticket: state.activeTicket, kind: state.countdownKind };
            state.autoStopSent = false;
          } else if (!state.ownedTickets[dev.session] && state.countdownKind !== "episode") {
            state.ownedTickets[dev.session] = { ticket: null, kind: state.countdownKind };
            state.autoStopSent = false;
          }
          state.watchedSession = dev.session;
          const durTarget = state.countdownKind === "calibration" ? 30 : parseInt($("durSelect").value, 10);
          if (durTarget > 0 && dev.seconds >= durTarget && !state.autoStopSent) {
            state.autoStopSent = true;
            apiPost("/api/command", { action: "stop" }).catch(() => {});
          }
        }

        // Auto-export after stop & save
        if (!dev.recording && !dev.saving && dev.session && state.watchedSession === dev.session && $("autoExportChk").checked && !state.exportedSessions.has(dev.session) && !st.exporting) {
          state.exportedSessions.add(dev.session);
          state.watchedSession = null;
          const meta = state.ownedTickets[dev.session] || { ticket: null, kind: dev.recording_kind === "calibration" ? "calibration" : "episode" };
          apiPost("/api/export", {
            session: dev.session,
            kind: meta.kind,
            ticket: meta.ticket,
            expected_duration_s: meta.kind === "episode" ? parseInt($("durSelect").value, 10) : 0,
            rejected: state.rejectedSessions.has(dev.session),
          }).catch((e) => toast(e.message, true));
        }

        // Update 3D skeleton
        update3D(dev);
      }

      // Handle finished export QC result
      if (st.last_export && st.last_export.session !== (state.lastBatchResult?.session || "")) {
        state.lastBatchResult = st.last_export;
        const qCard = $("lastQcCard");
        qCard.className = "card tele-card qc-card " + (st.last_export.accepted ? "pass" : "fail");
        $("lastQcInfo").textContent = st.last_export.message || "";
        if (st.last_export.kind === "episode") {
          await loadConfig();
          if (!st.last_export.accepted && !state.rejectedSessions.has(st.last_export.session)) {
            state.batchArmed = false;
            speak("质检未通过，已暂停，请按R重录");
          } else if (state.batchArmed) {
            const gp = currentGroupProg();
            if (gp && gp.next_ticket) {
              setTimeout(() => { if (state.batchArmed && !state.live?.recording) startCountdown("episode"); }, 600);
            } else {
              state.batchArmed = false;
              speak("当前组别已采满，请切换组别");
            }
          }
        }
      }

      // Buttons enabled state
      const canStart = Boolean(st.online && dev?.ready && !dev?.recording && !st.exporting && state.countdownEnd === 0);
      $("startRecBtn").disabled = !canStart;
      $("calibBtn").disabled = !canStart;
      $("stopRecBtn").disabled = !(state.countdownEnd > 0 || (st.online && dev?.recording));
      $("pauseLoopBtn").textContent = (state.batchArmed || state.countdownEnd > 0) ? "暂停循环 (空格)" : "继续循环 (空格)";

      updateStepper(dev, st);
    } catch (_) {}
  }

  function scheduleNextFrame() {
    const delay = document.hidden ? 1000 : (state.live?.recording ? 600 : 260);
    setTimeout(frameLoop, delay);
  }

  function frameLoop() {
    if (document.hidden || !state.studio?.online || state.studio?.exporting) {
      scheduleNextFrame();
      return;
    }
    const img = $("rgbPreview");
    const url = `/api/frame.jpg?t=${Date.now()}`;
    const probe = new Image();
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      scheduleNextFrame();
    };
    const safety = setTimeout(finish, 2000);
    probe.onload = () => {
      clearTimeout(safety);
      img.src = probe.src;
      img.style.display = "block";
      $("rgbPlaceholder").classList.add("hidden");
      finish();
    };
    probe.onerror = () => {
      clearTimeout(safety);
      finish();
    };
    probe.src = url;
  }

  // ---------------- Lightweight Interactive 3D Skeleton Canvas ----------------
  const canvas = $("handsCanvas");
  const ctx = canvas.getContext("2d");
  let dragging = false, lastMX = 0, lastMY = 0;

  canvas.addEventListener("mousedown", (e) => { dragging = true; lastMX = e.clientX; lastMY = e.clientY; });
  window.addEventListener("mouseup", () => { dragging = false; });
  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    state.yaw -= (e.clientX - lastMX) * 0.008;
    state.pitch = Math.max(-1.2, Math.min(1.3, state.pitch + (e.clientY - lastMY) * 0.008));
    lastMX = e.clientX; lastMY = e.clientY;
    render3D();
  });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    state.dist = Math.max(0.25, Math.min(2.5, state.dist * (1 + e.deltaY * 0.001)));
    render3D();
  }, { passive: false });

  document.querySelectorAll("#streamSeg .seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll("#streamSeg .seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.streamMode = parseInt(b.dataset.mode, 10);
      render3D();
    });
  });

  $("resetCamBtn").addEventListener("click", () => {
    state.yaw = 0.65; state.pitch = 0.42; state.dist = 0.88;
    state.centeredOnce = false;
    state.trails = [[], [], [], []];
    render3D();
  });

  function fluToWorld(j) {
    return { x: -j.y, y: j.z, z: -j.x };
  }

  function update3D(dev) {
    if (!state.centeredOnce) {
      const wrists = [];
      for (const h of [dev.left, dev.right]) {
        if (h?.raw?.[1]?.valid) wrists.push(fluToWorld(h.raw[1]));
      }
      if (wrists.length) {
        state.center = {
          x: wrists.reduce((a, b) => a + b.x, 0) / wrists.length,
          y: wrists.reduce((a, b) => a + b.y, 0) / wrists.length,
          z: wrists.reduce((a, b) => a + b.z, 0) / wrists.length,
        };
        state.centeredOnce = true;
      }
    }
    const groups = [dev.left?.raw, dev.right?.raw, dev.left?.fused, dev.right?.fused];
    groups.forEach((pts, gi) => {
      if (pts && pts[1] && pts[1].valid) {
        state.trails[gi].push(fluToWorld(pts[1]));
        if (state.trails[gi].length > 55) state.trails[gi].shift();
      }
    });
    render3D();
  }

  function project(pt, w, h) {
    const cx = pt.x - state.center.x, cy = pt.y - state.center.y, cz = pt.z - state.center.z;
    const cyaw = Math.cos(state.yaw), syaw = Math.sin(state.yaw);
    const cp = Math.cos(state.pitch), sp = Math.sin(state.pitch);
    const x1 = cx * cyaw - cz * syaw;
    const z1 = cx * syaw + cz * cyaw;
    const y2 = cy * cp - z1 * sp;
    const z2 = cy * sp + z1 * cp + state.dist;
    if (z2 <= 0.05) return null;
    const f = Math.min(w, h) * 1.15;
    return { x: w * 0.5 + (x1 / z2) * f, y: h * 0.52 - (y2 / z2) * f, z: z2 };
  }

  function render3D() {
    const rect = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(320, Math.floor(rect.width)), h = Math.max(240, Math.floor(rect.height));
    if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
      canvas.width = w * dpr; canvas.height = h * dpr;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#020617";
    ctx.fillRect(0, 0, w, h);

    // 5 cm floor grid
    const floorY = state.center.y - 0.14;
    ctx.strokeStyle = "#1e293b";
    ctx.lineWidth = 1;
    for (let i = -8; i <= 8; i++) {
      const d = i * 0.05;
      const p1 = project({ x: state.center.x + d, y: floorY, z: state.center.z - 0.4 }, w, h);
      const p2 = project({ x: state.center.x + d, y: floorY, z: state.center.z + 0.4 }, w, h);
      if (p1 && p2) { ctx.beginPath(); ctx.moveTo(p1.x, p1.y); ctx.lineTo(p2.x, p2.y); ctx.stroke(); }
      const q1 = project({ x: state.center.x - 0.4, y: floorY, z: state.center.z + d }, w, h);
      const q2 = project({ x: state.center.x + 0.4, y: floorY, z: state.center.z + d }, w, h);
      if (q1 && q2) { ctx.beginPath(); ctx.moveTo(q1.x, q1.y); ctx.lineTo(q2.x, q2.y); ctx.stroke(); }
    }

    // FLU Axes
    const org = { x: state.center.x - 0.28, y: floorY, z: state.center.z + 0.28 };
    const po = project(org, w, h);
    if (po) {
      for (const [end, col] of [
        [{ x: org.x, y: org.y, z: org.z - 0.10 }, "#ef4444"],
        [{ x: org.x - 0.10, y: org.y, z: org.z }, "#22c55e"],
        [{ x: org.x, y: org.y + 0.10, z: org.z }, "#3b82f6"],
      ]) {
        const pe = project(end, w, h);
        if (pe) { ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(po.x, po.y); ctx.lineTo(pe.x, pe.y); ctx.stroke(); }
      }
    }

    const dev = state.live;
    if (!dev) return;
    const groups = [dev.left?.raw, dev.right?.raw, dev.left?.fused, dev.right?.fused];
    groups.forEach((pts, gi) => {
      const show = state.streamMode === 2 || (state.streamMode === 0 && gi < 2) || (state.streamMode === 1 && gi >= 2);
      if (!show || !pts) return;
      const col = gi < 2 ? "#fb923c" : "#22d3ee";

      // Trail
      const tr = state.trails[gi];
      if (tr.length > 1) {
        ctx.strokeStyle = gi < 2 ? "rgba(251,146,60,0.45)" : "rgba(34,211,238,0.55)";
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        let started = false;
        for (const tp of tr) {
          const pp = project(tp, w, h);
          if (!pp) continue;
          if (!started) { ctx.moveTo(pp.x, pp.y); started = true; } else ctx.lineTo(pp.x, pp.y);
        }
        ctx.stroke();
      }

      // Bones
      ctx.strokeStyle = col;
      ctx.lineWidth = gi < 2 ? 1.8 : 2.4;
      for (const [aIdx, bIdx] of HAND_EDGES) {
        const ja = pts[aIdx], jb = pts[bIdx];
        if (!ja?.valid || !jb?.valid) continue;
        const pa = project(fluToWorld(ja), w, h), pb = project(fluToWorld(jb), w, h);
        if (pa && pb) { ctx.beginPath(); ctx.moveTo(pa.x, pa.y); ctx.lineTo(pb.x, pb.y); ctx.stroke(); }
      }
      // Joints
      ctx.fillStyle = col;
      for (const j of pts) {
        if (!j?.valid) continue;
        const p = project(fluToWorld(j), w, h);
        if (p) { ctx.beginPath(); ctx.arc(p.x, p.y, gi < 2 ? 2.4 : 3.0, 0, Math.PI * 2); ctx.fill(); }
      }
    });

    // Trackers
    for (const trk of dev.trackers || []) {
      if (!trk.pose?.valid) continue;
      const p = project(fluToWorld(trk.pose), w, h);
      if (!p) continue;
      ctx.fillStyle = "#f472b6";
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 1.5;
      ctx.fillRect(p.x - 6, p.y - 6, 12, 12);
      ctx.strokeRect(p.x - 6, p.y - 6, 12, 12);
    }
  }

  // ---------------- Review Tab ----------------
  async function loadReviewEpisodes() {
    const b = $("reviewBatchSelect").value;
    if (!b) return;
    const data = await apiGet(`/api/batch/episodes?batch=${encodeURIComponent(b)}`);
    state.reviewData = data;
    $("kpiValid").textContent = data.total_valid;
    $("kpiOk").textContent = data.ok_count;
    $("kpiWarn").textContent = data.warn_count;
    $("kpiRej").textContent = data.rejected_count;
    renderReviewTable();
  }

  function renderReviewTable() {
    const data = state.reviewData;
    const tbody = $("reviewTbody");
    tbody.innerHTML = "";
    if (!data) return;
    const q = ($("reviewSearch").value || "").trim().toLowerCase();
    const list = state.reviewFilter === "rejected" ? (data.rejected || []) : (data.episodes || []).filter((e) => {
      if (state.reviewFilter === "ok" && e.quality_flag !== "ok") return false;
      if (state.reviewFilter === "warn" && e.quality_flag === "ok") return false;
      return true;
    });
    const filtered = list.filter((e) => !q || `${e.condition} ${e.trial} ${e.episode_id}`.toLowerCase().includes(q));
    filtered.forEach((ep, i) => {
      const tr = document.createElement("tr");
      if (state.selectedEp && state.selectedEp.folder === ep.folder) tr.classList.add("selected");
      const flagHtml = ep.quality_flag === "ok"
        ? `<span class="badge-ok">正常</span>`
        : (ep.quality_flag === "warn_frame_drop" ? `<span class="badge-warn">掉帧预警</span>` : `<span class="badge-bad">已标废</span>`);
      tr.innerHTML = `
        <td class="mono">${ep.idx || (i + 1)}</td>
        <td>${ep.condition}</td>
        <td>${ep.hand_cn || (ep.hand === "left" ? "左手" : (ep.hand === "right" ? "右手" : "双手"))}</td>
        <td class="mono">${ep.trial}</td>
        <td class="mono">${ep.actual_fps ? ep.actual_fps.toFixed(1) + " fps" : "--"}</td>
        <td class="mono">${ep.max_frame_gap_ms ? ep.max_frame_gap_ms.toFixed(0) + " ms" : "--"}</td>
        <td class="mono">${ep.jitter_pp_ms ? ep.jitter_pp_ms.toFixed(1) + " ms" : "--"}</td>
        <td>${flagHtml}</td>
      `;
      tr.addEventListener("click", () => selectReviewEpisode(ep));
      tbody.appendChild(tr);
    });
  }

  function selectReviewEpisode(ep) {
    state.selectedEp = ep;
    renderReviewTable();
    $("playerTitle").textContent = `${ep.condition} · ${ep.trial} (${ep.episode_id})`;
    $("markRejectBtn").disabled = !(ep.accepted !== false);
    const vid = $("reviewVideo");
    if (ep.mp4_path) {
      vid.src = `/api/video?path=${encodeURIComponent(ep.mp4_path)}`;
      vid.load();
    } else {
      vid.removeAttribute("src");
    }
    $("epDetailGrid").innerHTML = `
      <div class="detail-item"><strong>实际帧率</strong><br/><span class="mono">${ep.actual_fps} fps</span></div>
      <div class="detail-item"><strong>最大帧间隔</strong><br/><span class="mono">${ep.max_frame_gap_ms} ms</span></div>
      <div class="detail-item"><strong>录制时长 / 帧数</strong><br/><span class="mono">${ep.duration_s || "--"}s · 视频 ${ep.video_frames || "--"} 帧</span></div>
      <div class="detail-item"><strong>1:1 同步表</strong><br/><span>${ep.has_aligned_sync ? "已生成 aligned_video_sync.csv" : "未生成（原始批次）"}</span></div>
    `;
  }

  $("refreshReviewBtn").addEventListener("click", loadReviewEpisodes);
  $("reviewBatchSelect").addEventListener("change", loadReviewEpisodes);
  $("reviewSearch").addEventListener("input", renderReviewTable);
  document.querySelectorAll(".filter-pills .seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll(".filter-pills .seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.reviewFilter = b.dataset.filter;
      renderReviewTable();
    });
  });

  $("markRejectBtn").addEventListener("click", async () => {
    if (!state.selectedEp) return;
    try {
      await apiPost("/api/undo", {
        folder: state.selectedEp.folder,
        batch_name: $("reviewBatchSelect").value,
      });
      toast(`已将 ${state.selectedEp.trial} 移入待复核并重建索引`);
      state.selectedEp = null;
      await loadReviewEpisodes();
      await loadConfig();
    } catch (err) {
      toast(err.message, true);
    }
  });

  // ---------------- Alignment Tab ----------------
  $("runAlignBtn").addEventListener("click", async () => {
    const bname = $("alignBatchSelect").value;
    if (!bname) return toast("请选择待对齐批次", true);
    try {
      await apiPost("/api/batch/align", { batch_name: bname });
      $("runAlignBtn").disabled = true;
      toast("已启动一键时间对齐…");
      pollAlignStatus();
    } catch (err) {
      toast(err.message, true);
    }
  });

  async function pollAlignStatus() {
    clearTimeout(state.alignTimer);
    try {
      const st = await apiGet("/api/align/status");
      $("alignStatusMsg").textContent = st.message || "";
      $("alignProgText").textContent = `${st.done || 0} / ${st.total || 0}`;
      const pct = st.total > 0 ? Math.round((100 * st.done) / st.total) : 0;
      $("alignProgFill").style.width = `${pct}%`;

      if (st.summary) {
        const s = st.summary;
        const bcs = s.batch_clean_stats;
        const batchCard = bcs
          ? `<div class="detail-item" style="grid-column: 1 / -1;"><strong>全批干净段手部延迟分布</strong><br/><span class="mono">中位数 ${bcs.median_ms} ms ｜ 均值 ${bcs.mean_ms ?? "--"}±${bcs.std_ms ?? "--"} ms (有效样本 n=${bcs.n})</span></div>`
          : "";
        $("alignSummaryArea").innerHTML = `
          <div class="detail-item"><strong>已对齐总条数</strong><br/><span class="mono">${s.total_episodes} 条 (正常 ${s.ok_episodes})</span></div>
          <div class="detail-item"><strong>相机固定延迟</strong><br/><span class="mono">${s.dt_cam_30fps_ms ? `30fps ${s.dt_cam_30fps_ms} ms / ` : ""}50fps ${s.dt_cam_50fps_ms} ms / 60fps ${s.dt_cam_60fps_ms} ms</span></div>
          <div class="detail-item"><strong>手部批次中位</strong><br/><span class="mono">${s.dt_hand_default_ms} ms (n=${s.dt_hand_batch_n})</span></div>
          <div class="detail-item"><strong>0 偏移自检误差</strong><br/><span class="mono">${(s.zero_shift_self_test?.max_pos_err_m || 0).toExponential(2)} m</span></div>
          ${batchCard}
        `;
      }
      if (st.running) {
        state.alignTimer = setTimeout(pollAlignStatus, 500);
      } else {
        $("runAlignBtn").disabled = false;
        await loadBatches();
      }
    } catch (_) {
      $("runAlignBtn").disabled = false;
    }
  }

  async function statusLoop() {
    await pollStatus();
    setTimeout(statusLoop, document.hidden ? 800 : 220);
  }

  function deviceLoop() {
    if (!document.hidden && !state.live?.recording && !state.studio?.exporting) {
      refreshDevices().catch(() => {});
    }
    setTimeout(deviceLoop, 8000);
  }

  // ---------------- Boot ----------------
  async function init() {
    await loadConfig();
    await refreshDevices();
    render3D();
    statusLoop();
    frameLoop();
    setTimeout(deviceLoop, 8000);
  }
  init();
})();
