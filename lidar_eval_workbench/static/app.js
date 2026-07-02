const state = {
  pollTimer: null,
  scanPollTimer: null,
  scanRequestInFlight: false,
  shutdownInProgress: false,
  activeTask: "data-link",
  activeReportId: null,
  activeReport: null,
  activeRangeReportId: null,
  activeRangeReport: null,
  activeNearReportId: null,
  activeNearReport: null,
  activeAngleReportId: null,
  activeAngleReport: null,
  activeLightReportId: null,
  activeLightReport: null,
  activeMaterialReportId: null,
  activeMaterialReport: null,
  activeIncidenceReportId: null,
  activeIncidenceReport: null,
  lastScanSample: null,
  reportVerdictCache: new Map(),
  rangeVerdictCache: new Map(),
  angleVerdictCache: new Map(),
  lightVerdictCache: new Map(),
  materialVerdictCache: new Map(),
  incidenceVerdictCache: new Map(),
  deskewRuns: [],
  activeDeskewRunId: null,
  activeDeskewFrames: [],
  activeDeskewFrameIndex: null,
  activeDeskewFrame: null,
  deskewReplayLoaded: false,
  deskewReplayLoading: false,
  lastDeskewAutoLoadedRunId: null,
  deskewFrameRequestSeq: 0,
  deskewMetricsRequestSeq: 0,
};

const defaultScanTopic = "/scan";
const liveScanIntervalMs = 100;
const reportChartZoomLevels = [1, 1.25, 1.5, 2, 3, 4];
const reportChartMaxAbsValue = 1e6;

const $ = (id) => document.getElementById(id);

const seriesConfigs = {
  range: {
    listId: "rangeDistancesList",
    addButtonId: "addRangeDistanceBtn",
    countId: "rangeSeriesCount",
    itemLabel: "测试距离",
    countLabel: "组",
    unit: "m",
    min: "0.05",
    step: "0.01",
    defaultValues: ["0.50", "1.00", "1.50"],
    defaultNewValue: "2.00",
    onChange: () => recomputeRangeJudgement(),
  },
  near: {
    listId: "nearDistancesList",
    addButtonId: "addNearDistanceBtn",
    countId: "nearSeriesCount",
    itemLabel: "近距离",
    countLabel: "组",
    unit: "m",
    min: "0.01",
    step: "0.01",
    defaultValues: ["0.10", "0.15", "0.20", "0.25", "0.30"],
    defaultNewValue: "0.35",
    onChange: () => renderNearVerdictPanel(state.activeNearReport),
  },
  angle: {
    listId: "angleValuesList",
    addButtonId: "addAngleValueBtn",
    countId: "angleSeriesCount",
    itemLabel: "角度",
    countLabel: "个测试角度",
    unit: "deg",
    min: "",
    step: "0.1",
    defaultValues: ["-90", "-45", "0", "45", "90"],
    defaultNewValue: "0",
    onChange: () => recomputeAngleJudgement(),
  },
};

const defaultLightConditions = [
  {label: "暗光", lux: "80"},
  {label: "普通室内", lux: "300"},
  {label: "强光", lux: "1000"},
];

const defaultMaterialConditions = [
  {label: "白色哑光板"},
  {label: "黑色哑光板"},
  {label: "黑色橡胶"},
  {label: "透明玻璃"},
  {label: "金属板"},
  {label: "反光贴"},
];

const defaultIncidenceConditions = [
  {planned: "0"},
  {planned: "15"},
  {planned: "30"},
  {planned: "45"},
  {planned: "60"},
];

function setText(id, value) {
  const element = $(id);
  if (element) {
    element.textContent = value;
  }
}

function setPill(element, kind, text) {
  if (!element) {
    return;
  }
  element.classList.remove("ok", "bad", "neutral");
  element.classList.add(kind || "neutral");
  element.textContent = text;
}

function globalScanTopic() {
  const input = $("globalScanTopicInput");
  return input && input.value.trim() ? input.value.trim() : defaultScanTopic;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

async function apiGet(path) {
  const response = await fetch(path);
  if (!response.ok) {
    throw new Error(await responseErrorText(response));
  }
  return response.json();
}

async function apiPost(path, payload) {
  const response = await fetch(path, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload || {}),
  });
  if (!response.ok) {
    throw new Error(await responseErrorText(response));
  }
  return response.json();
}

async function responseErrorText(response) {
  const fallback = `${response.status} ${response.statusText}`;
  try {
    const text = await response.text();
    if (!text) {
      return fallback;
    }
    try {
      const data = JSON.parse(text);
      return data.message || data.detail || data.error || text;
    } catch (error) {
      return text;
    }
  } catch (error) {
    return fallback;
  }
}

function stopLocalTimers() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  if (state.scanPollTimer) {
    clearInterval(state.scanPollTimer);
    state.scanPollTimer = null;
  }
}

async function shutdownWorkbench() {
  if (state.shutdownInProgress) {
    return;
  }
  const confirmed = window.confirm("关闭工作台会停止页面服务，并停止由工作台启动的后台测试进程。确定关闭吗？");
  if (!confirmed) {
    return;
  }

  state.shutdownInProgress = true;
  const button = $("shutdownWorkbenchBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "正在关闭";
  }
  setPill($("serverPill"), "neutral", "正在关闭");
  setText("workspacePath", "工作台正在关闭，后台进程将一起停止。");
  stopLocalTimers();

  try {
    await apiPost("/api/workbench/shutdown", {});
    setPill($("serverPill"), "bad", "已关闭");
    setText("workspacePath", "工作台已关闭。再次使用时需要重新启动 app.py。");
  } catch (error) {
    state.shutdownInProgress = false;
    if (button) {
      button.disabled = false;
      button.textContent = "关闭工作台";
    }
    setPill($("serverPill"), "bad", "关闭失败");
    setText("workspacePath", "关闭失败，请刷新页面后重试。");
    startLiveScan();
    refreshStatus().catch(() => {});
    if (!state.pollTimer) {
      state.pollTimer = setInterval(() => refreshStatus().catch(() => {}), 2000);
    }
  }
}

function seriesInputs(listId) {
  const list = $(listId);
  if (!list) {
    return [];
  }
  return Array.from(list.querySelectorAll("input[data-role='series-value']"));
}

function seriesValues(listId) {
  return seriesInputs(listId)
    .map((input) => Number(input.value))
    .filter((value) => Number.isFinite(value));
}

function requiredSeriesValues(listId, label) {
  const inputs = seriesInputs(listId);
  const invalidIndex = inputs.findIndex((input) => {
    const value = input.value.trim();
    return value === "" || !Number.isFinite(Number(value));
  });
  if (invalidIndex >= 0) {
    throw new Error(`请检查${label}列表，第 ${invalidIndex + 1} 组还没有填写有效数字。`);
  }
  const values = inputs.map((input) => Number(input.value));
  if (!values.length) {
    throw new Error(`请至少填写 1 组${label}。`);
  }
  return values;
}

function seriesValuesOrDefaults(config) {
  const values = seriesValues(config.listId);
  if (values.length) {
    return values;
  }
  return config.defaultValues.map((value) => Number(value)).filter((value) => Number.isFinite(value));
}

function nextSeriesValue(config) {
  const values = seriesValues(config.listId);
  if (!values.length) {
    return config.defaultNewValue;
  }
  if (config.unit === "m") {
    const step = config.listId === "rangeDistancesList" ? 0.5 : 0.05;
    return (Math.max(...values) + step).toFixed(2);
  }
  const candidates = [-90, -60, -45, -30, 0, 30, 45, 60, 90];
  const unused = candidates.find((candidate) => !values.some((value) => Math.abs(value - candidate) < 0.0001));
  if (unused !== undefined) {
    return String(unused);
  }
  return String(values[values.length - 1] + 15);
}

function updateSeriesLabels(config) {
  const rows = Array.from($(config.listId).querySelectorAll(".series-row"));
  rows.forEach((row, index) => {
    const label = row.querySelector("[data-role='series-label']");
    const input = row.querySelector("[data-role='series-value']");
    const removeButton = row.querySelector("[data-role='series-remove']");
    if (label) {
      label.textContent = config.listId === "angleValuesList"
        ? `第 ${index + 1} 个测试角度`
        : `第 ${index + 1} 组${config.itemLabel}`;
    }
    if (input) {
      input.setAttribute("aria-label", `第 ${index + 1} 组${config.itemLabel}，单位 ${config.unit}`);
    }
    if (removeButton) {
      removeButton.disabled = rows.length <= 1;
    }
  });
  if (config.countId) {
    const countText = `${rows.length} ${config.countLabel}`;
    setText(config.countId, countText);
  }
}

function setSeriesValues(config, values) {
  const list = $(config.listId);
  list.innerHTML = "";
  values.forEach((value) => addSeriesRow(config, String(value)));
  updateSeriesLabels(config);
}

function setSeriesDisabled(config, disabled) {
  $(config.addButtonId).disabled = disabled;
  seriesInputs(config.listId).forEach((input) => {
    input.disabled = disabled;
  });
  Array.from($(config.listId).querySelectorAll("[data-role='series-remove']")).forEach((button) => {
    button.disabled = disabled || seriesInputs(config.listId).length <= 1;
  });
}

function addSeriesRow(config, value) {
  const list = $(config.listId);
  const row = document.createElement("div");
  row.className = "series-row";

  const label = document.createElement("label");
  label.className = "field";

  const labelText = document.createElement("span");
  labelText.dataset.role = "series-label";

  const input = document.createElement("input");
  input.dataset.role = "series-value";
  input.type = "number";
  input.step = config.step;
  input.value = value;
  if (config.min) {
    input.min = config.min;
  }
  input.addEventListener("input", () => config.onChange());

  const inputWrap = document.createElement("div");
  inputWrap.className = "series-input-wrap";

  const unit = document.createElement("span");
  unit.className = "series-input-unit";
  unit.textContent = config.unit;
  unit.setAttribute("aria-hidden", "true");

  label.appendChild(labelText);
  inputWrap.appendChild(input);
  inputWrap.appendChild(unit);
  label.appendChild(inputWrap);

  const removeButton = document.createElement("button");
  removeButton.className = "button secondary small";
  removeButton.type = "button";
  removeButton.dataset.role = "series-remove";
  removeButton.textContent = "删除";
  removeButton.addEventListener("click", () => {
    row.remove();
    updateSeriesLabels(config);
    config.onChange();
  });

  row.appendChild(label);
  row.appendChild(removeButton);
  list.appendChild(row);
  updateSeriesLabels(config);
}

function setupSeriesList(config) {
  const list = $(config.listId);
  list.innerHTML = "";
  config.defaultValues.forEach((value) => addSeriesRow(config, value));
  $(config.addButtonId).addEventListener("click", () => {
    addSeriesRow(config, nextSeriesValue(config));
    config.onChange();
  });
}

function initializeSeriesInputs() {
  setupSeriesList(seriesConfigs.range);
  setupSeriesList(seriesConfigs.near);
  setupSeriesList(seriesConfigs.angle);
}

function lightConditionRows() {
  const list = $("lightConditionsList");
  if (!list) {
    return [];
  }
  return Array.from(list.querySelectorAll(".condition-row"));
}

function lightConditions() {
  return lightConditionRows()
    .map((row) => ({
      label: row.querySelector("input[data-role='condition-label']").value.trim(),
      lux: Number(row.querySelector("input[data-role='condition-lux']").value),
    }))
    .filter((condition) => condition.label || Number.isFinite(condition.lux));
}

function updateLightConditionLabels() {
  const rows = lightConditionRows();
  rows.forEach((row, index) => {
    const label = row.querySelector("[data-role='condition-label-title']");
    const luxLabel = row.querySelector("[data-role='condition-lux-title']");
    const removeButton = row.querySelector("[data-role='condition-remove']");
    if (label) {
      label.textContent = `光照名称 ${index + 1}`;
    }
    if (luxLabel) {
      luxLabel.textContent = `照度读数 ${index + 1} lux`;
    }
    if (removeButton) {
      removeButton.disabled = rows.length <= 1;
    }
  });
  setText("lightConditionCount", `已设置 ${rows.length} 组光照`);
}

function addLightConditionRow(labelValue, luxValue) {
  const row = document.createElement("div");
  row.className = "condition-row";

  const labelField = document.createElement("label");
  labelField.className = "field";
  const labelTitle = document.createElement("span");
  labelTitle.dataset.role = "condition-label-title";
  const labelInput = document.createElement("input");
  labelInput.dataset.role = "condition-label";
  labelInput.type = "text";
  labelInput.value = labelValue;
  labelInput.addEventListener("input", recomputeLightJudgement);
  labelField.appendChild(labelTitle);
  labelField.appendChild(labelInput);

  const luxField = document.createElement("label");
  luxField.className = "field";
  const luxTitle = document.createElement("span");
  luxTitle.dataset.role = "condition-lux-title";
  const luxInput = document.createElement("input");
  luxInput.dataset.role = "condition-lux";
  luxInput.type = "number";
  luxInput.min = "0";
  luxInput.step = "1";
  luxInput.value = luxValue;
  luxInput.addEventListener("input", recomputeLightJudgement);
  luxField.appendChild(luxTitle);
  luxField.appendChild(luxInput);

  const removeButton = document.createElement("button");
  removeButton.className = "button secondary small";
  removeButton.type = "button";
  removeButton.dataset.role = "condition-remove";
  removeButton.textContent = "删除";
  removeButton.addEventListener("click", () => {
    row.remove();
    updateLightConditionLabels();
    recomputeLightJudgement();
  });

  row.appendChild(labelField);
  row.appendChild(luxField);
  row.appendChild(removeButton);
  $("lightConditionsList").appendChild(row);
  updateLightConditionLabels();
}

function setupLightConditions() {
  $("lightConditionsList").innerHTML = "";
  defaultLightConditions.forEach((condition) => addLightConditionRow(condition.label, condition.lux));
  $("addLightConditionBtn").addEventListener("click", () => {
    const nextIndex = lightConditionRows().length + 1;
    addLightConditionRow(`光照${nextIndex}`, "");
    recomputeLightJudgement();
  });
}

function setLightConditionsDisabled(disabled) {
  $("addLightConditionBtn").disabled = disabled;
  lightConditionRows().forEach((row) => {
    row.querySelector("input[data-role='condition-label']").disabled = disabled;
    row.querySelector("input[data-role='condition-lux']").disabled = disabled;
    const removeButton = row.querySelector("[data-role='condition-remove']");
    removeButton.disabled = disabled || lightConditionRows().length <= 1;
  });
}

function requiredLightConditions() {
  const rows = lightConditionRows();
  if (!rows.length) {
    throw new Error("请至少填写 1 组光照条件。");
  }

  return rows.map((row, index) => {
    const label = row.querySelector("input[data-role='condition-label']").value.trim();
    const rawLux = row.querySelector("input[data-role='condition-lux']").value.trim();
    const lux = Number(rawLux);
    if (!label) {
      throw new Error(`请填写第 ${index + 1} 组光照名称。`);
    }
    if (rawLux === "" || !Number.isFinite(lux) || lux < 0) {
      throw new Error(`请填写第 ${index + 1} 组照度计读数，单位 lux，不能小于 0。`);
    }
    return {label, lux};
  });
}

function initializeLightInputs() {
  setupLightConditions();
}

function materialConditionRows() {
  const list = $("materialConditionsList");
  return list ? Array.from(list.querySelectorAll(".material-row")) : [];
}

function updateMaterialConditionLabels() {
  const rows = materialConditionRows();
  rows.forEach((row, index) => {
    const labelTitle = row.querySelector("[data-role='material-label-title']");
    const removeButton = row.querySelector("[data-role='material-remove']");
    if (labelTitle) {
      labelTitle.textContent = `材料名称 ${index + 1}`;
    }
    if (removeButton) {
      removeButton.disabled = rows.length <= 1;
    }
  });
  setText("materialConditionCount", `已设置 ${rows.length} 种材料`);
}

function addMaterialConditionRow(condition = {}) {
  const row = document.createElement("div");
  row.className = "material-row";

  const field = document.createElement("label");
  field.className = "field";
  const title = document.createElement("span");
  title.dataset.role = "material-label-title";
  const input = document.createElement("input");
  input.dataset.role = "material-label";
  input.type = "text";
  input.value = condition.label || "";
  input.addEventListener("input", recomputeMaterialJudgement);
  field.appendChild(title);
  field.appendChild(input);
  row.appendChild(field);

  const removeButton = document.createElement("button");
  removeButton.className = "button secondary small";
  removeButton.type = "button";
  removeButton.dataset.role = "material-remove";
  removeButton.textContent = "删除";
  removeButton.addEventListener("click", () => {
    row.remove();
    updateMaterialConditionLabels();
    recomputeMaterialJudgement();
  });
  row.appendChild(removeButton);

  $("materialConditionsList").appendChild(row);
  updateMaterialConditionLabels();
}

function setupMaterialConditions() {
  $("materialConditionsList").innerHTML = "";
  defaultMaterialConditions.forEach((condition) => addMaterialConditionRow(condition));
  $("addMaterialConditionBtn").addEventListener("click", () => {
    const nextIndex = materialConditionRows().length + 1;
    addMaterialConditionRow({label: `材料${nextIndex}`});
    recomputeMaterialJudgement();
  });
}

function materialConditions() {
  return materialConditionRows()
    .map((row) => ({
      label: row.querySelector("input[data-role='material-label']").value.trim(),
    }))
    .filter((condition) => condition.label);
}

function requiredMaterialConditions() {
  const rows = materialConditionRows();
  if (!rows.length) {
    throw new Error("请至少填写 1 种材料。");
  }
  return rows.map((row, index) => {
    const label = row.querySelector("input[data-role='material-label']").value.trim();
    if (!label) {
      throw new Error(`请填写第 ${index + 1} 组材料名称。`);
    }
    return {
      label,
      group: "未分类",
      sample_id: "",
      surface_condition: "",
    };
  });
}

function setMaterialConditionsDisabled(disabled) {
  $("addMaterialConditionBtn").disabled = disabled;
  materialConditionRows().forEach((row) => {
    row.querySelectorAll("input").forEach((input) => {
      input.disabled = disabled;
    });
    const removeButton = row.querySelector("[data-role='material-remove']");
    removeButton.disabled = disabled || materialConditionRows().length <= 1;
  });
}

function initializeMaterialInputs() {
  setupMaterialConditions();
}

function incidenceConditionRows() {
  const list = $("incidenceConditionsList");
  return list ? Array.from(list.querySelectorAll(".incidence-row")) : [];
}

function updateIncidenceConditionLabels() {
  const rows = incidenceConditionRows();
  rows.forEach((row, index) => {
    const plannedTitle = row.querySelector("[data-role='incidence-planned-title']");
    const removeButton = row.querySelector("[data-role='incidence-remove']");
    if (plannedTitle) {
      plannedTitle.textContent = `角度 ${index + 1}`;
    }
    if (removeButton) {
      removeButton.disabled = rows.length <= 1;
    }
  });
  setText("incidenceConditionCount", `${rows.length} 个角度`);
}

function addIncidenceConditionRow(condition = {}) {
  const row = document.createElement("div");
  row.className = "incidence-row";

  const plannedField = document.createElement("label");
  plannedField.className = "field incidence-main-field";
  const plannedTitle = document.createElement("span");
  plannedTitle.dataset.role = "incidence-planned-title";
  const plannedInput = document.createElement("input");
  plannedInput.dataset.role = "incidence-planned";
  plannedInput.type = "number";
  plannedInput.step = "0.1";
  plannedInput.min = "0";
  plannedInput.max = "89.9";
  plannedInput.value = condition.planned || "0";
  plannedInput.addEventListener("input", recomputeIncidenceJudgement);
  plannedField.appendChild(plannedTitle);
  plannedField.appendChild(plannedInput);

  const removeButton = document.createElement("button");
  removeButton.className = "button secondary small";
  removeButton.type = "button";
  removeButton.dataset.role = "incidence-remove";
  removeButton.textContent = "删除";
  removeButton.addEventListener("click", () => {
    row.remove();
    updateIncidenceConditionLabels();
    recomputeIncidenceJudgement();
  });
  row.appendChild(plannedField);
  row.appendChild(removeButton);

  $("incidenceConditionsList").appendChild(row);
  updateIncidenceConditionLabels();
}

function setupIncidenceConditions() {
  $("incidenceConditionsList").innerHTML = "";
  defaultIncidenceConditions.forEach((condition) => addIncidenceConditionRow(condition));
  $("addIncidenceConditionBtn").addEventListener("click", () => {
    const rows = incidenceConditionRows();
    const lastPlanned = rows.length
      ? Number(rows[rows.length - 1].querySelector("input[data-role='incidence-planned']").value)
      : 0;
    const next = Number.isFinite(lastPlanned) ? Math.min(lastPlanned + 15, 89) : 0;
    addIncidenceConditionRow({
      planned: String(next),
    });
    recomputeIncidenceJudgement();
  });
}

function incidenceConditions() {
  return incidenceConditionRows().map((row) => {
    const plannedRaw = row.querySelector("input[data-role='incidence-planned']").value.trim();
    const planned = Number(plannedRaw);
    const targetDistance = Number($("incidenceTargetDistanceInput").value || 1.0);
    return {
      planned_angle_deg: planned,
      actual_angle_deg: planned,
      actual_target_distance_m: targetDistance,
    };
  });
}

function requiredIncidenceConditions() {
  const rows = incidenceConditionRows();
  if (!rows.length) {
    throw new Error("请至少填写 1 个入射角。");
  }
  return incidenceConditions().map((condition, index) => {
    if (!Number.isFinite(condition.planned_angle_deg) || condition.planned_angle_deg < 0 || condition.planned_angle_deg >= 90) {
      throw new Error(`请检查第 ${index + 1} 组目标角度，应满足 0 到 90 度之间且不含 90 度。`);
    }
    if (!Number.isFinite(condition.actual_target_distance_m) || condition.actual_target_distance_m <= 0) {
      throw new Error("目标距离必须大于 0。");
    }
    return condition;
  });
}

function setIncidenceConditionsDisabled(disabled) {
  $("addIncidenceConditionBtn").disabled = disabled;
  incidenceConditionRows().forEach((row) => {
    row.querySelectorAll("input").forEach((input) => {
      input.disabled = disabled;
    });
    const removeButton = row.querySelector("[data-role='incidence-remove']");
    removeButton.disabled = disabled || incidenceConditionRows().length <= 1;
  });
}

function initializeIncidenceInputs() {
  setupIncidenceConditions();
}

function controls() {
  const scanTopic = globalScanTopic();
  return {
    scan_topic: scanTopic,
    topic: scanTopic,
    frame_id: $("frameInput").value.trim() || "base_scan",
    frames: Number($("framesInput").value || 30),
    timeout: Number($("timeoutInput").value || 8),
    expected_rate_hz: Number($("expectedRateInput").value || 10),
    rate_tolerance_pct: Number($("rateToleranceInput").value || 20),
  };
}

function rangeControls() {
  const distances = seriesValuesOrDefaults(seriesConfigs.range);
  const scanTopic = globalScanTopic();
  return {
    scan_topic: scanTopic,
    topic: scanTopic,
    distances,
    frames: Number($("rangeFramesInput").value || 100),
    timeout: Number($("rangeTimeoutInput").value || 25),
    center_angle_deg: Number($("rangeCenterAngleInput").value || 0),
    angle_window_deg: Number($("rangeAngleWindowInput").value || 6),
    distance_gate_m: Number($("rangeDistanceGateInput").value || 0.30),
    settle_seconds: Number($("rangeSettleInput").value || 1.0),
    test_label: "front_board_distance",
    mean_error_limit_m: Number($("rangeMeanErrorLimitInput").value || 0.05),
    p95_error_limit_m: Number($("rangeP95LimitInput").value || 0.08),
    valid_rate_limit_pct: Number($("rangeValidRateLimitInput").value || 80),
  };
}

function nearControls(options = {}) {
  const distances = options.requireSeries
    ? requiredSeriesValues(seriesConfigs.near.listId, "近距离")
    : seriesValuesOrDefaults(seriesConfigs.near);
  const scanTopic = globalScanTopic();
  return {
    scan_topic: scanTopic,
    topic: scanTopic,
    distances,
    frames: Number($("nearFramesInput").value || 100),
    timeout: Number($("nearTimeoutInput").value || 25),
    center_angle_deg: Number($("nearCenterAngleInput").value || 0),
    angle_window_deg: Number($("nearAngleWindowInput").value || 6),
    distance_gate_m: Number($("nearDistanceGateInput").value || 0.05),
    settle_seconds: Number($("nearSettleInput").value || 1.0),
    min_valid_frame_rate: 0.90,
    max_rmse_m: 0.03,
    required_consecutive_passes: 2,
    test_label: "near_blind_zone",
  };
}

function angleControls(options = {}) {
  const angles = options.requireSeries
    ? requiredSeriesValues(seriesConfigs.angle.listId, "角度")
    : seriesValuesOrDefaults(seriesConfigs.angle);
  const scanTopic = globalScanTopic();
  return {
    scan_topic: scanTopic,
    topic: scanTopic,
    angles,
    target_distance_m: Number($("angleTargetDistanceInput").value || 1.0),
    frames: Number($("angleFramesInput").value || 100),
    timeout: Number($("angleTimeoutInput").value || 25),
    angle_window_deg: Number($("angleAngleWindowInput").value || 10),
    distance_gate_m: Number($("angleDistanceGateInput").value || 0.30),
    settle_seconds: Number($("angleSettleInput").value || 1.0),
    mean_angle_error_limit_deg: Number($("angleMeanErrorLimitInput").value || 2),
    p95_angle_error_limit_deg: Number($("angleP95LimitInput").value || 3),
    valid_rate_limit_pct: Number($("angleValidRateLimitInput").value || 80),
    test_label: "angle_accuracy",
  };
}

function lightControls(options = {}) {
  const conditions = options.requireConditions
    ? requiredLightConditions()
    : (lightConditions().length ? lightConditions() : defaultLightConditions.map((condition) => ({
      label: condition.label,
      lux: Number(condition.lux),
    })));
  const scanTopic = globalScanTopic();
  return {
    scan_topic: scanTopic,
    topic: scanTopic,
    light_conditions: conditions,
    target_distance_m: Number($("lightTargetDistanceInput").value || 1.0),
    frames: Number($("lightFramesInput").value || 100),
    timeout: Number($("lightTimeoutInput").value || 25),
    center_angle_deg: Number($("lightCenterAngleInput").value || 0),
    angle_window_deg: Number($("lightAngleWindowInput").value || 6),
    distance_gate_m: Number($("lightDistanceGateInput").value || 0.30),
    outlier_error_m: Number($("lightOutlierErrorInput").value || 0.10),
    settle_seconds: Number($("lightSettleInput").value || 1.0),
    valid_rate_limit_pct: Number($("lightValidRateLimitInput").value || 90),
    mean_error_limit_m: Number($("lightMeanErrorLimitInput").value || 0.05),
    p95_error_limit_m: Number($("lightP95LimitInput").value || 0.08),
    abnormal_rate_limit_pct: Number($("lightAbnormalRateLimitInput").value || 5),
    test_label: "light_robustness",
  };
}

function optionalInputNumber(id) {
  const value = $(id).value.trim();
  if (value === "") {
    return null;
  }
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function materialControls(options = {}) {
  const conditions = options.requireConditions
    ? requiredMaterialConditions()
    : (materialConditions().length ? materialConditions() : defaultMaterialConditions.map((condition) => ({
      label: condition.label,
      group: "未分类",
      sample_id: "",
      surface_condition: "",
    })));
  const scanTopic = globalScanTopic();
  return {
    scan_topic: scanTopic,
    topic: scanTopic,
    material_conditions: conditions,
    target_distance_m: Number($("materialTargetDistanceInput").value || 1.0),
    actual_target_distance_m: Number($("materialActualTargetDistanceInput").value || $("materialTargetDistanceInput").value || 1.0),
    incidence_angle_deg: Number($("materialIncidenceAngleInput").value || 0),
    actual_incidence_angle_deg: Number($("materialActualIncidenceAngleInput").value || $("materialIncidenceAngleInput").value || 0),
    frames: Number($("materialFramesInput").value || 100),
    timeout: Number($("materialTimeoutInput").value || 25),
    center_angle_deg: Number($("materialCenterAngleInput").value || 0),
    angle_window_deg: Number($("materialAngleWindowInput").value || 6),
    distance_gate_m: Number($("materialDistanceGateInput").value || 0.30),
    outlier_error_m: Number($("materialOutlierErrorInput").value || 0.10),
    background_distance_m: optionalInputNumber("materialBackgroundDistanceInput"),
    target_width_m: optionalInputNumber("materialTargetWidthInput"),
    target_height_m: optionalInputNumber("materialTargetHeightInput"),
    settle_seconds: Number($("materialSettleInput").value || 1.0),
    valid_rate_limit_pct: Number($("materialValidRateLimitInput").value || 90),
    mean_error_limit_m: Number($("materialMeanErrorLimitInput").value || 0.05),
    p95_error_limit_m: Number($("materialP95LimitInput").value || 0.08),
    abnormal_rate_limit_pct: Number($("materialAbnormalRateLimitInput").value || 5),
    test_label: "material_response",
  };
}

function incidenceControls(options = {}) {
  const conditions = options.requireConditions
    ? requiredIncidenceConditions()
    : incidenceConditions().filter((condition) => (
      Number.isFinite(condition.planned_angle_deg)
      && Number.isFinite(condition.actual_angle_deg)
      && Number.isFinite(condition.actual_target_distance_m)
    ));
  const scanTopic = globalScanTopic();
  return {
    scan_topic: scanTopic,
    topic: scanTopic,
    material_label: $("incidenceMaterialLabelInput").value.trim() || "白色哑光板",
    material_group: $("incidenceMaterialGroupInput").value.trim() || "基准材料",
    material_description: $("incidenceDescriptionInput").value.trim(),
    material_sample_id: $("incidenceSampleIdInput").value.trim(),
    surface_condition: $("incidenceSurfaceInput").value.trim(),
    target_distance_m: Number($("incidenceTargetDistanceInput").value || 1.0),
    incidence_conditions: conditions.length ? conditions : defaultIncidenceConditions.map((condition) => ({
      planned_angle_deg: Number(condition.planned),
      actual_angle_deg: Number(condition.planned),
      actual_target_distance_m: Number($("incidenceTargetDistanceInput").value || 1.0),
    })),
    frames: Number($("incidenceFramesInput").value || 100),
    timeout: Number($("incidenceTimeoutInput").value || 25),
    center_angle_deg: Number($("incidenceCenterAngleInput").value || 0),
    angle_window_deg: Number($("incidenceAngleWindowInput").value || 6),
    distance_gate_m: Number($("incidenceDistanceGateInput").value || 0.30),
    outlier_error_m: Number($("incidenceOutlierErrorInput").value || 0.10),
    background_distance_m: optionalInputNumber("incidenceBackgroundDistanceInput"),
    target_width_m: optionalInputNumber("incidenceTargetWidthInput"),
    target_height_m: optionalInputNumber("incidenceTargetHeightInput"),
    settle_seconds: Number($("incidenceSettleInput").value || 1.0),
    valid_rate_limit_pct: Number($("incidenceValidRateLimitInput").value || 90),
    mean_error_limit_m: Number($("incidenceMeanErrorLimitInput").value || 0.05),
    p95_error_limit_m: Number($("incidenceP95LimitInput").value || 0.08),
    abnormal_rate_limit_pct: Number($("incidenceAbnormalRateLimitInput").value || 5),
    test_label: "incidence_angle",
  };
}

function undistortControls() {
  return {
    scan_topic: globalScanTopic(),
    topic: globalScanTopic(),
    imu_topic: $("undistortImuTopicInput").value.trim() || "/imu/data_raw",
    frames: Number($("undistortFramesInput").value || 600),
    timeout: Number($("undistortTimeoutInput").value || 70),
    static_init_seconds: Number($("undistortStaticSecondsInput").value || 2),
    settle_seconds: Number($("undistortSettleInput").value || 0),
    board_angle_min_deg: Number($("undistortAngleStartInput").value || -45),
    board_angle_max_deg: Number($("undistortAngleEndInput").value || 45),
    board_distance_min_m: Number($("undistortRangeMinInput").value || 0),
    board_distance_max_m: Number($("undistortRangeMaxInput").value || 3),
    scan_time_reference: $("undistortTimeReferenceInput").value || "last",
    scan_rotation_direction: $("undistortRotationInput").value || "clockwise",
    first_beam_angle_deg: Number($("undistortFirstBeamInput").value || 0),
  };
}

function friendlyOutput(title, text) {
  state.activeReportId = null;
  state.activeReport = null;
  setText("selectedReport", title);
  $("verdictPanel").innerHTML = "";
  $("resultTable").innerHTML = "";
  $("outputView").textContent = text || "";
}

function friendlyRangeOutput(title, text) {
  state.activeRangeReportId = null;
  state.activeRangeReport = null;
  setText("rangeSelectedReport", title);
  $("rangeVerdictPanel").innerHTML = "";
  $("rangeResultTable").innerHTML = "";
  $("rangeOutputView").textContent = text || "";
}

function friendlyNearOutput(title, text) {
  state.activeNearReportId = null;
  state.activeNearReport = null;
  setText("nearSelectedReport", title);
  $("nearVerdictPanel").innerHTML = "";
  $("nearResultTable").innerHTML = "";
  $("nearOutputView").textContent = text || "";
}

function friendlyAngleOutput(title, text) {
  state.activeAngleReportId = null;
  state.activeAngleReport = null;
  setText("angleSelectedReport", title);
  $("angleVerdictPanel").innerHTML = "";
  $("angleResultTable").innerHTML = "";
  $("angleOutputView").textContent = text || "";
}

function friendlyLightOutput(title, text) {
  state.activeLightReportId = null;
  state.activeLightReport = null;
  setText("lightSelectedReport", title);
  $("lightVerdictPanel").innerHTML = "";
  $("lightResultTable").innerHTML = "";
  $("lightOutputView").textContent = text || "";
}

function friendlyMaterialOutput(title, text) {
  state.activeMaterialReportId = null;
  state.activeMaterialReport = null;
  setText("materialSelectedReport", title);
  $("materialVerdictPanel").innerHTML = "";
  $("materialResultTable").innerHTML = "";
  $("materialOutputView").textContent = text || "";
}

function friendlyIncidenceOutput(title, text) {
  state.activeIncidenceReportId = null;
  state.activeIncidenceReport = null;
  setText("incidenceSelectedReport", title);
  $("incidenceVerdictPanel").innerHTML = "";
  $("incidenceResultTable").innerHTML = "";
  $("incidenceOutputView").textContent = text || "";
}

function formatProcess(info) {
  if (!info || !info.running) {
    return "未运行";
  }
  return "正在运行";
}

function judgementLabel(status) {
  const labels = {
    PASS: "通过",
    FAIL: "未通过",
    UNKNOWN: "无法判断",
  };
  return labels[status] || "无法判断";
}

function judgementClass(status) {
  return String(status || "UNKNOWN").toLowerCase();
}

function referenceJudgementLabel(status) {
  const labels = {
    PASS: "参考通过",
    FAIL: "参考未通过",
    UNKNOWN: "无法参考",
  };
  return labels[status] || "无法参考";
}

function dataStatusLabel(status) {
  const labels = {
    METRICS_ONLY: "已生成指标",
    METRICS_ONLY_WITH_WARNINGS: "已生成指标，有警告",
    DATA_INSUFFICIENT: "数据不足",
    NO_DATA: "无数据",
  };
  return labels[status] || "数据状态未知";
}

function dataStatusClass(status) {
  if (status === "METRICS_ONLY") {
    return "unknown";
  }
  if (status === "DATA_INSUFFICIENT" || status === "NO_DATA") {
    return "fail";
  }
  return "unknown";
}

function dataStatusNote(report, fallback) {
  return report && report.run_status_note ? report.run_status_note : fallback;
}

function rangeStatusLabel(status) {
  const labels = {
    valid: "已完成",
    valid_with_warnings: "已完成，有少量异常",
    valid_with_no_target_frames: "已完成，部分帧未测到目标",
    valid_with_outliers: "已完成，存在异常误差帧",
    valid_with_invalid_scan_metadata: "已完成，部分扫描数据异常",
    timeout_with_valid_frames: "采集超时，但已有有效目标帧",
    timeout_with_warnings: "采集超时，且存在异常数据",
    no_valid_frames: "未测到目标",
    no_roi_points: "目标区域没有扫描点",
    gate_rejected: "目标距离不在允许范围",
    invalid_scan_metadata: "扫描数据格式异常",
    error_outlier: "误差超过异常阈值",
    no_target_points: "目标区域没有可用测距点",
    no_scan_messages: "未收到雷达数据",
    timeout: "采集超时",
  };
  return labels[status] || "无法判断";
}

function rangeStatusClass(status) {
  if (isValidStatus(status)) {
    return "pass";
  }
  if (!status) {
    return "unknown";
  }
  return "fail";
}

function isValidStatus(status) {
  const value = String(status || "");
  return value === "valid" || value.startsWith("valid_with_") || value === "timeout_with_valid_frames";
}

function rangeStageLabel(stage) {
  const labels = {
    starting: "正在准备",
    waiting_for_setup: "请摆放目标板",
    collecting: "正在采集",
    distance_finished: "本组完成",
    finished: "测试已完成",
    idle: "未开始",
  };
  return labels[stage] || "正在运行";
}

function updateGuidedButtons(buttons, running, logState) {
  const stage = logState ? logState.stage : "idle";
  const waitingForSetup = running && stage === "waiting_for_setup";
  const collecting = running && stage === "collecting";

  $(buttons.start).disabled = running;
  $(buttons.continue).disabled = !waitingForSetup;
  $(buttons.quit).disabled = !running;
  $(buttons.stop).disabled = !running;
  $(buttons.continue).textContent = waitingForSetup && logState && logState.current_group
    ? `开始采集第 ${logState.current_group} 组`
    : collecting
      ? "正在采集，请稍候"
      : "开始采集本组";
  $(buttons.quit).textContent = collecting ? "本组结束后生成报告" : "提前结束并生成报告";
  $(buttons.stop).textContent = "停止本次测试";
}

function renderStatus(status) {
  setPill($("serverPill"), "ok", "已连接");
  setText("workspacePath", "接收外部已发布话题数据");
  setText("rosSetupState", status.ros_setup_exists ? "OK" : "缺失");
  setText("installState", status.install_setup_exists ? "OK" : "未构建");
  setText("checkStateText", formatProcess(status.data_link_check));
  setText("rangeStateText", formatProcess(status.range_accuracy));
  setText("nearStateText", formatProcess(status.near_blind_zone));
  setText("angleStateText", formatProcess(status.angle_accuracy));
  setText("lightStateText", formatProcess(status.light_robustness));
  setText("materialStateText", formatProcess(status.material_response));
  setText("incidenceStateText", formatProcess(status.incidence_angle));
  setText("deskewStateText", formatProcess(status.motion_distortion_deskew));

  const latestReport = status.latest_data_link_report;
  const latestRangeReport = status.latest_range_report;
  const latestNearReport = status.latest_near_report;
  const latestAngleReport = status.latest_angle_report;
  const latestLightReport = status.latest_light_report;
  const latestMaterialReport = status.latest_material_report;
  const latestIncidenceReport = status.latest_incidence_report;
  const latestDeskewReport = status.latest_deskew_report;
  setText("latestReportState", latestReport ? latestReport.run_id : "--");
  setText("reportCountState", String((status.latest_reports || []).length));
  setText("rangeLatestReportState", latestRangeReport ? latestRangeReport.run_id : "--");
  setText("rangeReportCountState", String((status.latest_range_reports || []).length));
  setText("nearLatestReportState", latestNearReport ? latestNearReport.run_id : "--");
  setText("nearReportCountState", String((status.latest_near_reports || []).length));
  setText("angleLatestReportState", latestAngleReport ? latestAngleReport.run_id : "--");
  setText("angleReportCountState", String((status.latest_angle_reports || []).length));
  setText("lightLatestReportState", latestLightReport ? latestLightReport.run_id : "--");
  setText("lightReportCountState", String((status.latest_light_reports || []).length));
  setText("materialLatestReportState", latestMaterialReport ? latestMaterialReport.run_id : "--");
  setText("materialReportCountState", String((status.latest_material_reports || []).length));
  setText("incidenceLatestReportState", latestIncidenceReport ? latestIncidenceReport.run_id : "--");
  setText("incidenceReportCountState", String((status.latest_incidence_reports || []).length));
  renderReports(status.latest_reports || []);
  renderRangeReports(status.latest_range_reports || []);
  renderNearReports(status.latest_near_reports || []);
  renderAngleReports(status.latest_angle_reports || []);
  renderLightReports(status.latest_light_reports || []);
  renderMaterialReports(status.latest_material_reports || []);
  renderIncidenceReports(status.latest_incidence_reports || []);

  const topRange = (status.latest_range_reports || [])[0];
  setText("rangeValidCountState", topRange ? `${topRange.valid_count}/${topRange.distance_count}` : "--");
  setText("rangeReceivedFramesState", topRange ? String(topRange.received_frames) : "--");
  const topNear = (status.latest_near_reports || [])[0];
  setText("nearPassCountState", topNear ? String(topNear.distance_count ?? "--") : "--");
  setText("nearReceivedFramesState", topNear ? String(topNear.received_frames) : "--");
  const topAngle = (status.latest_angle_reports || [])[0];
  setText("angleValidCountState", topAngle ? `${topAngle.valid_count}/${topAngle.angle_count}` : "--");
  setText("angleReceivedFramesState", topAngle ? String(topAngle.received_frames) : "--");
  const topLight = (status.latest_light_reports || [])[0];
  setText("lightValidCountState", topLight ? `${topLight.valid_count}/${topLight.condition_count}` : "--");
  setText("lightReceivedFramesState", topLight ? String(topLight.received_frames) : "--");
  const topMaterial = (status.latest_material_reports || [])[0];
  setText("materialValidCountState", topMaterial ? `${topMaterial.valid_count}/${topMaterial.material_count}` : "--");
  setText("materialReceivedFramesState", topMaterial ? String(topMaterial.received_frames) : "--");
  const topIncidence = (status.latest_incidence_reports || [])[0];
  setText("incidenceValidCountState", topIncidence ? `${topIncidence.valid_count}/${topIncidence.angle_count}` : "--");
  setText("incidenceReceivedFramesState", topIncidence ? String(topIncidence.received_frames) : "--");

  const checkRunning = Boolean(status.data_link_check && status.data_link_check.running);
  $("startCheckBtn").disabled = checkRunning;
  $("stopCheckBtn").disabled = !checkRunning;

  const rangeRunning = Boolean(status.range_accuracy && status.range_accuracy.running);
  const rangeLogState = status.range_accuracy ? status.range_accuracy.log_state : null;
  const nearRunning = Boolean(status.near_blind_zone && status.near_blind_zone.running);
  const nearLogState = status.near_blind_zone ? status.near_blind_zone.log_state : null;
  const angleRunning = Boolean(status.angle_accuracy && status.angle_accuracy.running);
  const angleLogState = status.angle_accuracy ? status.angle_accuracy.log_state : null;
  const lightRunning = Boolean(status.light_robustness && status.light_robustness.running);
  const lightLogState = status.light_robustness ? status.light_robustness.log_state : null;
  const materialRunning = Boolean(status.material_response && status.material_response.running);
  const materialLogState = status.material_response ? status.material_response.log_state : null;
  const incidenceRunning = Boolean(status.incidence_angle && status.incidence_angle.running);
  const incidenceLogState = status.incidence_angle ? status.incidence_angle.log_state : null;
  const deskewRunning = Boolean(status.motion_distortion_deskew && status.motion_distortion_deskew.running);
  const deskewLogState = status.motion_distortion_deskew ? status.motion_distortion_deskew.log_state : null;
  setSeriesDisabled(seriesConfigs.range, rangeRunning);
  setSeriesDisabled(seriesConfigs.near, nearRunning);
  setSeriesDisabled(seriesConfigs.angle, angleRunning);
  setLightConditionsDisabled(lightRunning);
  setMaterialConditionsDisabled(materialRunning);
  setIncidenceConditionsDisabled(incidenceRunning);
  updateGuidedButtons(
    {start: "startRangeBtn", continue: "continueRangeBtn", quit: "quitRangeBtn", stop: "stopRangeBtn"},
    rangeRunning,
    rangeLogState,
  );
  updateGuidedButtons(
    {start: "startNearBtn", continue: "continueNearBtn", quit: "quitNearBtn", stop: "stopNearBtn"},
    nearRunning,
    nearLogState,
  );
  updateGuidedButtons(
    {start: "startAngleBtn", continue: "continueAngleBtn", quit: "quitAngleBtn", stop: "stopAngleBtn"},
    angleRunning,
    angleLogState,
  );
  updateGuidedButtons(
    {start: "startLightBtn", continue: "continueLightBtn", quit: "quitLightBtn", stop: "stopLightBtn"},
    lightRunning,
    lightLogState,
  );
  updateGuidedButtons(
    {start: "startMaterialBtn", continue: "continueMaterialBtn", quit: "quitMaterialBtn", stop: "stopMaterialBtn"},
    materialRunning,
    materialLogState,
  );
  updateGuidedButtons(
    {start: "startIncidenceBtn", continue: "continueIncidenceBtn", quit: "quitIncidenceBtn", stop: "stopIncidenceBtn"},
    incidenceRunning,
    incidenceLogState,
  );
  $("startDeskewBtn").disabled = deskewRunning;
  $("deskewStaticReadyBtn").disabled = !deskewRunning || !(deskewLogState && deskewLogState.stage === "waiting_for_static");
  $("deskewMotionReadyBtn").disabled = !deskewRunning || !(deskewLogState && deskewLogState.stage === "waiting_for_motion");
  $("stopDeskewBtn").disabled = !deskewRunning;
  renderRangePrompt(rangeLogState, rangeRunning);
  renderNearPrompt(nearLogState, nearRunning);
  renderAnglePrompt(angleLogState, angleRunning);
  renderLightPrompt(lightLogState, lightRunning);
  renderMaterialPrompt(materialLogState, materialRunning);
  renderIncidencePrompt(incidenceLogState, incidenceRunning);

  if (deskewRunning && deskewLogState) {
    $("deskewNotice").textContent = deskewLogState.operator_message || "去畸变测试正在运行，请等待页面提示。";
  } else if (latestDeskewReport) {
    $("deskewNotice").textContent = `去畸变测试已生成结果 ${latestDeskewReport.run_id}，可在下方回放历史帧。`;
    if (state.lastDeskewAutoLoadedRunId !== latestDeskewReport.run_id) {
      state.lastDeskewAutoLoadedRunId = latestDeskewReport.run_id;
      loadDeskewRuns({preserveSelection: false}).catch(() => {});
    }
  } else {
    $("deskewNotice").textContent = "保持机器人静止，点击“开始去畸变测试”后按页面提示依次初始化和采集。";
  }

  if (checkRunning && latestReport) {
    $("checkNotice").textContent = `报告 ${latestReport.run_id} 已生成。如仍显示正在运行，请确认后点击“停止测试”。`;
    if (state.activeReportId !== latestReport.run_id) {
      loadReport(latestReport.run_id).catch(showError);
    }
  } else if (checkRunning) {
    $("checkNotice").textContent = "测试正在运行，等待结果报告生成。";
  } else {
    $("checkNotice").textContent = "生成报告后如仍显示正在运行，请手动点击“停止测试”。";
  }

  if (rangeRunning && rangeLogState && rangeLogState.stage === "waiting_for_setup") {
    const groupText = rangeLogState.current_group && rangeLogState.total_groups
      ? `第 ${rangeLogState.current_group}/${rangeLogState.total_groups} 组`
      : "当前距离点";
    const distanceText = Number.isFinite(rangeLogState.target_distance_m)
      ? `${formatNumber(rangeLogState.target_distance_m, 3)} m`
      : "目标距离";
    $("rangeNotice").textContent = `${groupText}：请把目标板放到 ${distanceText}，稳定后点击“开始采集本组”。`;
  } else if (rangeRunning && rangeLogState && rangeLogState.stage === "collecting") {
    $("rangeNotice").textContent = "正在采集当前距离点，请保持雷达和目标板不动。采集完成后页面会自动进入下一步。";
  } else if (rangeRunning && latestRangeReport) {
    $("rangeNotice").textContent = `新报告已生成：${latestRangeReport.run_id}。可以在右侧查看结果。`;
    if (state.activeRangeReportId !== latestRangeReport.run_id) {
      loadRangeReport(latestRangeReport.run_id).catch(showError);
    }
  } else if (rangeRunning) {
    $("rangeNotice").textContent = "测距流程正在准备，请稍候。";
  } else if (latestRangeReport && state.activeRangeReportId !== latestRangeReport.run_id) {
    $("rangeNotice").textContent = `测距测试已生成报告 ${latestRangeReport.run_id}。`;
    loadRangeReport(latestRangeReport.run_id).catch(showError);
  } else {
    $("rangeNotice").textContent = "输入一个或多个目标距离后，点击“开始测距流程”。页面会逐组提示目标板摆放距离。";
  }

  if (nearRunning && nearLogState && nearLogState.stage === "waiting_for_setup") {
    const groupText = nearLogState.current_group && nearLogState.total_groups
      ? `第 ${nearLogState.current_group}/${nearLogState.total_groups} 组`
      : "当前距离点";
    const distanceText = Number.isFinite(nearLogState.target_distance_m)
      ? `${formatNumber(nearLogState.target_distance_m, 3)} m`
      : "目标距离";
    $("nearNotice").textContent = `${groupText}：请把目标板放到 ${distanceText}，稳定后点击“开始采集本组”。`;
  } else if (nearRunning && nearLogState && nearLogState.stage === "collecting") {
    $("nearNotice").textContent = "正在采集当前近距离点，请保持雷达和目标板不动。采集完成后页面会自动进入下一步。";
  } else if (nearRunning && latestNearReport) {
    $("nearNotice").textContent = `新报告已生成：${latestNearReport.run_id}。可以在右侧查看结果。`;
    if (state.activeNearReportId !== latestNearReport.run_id) {
      loadNearReport(latestNearReport.run_id).catch(showError);
    }
  } else if (nearRunning) {
    $("nearNotice").textContent = "盲区流程正在准备，请稍候。";
  } else if (latestNearReport && state.activeNearReportId !== latestNearReport.run_id) {
    $("nearNotice").textContent = `近距离盲区测试已生成报告 ${latestNearReport.run_id}。`;
    loadNearReport(latestNearReport.run_id).catch(showError);
  } else {
    $("nearNotice").textContent = "输入一组或多组近距离后，点击“开始盲区流程”。页面会逐组提示目标板摆放距离。";
  }

  if (angleRunning && angleLogState && angleLogState.stage === "waiting_for_setup") {
    const groupText = angleLogState.current_group && angleLogState.total_groups
      ? `第 ${angleLogState.current_group}/${angleLogState.total_groups} 组`
      : "当前角度点";
    const angleText = Number.isFinite(angleLogState.target_angle_deg)
      ? `${formatNumber(angleLogState.target_angle_deg, 1)} deg`
      : "目标角度";
    const distanceText = Number.isFinite(angleLogState.target_distance_m)
      ? `${formatNumber(angleLogState.target_distance_m, 3)} m`
      : "设定距离";
    $("angleNotice").textContent = `${groupText}：请把目标板放到 ${angleText}，距离保持 ${distanceText}，稳定后点击“开始采集本组”。`;
  } else if (angleRunning && angleLogState && angleLogState.stage === "collecting") {
    $("angleNotice").textContent = "正在采集当前角度点，请保持雷达、目标板角度和距离不动。采集完成后页面会自动进入下一步。";
  } else if (angleRunning && latestAngleReport) {
    $("angleNotice").textContent = `新报告已生成：${latestAngleReport.run_id}。可以在右侧查看结果。`;
    if (state.activeAngleReportId !== latestAngleReport.run_id) {
      loadAngleReport(latestAngleReport.run_id).catch(showError);
    }
  } else if (angleRunning) {
    $("angleNotice").textContent = "角度流程正在准备，请稍候。";
  } else if (latestAngleReport && state.activeAngleReportId !== latestAngleReport.run_id) {
    $("angleNotice").textContent = `角度准确性测试已生成报告 ${latestAngleReport.run_id}。`;
    loadAngleReport(latestAngleReport.run_id).catch(showError);
  } else {
    $("angleNotice").textContent = "输入测试角度和目标距离后，点击“开始角度流程”。页面会逐组提示目标板摆放角度。";
  }

  if (lightRunning && lightLogState && lightLogState.stage === "waiting_for_setup") {
    const groupText = lightLogState.current_group && lightLogState.total_groups
      ? `第 ${lightLogState.current_group}/${lightLogState.total_groups} 组`
      : "当前光照组";
    const luxText = Number.isFinite(lightLogState.lux)
      ? `${formatNumber(lightLogState.lux, 1)} lux`
      : "照度读数";
    const labelText = lightLogState.light_label || "当前光照";
    $("lightNotice").textContent = `${groupText}：请调节到 ${labelText}（${luxText}），稳定后点击“开始采集本组”。`;
  } else if (lightRunning && lightLogState && lightLogState.stage === "collecting") {
    $("lightNotice").textContent = "正在采集当前光照组，请保持雷达、目标板和光照条件不变。采集完成后页面会自动进入下一步。";
  } else if (lightRunning && latestLightReport) {
    $("lightNotice").textContent = `新报告已生成：${latestLightReport.run_id}。可以在右侧查看结果。`;
    if (state.activeLightReportId !== latestLightReport.run_id) {
      loadLightReport(latestLightReport.run_id).catch(showError);
    }
  } else if (lightRunning) {
    $("lightNotice").textContent = "光照流程正在准备，请稍候。";
  } else if (latestLightReport && state.activeLightReportId !== latestLightReport.run_id) {
    $("lightNotice").textContent = `光照鲁棒性测试已生成报告 ${latestLightReport.run_id}。`;
    loadLightReport(latestLightReport.run_id).catch(showError);
  } else {
    $("lightNotice").textContent = "输入一组或多组照度读数后，点击“开始光照流程”。页面会逐组提示调光和目标板摆放要求。";
  }

  if (materialRunning && materialLogState && materialLogState.stage === "waiting_for_setup") {
    const groupText = materialLogState.current_group && materialLogState.total_groups
      ? `第 ${materialLogState.current_group}/${materialLogState.total_groups} 组`
      : "当前材料组";
    const materialText = materialLogState.material_label || "当前材料";
    const distanceText = Number.isFinite(materialLogState.target_distance_m)
      ? `${formatNumber(materialLogState.target_distance_m, 3)} m`
      : "设定距离";
    $("materialNotice").textContent = `${groupText}：请更换为 ${materialText}，目标距离保持 ${distanceText}，稳定后点击“开始采集本组”。`;
  } else if (materialRunning && materialLogState && materialLogState.stage === "collecting") {
    $("materialNotice").textContent = "正在采集当前材料，请保持材料、目标距离、目标角度、背景和雷达不变。采集完成后页面会自动进入下一步。";
  } else if (materialRunning && latestMaterialReport) {
    $("materialNotice").textContent = `新报告已生成：${latestMaterialReport.run_id}。可以在右侧查看结果。`;
    if (state.activeMaterialReportId !== latestMaterialReport.run_id) {
      loadMaterialReport(latestMaterialReport.run_id).catch(showError);
    }
  } else if (materialRunning) {
    $("materialNotice").textContent = "材质流程正在准备，请稍候。";
  } else if (latestMaterialReport && state.activeMaterialReportId !== latestMaterialReport.run_id) {
    $("materialNotice").textContent = `材质响应测试已生成报告 ${latestMaterialReport.run_id}。`;
    loadMaterialReport(latestMaterialReport.run_id).catch(showError);
  } else {
    $("materialNotice").textContent = "输入一组或多组材料后，点击“开始材质流程”。页面会逐组提示需要更换的材料。";
  }

  if (incidenceRunning && incidenceLogState && incidenceLogState.stage === "waiting_for_setup") {
    const groupText = incidenceLogState.current_group && incidenceLogState.total_groups
      ? `第 ${incidenceLogState.current_group}/${incidenceLogState.total_groups} 组`
      : "当前入射角组";
    const plannedText = Number.isFinite(incidenceLogState.planned_incidence_angle_deg)
      ? `${formatNumber(incidenceLogState.planned_incidence_angle_deg, 1)} deg`
      : "目标角度";
    $("incidenceNotice").textContent = `${groupText}：请将目标板调整到 ${plannedText}，稳定后点击“开始采集本组”。`;
  } else if (incidenceRunning && incidenceLogState && incidenceLogState.stage === "collecting") {
    $("incidenceNotice").textContent = "正在采集当前入射角，请保持目标板倾斜角度、中心位置、目标距离和雷达不变。采集完成后页面会自动进入下一步。";
  } else if (incidenceRunning && latestIncidenceReport) {
    $("incidenceNotice").textContent = `新报告已生成：${latestIncidenceReport.run_id}。可以在右侧查看结果。`;
    if (state.activeIncidenceReportId !== latestIncidenceReport.run_id) {
      loadIncidenceReport(latestIncidenceReport.run_id).catch(showError);
    }
  } else if (incidenceRunning) {
    $("incidenceNotice").textContent = "入射角流程正在准备，请稍候。";
  } else if (latestIncidenceReport && state.activeIncidenceReportId !== latestIncidenceReport.run_id) {
    $("incidenceNotice").textContent = `入射角响应测试已生成报告 ${latestIncidenceReport.run_id}。`;
    loadIncidenceReport(latestIncidenceReport.run_id).catch(showError);
  } else {
    $("incidenceNotice").textContent = "输入一组或多组入射角后，点击“开始入射角流程”。页面会逐组提示目标板旋转角度。";
  }
}

function renderReports(reports) {
  const list = $("reportsList");
  renderReportPicker({
    selectedId: "selectedReport",
    selectId: "reportSelect",
    reports,
    emptyText: "暂无历史报告",
    labelFn: (report) => reportOptionLabel(report, null, `接收帧数 ${report.received_frames ?? "--"}`),
    loadFn: loadReport,
    refreshFn: refreshReports,
    activeIdFn: () => state.activeReportId,
    resetFn: () => resetGenericReportDetail("暂无历史报告，请先完成一次数据链路测试。"),
  });
  if (!reports.length) {
    list.innerHTML = `<div class="empty">暂无报告</div>`;
    return;
  }

  list.innerHTML = "";

  updateReportBadges(reports).catch(() => {});
}

function renderRangeReports(reports) {
  const list = $("rangeReportsList");
  renderReportPicker({
    selectedId: "rangeSelectedReport",
    selectId: "rangeReportSelect",
    reports,
    emptyText: "暂无测距报告",
    labelFn: (report) => reportOptionLabel(report, null, `距离组 ${report.distance_count ?? "--"}，接收 ${report.received_frames ?? "--"} 帧`),
    loadFn: loadRangeReport,
    refreshFn: refreshRangeReports,
    activeIdFn: () => state.activeRangeReportId,
    resetFn: () => resetTaskReportDetail("range", "暂无测距报告，请先运行测距流程。"),
  });
  if (!reports.length) {
    list.innerHTML = `<div class="empty">暂无测距报告</div>`;
    return;
  }

  list.innerHTML = "";

  updateRangeReportBadges(reports).catch(() => {});
}

function renderNearReports(reports) {
  const list = $("nearReportsList");
  renderReportPicker({
    selectedId: "nearSelectedReport",
    selectId: "nearReportSelect",
    reports,
    emptyText: "暂无盲区报告",
    labelFn: (report) => reportOptionLabel(report, null, `距离组 ${report.distance_count ?? "--"}，接收 ${report.received_frames ?? "--"} 帧`),
    loadFn: loadNearReport,
    refreshFn: refreshNearReports,
    activeIdFn: () => state.activeNearReportId,
    resetFn: () => resetTaskReportDetail("near", "暂无盲区报告，请先运行近距离盲区流程。"),
  });
  if (!reports.length) {
    list.innerHTML = `<div class="empty">暂无盲区报告</div>`;
    return;
  }

  list.innerHTML = "";

}

function renderAngleReports(reports) {
  const list = $("angleReportsList");
  renderReportPicker({
    selectedId: "angleSelectedReport",
    selectId: "angleReportSelect",
    reports,
    emptyText: "暂无角度报告",
    labelFn: (report) => reportOptionLabel(report, null, `角度组 ${report.angle_count ?? "--"}，接收 ${report.received_frames ?? "--"} 帧`),
    loadFn: loadAngleReport,
    refreshFn: refreshAngleReports,
    activeIdFn: () => state.activeAngleReportId,
    resetFn: () => resetTaskReportDetail("angle", "暂无角度报告，请先运行角度准确性流程。"),
  });
  if (!reports.length) {
    list.innerHTML = `<div class="empty">暂无角度报告</div>`;
    return;
  }

  list.innerHTML = "";

  updateAngleReportBadges(reports).catch(() => {});
}

function renderLightReports(reports) {
  const list = $("lightReportsList");
  renderReportPicker({
    selectedId: "lightSelectedReport",
    selectId: "lightReportSelect",
    reports,
    emptyText: "暂无光照报告",
    labelFn: (report) => reportOptionLabel(report, null, `光照条件 ${report.condition_count ?? "--"}，接收 ${report.received_frames ?? "--"} 帧`),
    loadFn: loadLightReport,
    refreshFn: refreshLightReports,
    activeIdFn: () => state.activeLightReportId,
    resetFn: () => resetTaskReportDetail("light", "暂无光照报告，请先运行光照鲁棒性流程。"),
  });
  if (!reports.length) {
    list.innerHTML = `<div class="empty">暂无光照报告</div>`;
    return;
  }

  list.innerHTML = "";
}

function renderMaterialReports(reports) {
  const list = $("materialReportsList");
  renderReportPicker({
    selectedId: "materialSelectedReport",
    selectId: "materialReportSelect",
    reports,
    emptyText: "暂无材质报告",
    labelFn: (report) => reportOptionLabel(report, null, `材料 ${report.material_count ?? "--"}，接收 ${report.received_frames ?? "--"} 帧`),
    loadFn: loadMaterialReport,
    refreshFn: refreshMaterialReports,
    activeIdFn: () => state.activeMaterialReportId,
    resetFn: () => resetTaskReportDetail("material", "暂无材质报告，请先运行材质响应流程。"),
  });
  if (!reports.length) {
    list.innerHTML = `<div class="empty">暂无材质报告</div>`;
    return;
  }

  list.innerHTML = "";
}

function renderIncidenceReports(reports) {
  const list = $("incidenceReportsList");
  renderReportPicker({
    selectedId: "incidenceSelectedReport",
    selectId: "incidenceReportSelect",
    reports,
    emptyText: "暂无入射角报告",
    labelFn: (report) => reportOptionLabel(report, null, `入射角组 ${report.angle_count ?? "--"}，接收 ${report.received_frames ?? "--"} 帧`),
    loadFn: loadIncidenceReport,
    refreshFn: refreshIncidenceReports,
    activeIdFn: () => state.activeIncidenceReportId,
    resetFn: () => resetTaskReportDetail("incidence", "暂无入射角报告，请先运行入射角响应流程。"),
  });
  if (!reports.length) {
    list.innerHTML = `<div class="empty">暂无入射角报告</div>`;
    return;
  }

  list.innerHTML = "";
}

function defaultRangeSetupSteps(logState) {
  const center = Number.isFinite(logState && logState.center_angle_deg)
    ? formatNumber(logState.center_angle_deg, 1)
    : "0";
  const halfWindow = Number.isFinite(logState && logState.half_angle_window_deg)
    ? formatNumber(logState.half_angle_window_deg, 1)
    : "3";
  return [
    "保持雷达固定，不要移动。",
    "将目标板放在雷达正前方。",
    "让目标板表面尽量正对雷达。",
    "让目标板中心高度与雷达扫描平面一致。",
    "用卷尺或激光测距仪确认雷达中心到目标板表面的距离。",
    `清空目标识别区域内的其他障碍物：${center} deg ± ${halfWindow} deg。`,
    "摆放完成后等待目标板稳定。",
  ];
}

function operatorResultRows(result) {
  if (!result) {
    return [];
  }

  const rows = [
    ["目标距离", Number.isFinite(result.true_distance_m) ? `${formatNumber(result.true_distance_m, 3)} m` : "--"],
    ["识别结果", `<span class="mini-status ${rangeStatusClass(result.raw_status)}">${rangeStatusLabel(result.raw_status)}</span>`],
    ...operatorFrameRows(result),
    ["平均距离", Number.isFinite(result.mean_distance_m) ? `${formatNumber(result.mean_distance_m, 4)} m` : "--"],
    ["平均误差绝对值", Number.isFinite(result.mean_error_m) ? `${formatNumber(Math.abs(result.mean_error_m), 4)} m` : "--"],
    ["P95绝对误差", Number.isFinite(result.p95_abs_error_m) ? `${formatNumber(result.p95_abs_error_m, 4)} m` : "--"],
    ["说明", result.notes || "--"],
  ];
  return rows;
}

function renderOperatorResult(result) {
  const rows = operatorResultRows(result);
  if (!rows.length) {
    return "";
  }

  return `
    <div class="prompt-result-title">上一组结果</div>
    <div class="operator-result-table">
      <table>
        <tbody>
          ${rows.map(([name, value]) => `
            <tr>
              <th>${escapeHtml(name)}</th>
              <td>${String(value).startsWith("<span") ? value : escapeHtml(value)}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    </div>
  `;
}

function renderRangePrompt(logState, running) {
  const panel = $("rangePromptPanel");
  if (!running || !logState) {
    panel.innerHTML = "";
    return;
  }

  const stage = rangeStageLabel(logState.stage);
  const groupText = logState.current_group && logState.total_groups
    ? `第 ${logState.current_group}/${logState.total_groups} 组`
    : "当前组";
  const distanceText = Number.isFinite(logState.target_distance_m)
    ? `${formatNumber(logState.target_distance_m, 3)} m`
    : "等待目标距离";
  const steps = Array.isArray(logState.setup_steps) && logState.setup_steps.length
    ? logState.setup_steps
    : defaultRangeSetupSteps(logState);
  const stageNote = logState.operator_message || "页面会提示当前需要完成的操作。";
  const isCollecting = logState.stage === "collecting";
  const isFinished = logState.stage === "finished";

  panel.innerHTML = `
    <div class="operator-card">
      <div class="prompt-head">
        <span>${escapeHtml(stage)}</span>
        <strong>${escapeHtml(groupText)} · ${escapeHtml(distanceText)}</strong>
      </div>
      <div class="operator-body">
        <p class="stage-note">${escapeHtml(stageNote)}</p>
        ${isCollecting ? `
          <div class="collecting-box">
            <strong>采集中</strong>
            <span>请保持目标板和雷达不动，页面会自动刷新采集结果。</span>
          </div>
        ` : ""}
        ${isFinished ? `
          <div class="collecting-box done">
            <strong>流程完成</strong>
            <span>请在右侧报告区域查看本次测距结果。</span>
          </div>
        ` : ""}
        ${!isCollecting && !isFinished ? `
          <ol class="operator-steps">
            ${steps.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}
          </ol>
          <div class="operator-action">完成摆放并等待稳定后，点击上方“开始采集本组”。</div>
        ` : ""}
      </div>
    </div>
    ${renderOperatorResult(logState.last_result)}
  `;
}

function passTextClass(value) {
  return String(value || "").trim().toUpperCase() === "PASS" ? "pass" : "fail";
}

function passTextLabel(value) {
  return String(value || "").trim().toUpperCase() === "PASS" ? "通过" : "未通过";
}

function renderOperatorRows(title, rows) {
  if (!rows.length) {
    return "";
  }

  return `
    <div class="prompt-result-title">${escapeHtml(title)}</div>
    <div class="operator-result-table">
      <table>
        <tbody>
          ${rows.map(([name, value]) => `
            <tr>
              <th>${escapeHtml(name)}</th>
              <td>${String(value).startsWith("<span") ? value : escapeHtml(value)}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    </div>
  `;
}

function operatorFrameRows(result) {
  return [
    ["计划采集帧数", frameCountText(result.requested_frames)],
    ["实际接收帧数", frameCountText(result.received_frames)],
    ["采集完成率", completionRateText(result)],
    ["有效目标帧", validTargetFramesText(result)],
  ];
}

function nearOperatorResultRows(result) {
  if (!result) {
    return [];
  }

  return [
    ["目标距离", Number.isFinite(result.true_distance_m) ? `${formatNumber(result.true_distance_m, 3)} m` : "--"],
    ["平均距离", Number.isFinite(result.mean_distance_m) ? `${formatNumber(result.mean_distance_m, 4)} m` : "--"],
    ["平均误差", Number.isFinite(result.mean_error_m) ? `${formatNumber(result.mean_error_m, 4)} m` : "--"],
    ["绝对误差", Number.isFinite(result.mean_error_m) ? `${formatNumber(Math.abs(result.mean_error_m), 4)} m` : "--"],
    ["采集数量", validTargetFramesText(result)],
    ["说明", result.notes || "--"],
  ];
}

function angleOperatorResultRows(result) {
  if (!result) {
    return [];
  }

  return [
    ["目标角度", Number.isFinite(result.true_angle_deg) ? `${formatNumber(result.true_angle_deg, 1)} deg` : "--"],
    ["识别结果", `<span class="mini-status ${rangeStatusClass(result.raw_status)}">${rangeStatusLabel(result.raw_status)}</span>`],
    ...operatorFrameRows(result),
    ["平均测量角度", Number.isFinite(result.mean_measured_angle_deg) ? `${formatNumber(result.mean_measured_angle_deg, 3)} deg` : "--"],
    ["平均角度误差绝对值", Number.isFinite(result.mean_angle_error_deg) ? `${formatNumber(Math.abs(result.mean_angle_error_deg), 3)} deg` : "--"],
    ["P95角度绝对误差", Number.isFinite(result.p95_abs_angle_error_deg) ? `${formatNumber(result.p95_abs_angle_error_deg, 3)} deg` : "--"],
    ["说明", result.notes || "--"],
  ];
}

function lightOperatorResultRows(result) {
  if (!result) {
    return [];
  }

  const abnormalPct = Number.isFinite(result.abnormal_frame_rate_pct)
    ? `${formatNumber(result.abnormal_frame_rate_pct, 1)}%`
    : "--";
  return [
    ["光照名称", result.light_label || "--"],
    ["照度读数", Number.isFinite(result.lux) ? `${formatNumber(result.lux, 1)} lux` : "--"],
    ["识别结果", `<span class="mini-status ${rangeStatusClass(result.raw_status)}">${rangeStatusLabel(result.raw_status)}</span>`],
    ...operatorFrameRows(result),
    ["平均距离", Number.isFinite(result.mean_distance_m) ? `${formatNumber(result.mean_distance_m, 4)} m` : "--"],
    ["平均误差绝对值", Number.isFinite(result.mean_error_m) ? `${formatNumber(Math.abs(result.mean_error_m), 4)} m` : "--"],
    ["RMSE（均方根误差）", Number.isFinite(result.rmse_m) ? `${formatNumber(result.rmse_m, 4)} m` : "--"],
    ["异常帧比例", abnormalPct],
    ["说明", result.notes || "--"],
  ];
}

function materialOperatorResultRows(result) {
  if (!result) {
    return [];
  }

  const noTargetPct = Number.isFinite(result.no_target_frame_rate_pct)
    ? `${formatNumber(result.no_target_frame_rate_pct, 1)}%`
    : "--";
  const abnormalPct = Number.isFinite(result.abnormal_frame_rate_pct)
    ? `${formatNumber(result.abnormal_frame_rate_pct, 1)}%`
    : "--";
  return [
    ["材料名称", result.material_label || "--"],
    ["实验记录", materialExperimentRecord(result)],
    ["识别结果", `<span class="mini-status ${rangeStatusClass(result.raw_status)}">${rangeStatusLabel(result.raw_status)}</span>`],
    ...operatorFrameRows(result),
    ["未测到目标比例", noTargetPct],
    ["平均距离", Number.isFinite(result.mean_distance_m) ? `${formatNumber(result.mean_distance_m, 4)} m` : "--"],
    ["平均误差绝对值", Number.isFinite(result.mean_error_m) ? `${formatNumber(Math.abs(result.mean_error_m), 4)} m` : "--"],
    ["P95绝对误差", Number.isFinite(result.p95_abs_error_m) ? `${formatNumber(result.p95_abs_error_m, 4)} m` : "--"],
    ["异常数据比例", abnormalPct],
    ["说明", result.notes || "--"],
  ];
}

function incidenceOperatorResultRows(result) {
  if (!result) {
    return [];
  }

  const noTargetPct = Number.isFinite(result.no_target_frame_rate_pct)
    ? `${formatNumber(result.no_target_frame_rate_pct, 1)}%`
    : "--";
  const abnormalPct = Number.isFinite(result.abnormal_frame_rate_pct)
    ? `${formatNumber(result.abnormal_frame_rate_pct, 1)}%`
    : "--";
  return [
    ["测试入射角", Number.isFinite(result.actual_incidence_angle_deg) ? `${formatNumber(result.actual_incidence_angle_deg, 1)} deg` : Number.isFinite(result.planned_incidence_angle_deg) ? `${formatNumber(result.planned_incidence_angle_deg, 1)} deg` : "--"],
    ["实验记录", incidenceExperimentRecord(result)],
    ["识别结果", `<span class="mini-status ${rangeStatusClass(result.raw_status)}">${rangeStatusLabel(result.raw_status)}</span>`],
    ...operatorFrameRows(result),
    ["未测到目标比例", noTargetPct],
    ["平均距离", Number.isFinite(result.mean_distance_m) ? `${formatNumber(result.mean_distance_m, 4)} m` : "--"],
    ["平均误差绝对值", Number.isFinite(result.mean_error_m) ? `${formatNumber(Math.abs(result.mean_error_m), 4)} m` : "--"],
    ["P95绝对误差", Number.isFinite(result.p95_abs_error_m) ? `${formatNumber(result.p95_abs_error_m, 4)} m` : "--"],
    ["异常数据比例", abnormalPct],
    ["说明", result.notes || "--"],
  ];
}

function defaultNearSetupSteps(logState) {
  const center = Number.isFinite(logState && logState.center_angle_deg)
    ? formatNumber(logState.center_angle_deg, 1)
    : "0";
  const halfWindow = Number.isFinite(logState && logState.half_angle_window_deg)
    ? formatNumber(logState.half_angle_window_deg, 1)
    : "3";
  return [
    "保持雷达固定，不要移动。",
    "将目标板放在雷达正前方。",
    "用卷尺或激光测距仪确认雷达中心到目标板表面的距离。",
    "近距离摆放时不要让目标板碰到雷达外壳或安装结构。",
    `清空目标识别区域内的其他障碍物：${center} deg ± ${halfWindow} deg。`,
    "摆放完成后等待目标板稳定。",
  ];
}

function defaultAngleSetupSteps(logState) {
  const hasAngle = Number.isFinite(logState && logState.target_angle_deg);
  const angle = hasAngle
    ? formatNumber(logState.target_angle_deg, 1)
    : "当前角度";
  const distance = Number.isFinite(logState && logState.target_distance_m)
    ? `${formatNumber(logState.target_distance_m, 3)} m`
    : "设定距离";
  const halfWindow = Number.isFinite(logState && logState.half_angle_window_deg)
    ? formatNumber(logState.half_angle_window_deg, 1)
    : "5";
  const windowText = hasAngle
    ? `${angle} deg ± ${halfWindow} deg`
    : `当前角度 ± ${halfWindow} deg`;
  return [
    "保持雷达固定，不要移动。",
    `将目标板中心放到 ${angle} 方向。`,
    `让目标板到雷达中心的距离保持为 ${distance}。`,
    "让目标板中心高度与雷达扫描平面一致。",
    "目标板表面尽量朝向雷达，减少边缘误差。",
    `清空目标识别区域内的其他障碍物：${windowText}。`,
    "摆放完成后等待目标板稳定。",
  ];
}

function defaultLightSetupSteps(logState) {
  const distance = Number.isFinite(logState && logState.target_distance_m)
    ? `${formatNumber(logState.target_distance_m, 3)} m`
    : "设定距离";
  const center = Number.isFinite(logState && logState.center_angle_deg)
    ? formatNumber(logState.center_angle_deg, 1)
    : "0";
  const halfWindow = Number.isFinite(logState && logState.half_angle_window_deg)
    ? formatNumber(logState.half_angle_window_deg, 1)
    : "3";
  const lightLabel = logState && logState.light_label ? logState.light_label : "当前光照";
  const luxText = Number.isFinite(logState && logState.lux)
    ? `${formatNumber(logState.lux, 1)} lux`
    : "照度计读数";
  return [
    "保持雷达固定，不要移动。",
    "保持目标板位置不变，只调整光照条件。",
    `目标板距离雷达中心保持为 ${distance}。`,
    `调节到本组光照：${lightLabel}，${luxText}。`,
    "把照度计探头放在目标板附近，待读数稳定后再记录。",
    `清空目标识别区域内的其他障碍物：${center} deg ± ${halfWindow} deg。`,
    "光照和目标均稳定后，再开始采集。",
  ];
}

function defaultMaterialSetupSteps(logState) {
  const materialLabel = logState && logState.material_label ? logState.material_label : "当前材料";
  const distance = Number.isFinite(logState && logState.target_distance_m)
    ? `${formatNumber(logState.target_distance_m, 3)} m`
    : "设定距离";
  const incidence = Number.isFinite(logState && logState.actual_incidence_angle_deg)
    ? `${formatNumber(logState.actual_incidence_angle_deg, 1)} deg`
    : "设定入射角";
  const center = Number.isFinite(logState && logState.center_angle_deg)
    ? formatNumber(logState.center_angle_deg, 1)
    : "0";
  const halfWindow = Number.isFinite(logState && logState.half_angle_window_deg)
    ? formatNumber(logState.half_angle_window_deg, 1)
    : "3";
  return [
    "保持雷达、目标板位置和目标方向不变。",
    `更换为 ${materialLabel}。`,
    `目标表面到雷达中心的距离保持为 ${distance}。`,
    `目标板表面倾斜程度保持为 ${incidence}；0 度表示正对雷达，角度越大表示越斜。`,
    "透明或强反光材料应确认后方背景稳定，不要临时移动背景物。",
    `清空目标识别区域内的其他障碍物：${center} deg ± ${halfWindow} deg。`,
    "材料、目标和背景都稳定后，再开始采集。",
  ];
}

function defaultIncidenceSetupSteps(logState) {
  const materialLabel = logState && logState.material_label ? logState.material_label : "当前材料";
  const targetAngle = Number.isFinite(logState && logState.planned_incidence_angle_deg)
    ? `${formatNumber(logState.planned_incidence_angle_deg, 1)} deg`
    : "目标角度";
  const distance = Number.isFinite(logState && logState.target_distance_m)
    ? `${formatNumber(logState.target_distance_m, 3)} m`
    : "设定距离";
  const center = Number.isFinite(logState && logState.center_angle_deg)
    ? formatNumber(logState.center_angle_deg, 1)
    : "0";
  const halfWindow = Number.isFinite(logState && logState.half_angle_window_deg)
    ? formatNumber(logState.half_angle_window_deg, 1)
    : "3";
  return [
    `保持同一目标材料：${materialLabel}。`,
    `请将目标板调整到 ${targetAngle}。`,
    "0 度表示目标板正对雷达；角度越大，目标板越斜。",
    "以目标板中心为参考旋转目标板，尽量不要改变目标中心位置。",
    `目标板中心方向保持在 ${center} deg，目标距离保持为 ${distance}。`,
    "目标板中心高度应与雷达扫描平面一致。",
    `清空目标识别区域内的其他障碍物：${center} deg ± ${halfWindow} deg。`,
    "角度、距离和目标板都稳定后，再开始采集。",
  ];
}

function renderGuidedPrompt(panelId, logState, running, options) {
  const panel = $(panelId);
  if (!running || !logState) {
    panel.innerHTML = "";
    return;
  }

  const stage = rangeStageLabel(logState.stage);
  const groupText = logState.current_group && logState.total_groups
    ? `第 ${logState.current_group}/${logState.total_groups} 组`
    : "当前组";
  const targetText = options.targetText(logState);
  const steps = Array.isArray(logState.setup_steps) && logState.setup_steps.length
    ? logState.setup_steps
    : options.defaultSteps(logState);
  const stageNote = logState.operator_message || "页面会提示当前需要完成的操作。";
  const isCollecting = logState.stage === "collecting";
  const isFinished = logState.stage === "finished";

  panel.innerHTML = `
    <div class="operator-card">
      <div class="prompt-head">
        <span>${escapeHtml(stage)}</span>
        <strong>${escapeHtml(groupText)} · ${escapeHtml(targetText)}</strong>
      </div>
      <div class="operator-body">
        <p class="stage-note">${escapeHtml(stageNote)}</p>
        ${isCollecting ? `
          <div class="collecting-box">
            <strong>采集中</strong>
            <span>${escapeHtml(options.collectingText)}</span>
          </div>
        ` : ""}
        ${isFinished ? `
          <div class="collecting-box done">
            <strong>流程完成</strong>
            <span>${escapeHtml(options.finishedText)}</span>
          </div>
        ` : ""}
        ${!isCollecting && !isFinished ? `
          <ol class="operator-steps">
            ${steps.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}
          </ol>
          <div class="operator-action">完成摆放并等待稳定后，点击上方“开始采集本组”。</div>
        ` : ""}
      </div>
    </div>
    ${options.resultRenderer(logState.last_result)}
  `;
}

function renderNearPrompt(logState, running) {
  renderGuidedPrompt("nearPromptPanel", logState, running, {
    targetText: (stateValue) => Number.isFinite(stateValue.target_distance_m)
      ? `${formatNumber(stateValue.target_distance_m, 3)} m`
      : "等待目标距离",
    defaultSteps: defaultNearSetupSteps,
    collectingText: "请保持近距离目标板和雷达不动，页面会自动刷新采集结果。",
    finishedText: "请在右侧报告区域查看本次盲区结果。",
    resultRenderer: (result) => renderOperatorRows("上一组结果", nearOperatorResultRows(result)),
  });
}

function renderAnglePrompt(logState, running) {
  renderGuidedPrompt("anglePromptPanel", logState, running, {
    targetText: (stateValue) => {
      const angleText = Number.isFinite(stateValue.target_angle_deg)
        ? `${formatNumber(stateValue.target_angle_deg, 1)} deg`
        : "等待目标角度";
      const distanceText = Number.isFinite(stateValue.target_distance_m)
        ? `${formatNumber(stateValue.target_distance_m, 3)} m`
        : "设定距离";
      return `${angleText} · ${distanceText}`;
    },
    defaultSteps: defaultAngleSetupSteps,
    collectingText: "请保持目标板角度、距离和雷达不动，页面会自动刷新采集结果。",
    finishedText: "请在右侧报告区域查看本次角度结果。",
    resultRenderer: (result) => renderOperatorRows("上一组结果", angleOperatorResultRows(result)),
  });
}

function renderLightPrompt(logState, running) {
  renderGuidedPrompt("lightPromptPanel", logState, running, {
    targetText: (stateValue) => {
      const labelText = stateValue.light_label || "等待光照名称";
      const luxText = Number.isFinite(stateValue.lux)
        ? `${formatNumber(stateValue.lux, 1)} lux`
        : "等待照度读数";
      return `${labelText} · ${luxText}`;
    },
    defaultSteps: defaultLightSetupSteps,
    collectingText: "请保持光照、目标板和雷达不动，页面会自动刷新采集结果。",
    finishedText: "请在右侧报告区域查看本次光照鲁棒性结果。",
    resultRenderer: (result) => renderOperatorRows("上一组结果", lightOperatorResultRows(result)),
  });
}

function renderMaterialPrompt(logState, running) {
  renderGuidedPrompt("materialPromptPanel", logState, running, {
    targetText: (stateValue) => {
      const materialText = stateValue.material_label || "等待材料名称";
      const distanceText = Number.isFinite(stateValue.target_distance_m)
        ? `${formatNumber(stateValue.target_distance_m, 3)} m`
        : "设定距离";
      return `${materialText} · ${distanceText}`;
    },
    defaultSteps: defaultMaterialSetupSteps,
    collectingText: "请保持材料、目标距离、目标角度、背景和雷达不变，页面会自动刷新采集结果。",
    finishedText: "请在右侧报告区域查看本次材质响应结果。",
    resultRenderer: (result) => renderOperatorRows("上一组结果", materialOperatorResultRows(result)),
  });
}

function renderIncidencePrompt(logState, running) {
  renderGuidedPrompt("incidencePromptPanel", logState, running, {
    targetText: (stateValue) => {
      const plannedText = Number.isFinite(stateValue.planned_incidence_angle_deg)
        ? `${formatNumber(stateValue.planned_incidence_angle_deg, 1)} deg`
        : "目标角度";
      return plannedText;
    },
    defaultSteps: defaultIncidenceSetupSteps,
    collectingText: "请保持目标板倾斜角度、中心位置、目标距离和雷达不变，页面会自动刷新采集结果。",
    finishedText: "请在右侧报告区域查看本次入射角响应结果。",
    resultRenderer: (result) => renderOperatorRows("上一组结果", incidenceOperatorResultRows(result)),
  });
}

function firstDefined(...values) {
  return values.find((value) => value !== undefined && value !== null && value !== "");
}

function numberFromValue(value) {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value;
  }
  if (value === undefined || value === null) {
    return null;
  }

  const match = String(value).replace(/,/g, "").match(/-?\d+(?:\.\d+)?(?:e[+-]?\d+)?/i);
  if (!match) {
    return null;
  }

  const parsed = Number(match[0]);
  return Number.isFinite(parsed) ? parsed : null;
}

function metricRowValue(report, name) {
  const row = (report.table || []).find((item) => item.name === name);
  return row ? row.value : null;
}

function payloadMetric(report, key) {
  return report && report.payload && report.payload.metrics
    ? report.payload.metrics[key]
    : null;
}

function metricNumber(report, rowName, payloadKey) {
  return numberFromValue(firstDefined(
    payloadKey ? payloadMetric(report, payloadKey) : null,
    metricRowValue(report, rowName),
  ));
}

function finiteMinimum(report) {
  const payloadValue = payloadMetric(report, "finite_min");
  const payloadNumber = numberFromValue(payloadValue);
  if (payloadNumber !== null) {
    return payloadNumber;
  }

  const rangeText = metricRowValue(report, "有效点数量范围");
  const matches = String(rangeText || "").match(/-?\d+(?:\.\d+)?/g);
  if (!matches || !matches.length) {
    return null;
  }

  const values = matches.map(Number).filter(Number.isFinite);
  return values.length ? Math.min(...values) : null;
}

function formatNumber(value, digits = 3) {
  if (!Number.isFinite(value)) {
    return "--";
  }
  const fixed = value.toFixed(digits);
  return fixed.includes(".") ? fixed.replace(/\.?0+$/, "") : fixed;
}

function formatAbsFromValue(value, digits = 3) {
  const number = numberFromValue(value);
  return number === null ? "--" : formatNumber(Math.abs(number), digits);
}

function formatCount(value) {
  const number = numberFromValue(value);
  return number === null ? "--" : formatNumber(number, 0);
}

function formatRatePercent(value) {
  const number = numberFromValue(value);
  return number === null ? "--" : `${formatNumber(number * 100, 1)}%`;
}

function rowNumber(row, key) {
  return numberFromValue(row ? row[key] : null);
}

function frameStats(row) {
  const requested = rowNumber(row, "requested_frames");
  const received = rowNumber(row, "received_frames");
  const valid = rowNumber(row, "valid_frames");
  const completionRate = requested !== null && requested > 0 && received !== null
    ? received / requested
    : null;
  const validTargetRate = received !== null && received > 0 && valid !== null
    ? valid / received
    : numberFromValue(row ? row.valid_frame_rate : null);

  return {requested, received, valid, completionRate, validTargetRate};
}

function sumRowsNumber(rows, key) {
  return (rows || []).reduce((total, row) => {
    const value = rowNumber(row, key);
    return total + (value || 0);
  }, 0);
}

function summaryFrameTotals(summary, rows) {
  return {
    requested: summary.requested_frames ?? sumRowsNumber(rows, "requested_frames"),
    received: summary.received_frames ?? sumRowsNumber(rows, "received_frames"),
  };
}

function frameCountText(value) {
  const number = numberFromValue(value);
  return number === null ? "--" : `${formatNumber(number, 0)} 帧`;
}

function completionRateText(row) {
  const stats = frameStats(row);
  if (stats.completionRate === null) {
    return "--";
  }
  return `${formatNumber(stats.completionRate * 100, 1)}%`;
}

function validTargetFramesText(row) {
  const stats = frameStats(row);
  const validText = stats.valid === null ? "--" : formatNumber(stats.valid, 0);
  const rateText = stats.validTargetRate === null ? "--" : `${formatNumber(stats.validTargetRate * 100, 1)}%`;
  return `${validText} 帧 / ${rateText}`;
}

function geometrySourceLabel(value) {
  const labels = {
    configured_values: "页面设定值",
    user_recorded_actual_values: "现场记录值",
    partially_user_recorded_actual_values: "部分现场记录",
  };
  return labels[value] || "页面设定值";
}

function metricPart(label, value, unit, digits = 3) {
  const number = numberFromValue(value);
  if (number === null) {
    return null;
  }
  return `${label}${formatNumber(number, digits)}${unit}`;
}

function targetDistanceRecordText(row) {
  const configured = numberFromValue(row.configured_target_distance_m);
  const actual = numberFromValue(firstDefined(row.actual_target_distance_m, row.target_distance_m, row.true_distance_m));
  if (actual === null && configured === null) {
    return "距离未记录";
  }
  if (configured !== null && actual !== null && Math.abs(configured - actual) > 0.0005) {
    return `目标距离 ${formatNumber(actual, 3)} m（设定 ${formatNumber(configured, 3)} m）`;
  }
  return `目标距离 ${formatNumber(actual ?? configured, 3)} m`;
}

function materialExperimentRecord(row) {
  const parts = [
    targetDistanceRecordText(row),
    metricPart("入射角 ", firstDefined(row.actual_incidence_angle_deg, row.planned_incidence_angle_deg), " deg", 1),
    metricPart("背景 ", row.background_distance_m, " m", 3),
    metricPart("宽 ", row.target_width_m, " m", 3),
    metricPart("高 ", row.target_height_m, " m", 3),
    geometrySourceLabel(row.actual_geometry_source),
  ].filter(Boolean);
  return parts.join("；");
}

function incidenceExperimentRecord(row) {
  const planned = numberFromValue(row.planned_incidence_angle_deg);
  const actual = numberFromValue(row.actual_incidence_angle_deg);
  const angleText = planned !== null && actual !== null && Math.abs(planned - actual) > 0.0005
    ? `入射角 ${formatNumber(actual, 1)} deg（设定 ${formatNumber(planned, 1)} deg）`
    : `入射角 ${formatNumber(actual ?? planned, 1)} deg`;
  const parts = [
    angleText,
    targetDistanceRecordText(row),
    metricPart("背景 ", row.background_distance_m, " m", 3),
    geometrySourceLabel(row.actual_geometry_source),
  ].filter(Boolean);
  return parts.join("；");
}

function completionCheck(row) {
  const stats = frameStats(row);
  if (stats.requested === null || stats.requested <= 0 || stats.received === null) {
    return null;
  }
  return stats.received >= stats.requested;
}

function frameCompletionSummary(row) {
  const stats = frameStats(row);
  const requested = stats.requested === null ? "--" : formatNumber(stats.requested, 0);
  const received = stats.received === null ? "--" : formatNumber(stats.received, 0);
  const completion = stats.completionRate === null ? "--" : `${formatNumber(stats.completionRate * 100, 1)}%`;
  return `采集完成率 ${completion}（接收 ${received}/${requested} 帧）`;
}

function validTargetRateText(row) {
  const stats = frameStats(row);
  return stats.validTargetRate === null ? "--" : `${formatNumber(stats.validTargetRate * 100, 1)}%`;
}

function frameQualityStatus(row, validRateLimitPct) {
  const completionOk = completionCheck(row);
  const stats = frameStats(row);
  const validRatePct = stats.validTargetRate === null ? null : stats.validTargetRate * 100;
  const validRateOk = validRatePct !== null && validRatePct >= validRateLimitPct;
  return {
    completionOk,
    validRatePct,
    validRateOk,
    unknown: completionOk === null || validRateOk === null,
    failed: completionOk === false || validRateOk === false,
  };
}

function frameQualityExpectedText(validRateLimitPct) {
  return `采集完成率达到 100%，有效目标帧率（占接收帧）不低于 ${formatNumber(validRateLimitPct, 1)}%`;
}

function frameQualityActualText(row) {
  return `${frameCompletionSummary(row)}，有效目标帧率 ${validTargetRateText(row)}`;
}

function checkRow(name, expected, actual, passed) {
  let status = "UNKNOWN";
  if (passed === true) {
    status = "PASS";
  } else if (passed === false) {
    status = "FAIL";
  }
  return {name, expected, actual, status};
}

function buildFrontendVerdict(report) {
  const config = controls();
  const requestedFrames = metricNumber(report, "计划帧数", "requested_frames");
  const receivedFrames = metricNumber(report, "实际接收帧数", "received_frames");
  const reverseCount = metricNumber(report, "时间戳倒退次数", "timestamp_reverse_count");
  const estimatedRate = metricNumber(report, "估计发布频率", "estimated_rate_hz");
  const finiteMin = finiteMinimum(report);
  const expectedRate = config.expected_rate_hz;
  const tolerancePct = config.rate_tolerance_pct;
  const tolerance = tolerancePct / 100;
  const lowRate = expectedRate * (1 - tolerance);
  const highRate = expectedRate * (1 + tolerance);

  const rows = [
    checkRow(
      "接收帧数",
      requestedFrames === null ? "报告缺少计划帧数" : `>= ${requestedFrames}`,
      receivedFrames === null ? "--" : receivedFrames,
      requestedFrames !== null && receivedFrames !== null
        ? receivedFrames >= requestedFrames && receivedFrames > 0
        : null,
    ),
    checkRow(
      "有效测距点",
      "每帧至少存在有效距离点",
      finiteMin === null ? "--" : `最少 ${finiteMin}`,
      finiteMin !== null ? finiteMin > 0 : null,
    ),
    checkRow(
      "时间戳连续",
      "倒退次数 = 0",
      reverseCount === null ? "--" : reverseCount,
      reverseCount !== null ? reverseCount === 0 : null,
    ),
    checkRow(
      "帧率范围",
      Number.isFinite(expectedRate) && Number.isFinite(tolerancePct) && expectedRate > 0
        ? `${formatNumber(lowRate)} - ${formatNumber(highRate)} Hz`
        : "参数无效",
      estimatedRate === null ? "--" : `${formatNumber(estimatedRate)} Hz`,
      estimatedRate !== null && Number.isFinite(expectedRate) && Number.isFinite(tolerancePct) && expectedRate > 0
        ? estimatedRate >= lowRate && estimatedRate <= highRate
        : null,
    ),
  ];

  let status = "PASS";
  if (rows.some((row) => row.status === "FAIL")) {
    status = "FAIL";
  } else if (rows.some((row) => row.status === "UNKNOWN")) {
    status = "UNKNOWN";
  }

  return {
    status,
    rows,
    expectedRate,
    tolerancePct,
  };
}

function verdictCacheKey(reportRef) {
  const config = controls();
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const mtime = typeof reportRef === "string" ? "live" : reportRef.mtime;
  return `${runId}|${mtime}|${config.expected_rate_hz}|${config.rate_tolerance_pct}`;
}

async function frontendVerdictForRun(reportRef) {
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const key = verdictCacheKey(reportRef);
  if (state.reportVerdictCache.has(key)) {
    return state.reportVerdictCache.get(key);
  }

  const report = await apiGet(`/api/reports/${encodeURIComponent(runId)}`);
  const verdict = buildFrontendVerdict(report);
  if (verdict.status !== "UNKNOWN") {
    state.reportVerdictCache.set(key, verdict);
  }
  return verdict;
}

async function updateReportBadges(reports) {
  await Promise.all((reports || []).map(async (report) => {
    const verdict = await frontendVerdictForRun(report);
    const item = Array.from($("reportsList").querySelectorAll(".report-item"))
      .find((button) => button.dataset.runId === report.run_id);
    if (!item) {
      return;
    }

    const badge = item.querySelector("[data-role='status']");
    if (!badge) {
      return;
    }
    badge.textContent = judgementLabel(verdict.status);
    badge.className = `report-status ${judgementClass(verdict.status)}`;
  }));
}

function recomputeFrontendJudgement() {
  state.reportVerdictCache.clear();
  renderVerdictPanel(state.activeReport);

  const reports = Array.from($("reportsList").querySelectorAll(".report-item"))
    .map((button) => ({run_id: button.dataset.runId}))
    .filter((report) => report.run_id);
  updateReportBadges(reports).catch(() => {});
}

function renderVerdictPanel(report) {
  const panel = $("verdictPanel");
  if (!report) {
    panel.innerHTML = "";
    return;
  }

  const verdict = buildFrontendVerdict(report);
  const statusClass = judgementClass(verdict.status);

  panel.innerHTML = `
    <div class="verdict-head">
      <span class="verdict-badge ${statusClass}">${judgementLabel(verdict.status)}</span>
      <div>
        <strong>前端判定</strong>
        <span>期望帧率 ${formatNumber(verdict.expectedRate)} Hz，允许偏差 ${formatNumber(verdict.tolerancePct, 1)}%</span>
      </div>
    </div>
    <table class="verdict-table">
      <thead>
        <tr>
          <th>检查项</th>
          <th>期望</th>
          <th>实际</th>
          <th>结果</th>
        </tr>
      </thead>
      <tbody>
        ${verdict.rows.map((row) => `
          <tr>
            <td>${row.name}</td>
            <td>${row.expected}</td>
            <td>${row.actual}</td>
            <td><span class="mini-status ${judgementClass(row.status)}">${judgementLabel(row.status)}</span></td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function percentOfBasis(value, basis, digits = 2) {
  if (!Number.isFinite(value) || !Number.isFinite(basis) || basis <= 0) {
    return "--";
  }
  return `${formatNumber(value / basis * 100, digits)}%`;
}

function errorValueWithPercent(value, unit, basis, basisLabel, digits = 4) {
  if (!Number.isFinite(value)) {
    return "--";
  }
  const percent = percentOfBasis(Math.abs(value), basis);
  return percent === "--"
    ? `${formatNumber(Math.abs(value), digits)} ${unit}`
    : `${formatNumber(Math.abs(value), digits)} ${unit}（占${basisLabel} ${percent}）`;
}

function rangeVerdictCacheKey(reportRef) {
  const config = rangeControls();
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const mtime = typeof reportRef === "string" ? "live" : reportRef.mtime;
  return [
    runId,
    mtime,
    config.mean_error_limit_m,
    config.p95_error_limit_m,
    config.valid_rate_limit_pct,
  ].join("|");
}

function buildRangeVerdict(report) {
  const config = rangeControls();
  const rows = report.distance_rows || [];
  const validRateLimit = config.valid_rate_limit_pct;
  const meanErrorLimit = config.mean_error_limit_m;
  const p95Limit = config.p95_error_limit_m;

  const checks = rows.map((row) => {
    const distance = numberFromValue(row.true_distance_m);
    const frameQuality = frameQualityStatus(row, validRateLimit);
    const meanError = numberFromValue(row.mean_error_m);
    const p95Error = numberFromValue(row.p95_abs_error_m);
    const statusOk = isValidStatus(row.status);
    const meanOk = meanError !== null && Math.abs(meanError) <= meanErrorLimit;
    const p95Ok = p95Error !== null && p95Error <= p95Limit;

    let status = "PASS";
    if (!statusOk || frameQuality.failed || meanOk === false || p95Ok === false) {
      status = "FAIL";
    } else if ([frameQuality.completionOk, frameQuality.validRateOk, meanOk, p95Ok].some((value) => value === null)) {
      status = "UNKNOWN";
    }

    return {
      name: `距离 ${formatNumber(distance)} m`,
      expected: `${frameQualityExpectedText(validRateLimit)}，平均误差绝对值不超过 ${formatNumber(meanErrorLimit, 4)} m，P95绝对误差不超过 ${formatNumber(p95Limit, 4)} m`,
      actual: `${frameQualityActualText(row)}，平均误差绝对值 ${errorValueWithPercent(meanError, "m", distance, "目标距离")}，P95绝对误差 ${errorValueWithPercent(p95Error, "m", distance, "目标距离")}`,
      status,
    };
  });

  if (!checks.length) {
    checks.push(checkRow("测距结果", "至少完成 1 组距离", "暂无距离点数据", null));
  }

  let status = "PASS";
  if (checks.some((row) => row.status === "FAIL")) {
    status = "FAIL";
  } else if (checks.some((row) => row.status === "UNKNOWN")) {
    status = "UNKNOWN";
  }

  return {status, rows: checks, config};
}

async function frontendRangeVerdictForRun(reportRef) {
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const key = rangeVerdictCacheKey(reportRef);
  if (state.rangeVerdictCache.has(key)) {
    return state.rangeVerdictCache.get(key);
  }

  const report = await apiGet(`/api/range-reports/${encodeURIComponent(runId)}`);
  const verdict = buildRangeVerdict(report);
  if (verdict.status !== "UNKNOWN") {
    state.rangeVerdictCache.set(key, verdict);
  }
  return verdict;
}

async function updateRangeReportBadges(reports) {
  await Promise.all((reports || []).map(async (report) => {
    const verdict = await frontendRangeVerdictForRun(report);
    const item = Array.from($("rangeReportsList").querySelectorAll(".report-item"))
      .find((button) => button.dataset.runId === report.run_id);
    if (!item) {
      return;
    }

    const badge = item.querySelector("[data-role='status']");
    if (!badge) {
      return;
    }
    badge.textContent = judgementLabel(verdict.status);
    badge.className = `report-status ${judgementClass(verdict.status)}`;
  }));
}

function recomputeRangeJudgement() {
  state.rangeVerdictCache.clear();
  renderRangeVerdictPanel(state.activeRangeReport);

  const reports = Array.from($("rangeReportsList").querySelectorAll(".report-item"))
    .map((button) => ({run_id: button.dataset.runId}))
    .filter((report) => report.run_id);
  updateRangeReportBadges(reports).catch(() => {});
}

function renderRangeVerdictPanel(report) {
  const panel = $("rangeVerdictPanel");
  if (!report) {
    panel.innerHTML = "";
    return;
  }

  const verdict = buildRangeVerdict(report);
  const statusClass = judgementClass(verdict.status);

  panel.innerHTML = `
    <div class="verdict-head">
      <span class="verdict-badge ${statusClass}">${judgementLabel(verdict.status)}</span>
      <div>
        <strong>当前页面复核</strong>
        <span>复核条件：采集完成率达到 100%，有效目标帧率（占接收帧）不低于 ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%，平均误差绝对值不超过 ${formatNumber(verdict.config.mean_error_limit_m, 4)} m，P95绝对误差不超过 ${formatNumber(verdict.config.p95_error_limit_m, 4)} m</span>
      </div>
    </div>
    <table class="verdict-table">
      <thead>
        <tr>
          <th>距离点</th>
          <th>复核条件</th>
          <th>实际结果</th>
          <th>结论</th>
        </tr>
      </thead>
      <tbody>
        ${verdict.rows.map((row) => `
          <tr>
            <td>${row.name}</td>
            <td>${row.expected}</td>
            <td>${row.actual}</td>
            <td><span class="mini-status ${judgementClass(row.status)}">${judgementLabel(row.status)}</span></td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function buildNearMeasurementSummary(report) {
  const rows = report.distance_rows || [];
  const measuredRows = rows.filter((row) => numberFromValue(row.mean_error_m) !== null);
  const absErrors = measuredRows
    .map((row) => Math.abs(numberFromValue(row.mean_error_m)))
    .filter(Number.isFinite);
  const maxAbsError = absErrors.length ? Math.max(...absErrors) : null;
  const averageAbsError = absErrors.length
    ? absErrors.reduce((total, value) => total + value, 0) / absErrors.length
    : null;
  const relativeErrors = measuredRows
    .map((row) => {
      const distance = numberFromValue(row.true_distance_m);
      const error = numberFromValue(row.mean_error_m);
      return distance !== null && distance > 0 && error !== null
        ? Math.abs(error) / distance * 100
        : null;
    })
    .filter((value) => value !== null && Number.isFinite(value));
  const averageRelativeErrorPct = relativeErrors.length
    ? relativeErrors.reduce((total, value) => total + value, 0) / relativeErrors.length
    : null;
  const maxRelativeErrorPct = relativeErrors.length ? Math.max(...relativeErrors) : null;

  return {
    distanceCount: rows.length,
    measuredCount: measuredRows.length,
    maxAbsError,
    averageAbsError,
    averageRelativeErrorPct,
    maxRelativeErrorPct,
  };
}

function recomputeNearJudgement() {
  renderNearVerdictPanel(state.activeNearReport);
}

function renderNearVerdictPanel(report) {
  const panel = $("nearVerdictPanel");
  if (!report) {
    panel.innerHTML = "";
    return;
  }

  const summary = buildNearMeasurementSummary(report);

  panel.innerHTML = `
    <div class="verdict-head">
      <div>
        <strong>误差概览</strong>
        <span>已记录 ${formatNumber(summary.measuredCount, 0)}/${formatNumber(summary.distanceCount, 0)} 组距离；平均绝对误差 ${summary.averageAbsError === null ? "--" : `${formatNumber(summary.averageAbsError, 4)} m`}（${summary.averageRelativeErrorPct === null ? "--" : `${formatNumber(summary.averageRelativeErrorPct, 2)}%`}）；最大绝对误差 ${summary.maxAbsError === null ? "--" : `${formatNumber(summary.maxAbsError, 4)} m`}（${summary.maxRelativeErrorPct === null ? "--" : `${formatNumber(summary.maxRelativeErrorPct, 2)}%`}）</span>
      </div>
    </div>
  `;
}

function angleVerdictCacheKey(reportRef) {
  const config = angleControls();
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const mtime = typeof reportRef === "string" ? "live" : reportRef.mtime;
  return [
    runId,
    mtime,
    config.mean_angle_error_limit_deg,
    config.p95_angle_error_limit_deg,
    config.valid_rate_limit_pct,
  ].join("|");
}

function buildAngleVerdict(report) {
  const config = angleControls();
  const rows = report.angle_rows || [];
  const validRateLimit = config.valid_rate_limit_pct;
  const meanLimit = config.mean_angle_error_limit_deg;
  const p95Limit = config.p95_angle_error_limit_deg;

  const checks = rows.map((row) => {
    const angle = numberFromValue(row.true_angle_deg);
    const frameQuality = frameQualityStatus(row, validRateLimit);
    const meanError = numberFromValue(row.mean_angle_error_deg);
    const p95Error = numberFromValue(row.p95_abs_angle_error_deg);
    const statusOk = isValidStatus(row.status);
    const meanOk = meanError !== null && Math.abs(meanError) <= meanLimit;
    const p95Ok = p95Error !== null && p95Error <= p95Limit;

    let status = "PASS";
    if (!statusOk || frameQuality.failed || meanOk === false || p95Ok === false) {
      status = "FAIL";
    } else if ([frameQuality.completionOk, frameQuality.validRateOk, meanOk, p95Ok].some((value) => value === null)) {
      status = "UNKNOWN";
    }

    return {
      name: `角度 ${formatNumber(angle, 1)} deg`,
      expected: `${frameQualityExpectedText(validRateLimit)}，平均角度误差绝对值不超过 ${formatNumber(meanLimit, 3)} deg，P95角度绝对误差不超过 ${formatNumber(p95Limit, 3)} deg`,
      actual: `${frameQualityActualText(row)}，平均角度误差绝对值 ${errorValueWithPercent(meanError, "deg", 180, "180°量程", 3)}，P95角度绝对误差 ${errorValueWithPercent(p95Error, "deg", 180, "180°量程", 3)}`,
      status,
    };
  });

  if (!checks.length) {
    checks.push(checkRow("角度结果", "至少完成 1 组角度", "暂无角度点数据", null));
  }

  let status = "PASS";
  if (checks.some((row) => row.status === "FAIL")) {
    status = "FAIL";
  } else if (checks.some((row) => row.status === "UNKNOWN")) {
    status = "UNKNOWN";
  }

  return {status, rows: checks, config};
}

async function frontendAngleVerdictForRun(reportRef) {
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const key = angleVerdictCacheKey(reportRef);
  if (state.angleVerdictCache.has(key)) {
    return state.angleVerdictCache.get(key);
  }

  const report = await apiGet(`/api/angle-accuracy-reports/${encodeURIComponent(runId)}`);
  const verdict = buildAngleVerdict(report);
  if (verdict.status !== "UNKNOWN") {
    state.angleVerdictCache.set(key, verdict);
  }
  return verdict;
}

async function updateAngleReportBadges(reports) {
  await Promise.all((reports || []).map(async (report) => {
    const verdict = await frontendAngleVerdictForRun(report);
    const item = Array.from($("angleReportsList").querySelectorAll(".report-item"))
      .find((button) => button.dataset.runId === report.run_id);
    if (!item) {
      return;
    }

    const badge = item.querySelector("[data-role='status']");
    if (!badge) {
      return;
    }
    badge.textContent = judgementLabel(verdict.status);
    badge.className = `report-status ${judgementClass(verdict.status)}`;
  }));
}

function recomputeAngleJudgement() {
  state.angleVerdictCache.clear();
  renderAngleVerdictPanel(state.activeAngleReport);

  const reports = Array.from($("angleReportsList").querySelectorAll(".report-item"))
    .map((button) => ({run_id: button.dataset.runId}))
    .filter((report) => report.run_id);
  updateAngleReportBadges(reports).catch(() => {});
}

function renderAngleVerdictPanel(report) {
  const panel = $("angleVerdictPanel");
  if (!report) {
    panel.innerHTML = "";
    return;
  }

  const verdict = buildAngleVerdict(report);
  const statusClass = judgementClass(verdict.status);

  panel.innerHTML = `
    <div class="verdict-head">
      <span class="verdict-badge ${statusClass}">${judgementLabel(verdict.status)}</span>
      <div>
        <strong>当前页面复核</strong>
        <span>复核条件：采集完成率达到 100%，有效目标帧率（占接收帧）不低于 ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%，平均角度误差绝对值不超过 ${formatNumber(verdict.config.mean_angle_error_limit_deg, 3)} deg，P95角度绝对误差不超过 ${formatNumber(verdict.config.p95_angle_error_limit_deg, 3)} deg</span>
      </div>
    </div>
    <table class="verdict-table">
      <thead>
        <tr>
          <th>角度点</th>
          <th>复核条件</th>
          <th>实际结果</th>
          <th>结论</th>
        </tr>
      </thead>
      <tbody>
        ${verdict.rows.map((row) => `
          <tr>
            <td>${row.name}</td>
            <td>${row.expected}</td>
            <td>${row.actual}</td>
            <td><span class="mini-status ${judgementClass(row.status)}">${judgementLabel(row.status)}</span></td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function lightVerdictCacheKey(reportRef) {
  const config = lightControls();
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const mtime = typeof reportRef === "string" ? "live" : reportRef.mtime;
  return [
    runId,
    mtime,
    config.valid_rate_limit_pct,
    config.mean_error_limit_m,
    config.p95_error_limit_m,
    config.abnormal_rate_limit_pct,
  ].join("|");
}

function buildLightVerdict(report) {
  const config = lightControls();
  const rows = report.light_rows || [];
  const validRateLimit = config.valid_rate_limit_pct;
  const meanErrorLimit = config.mean_error_limit_m;
  const p95Limit = config.p95_error_limit_m;
  const abnormalRateLimit = config.abnormal_rate_limit_pct;

  const checks = rows.map((row) => {
    const label = String(row.light_label || `第 ${row.test_index || ""} 组`).trim();
    const lux = numberFromValue(row.lux);
    const frameQuality = frameQualityStatus(row, validRateLimit);
    const meanError = numberFromValue(row.mean_error_m);
    const p95Error = numberFromValue(row.p95_abs_error_m);
    const abnormalRate = numberFromValue(row.abnormal_frame_rate);
    const abnormalRatePct = abnormalRate === null ? null : abnormalRate * 100;
    const targetDistance = numberFromValue(firstDefined(
      row.actual_target_distance_m,
      row.configured_target_distance_m,
      row.target_distance_m,
      config.target_distance_m,
    ));
    const statusOk = isValidStatus(row.status);
    const meanOk = meanError !== null && Math.abs(meanError) <= meanErrorLimit;
    const p95Ok = p95Error !== null && p95Error <= p95Limit;
    const abnormalOk = abnormalRatePct !== null && abnormalRatePct <= abnormalRateLimit;

    let status = "PASS";
    if (!statusOk || frameQuality.failed || meanOk === false || p95Ok === false || abnormalOk === false) {
      status = "FAIL";
    } else if ([frameQuality.completionOk, frameQuality.validRateOk, meanOk, p95Ok, abnormalOk].some((value) => value === null)) {
      status = "UNKNOWN";
    }

    const luxText = lux === null ? "" : `（${formatNumber(lux, 1)} lux）`;
    return {
      name: `${label || "光照条件"}${luxText}`,
      expected: `${frameQualityExpectedText(validRateLimit)}，平均误差绝对值不超过 ${formatNumber(meanErrorLimit, 4)} m，P95绝对误差不超过 ${formatNumber(p95Limit, 4)} m，异常帧比例不超过 ${formatNumber(abnormalRateLimit, 1)}%`,
      actual: `${frameQualityActualText(row)}，平均误差绝对值 ${errorValueWithPercent(meanError, "m", targetDistance, "目标距离")}，P95绝对误差 ${errorValueWithPercent(p95Error, "m", targetDistance, "目标距离")}，异常帧比例 ${abnormalRatePct === null ? "--" : `${formatNumber(abnormalRatePct, 1)}%`}`,
      status,
    };
  });

  if (!checks.length) {
    checks.push(checkRow("光照结果", "至少完成 1 组光照", "暂无光照数据", null));
  }

  let status = "PASS";
  if (checks.some((row) => row.status === "FAIL")) {
    status = "FAIL";
  } else if (checks.some((row) => row.status === "UNKNOWN")) {
    status = "UNKNOWN";
  }

  return {status, rows: checks, config};
}

async function frontendLightVerdictForRun(reportRef) {
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const key = lightVerdictCacheKey(reportRef);
  if (state.lightVerdictCache.has(key)) {
    return state.lightVerdictCache.get(key);
  }

  const report = await apiGet(`/api/light-robustness-reports/${encodeURIComponent(runId)}`);
  const verdict = buildLightVerdict(report);
  if (verdict.status !== "UNKNOWN") {
    state.lightVerdictCache.set(key, verdict);
  }
  return verdict;
}

async function updateLightReportBadges(reports) {
  await Promise.all((reports || []).map(async (report) => {
    const verdict = await frontendLightVerdictForRun(report);
    const item = Array.from($("lightReportsList").querySelectorAll(".report-item"))
      .find((button) => button.dataset.runId === report.run_id);
    if (!item) {
      return;
    }

    const badge = item.querySelector("[data-role='status']");
    if (!badge) {
      return;
    }
    badge.textContent = judgementLabel(verdict.status);
    badge.className = `report-status ${judgementClass(verdict.status)}`;
  }));
}

function recomputeLightJudgement() {
  state.lightVerdictCache.clear();
  renderLightVerdictPanel(state.activeLightReport);
}

function renderLightVerdictPanel(report) {
  const panel = $("lightVerdictPanel");
  if (!report) {
    panel.innerHTML = "";
    return;
  }

  const verdict = buildLightVerdict(report);
  const statusClass = judgementClass(verdict.status);

  panel.innerHTML = `
    <div class="verdict-head">
      <span class="verdict-badge ${statusClass}">${referenceJudgementLabel(verdict.status)}</span>
      <div>
        <strong>光照参考阈值</strong>
        <span>仅用于页面辅助筛查：采集完成率达到 100%，有效目标帧率（占接收帧）不低于 ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%，平均误差绝对值不超过 ${formatNumber(verdict.config.mean_error_limit_m, 4)} m，P95绝对误差不超过 ${formatNumber(verdict.config.p95_error_limit_m, 4)} m，异常帧比例不超过 ${formatNumber(verdict.config.abnormal_rate_limit_pct, 1)}%</span>
      </div>
    </div>
    <table class="verdict-table">
      <thead>
        <tr>
          <th>光照条件</th>
          <th>参考条件</th>
          <th>实际结果</th>
          <th>参考</th>
        </tr>
      </thead>
      <tbody>
        ${verdict.rows.map((row) => `
          <tr>
            <td>${escapeHtml(row.name)}</td>
            <td>${escapeHtml(row.expected)}</td>
            <td>${escapeHtml(row.actual)}</td>
            <td><span class="mini-status ${judgementClass(row.status)}">${referenceJudgementLabel(row.status)}</span></td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function buildTargetResponseChecks(rows, config, labelBuilder) {
  const validRateLimit = config.valid_rate_limit_pct;
  const meanErrorLimit = config.mean_error_limit_m;
  const p95Limit = config.p95_error_limit_m;
  const abnormalRateLimit = config.abnormal_rate_limit_pct;

  return rows.map((row, index) => {
    const frameQuality = frameQualityStatus(row, validRateLimit);
    const meanError = numberFromValue(row.mean_error_m);
    const p95Error = numberFromValue(row.p95_abs_error_m);
    const abnormalRate = numberFromValue(row.abnormal_frame_rate);
    const abnormalRatePct = abnormalRate === null ? null : abnormalRate * 100;
    const targetDistance = numberFromValue(firstDefined(
      row.actual_target_distance_m,
      row.configured_target_distance_m,
      row.true_distance_m,
      config.actual_target_distance_m,
      config.target_distance_m,
    ));
    const statusOk = isValidStatus(row.status);
    const meanOk = meanError !== null && Math.abs(meanError) <= meanErrorLimit;
    const p95Ok = p95Error !== null && p95Error <= p95Limit;
    const abnormalOk = abnormalRatePct !== null && abnormalRatePct <= abnormalRateLimit;

    let status = "PASS";
    if (!statusOk || frameQuality.failed || meanOk === false || p95Ok === false || abnormalOk === false) {
      status = "FAIL";
    } else if ([frameQuality.completionOk, frameQuality.validRateOk, meanOk, p95Ok, abnormalOk].some((value) => value === null)) {
      status = "UNKNOWN";
    }

    return {
      name: labelBuilder(row, index),
      expected: `${frameQualityExpectedText(validRateLimit)}，平均误差绝对值不超过 ${formatNumber(meanErrorLimit, 4)} m，P95绝对误差不超过 ${formatNumber(p95Limit, 4)} m，异常数据比例不超过 ${formatNumber(abnormalRateLimit, 1)}%`,
      actual: `${frameQualityActualText(row)}，平均误差绝对值 ${errorValueWithPercent(meanError, "m", targetDistance, "目标距离")}，P95绝对误差 ${errorValueWithPercent(p95Error, "m", targetDistance, "目标距离")}，异常数据比例 ${abnormalRatePct === null ? "--" : `${formatNumber(abnormalRatePct, 1)}%`}`,
      status,
    };
  });
}

function materialVerdictCacheKey(reportRef) {
  const config = materialControls();
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const mtime = typeof reportRef === "string" ? "live" : reportRef.mtime;
  return [
    runId,
    mtime,
    config.valid_rate_limit_pct,
    config.mean_error_limit_m,
    config.p95_error_limit_m,
    config.abnormal_rate_limit_pct,
  ].join("|");
}

function buildMaterialVerdict(report) {
  const config = materialControls();
  const rows = report.material_rows || [];
  const checks = buildTargetResponseChecks(rows, config, (row, index) => {
    return String(row.material_label || `第 ${index + 1} 组材料`).trim();
  });

  if (!checks.length) {
    checks.push(checkRow("材质结果", "至少完成 1 组材料", "暂无材质数据", null));
  }

  let status = "PASS";
  if (checks.some((row) => row.status === "FAIL")) {
    status = "FAIL";
  } else if (checks.some((row) => row.status === "UNKNOWN")) {
    status = "UNKNOWN";
  }

  return {status, rows: checks, config};
}

async function frontendMaterialVerdictForRun(reportRef) {
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const key = materialVerdictCacheKey(reportRef);
  if (state.materialVerdictCache.has(key)) {
    return state.materialVerdictCache.get(key);
  }

  const report = await apiGet(`/api/material-response-reports/${encodeURIComponent(runId)}`);
  const verdict = buildMaterialVerdict(report);
  if (verdict.status !== "UNKNOWN") {
    state.materialVerdictCache.set(key, verdict);
  }
  return verdict;
}

async function updateMaterialReportBadges(reports) {
  await Promise.all((reports || []).map(async (report) => {
    const verdict = await frontendMaterialVerdictForRun(report);
    const item = Array.from($("materialReportsList").querySelectorAll(".report-item"))
      .find((button) => button.dataset.runId === report.run_id);
    if (!item) {
      return;
    }

    const badge = item.querySelector("[data-role='status']");
    if (!badge) {
      return;
    }
    badge.textContent = judgementLabel(verdict.status);
    badge.className = `report-status ${judgementClass(verdict.status)}`;
  }));
}

function recomputeMaterialJudgement() {
  state.materialVerdictCache.clear();
  renderMaterialVerdictPanel(state.activeMaterialReport);
}

function renderMaterialVerdictPanel(report) {
  const panel = $("materialVerdictPanel");
  if (!report) {
    panel.innerHTML = "";
    return;
  }

  const verdict = buildMaterialVerdict(report);
  const statusClass = judgementClass(verdict.status);

  panel.innerHTML = `
    <div class="verdict-head">
      <span class="verdict-badge ${statusClass}">${referenceJudgementLabel(verdict.status)}</span>
      <div>
        <strong>材质参考阈值</strong>
        <span>仅用于页面辅助筛查：采集完成率达到 100%，有效目标帧率（占接收帧）不低于 ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%，平均误差绝对值不超过 ${formatNumber(verdict.config.mean_error_limit_m, 4)} m，P95绝对误差不超过 ${formatNumber(verdict.config.p95_error_limit_m, 4)} m，异常数据比例不超过 ${formatNumber(verdict.config.abnormal_rate_limit_pct, 1)}%</span>
      </div>
    </div>
    <table class="verdict-table">
      <thead>
        <tr>
          <th>材料</th>
          <th>参考条件</th>
          <th>实际结果</th>
          <th>参考</th>
        </tr>
      </thead>
      <tbody>
        ${verdict.rows.map((row) => `
          <tr>
            <td>${escapeHtml(row.name)}</td>
            <td>${escapeHtml(row.expected)}</td>
            <td>${escapeHtml(row.actual)}</td>
            <td><span class="mini-status ${judgementClass(row.status)}">${referenceJudgementLabel(row.status)}</span></td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function incidenceVerdictCacheKey(reportRef) {
  const config = incidenceControls();
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const mtime = typeof reportRef === "string" ? "live" : reportRef.mtime;
  return [
    runId,
    mtime,
    config.valid_rate_limit_pct,
    config.mean_error_limit_m,
    config.p95_error_limit_m,
    config.abnormal_rate_limit_pct,
  ].join("|");
}

function buildIncidenceVerdict(report) {
  const config = incidenceControls();
  const rows = report.incidence_rows || [];
  const checks = buildTargetResponseChecks(rows, config, (row, index) => {
    const planned = numberFromValue(row.planned_incidence_angle_deg);
    const actual = numberFromValue(row.actual_incidence_angle_deg);
    if (planned === null && actual === null) {
      return `第 ${index + 1} 组入射角`;
    }
    if (planned !== null && actual !== null && Math.abs(planned - actual) > 0.0005) {
      return `${formatNumber(actual, 1)} deg（设定 ${formatNumber(planned, 1)} deg）`;
    }
    return `${formatNumber(actual ?? planned, 1)} deg`;
  });

  if (!checks.length) {
    checks.push(checkRow("入射角结果", "至少完成 1 组入射角", "暂无入射角数据", null));
  }

  let status = "PASS";
  if (checks.some((row) => row.status === "FAIL")) {
    status = "FAIL";
  } else if (checks.some((row) => row.status === "UNKNOWN")) {
    status = "UNKNOWN";
  }

  return {status, rows: checks, config};
}

async function frontendIncidenceVerdictForRun(reportRef) {
  const runId = typeof reportRef === "string" ? reportRef : reportRef.run_id;
  const key = incidenceVerdictCacheKey(reportRef);
  if (state.incidenceVerdictCache.has(key)) {
    return state.incidenceVerdictCache.get(key);
  }

  const report = await apiGet(`/api/incidence-angle-reports/${encodeURIComponent(runId)}`);
  const verdict = buildIncidenceVerdict(report);
  if (verdict.status !== "UNKNOWN") {
    state.incidenceVerdictCache.set(key, verdict);
  }
  return verdict;
}

async function updateIncidenceReportBadges(reports) {
  await Promise.all((reports || []).map(async (report) => {
    const verdict = await frontendIncidenceVerdictForRun(report);
    const item = Array.from($("incidenceReportsList").querySelectorAll(".report-item"))
      .find((button) => button.dataset.runId === report.run_id);
    if (!item) {
      return;
    }

    const badge = item.querySelector("[data-role='status']");
    if (!badge) {
      return;
    }
    badge.textContent = judgementLabel(verdict.status);
    badge.className = `report-status ${judgementClass(verdict.status)}`;
  }));
}

function recomputeIncidenceJudgement() {
  state.incidenceVerdictCache.clear();
  renderIncidenceVerdictPanel(state.activeIncidenceReport);
}

function renderIncidenceVerdictPanel(report) {
  const panel = $("incidenceVerdictPanel");
  if (!report) {
    panel.innerHTML = "";
    return;
  }

  const verdict = buildIncidenceVerdict(report);
  const statusClass = judgementClass(verdict.status);

  panel.innerHTML = `
    <div class="verdict-head">
      <span class="verdict-badge ${statusClass}">${referenceJudgementLabel(verdict.status)}</span>
      <div>
        <strong>入射角参考阈值</strong>
        <span>仅用于页面辅助筛查：采集完成率达到 100%，有效目标帧率（占接收帧）不低于 ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%，平均误差绝对值不超过 ${formatNumber(verdict.config.mean_error_limit_m, 4)} m，P95绝对误差不超过 ${formatNumber(verdict.config.p95_error_limit_m, 4)} m，异常数据比例不超过 ${formatNumber(verdict.config.abnormal_rate_limit_pct, 1)}%</span>
      </div>
    </div>
    <table class="verdict-table">
      <thead>
        <tr>
          <th>入射角</th>
          <th>参考条件</th>
          <th>实际结果</th>
          <th>参考</th>
        </tr>
      </thead>
      <tbody>
        ${verdict.rows.map((row) => `
          <tr>
            <td>${escapeHtml(row.name)}</td>
            <td>${escapeHtml(row.expected)}</td>
            <td>${escapeHtml(row.actual)}</td>
            <td><span class="mini-status ${judgementClass(row.status)}">${referenceJudgementLabel(row.status)}</span></td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function renderRangeResultTable(rows) {
  const table = $("rangeResultTable");
  if (!rows || !rows.length) {
    table.innerHTML = `<div class="empty">暂无测距结果</div>`;
    return;
  }

  table.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>组别</th>
          <th>目标距离</th>
          <th>识别结果</th>
          <th>计划采集帧数</th>
          <th>实际接收帧数</th>
          <th>采集完成率</th>
          <th>有效目标帧</th>
          <th>平均距离</th>
          <th>平均误差绝对值</th>
          <th>P95绝对误差</th>
          <th>说明</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((row) => `
          <tr>
            <td>${row.test_index || "--"}</td>
            <td>${formatNumber(numberFromValue(row.true_distance_m), 3)} m</td>
            <td><span class="mini-status ${rangeStatusClass(row.status)}">${rangeStatusLabel(row.status)}</span></td>
            <td>${frameCountText(row.requested_frames)}</td>
            <td>${frameCountText(row.received_frames)}</td>
            <td>${completionRateText(row)}</td>
            <td>${validTargetFramesText(row)}</td>
            <td>${formatNumber(numberFromValue(row.mean_distance_m), 4)} m</td>
            <td>${formatAbsFromValue(row.mean_error_m, 4)} m</td>
            <td>${formatNumber(numberFromValue(row.p95_abs_error_m), 4)} m</td>
            <td>${row.notes || ""}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function nearPassPoint(row) {
  return String(row && row.pass_distance_point || "").trim().toUpperCase() === "PASS";
}

function renderNearResultTable(rows) {
  const table = $("nearResultTable");
  if (!rows || !rows.length) {
    table.innerHTML = `<div class="empty">暂无盲区结果</div>`;
    return;
  }

  table.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>组别</th>
          <th>测试距离</th>
          <th>稳定结果</th>
          <th>有效目标帧</th>
          <th>测得距离</th>
          <th>误差</th>
          <th>RMSE</th>
          <th>P95绝对误差</th>
          <th>备注</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((row) => `
          <tr>
            <td>${row.test_index || "--"}</td>
            <td>${formatNumber(numberFromValue(row.true_distance_m), 3)} m</td>
            <td><span class="mini-status ${nearPassPoint(row) ? "pass" : "unknown"}">${nearPassPoint(row) ? "稳定" : "记录"}</span></td>
            <td>${validTargetFramesText(row)}</td>
            <td>${formatNumber(numberFromValue(row.mean_distance_m), 4)} m</td>
            <td>${formatNumber(numberFromValue(row.mean_error_m), 4)} m</td>
            <td>${formatNumber(numberFromValue(row.rmse_m), 4)} m</td>
            <td>${formatNumber(numberFromValue(row.p95_abs_error_m), 4)} m</td>
            <td>${escapeHtml(row.notes || validTargetFramesText(row))}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function renderAngleResultTable(rows) {
  const table = $("angleResultTable");
  if (!rows || !rows.length) {
    table.innerHTML = `<div class="empty">暂无角度结果</div>`;
    return;
  }

  table.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>组别</th>
          <th>目标角度</th>
          <th>识别结果</th>
          <th>计划采集帧数</th>
          <th>实际接收帧数</th>
          <th>采集完成率</th>
          <th>有效目标帧</th>
          <th>平均测量角度</th>
          <th>平均角度误差绝对值</th>
          <th>RMSE角度误差</th>
          <th>P95角度绝对误差</th>
          <th>说明</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((row) => `
          <tr>
            <td>${row.test_index || "--"}</td>
            <td>${formatNumber(numberFromValue(row.true_angle_deg), 1)} deg</td>
            <td><span class="mini-status ${rangeStatusClass(row.status)}">${rangeStatusLabel(row.status)}</span></td>
            <td>${frameCountText(row.requested_frames)}</td>
            <td>${frameCountText(row.received_frames)}</td>
            <td>${completionRateText(row)}</td>
            <td>${validTargetFramesText(row)}</td>
            <td>${formatNumber(numberFromValue(row.mean_measured_angle_deg), 3)} deg</td>
            <td>${formatAbsFromValue(row.mean_angle_error_deg, 3)} deg</td>
            <td>${formatNumber(numberFromValue(row.rmse_angle_error_deg), 3)} deg</td>
            <td>${formatNumber(numberFromValue(row.p95_abs_angle_error_deg), 3)} deg</td>
            <td>${row.notes || ""}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function renderLightResultTable(rows) {
  const table = $("lightResultTable");
  if (!rows || !rows.length) {
    table.innerHTML = `<div class="empty">暂无光照结果</div>`;
    return;
  }

  table.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>组别</th>
          <th>光照名称</th>
          <th>照度读数</th>
          <th>识别结果</th>
          <th>计划采集帧数</th>
          <th>实际接收帧数</th>
          <th>采集完成率</th>
          <th>有效目标帧</th>
          <th>平均距离</th>
          <th>平均误差绝对值</th>
          <th>RMSE（均方根误差）</th>
          <th>P95绝对误差</th>
          <th>异常帧比例</th>
          <th>说明</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((row) => `
          <tr>
            <td>${row.test_index || "--"}</td>
            <td>${escapeHtml(row.light_label || "--")}</td>
            <td>${formatNumber(numberFromValue(row.lux), 1)} lux</td>
            <td><span class="mini-status ${rangeStatusClass(row.status)}">${rangeStatusLabel(row.status)}</span></td>
            <td>${frameCountText(row.requested_frames)}</td>
            <td>${frameCountText(row.received_frames)}</td>
            <td>${completionRateText(row)}</td>
            <td>${validTargetFramesText(row)}</td>
            <td>${formatNumber(numberFromValue(row.mean_distance_m), 4)} m</td>
            <td>${formatAbsFromValue(row.mean_error_m, 4)} m</td>
            <td>${formatNumber(numberFromValue(row.rmse_m), 4)} m</td>
            <td>${formatNumber(numberFromValue(row.p95_abs_error_m), 4)} m</td>
            <td>${formatRatePercent(row.abnormal_frame_rate)}</td>
            <td>${escapeHtml(row.notes || "")}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function materialRowAdvice(row) {
  if (isValidStatus(row.status)) {
    return "可作为本材料测试数据使用。";
  }
  if (row.status === "no_valid_frames" || row.status === "no_roi_points" || row.status === "no_target_points") {
    return "检查材料是否放对、目标距离和中心高度是否正确；透明或反光材料请检查背景是否稳定。";
  }
  if (row.status === "gate_rejected") {
    return "检查目标距离记录是否与实际摆放一致，或适当放宽允许距离偏差。";
  }
  if (row.status === "timeout" || String(row.status || "").startsWith("timeout")) {
    return "检查雷达数据是否连续、目标板是否稳定，必要时增加最长等待时间。";
  }
  return "建议复查材料摆放、目标区域遮挡和雷达扫描话题。";
}

function incidenceRowAdvice(row) {
  if (isValidStatus(row.status)) {
    return "可作为本入射角测试数据使用。";
  }
  const actualAngle = numberFromValue(row.actual_incidence_angle_deg);
  if ((row.status === "no_valid_frames" || row.status === "no_roi_points" || row.status === "no_target_points") && actualAngle !== null && actualAngle >= 45) {
    return "高入射角下目标更容易丢失，请检查目标板宽度、旋转后中心位置和扫描平面高度。";
  }
  if (row.status === "no_valid_frames" || row.status === "no_roi_points" || row.status === "no_target_points") {
    return "检查目标板中心是否仍在雷达正前方、目标距离和中心高度是否正确。";
  }
  if (row.status === "gate_rejected") {
    return "检查旋转目标板后目标距离是否变化，必要时重新确认目标距离设置。";
  }
  if (row.status === "timeout" || String(row.status || "").startsWith("timeout")) {
    return "检查雷达数据是否连续、目标板是否稳定，必要时增加最长等待时间。";
  }
  return "建议复查入射角读数、目标中心位置、遮挡和雷达扫描话题。";
}

function renderMaterialResultTable(rows) {
  const table = $("materialResultTable");
  if (!rows || !rows.length) {
    table.innerHTML = `<div class="empty">本次没有形成有效结论。请先点击“检查雷达数据”，再复查目标板位置、材料设置和背景是否稳定。</div>`;
    return;
  }

  table.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>组别</th>
          <th>材料名称</th>
          <th>实验记录</th>
          <th>识别结果</th>
          <th>计划采集帧数</th>
          <th>实际接收帧数</th>
          <th>采集完成率</th>
          <th>有效目标帧</th>
          <th>未测到目标比例</th>
          <th>平均误差绝对值</th>
          <th>P95绝对误差</th>
          <th>异常数据比例</th>
          <th>建议</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((row) => `
          <tr>
            <td>${row.test_index || "--"}</td>
            <td>${escapeHtml(row.material_label || "--")}</td>
            <td>${escapeHtml(materialExperimentRecord(row))}</td>
            <td><span class="mini-status ${rangeStatusClass(row.status)}">${rangeStatusLabel(row.status)}</span></td>
            <td>${frameCountText(row.requested_frames)}</td>
            <td>${frameCountText(row.received_frames)}</td>
            <td>${completionRateText(row)}</td>
            <td>${validTargetFramesText(row)}</td>
            <td>${formatRatePercent(row.no_target_frame_rate)}</td>
            <td>${formatAbsFromValue(row.mean_error_m, 4)} m</td>
            <td>${formatNumber(numberFromValue(row.p95_abs_error_m), 4)} m</td>
            <td>${formatRatePercent(row.abnormal_frame_rate)}</td>
            <td>${escapeHtml(row.notes || materialRowAdvice(row))}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function renderIncidenceResultTable(rows) {
  const table = $("incidenceResultTable");
  if (!rows || !rows.length) {
    table.innerHTML = `<div class="empty">本次没有形成有效结论。请先点击“检查雷达数据”，再复查目标板位置、入射角设置和目标距离。</div>`;
    return;
  }

  table.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>组别</th>
          <th>测试入射角</th>
          <th>实验记录</th>
          <th>识别结果</th>
          <th>计划采集帧数</th>
          <th>实际接收帧数</th>
          <th>采集完成率</th>
          <th>有效目标帧</th>
          <th>未测到目标比例</th>
          <th>平均误差绝对值</th>
          <th>P95绝对误差</th>
          <th>异常数据比例</th>
          <th>建议</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((row) => `
          <tr>
            <td>${row.test_index || "--"}</td>
            <td>${formatNumber(numberFromValue(firstDefined(row.actual_incidence_angle_deg, row.planned_incidence_angle_deg)), 1)} deg</td>
            <td>${escapeHtml(incidenceExperimentRecord(row))}</td>
            <td><span class="mini-status ${rangeStatusClass(row.status)}">${rangeStatusLabel(row.status)}</span></td>
            <td>${frameCountText(row.requested_frames)}</td>
            <td>${frameCountText(row.received_frames)}</td>
            <td>${completionRateText(row)}</td>
            <td>${validTargetFramesText(row)}</td>
            <td>${formatRatePercent(row.no_target_frame_rate)}</td>
            <td>${formatAbsFromValue(row.mean_error_m, 4)} m</td>
            <td>${formatNumber(numberFromValue(row.p95_abs_error_m), 4)} m</td>
            <td>${formatRatePercent(row.abnormal_frame_rate)}</td>
            <td>${escapeHtml(row.notes || incidenceRowAdvice(row))}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

function renderResultTable(rows) {
  const table = $("resultTable");
  if (!rows || !rows.length) {
    table.innerHTML = `<div class="empty">暂无结构化结果</div>`;
    return;
  }

  table.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>类别</th>
          <th>指标</th>
          <th>结果</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((row) => `
          <tr>
            <td>${row.group}</td>
            <td>${row.name}</td>
            <td>${row.value ?? "--"}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;
}

async function refreshStatus() {
  const status = await apiGet("/api/status");
  renderStatus(status);
}

function activeControls() {
  if (state.activeTask === "range") {
    return rangeControls();
  }
  if (state.activeTask === "near") {
    return nearControls();
  }
  if (state.activeTask === "angle") {
    return angleControls();
  }
  if (state.activeTask === "light") {
    return lightControls();
  }
  if (state.activeTask === "material") {
    return materialControls();
  }
  if (state.activeTask === "incidence") {
    return incidenceControls();
  }
  if (state.activeTask === "undistortion") {
    return undistortControls();
  }
  return controls();
}

function activeFriendlyOutput() {
  if (state.activeTask === "range") {
    return friendlyRangeOutput;
  }
  if (state.activeTask === "near") {
    return friendlyNearOutput;
  }
  if (state.activeTask === "angle") {
    return friendlyAngleOutput;
  }
  if (state.activeTask === "light") {
    return friendlyLightOutput;
  }
  if (state.activeTask === "material") {
    return friendlyMaterialOutput;
  }
  if (state.activeTask === "incidence") {
    return friendlyIncidenceOutput;
  }
  return friendlyOutput;
}

async function startDataLinkCheck() {
  const result = await apiPost("/api/data-link/start", controls());
  if (result.running || result.started) {
    friendlyOutput("数据链路测试", "数据链路测试已启动。页面会自动等待并加载新生成的报告。");
  } else {
    friendlyOutput("数据链路测试", "测试程序暂时未准备好。请点击“刷新状态”；仍失败请联系维护人员。");
  }
  await refreshStatus();
}

async function stopDataLinkCheck() {
  await apiPost("/api/data-link/stop", {});
  friendlyOutput("数据链路测试", "测试已停止。");
  await refreshStatus();
}

async function startRangeAccuracy() {
  const config = prepareRangeStartControls();
  if (!config) {
    return;
  }
  const result = await apiPost("/api/range-accuracy/start", config);
  if (result.running || result.started) {
    friendlyRangeOutput("测距精度测试", "测距流程已启动。请按页面提示摆放第一组目标板，稳定后点击“开始采集本组”。");
  } else {
    friendlyRangeOutput("测距精度测试", "测试程序暂时未准备好。请点击“刷新状态”；仍失败请联系维护人员。");
  }
  await refreshStatus();
}

async function continueRangeAccuracy() {
  const result = await apiPost("/api/range-accuracy/continue", {});
  if (result.sent) {
    friendlyRangeOutput("测距精度测试", "已开始采集当前距离点。采集过程中请不要移动目标板或雷达。");
  } else {
    friendlyRangeOutput("测距精度测试", result.reason || "当前没有可继续的测距测试。");
  }
  await refreshStatus();
}

async function quitRangeAccuracy() {
  const confirmed = window.confirm("已完成的距离会保存，未测的距离不会计入报告。确认提前结束并生成报告吗？");
  if (!confirmed) {
    return;
  }
  const result = await apiPost("/api/range-accuracy/quit", {});
  if (result.sent) {
    friendlyRangeOutput("测距精度测试", "正在提前结束测距流程。已完成的数据会保存成报告。");
  } else {
    friendlyRangeOutput("测距精度测试", result.reason || "当前没有可结束的测距测试。");
  }
  await refreshStatus();
}

async function stopRangeAccuracy() {
  await apiPost("/api/range-accuracy/stop", {});
  friendlyRangeOutput("测距精度测试", "测距测试进程已停止。已完成的数据会尽量保留。");
  await refreshStatus();
}

function formatSeriesSummary(values, unit) {
  const suffix = unit === "m" ? "米" : "度";
  const digits = unit === "m" ? 3 : 1;
  return values.map((value, index) => `第 ${index + 1} 组：${formatNumber(value, digits)} ${suffix}`).join("、");
}

function isAscending(values) {
  return values.every((value, index) => index === 0 || value >= values[index - 1]);
}

function hasDuplicateValues(values) {
  const seen = new Set();
  return values.some((value) => {
    const key = value.toFixed(4);
    if (seen.has(key)) {
      return true;
    }
    seen.add(key);
    return false;
  });
}

function prepareNearStartControls() {
  const config = nearControls({requireSeries: true});

  if (!isAscending(config.distances)) {
    const shouldSort = window.confirm("盲区测试建议距离按从近到远排列。是否自动排序后开始？");
    if (!shouldSort) {
      return null;
    }
    config.distances = [...config.distances].sort((left, right) => left - right);
    setSeriesValues(seriesConfigs.near, config.distances.map((value) => value.toFixed(2)));
  }

  const confirmed = window.confirm(
    `将按以下 ${config.distances.length} 组距离依次测试：${formatSeriesSummary(config.distances, "m")}。\n开始后测试列表会暂时锁定，确认开始吗？`,
  );
  return confirmed ? config : null;
}

function prepareRangeStartControls() {
  const config = rangeControls();
  config.distances = requiredSeriesValues(seriesConfigs.range.listId, "目标距离");

  if (!isAscending(config.distances)) {
    const shouldSort = window.confirm("测距测试建议距离按从近到远排列。是否自动排序后开始？");
    if (!shouldSort) {
      return null;
    }
    config.distances = [...config.distances].sort((left, right) => left - right);
    setSeriesValues(seriesConfigs.range, config.distances.map((value) => value.toFixed(2)));
  }

  const confirmed = window.confirm(
    `将按以下 ${config.distances.length} 个目标距离依次测试：${formatSeriesSummary(config.distances, "m")}。\n开始后距离列表会暂时锁定，确认开始吗？`,
  );
  return confirmed ? config : null;
}

function prepareAngleStartControls() {
  const config = angleControls({requireSeries: true});
  if (hasDuplicateValues(config.angles)) {
    const shouldContinue = window.confirm("角度列表里有重复角度。是否仍然继续测试？");
    if (!shouldContinue) {
      return null;
    }
  }

  const confirmed = window.confirm(
    `将按以下 ${config.angles.length} 个角度依次测试：${formatSeriesSummary(config.angles, "deg")}。\n目标距离为 ${formatNumber(config.target_distance_m, 3)} 米。开始后测试列表会暂时锁定，确认开始吗？`,
  );
  return confirmed ? config : null;
}

function formatLightConditionsSummary(conditions) {
  return conditions
    .map((condition) => `${condition.label} ${formatNumber(condition.lux, 1)} lux`)
    .join("、");
}

function prepareLightStartControls() {
  const config = lightControls({requireConditions: true});
  const numericFields = [
    ["目标距离", config.target_distance_m],
    ["每组计划采集帧数", config.frames],
    ["最长等待时间", config.timeout],
    ["目标识别宽度", config.angle_window_deg],
    ["允许距离偏差", config.distance_gate_m],
    ["异常误差阈值", config.outlier_error_m],
    ["最少有效目标帧率（占接收帧）", config.valid_rate_limit_pct],
    ["最大平均误差绝对值", config.mean_error_limit_m],
    ["P95绝对误差上限", config.p95_error_limit_m],
    ["最大异常帧比例", config.abnormal_rate_limit_pct],
  ];
  const invalid = numericFields.find(([, value]) => !Number.isFinite(value));
  if (invalid) {
    throw new Error(`请检查“${invalid[0]}”是否填写为有效数字。`);
  }
  if (config.frames < 1) {
    throw new Error("每组计划采集帧数至少为 1。");
  }
  if (config.target_distance_m <= 0) {
    throw new Error("目标距离必须大于 0。");
  }

  const confirmed = window.confirm(
    `将按以下 ${config.light_conditions.length} 组光照依次测试：${formatLightConditionsSummary(config.light_conditions)}。\n目标距离保持 ${formatNumber(config.target_distance_m, 3)} 米。开始后光照列表会暂时锁定，确认开始吗？`,
  );
  return confirmed ? config : null;
}

function formatMaterialSummary(conditions) {
  return conditions
    .map((condition) => condition.label)
    .join("、");
}

function prepareMaterialStartControls() {
  const config = materialControls({requireConditions: true});
  const numericFields = [
    ["目标距离", config.target_distance_m],
    ["目标距离记录", config.actual_target_distance_m],
    ["入射角", config.incidence_angle_deg],
    ["入射角记录", config.actual_incidence_angle_deg],
    ["每组计划采集帧数", config.frames],
    ["最长等待时间", config.timeout],
    ["目标识别宽度", config.angle_window_deg],
    ["允许距离偏差", config.distance_gate_m],
    ["异常误差阈值", config.outlier_error_m],
    ["最少有效目标帧率（占接收帧）", config.valid_rate_limit_pct],
    ["最大平均误差绝对值", config.mean_error_limit_m],
    ["P95绝对误差上限", config.p95_error_limit_m],
    ["最大异常帧比例", config.abnormal_rate_limit_pct],
  ];
  const invalid = numericFields.find(([, value]) => !Number.isFinite(value));
  if (invalid) {
    throw new Error(`请检查“${invalid[0]}”是否填写为有效数字。`);
  }
  if (config.target_distance_m <= 0 || config.actual_target_distance_m <= 0) {
    throw new Error("目标距离必须大于 0。");
  }
  if (config.incidence_angle_deg < 0 || config.incidence_angle_deg >= 90 || config.actual_incidence_angle_deg < 0 || config.actual_incidence_angle_deg >= 90) {
    throw new Error("入射角应满足 0 到 90 度之间且不含 90 度。");
  }
  if (config.frames < 1) {
    throw new Error("每组计划采集帧数至少为 1。");
  }

  const confirmed = window.confirm(
    `将按以下 ${config.material_conditions.length} 种材料依次测试：${formatMaterialSummary(config.material_conditions)}。\n测试期间请只更换材料，目标距离和入射角保持不变。开始后材料列表会暂时锁定，确认开始吗？`,
  );
  return confirmed ? config : null;
}

function formatIncidenceSummary(conditions) {
  return conditions
    .map((condition) => `${formatNumber(condition.planned_angle_deg, 1)} 度`)
    .join("、");
}

function prepareIncidenceStartControls() {
  const config = incidenceControls({requireConditions: true});
  const numericFields = [
    ["目标距离", config.target_distance_m],
    ["每组计划采集帧数", config.frames],
    ["最长等待时间", config.timeout],
    ["目标识别宽度", config.angle_window_deg],
    ["允许距离偏差", config.distance_gate_m],
    ["异常误差阈值", config.outlier_error_m],
    ["最少有效目标帧率（占接收帧）", config.valid_rate_limit_pct],
    ["最大平均误差绝对值", config.mean_error_limit_m],
    ["P95绝对误差上限", config.p95_error_limit_m],
    ["最大异常帧比例", config.abnormal_rate_limit_pct],
  ];
  const invalid = numericFields.find(([, value]) => !Number.isFinite(value));
  if (invalid) {
    throw new Error(`请检查“${invalid[0]}”是否填写为有效数字。`);
  }
  if (config.target_distance_m <= 0) {
    throw new Error("目标距离必须大于 0。");
  }
  if (!config.material_label) {
    throw new Error("请填写本次入射角测试使用的材料名称。");
  }

  const confirmed = window.confirm(
    `将使用“${config.material_label}”按以下 ${config.incidence_conditions.length} 个入射角依次测试：${formatIncidenceSummary(config.incidence_conditions)}。\n入射角测试需要旋转目标板表面，尽量保持目标中心位置不变。开始后角度列表会暂时锁定，确认开始吗？`,
  );
  return confirmed ? config : null;
}

async function startNearBlindZone() {
  const config = prepareNearStartControls();
  if (!config) {
    return;
  }
  const result = await apiPost("/api/near-blind-zone/start", config);
  if (result.running || result.started) {
    friendlyNearOutput("近距离盲区测试", "盲区流程已启动。请按页面提示摆放第一组目标板，稳定后点击“开始采集本组”。");
  } else {
    friendlyNearOutput("近距离盲区测试", "测试程序暂时未准备好。请点击“刷新状态”；仍失败请联系维护人员。");
  }
  await refreshStatus();
}

async function continueNearBlindZone() {
  const result = await apiPost("/api/near-blind-zone/continue", {});
  if (result.sent) {
    friendlyNearOutput("近距离盲区测试", "已开始采集当前距离点。采集过程中请不要移动目标板或雷达。");
  } else {
    friendlyNearOutput("近距离盲区测试", result.reason || "当前没有可继续的盲区测试。");
  }
  await refreshStatus();
}

async function quitNearBlindZone() {
  const confirmed = window.confirm("已完成的距离会保存，未测的距离不会计入报告。确认提前结束并生成报告吗？");
  if (!confirmed) {
    return;
  }
  const result = await apiPost("/api/near-blind-zone/quit", {});
  if (result.sent) {
    friendlyNearOutput("近距离盲区测试", "正在提前结束盲区流程。已完成的数据会保存成报告。");
  } else {
    friendlyNearOutput("近距离盲区测试", result.reason || "当前没有可结束的盲区测试。");
  }
  await refreshStatus();
}

async function stopNearBlindZone() {
  await apiPost("/api/near-blind-zone/stop", {});
  friendlyNearOutput("近距离盲区测试", "盲区测试进程已停止。已完成的数据会尽量保留。");
  await refreshStatus();
}

async function startAngleAccuracy() {
  const config = prepareAngleStartControls();
  if (!config) {
    return;
  }
  const result = await apiPost("/api/angle-accuracy/start", config);
  if (result.running || result.started) {
    friendlyAngleOutput("角度准确性测试", "角度流程已启动。请按页面提示摆放第一组目标板，稳定后点击“开始采集本组”。");
  } else {
    friendlyAngleOutput("角度准确性测试", "测试程序暂时未准备好。请点击“刷新状态”；仍失败请联系维护人员。");
  }
  await refreshStatus();
}

async function continueAngleAccuracy() {
  const result = await apiPost("/api/angle-accuracy/continue", {});
  if (result.sent) {
    friendlyAngleOutput("角度准确性测试", "已开始采集当前角度点。采集过程中请不要移动目标板或雷达。");
  } else {
    friendlyAngleOutput("角度准确性测试", result.reason || "当前没有可继续的角度测试。");
  }
  await refreshStatus();
}

async function quitAngleAccuracy() {
  const confirmed = window.confirm("已完成的角度会保存，未测的角度不会计入报告。确认提前结束并生成报告吗？");
  if (!confirmed) {
    return;
  }
  const result = await apiPost("/api/angle-accuracy/quit", {});
  if (result.sent) {
    friendlyAngleOutput("角度准确性测试", "正在提前结束角度流程。已完成的数据会保存成报告。");
  } else {
    friendlyAngleOutput("角度准确性测试", result.reason || "当前没有可结束的角度测试。");
  }
  await refreshStatus();
}

async function stopAngleAccuracy() {
  await apiPost("/api/angle-accuracy/stop", {});
  friendlyAngleOutput("角度准确性测试", "角度测试进程已停止。已完成的数据会尽量保留。");
  await refreshStatus();
}

async function startLightRobustness() {
  const config = prepareLightStartControls();
  if (!config) {
    return;
  }
  const result = await apiPost("/api/light-robustness/start", config);
  if (result.running || result.started) {
    friendlyLightOutput("光照鲁棒性测试", "光照流程已启动。请按页面提示调节第一组光照，稳定后点击“开始采集本组”。");
  } else {
    friendlyLightOutput("光照鲁棒性测试", "测试程序暂时未准备好。请点击“刷新状态”；仍失败请联系维护人员。");
  }
  await refreshStatus();
}

async function continueLightRobustness() {
  const result = await apiPost("/api/light-robustness/continue", {});
  if (result.sent) {
    friendlyLightOutput("光照鲁棒性测试", "已开始采集当前光照组。采集过程中请保持光照、目标板和雷达不变。");
  } else {
    friendlyLightOutput("光照鲁棒性测试", result.reason || "当前没有可继续的光照测试。");
  }
  await refreshStatus();
}

async function quitLightRobustness() {
  const confirmed = window.confirm("已完成的光照组会保存，未测的光照组不会计入报告。确认提前结束并生成报告吗？");
  if (!confirmed) {
    return;
  }
  const result = await apiPost("/api/light-robustness/quit", {});
  if (result.sent) {
    friendlyLightOutput("光照鲁棒性测试", "正在提前结束光照流程。已完成的数据会保存成报告。");
  } else {
    friendlyLightOutput("光照鲁棒性测试", result.reason || "当前没有可结束的光照测试。");
  }
  await refreshStatus();
}

async function stopLightRobustness() {
  await apiPost("/api/light-robustness/stop", {});
  friendlyLightOutput("光照鲁棒性测试", "光照测试进程已停止。已完成的数据会尽量保留。");
  await refreshStatus();
}

async function startMaterialResponse() {
  const config = prepareMaterialStartControls();
  if (!config) {
    return;
  }
  const result = await apiPost("/api/material-response/start", config);
  if (result.running || result.started) {
    friendlyMaterialOutput("材质响应测试", "材质流程已启动。请按页面提示更换第一种材料，稳定后点击“开始采集本组”。");
  } else {
    friendlyMaterialOutput("材质响应测试", "测试程序暂时未准备好。请点击“刷新状态”；仍失败请联系维护人员。");
  }
  await refreshStatus();
}

async function continueMaterialResponse() {
  const result = await apiPost("/api/material-response/continue", {});
  if (result.sent) {
    friendlyMaterialOutput("材质响应测试", "已开始采集当前材料。采集过程中请保持材料、目标距离、目标角度、背景和雷达不变。");
  } else {
    friendlyMaterialOutput("材质响应测试", result.reason || "当前没有可继续的材质测试。");
  }
  await refreshStatus();
}

async function quitMaterialResponse() {
  const confirmed = window.confirm("已完成的材料会保存，未测的材料不会计入报告。确认提前结束并生成报告吗？");
  if (!confirmed) {
    return;
  }
  const result = await apiPost("/api/material-response/quit", {});
  if (result.sent) {
    friendlyMaterialOutput("材质响应测试", "正在提前结束材质流程。已完成的数据会保存成报告。");
  } else {
    friendlyMaterialOutput("材质响应测试", result.reason || "当前没有可结束的材质测试。");
  }
  await refreshStatus();
}

async function stopMaterialResponse() {
  await apiPost("/api/material-response/stop", {});
  friendlyMaterialOutput("材质响应测试", "材质测试已停止。已完成的数据会尽量保留。");
  await refreshStatus();
}

async function startIncidenceAngle() {
  const config = prepareIncidenceStartControls();
  if (!config) {
    return;
  }
  const result = await apiPost("/api/incidence-angle/start", config);
  if (result.running || result.started) {
    friendlyIncidenceOutput("入射角响应测试", "入射角流程已启动。请按页面提示旋转第一组目标板，稳定后点击“开始采集本组”。");
  } else {
    friendlyIncidenceOutput("入射角响应测试", "测试程序暂时未准备好。请点击“刷新状态”；仍失败请联系维护人员。");
  }
  await refreshStatus();
}

async function continueIncidenceAngle() {
  const result = await apiPost("/api/incidence-angle/continue", {});
  if (result.sent) {
    friendlyIncidenceOutput("入射角响应测试", "已开始采集当前入射角。采集过程中请保持目标板角度、中心位置、目标距离和雷达不变。");
  } else {
    friendlyIncidenceOutput("入射角响应测试", result.reason || "当前没有可继续的入射角测试。");
  }
  await refreshStatus();
}

async function quitIncidenceAngle() {
  const confirmed = window.confirm("已完成的入射角会保存，未测的入射角不会计入报告。确认提前结束并生成报告吗？");
  if (!confirmed) {
    return;
  }
  const result = await apiPost("/api/incidence-angle/quit", {});
  if (result.sent) {
    friendlyIncidenceOutput("入射角响应测试", "正在提前结束入射角流程。已完成的数据会保存成报告。");
  } else {
    friendlyIncidenceOutput("入射角响应测试", result.reason || "当前没有可结束的入射角测试。");
  }
  await refreshStatus();
}

async function stopIncidenceAngle() {
  await apiPost("/api/incidence-angle/stop", {});
  friendlyIncidenceOutput("入射角响应测试", "入射角测试已停止。已完成的数据会尽量保留。");
  await refreshStatus();
}

function validateDeskewControls(config) {
  const numericFields = [
    ["计划采集帧数", config.frames],
    ["最长采集时间", config.timeout],
    ["静止初始化时间", config.static_init_seconds],
    ["开始前等待", config.settle_seconds],
    ["起始角度", config.board_angle_min_deg],
    ["结束角度", config.board_angle_max_deg],
    ["最近距离", config.board_distance_min_m],
    ["最远距离", config.board_distance_max_m],
    ["第一束真实角度", config.first_beam_angle_deg],
  ];
  const invalid = numericFields.find(([, value]) => !Number.isFinite(value));
  if (invalid) {
    throw new Error(`请检查“${invalid[0]}”是否填写为有效数字。`);
  }
  if (config.frames < 1) {
    throw new Error("计划采集帧数至少为 1。");
  }
  if (config.timeout <= 0 || config.static_init_seconds <= 0 || config.settle_seconds < 0) {
    throw new Error("采集时间、初始化时间和等待时间设置不正确。");
  }
  if (config.board_distance_max_m <= config.board_distance_min_m) {
    throw new Error("ROI 最远距离必须大于最近距离。");
  }
}

async function startMotionDeskew() {
  const config = undistortControls();
  validateDeskewControls(config);
  const confirmed = window.confirm(
    `将采集 ${formatNumber(config.frames, 0)} 帧进行运动畸变与去畸变测试。\nROI：${formatNumber(config.board_angle_min_deg, 0)}° 到 ${formatNumber(config.board_angle_max_deg, 0)}°，${formatNumber(config.board_distance_min_m, 2)}-${formatNumber(config.board_distance_max_m, 2)} 米。\n确认开始吗？`,
  );
  if (!confirmed) {
    return;
  }
  const result = await apiPost("/api/motion-deskew/start", config);
  if (result.running || result.started) {
    $("deskewNotice").textContent = "去畸变测试已启动。请让机器人保持完全静止，然后点击“机器人已静止，开始初始化”。";
  } else {
    $("deskewNotice").textContent = "去畸变测试暂时未能启动。请先确认雷达和 IMU 数据正在发布，然后刷新状态重试。";
  }
  await refreshStatus();
}

async function continueDeskewStatic() {
  const result = await apiPost("/api/motion-deskew/static-ready", {});
  $("deskewNotice").textContent = result.sent
    ? "已开始静止初始化。请保持机器人完全不动，等待下一步提示。"
    : (result.reason || "当前没有等待初始化的去畸变测试。");
  await refreshStatus();
}

async function continueDeskewMotion() {
  const result = await apiPost("/api/motion-deskew/motion-ready", {});
  $("deskewNotice").textContent = result.sent
    ? "已开始运动采集。请按测试方案运动机器人，采集完成后会生成结果。"
    : (result.reason || "当前没有等待运动采集的去畸变测试。");
  await refreshStatus();
}

async function stopMotionDeskew() {
  await apiPost("/api/motion-deskew/stop", {});
  $("deskewNotice").textContent = "去畸变测试已停止。已生成的数据可以在历史回放中查看。";
  await refreshStatus();
  await loadDeskewRuns({preserveSelection: true});
}

function scanCheckSuccessText(result, suffix) {
  const sample = result.sample || {};
  const finite = sample.finite_count ?? "--";
  const total = sample.point_count ?? "--";
  if (Number(sample.finite_count) > 0) {
    return `已收到扫描帧，有效测距 ${finite}/${total}，可以继续${suffix}。`;
  }
  return `已收到扫描帧，但当前没有有效测距点。请检查雷达前方是否无遮挡、目标是否在扫描平面内，再继续${suffix}。`;
}

async function checkScanData(topic, output, suffix) {
  try {
    const result = await apiGet(`/api/scan-snapshot?topic=${encodeURIComponent(topic)}&timeout=0.8`);
    if (result.ok) {
      output("雷达数据检查", scanCheckSuccessText(result, suffix));
    } else {
      output("雷达数据检查", result.detail || "未收到雷达数据。请确认顶部雷达扫描话题填写正确，并且外部程序正在发布该话题。");
    }
  } finally {
    if (state.activeTask !== "data-link") {
      apiPost("/api/scan-stream/stop", {}).catch(() => {});
    }
  }
}

async function checkTopics() {
  await checkScanData(controls().scan_topic, friendlyOutput, "测试");
}

async function checkNodes() {
  const result = await apiGet("/api/nodes");
  if (result.returncode === 0) {
    friendlyOutput("测试工具检查", "测试工具可以响应。若仍无法测试，请点击“检查雷达数据”确认已收到扫描帧。");
  } else {
    friendlyOutput("测试工具检查", "测试工具暂时没有响应。请先停止本次测试并刷新状态；仍失败请联系维护人员。");
  }
}

async function checkRangeTopics() {
  await checkScanData(rangeControls().scan_topic, friendlyRangeOutput, "测距测试");
}

async function checkRangeNodes() {
  const result = await apiGet("/api/nodes");
  if (result.returncode === 0) {
    friendlyRangeOutput("测试工具检查", "测试工具可以响应。若仍无法测试，请点击“检查雷达数据”确认已收到扫描帧。");
  } else {
    friendlyRangeOutput("测试工具检查", "测试工具暂时没有响应。请先停止本次测试并刷新状态；仍失败请联系维护人员。");
  }
}

async function checkNearTopics() {
  await checkScanData(nearControls().scan_topic, friendlyNearOutput, "盲区测试");
}

async function checkNearNodes() {
  const result = await apiGet("/api/nodes");
  if (result.returncode === 0) {
    friendlyNearOutput("测试工具检查", "测试工具可以响应。若仍无法测试，请点击“检查雷达数据”确认已收到扫描帧。");
  } else {
    friendlyNearOutput("测试工具检查", "测试工具暂时没有响应。请先停止本次测试并刷新状态；仍失败请联系维护人员。");
  }
}

async function checkAngleTopics() {
  await checkScanData(angleControls().scan_topic, friendlyAngleOutput, "角度测试");
}

async function checkAngleNodes() {
  const result = await apiGet("/api/nodes");
  if (result.returncode === 0) {
    friendlyAngleOutput("测试工具检查", "测试工具可以响应。若仍无法测试，请点击“检查雷达数据”确认已收到扫描帧。");
  } else {
    friendlyAngleOutput("测试工具检查", "测试工具暂时没有响应。请先停止本次测试并刷新状态；仍失败请联系维护人员。");
  }
}

async function checkLightTopics() {
  await checkScanData(lightControls().scan_topic, friendlyLightOutput, "光照测试");
}

async function checkLightNodes() {
  const result = await apiGet("/api/nodes");
  if (result.returncode === 0) {
    friendlyLightOutput("测试工具检查", "测试工具可以响应。若仍无法测试，请点击“检查雷达数据”确认已收到扫描帧。");
  } else {
    friendlyLightOutput("测试工具检查", "测试工具暂时没有响应。请先停止本次测试并刷新状态；仍失败请联系维护人员。");
  }
}

async function checkMaterialTopics() {
  await checkScanData(materialControls().scan_topic, friendlyMaterialOutput, "材质测试");
}

async function checkMaterialNodes() {
  const result = await apiGet("/api/nodes");
  if (result.returncode === 0) {
    friendlyMaterialOutput("测试工具检查", "测试工具可以响应。若仍无法测试，请点击“检查雷达数据”确认已收到扫描帧。");
  } else {
    friendlyMaterialOutput("测试工具检查", "测试工具暂时没有响应。请先停止本次测试并刷新状态；仍失败请联系维护人员。");
  }
}

async function checkIncidenceTopics() {
  await checkScanData(incidenceControls().scan_topic, friendlyIncidenceOutput, "入射角测试");
}

async function checkIncidenceNodes() {
  const result = await apiGet("/api/nodes");
  if (result.returncode === 0) {
    friendlyIncidenceOutput("测试工具检查", "测试工具可以响应。若仍无法测试，请点击“检查雷达数据”确认已收到扫描帧。");
  } else {
    friendlyIncidenceOutput("测试工具检查", "测试工具暂时没有响应。请先停止本次测试并刷新状态；仍失败请联系维护人员。");
  }
}

async function refreshReports() {
  const result = await apiGet("/api/reports");
  renderReports(result.reports || []);
}

async function refreshRangeReports() {
  const result = await apiGet("/api/range-reports");
  renderRangeReports(result.reports || []);
}

async function refreshNearReports() {
  const result = await apiGet("/api/near-blind-zone-reports");
  renderNearReports(result.reports || []);
}

async function refreshAngleReports() {
  const result = await apiGet("/api/angle-accuracy-reports");
  renderAngleReports(result.reports || []);
}

async function refreshLightReports() {
  const result = await apiGet("/api/light-robustness-reports");
  renderLightReports(result.reports || []);
}

async function refreshMaterialReports() {
  const result = await apiGet("/api/material-response-reports");
  renderMaterialReports(result.reports || []);
}

async function refreshIncidenceReports() {
  const result = await apiGet("/api/incidence-angle-reports");
  renderIncidenceReports(result.reports || []);
}

function ensureReportPicker(config) {
  const anchor = $(config.selectedId);
  const panel = anchor ? anchor.closest(".detail-panel") : null;
  if (!panel) {
    return null;
  }

  let picker = panel.querySelector(`[data-report-picker="${config.selectId}"]`);
  if (!picker) {
    picker = document.createElement("div");
    picker.className = "report-picker";
    picker.dataset.reportPicker = config.selectId;

    const label = document.createElement("label");
    label.className = "field report-picker-field";
    const title = document.createElement("span");
    title.textContent = "历史报告";
    const select = document.createElement("select");
    select.id = config.selectId;
    label.appendChild(title);
    label.appendChild(select);

    const button = document.createElement("button");
    button.className = "button secondary";
    button.type = "button";
    button.textContent = "刷新报告";

    picker.appendChild(label);
    picker.appendChild(button);

    const titleRow = panel.querySelector(".panel-title");
    if (titleRow && titleRow.nextSibling) {
      panel.insertBefore(picker, titleRow.nextSibling);
    } else {
      panel.prepend(picker);
    }
  }

  const select = picker.querySelector("select");
  const button = picker.querySelector("button");
  select.onchange = () => {
    if (select.value) {
      config.loadFn(select.value).catch(showError);
    }
  };
  button.onclick = () => config.refreshFn().catch(showError);
  return {picker, select, button};
}

function renderReportPicker(config) {
  const refs = ensureReportPicker(config);
  if (!refs) {
    return;
  }
  const reports = Array.isArray(config.reports) ? config.reports : [];
  const {select} = refs;
  select.innerHTML = "";

  if (!reports.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = config.emptyText || "暂无报告";
    select.appendChild(option);
    select.disabled = true;
    if (config.resetFn) {
      config.resetFn(config.emptyText || "暂无报告");
    }
    return;
  }

  select.disabled = false;
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "选择历史报告";
  select.appendChild(placeholder);

  reports.forEach((report) => {
    const option = document.createElement("option");
    option.value = report.run_id;
    option.textContent = config.labelFn(report);
    select.appendChild(option);
  });

  const activeId = config.activeIdFn ? config.activeIdFn() : null;
  const hasActive = reports.some((report) => report.run_id === activeId);
  select.value = hasActive ? activeId : "";
  if (activeId && !hasActive && config.resetFn) {
    config.resetFn("当前详情不在报告列表中，请重新选择报告或点击刷新。");
  }
}

function reportOptionLabel(report, statusText, detailText) {
  const pieces = [statusText, report.run_id, detailText].filter(Boolean);
  return pieces.join(" | ");
}

function resetGenericReportDetail(message) {
  state.activeReportId = null;
  state.activeReport = null;
  setText("selectedReport", "暂无报告");
  $("verdictPanel").innerHTML = "";
  $("resultTable").innerHTML = "";
  $("outputView").textContent = message || "暂无报告。";
}

const taskReportDetailMap = {
  range: {
    activeIdKey: "activeRangeReportId",
    activeReportKey: "activeRangeReport",
    selectedId: "rangeSelectedReport",
    verdictId: "rangeVerdictPanel",
    tableId: "rangeResultTable",
    outputId: "rangeOutputView",
  },
  near: {
    activeIdKey: "activeNearReportId",
    activeReportKey: "activeNearReport",
    selectedId: "nearSelectedReport",
    verdictId: "nearVerdictPanel",
    tableId: "nearResultTable",
    outputId: "nearOutputView",
  },
  angle: {
    activeIdKey: "activeAngleReportId",
    activeReportKey: "activeAngleReport",
    selectedId: "angleSelectedReport",
    verdictId: "angleVerdictPanel",
    tableId: "angleResultTable",
    outputId: "angleOutputView",
  },
  light: {
    activeIdKey: "activeLightReportId",
    activeReportKey: "activeLightReport",
    selectedId: "lightSelectedReport",
    verdictId: "lightVerdictPanel",
    tableId: "lightResultTable",
    outputId: "lightOutputView",
  },
  material: {
    activeIdKey: "activeMaterialReportId",
    activeReportKey: "activeMaterialReport",
    selectedId: "materialSelectedReport",
    verdictId: "materialVerdictPanel",
    tableId: "materialResultTable",
    outputId: "materialOutputView",
  },
  incidence: {
    activeIdKey: "activeIncidenceReportId",
    activeReportKey: "activeIncidenceReport",
    selectedId: "incidenceSelectedReport",
    verdictId: "incidenceVerdictPanel",
    tableId: "incidenceResultTable",
    outputId: "incidenceOutputView",
  },
};

function resetTaskReportDetail(task, message) {
  const config = taskReportDetailMap[task];
  if (!config) {
    return;
  }
  state[config.activeIdKey] = null;
  state[config.activeReportKey] = null;
  setText(config.selectedId, "暂无报告");
  $(config.verdictId).innerHTML = "";
  $(config.tableId).innerHTML = "";
  $(config.outputId).innerHTML = `<div class="empty">${escapeHtml(message || "暂无报告。")}</div>`;
}

function rangeReportAdvice(rows, verdict) {
  if (verdict.status === "PASS") {
    return "所有已测距离点均满足当前判定条件。";
  }
  if (!rows || !rows.length) {
    return "报告里没有可用于判定的距离结果，请重新运行测距流程。";
  }

  const invalidRows = rows.filter((row) => !isValidStatus(row.status));
  if (invalidRows.length) {
    return "存在距离点没有识别到有效目标。请确认目标板是否位于正前方、距离是否设置正确、目标板角度是否稳定。";
  }
  return "存在距离点误差超过当前通过条件。可检查目标板实际距离、雷达固定状态和目标识别区域内是否有其他障碍物。";
}

function renderRangeReportSummary(report) {
  const verdict = buildRangeVerdict(report);
  const rows = report.distance_rows || [];
  const summary = report.summary_status || {};
  const distanceCount = summary.distance_count ?? rows.length;
  const validCount = summary.valid_count ?? rows.filter((row) => isValidStatus(row.status)).length;
  const frameTotals = summaryFrameTotals(summary, rows);
  const statusClass = judgementClass(verdict.status);

  return `
    <div class="summary-hero ${statusClass}">
      <span>${judgementLabel(verdict.status)}</span>
      <strong>${escapeHtml(rangeReportAdvice(rows, verdict))}</strong>
    </div>
    <table class="summary-table">
      <tbody>
        <tr>
          <th>有效距离组</th>
          <td>${validCount}/${distanceCount}</td>
        </tr>
        <tr>
          <th>计划采集帧数</th>
          <td>${frameCountText(frameTotals.requested)}</td>
        </tr>
        <tr>
          <th>实际接收帧数</th>
          <td>${frameCountText(frameTotals.received)}</td>
        </tr>
        <tr>
          <th>当前页面复核条件</th>
          <td>采集完成率 = 100%；有效目标帧率（占接收帧） ≥ ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%；平均误差绝对值 ≤ ${formatNumber(verdict.config.mean_error_limit_m, 4)} m；P95绝对误差 ≤ ${formatNumber(verdict.config.p95_error_limit_m, 4)} m</td>
        </tr>
        <tr>
          <th>报告目录</th>
          <td>${escapeHtml(report.path || "--")}</td>
        </tr>
      </tbody>
    </table>
  `;
}

function nearReportAdvice(rows, verdict) {
  if (!rows || !rows.length) {
    return "报告里没有近距离结果，请重新运行盲区流程。";
  }

  const invalidRows = rows.filter((row) => !isValidStatus(row.status));
  if (invalidRows.length) {
    return "部分距离没有识别到目标，表格中会保留该距离点并显示说明。";
  }
  return "已完成近距离误差记录，查看下方表格即可对比每个距离点的测量误差。";
}

function renderNearReportSummary(report) {
  const rows = report.distance_rows || [];
  const summary = report.summary_status || {};
  const distanceCount = summary.distance_count ?? rows.length;
  const measuredSummary = buildNearMeasurementSummary(report);
  const frameTotals = summaryFrameTotals(summary, rows);
  const estimatedMinDistance = numberFromValue(summary.estimated_min_distance_m);

  return `
    <div class="summary-hero unknown">
      <span>误差记录</span>
      <strong>${escapeHtml(nearReportAdvice(rows))}</strong>
    </div>
    <table class="summary-table">
      <tbody>
        <tr>
          <th>已记录距离组</th>
          <td>${measuredSummary.measuredCount}/${distanceCount}</td>
        </tr>
        <tr>
          <th>估计最小稳定检测距离</th>
          <td>${estimatedMinDistance === null ? "当前报告未给出" : `${formatNumber(estimatedMinDistance, 3)} m`}</td>
        </tr>
        <tr>
          <th>平均绝对误差</th>
          <td>${measuredSummary.averageAbsError === null ? "--" : `${formatNumber(measuredSummary.averageAbsError, 4)} m`}（${measuredSummary.averageRelativeErrorPct === null ? "--" : `${formatNumber(measuredSummary.averageRelativeErrorPct, 2)}%`}）</td>
        </tr>
        <tr>
          <th>最大绝对误差</th>
          <td>${measuredSummary.maxAbsError === null ? "--" : `${formatNumber(measuredSummary.maxAbsError, 4)} m`}（${measuredSummary.maxRelativeErrorPct === null ? "--" : `${formatNumber(measuredSummary.maxRelativeErrorPct, 2)}%`}）</td>
        </tr>
        <tr>
          <th>计划采集帧数</th>
          <td>${frameCountText(frameTotals.requested)}</td>
        </tr>
        <tr>
          <th>实际接收帧数</th>
          <td>${frameCountText(frameTotals.received)}</td>
        </tr>
        <tr>
          <th>报告目录</th>
          <td>${escapeHtml(report.path || "--")}</td>
        </tr>
      </tbody>
    </table>
  `;
}

function angleReportAdvice(rows, verdict) {
  if (verdict.status === "PASS") {
    return "所有已测角度点均满足当前判定条件。";
  }
  if (!rows || !rows.length) {
    return "报告里没有可用于判定的角度结果，请重新运行角度流程。";
  }

  const invalidRows = rows.filter((row) => !isValidStatus(row.status));
  if (invalidRows.length) {
    return "存在角度点没有识别到有效目标。请确认目标板是否放到提示角度、距离是否保持一致、目标区域内是否有遮挡。";
  }
  return "存在角度点误差超过当前通过条件。可检查目标板角度摆放、距离保持和雷达固定状态。";
}

function renderAngleReportSummary(report) {
  const verdict = buildAngleVerdict(report);
  const rows = report.angle_rows || [];
  const summary = report.summary_status || {};
  const angleCount = summary.angle_count ?? rows.length;
  const validCount = summary.valid_count ?? rows.filter((row) => isValidStatus(row.status)).length;
  const frameTotals = summaryFrameTotals(summary, rows);
  const statusClass = judgementClass(verdict.status);

  return `
    <div class="summary-hero ${statusClass}">
      <span>${judgementLabel(verdict.status)}</span>
      <strong>${escapeHtml(angleReportAdvice(rows, verdict))}</strong>
    </div>
    <table class="summary-table">
      <tbody>
        <tr>
          <th>有效角度</th>
          <td>${validCount}/${angleCount}</td>
        </tr>
        <tr>
          <th>计划采集帧数</th>
          <td>${frameCountText(frameTotals.requested)}</td>
        </tr>
        <tr>
          <th>实际接收帧数</th>
          <td>${frameCountText(frameTotals.received)}</td>
        </tr>
        <tr>
          <th>当前页面复核条件</th>
          <td>采集完成率 = 100%；有效目标帧率（占接收帧） ≥ ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%；平均角度误差绝对值 ≤ ${formatNumber(verdict.config.mean_angle_error_limit_deg, 3)} deg；P95角度绝对误差 ≤ ${formatNumber(verdict.config.p95_angle_error_limit_deg, 3)} deg</td>
        </tr>
        <tr>
          <th>报告目录</th>
          <td>${escapeHtml(report.path || "--")}</td>
        </tr>
      </tbody>
    </table>
  `;
}

function lightReportAdvice(rows, verdict) {
  if (verdict.status === "PASS") {
    return "所有已测光照条件均满足当前判定条件。";
  }
  if (!rows || !rows.length) {
    return "报告里没有可用于判定的光照结果，请重新运行光照流程。";
  }

  const invalidRows = rows.filter((row) => !isValidStatus(row.status));
  if (invalidRows.length) {
    return "存在光照条件没有识别到有效目标。请确认目标板距离和方向保持不变、照度计读数已稳定、目标区域内没有遮挡。";
  }
  return "存在光照条件误差或异常帧比例超过当前通过条件。可检查光源稳定性、目标板反光情况、目标距离和雷达固定状态。";
}

function renderLightReportSummary(report) {
  const verdict = buildLightVerdict(report);
  const rows = report.light_rows || [];
  const summary = report.summary_status || {};
  const conditionCount = summary.condition_count ?? rows.length;
  const validCount = summary.valid_count ?? rows.filter((row) => isValidStatus(row.status)).length;
  const frameTotals = summaryFrameTotals(summary, rows);
  const runStatus = report.run_status || "UNKNOWN";
  const statusClass = dataStatusClass(runStatus);

  return `
    <div class="summary-hero ${statusClass}">
      <span>${dataStatusLabel(runStatus)}</span>
      <strong>${escapeHtml(dataStatusNote(report, lightReportAdvice(rows, verdict)))}</strong>
    </div>
    <table class="summary-table">
      <tbody>
        <tr>
          <th>可用光照</th>
          <td>${validCount}/${conditionCount}</td>
        </tr>
        <tr>
          <th>计划采集帧数</th>
          <td>${frameCountText(frameTotals.requested)}</td>
        </tr>
        <tr>
          <th>实际接收帧数</th>
          <td>${frameCountText(frameTotals.received)}</td>
        </tr>
        <tr>
          <th>当前页面参考阈值</th>
          <td>${referenceJudgementLabel(verdict.status)}；采集完成率 = 100%；有效目标帧率（占接收帧） ≥ ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%；平均误差绝对值 ≤ ${formatNumber(verdict.config.mean_error_limit_m, 4)} m；P95绝对误差 ≤ ${formatNumber(verdict.config.p95_error_limit_m, 4)} m；异常帧比例 ≤ ${formatNumber(verdict.config.abnormal_rate_limit_pct, 1)}%</td>
        </tr>
        <tr>
          <th>报告目录</th>
          <td>${escapeHtml(report.path || "--")}</td>
        </tr>
      </tbody>
    </table>
  `;
}

function materialReportAdvice(rows, verdict) {
  if (verdict.status === "PASS") {
    return "所有已测材料均满足当前判定条件。";
  }
  if (!rows || !rows.length) {
    return "本次没有形成有效结论。请先点击“检查雷达数据”，再复查目标板位置、材料设置和背景是否稳定。";
  }

  const invalidRows = rows.filter((row) => !isValidStatus(row.status));
  if (invalidRows.length) {
    const materialNames = invalidRows.slice(0, 3).map((row) => row.material_label || "未命名材料").join("、");
    return `存在材料没有稳定识别到目标：${materialNames}。请检查材料是否放错、透明/反光材料后方背景、表面是否脏污或强反光。`;
  }
  return "存在材料误差或异常数据比例超过当前通过条件。建议复查风险材料，并记录为材料适配风险。";
}

function renderMaterialReportSummary(report) {
  const verdict = buildMaterialVerdict(report);
  const rows = report.material_rows || [];
  const summary = report.summary_status || {};
  const materialCount = summary.material_count ?? rows.length;
  const validCount = summary.valid_count ?? rows.filter((row) => isValidStatus(row.status)).length;
  const frameTotals = summaryFrameTotals(summary, rows);
  const runStatus = report.run_status || "UNKNOWN";
  const statusClass = dataStatusClass(runStatus);
  const riskMaterials = rows
    .filter((row) => !isValidStatus(row.status) || numberFromValue(row.abnormal_frame_rate) > verdict.config.abnormal_rate_limit_pct / 100)
    .map((row) => row.material_label)
    .filter(Boolean)
    .slice(0, 5);

  return `
    <div class="summary-hero ${statusClass}">
      <span>${dataStatusLabel(runStatus)}</span>
      <strong>${escapeHtml(dataStatusNote(report, materialReportAdvice(rows, verdict)))}</strong>
    </div>
    <table class="summary-table">
      <tbody>
        <tr>
          <th>可用材料</th>
          <td>${validCount}/${materialCount}</td>
        </tr>
        <tr>
          <th>计划采集帧数</th>
          <td>${frameCountText(frameTotals.requested)}</td>
        </tr>
        <tr>
          <th>实际接收帧数</th>
          <td>${frameCountText(frameTotals.received)}</td>
        </tr>
        <tr>
          <th>风险材料</th>
          <td>${riskMaterials.length ? escapeHtml(riskMaterials.join("、")) : "未发现明显风险材料"}</td>
        </tr>
        <tr>
          <th>当前页面参考阈值</th>
          <td>${referenceJudgementLabel(verdict.status)}；采集完成率 = 100%；有效目标帧率（占接收帧） ≥ ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%；平均误差绝对值 ≤ ${formatNumber(verdict.config.mean_error_limit_m, 4)} m；P95绝对误差 ≤ ${formatNumber(verdict.config.p95_error_limit_m, 4)} m；异常数据比例 ≤ ${formatNumber(verdict.config.abnormal_rate_limit_pct, 1)}%</td>
        </tr>
        <tr>
          <th>报告目录</th>
          <td>${escapeHtml(report.path || "--")}</td>
        </tr>
      </tbody>
    </table>
  `;
}

function incidenceReportAdvice(rows, verdict) {
  if (verdict.status === "PASS") {
    return "所有已测入射角均满足当前判定条件。";
  }
  if (!rows || !rows.length) {
    return "本次没有形成有效结论。请先点击“检查雷达数据”，再复查目标板位置、入射角设置和目标距离。";
  }

  const invalidRows = rows.filter((row) => !isValidStatus(row.status));
  if (invalidRows.length) {
    const angles = invalidRows.slice(0, 4).map((row) => `${formatNumber(numberFromValue(row.actual_incidence_angle_deg), 1)} 度`).join("、");
    return `存在入射角没有稳定识别到目标：${angles}。请检查角度是否过大、旋转后目标中心是否偏离扫描平面、目标板是否太窄。`;
  }
  return "存在入射角误差或异常数据比例超过当前通过条件。建议复测高角度组，并评估使用边界。";
}

function renderIncidenceReportSummary(report) {
  const verdict = buildIncidenceVerdict(report);
  const rows = report.incidence_rows || [];
  const summary = report.summary_status || {};
  const angleCount = summary.angle_count ?? rows.length;
  const validCount = summary.valid_count ?? rows.filter((row) => isValidStatus(row.status)).length;
  const frameTotals = summaryFrameTotals(summary, rows);
  const runStatus = report.run_status || "UNKNOWN";
  const statusClass = dataStatusClass(runStatus);
  const riskAngles = rows
    .filter((row) => !isValidStatus(row.status) || numberFromValue(row.abnormal_frame_rate) > verdict.config.abnormal_rate_limit_pct / 100)
    .map((row) => numberFromValue(row.actual_incidence_angle_deg))
    .filter((value) => value !== null)
    .slice(0, 5)
    .map((value) => `${formatNumber(value, 1)} 度`);

  return `
    <div class="summary-hero ${statusClass}">
      <span>${dataStatusLabel(runStatus)}</span>
      <strong>${escapeHtml(dataStatusNote(report, incidenceReportAdvice(rows, verdict)))}</strong>
    </div>
    <table class="summary-table">
      <tbody>
        <tr>
          <th>可用角度</th>
          <td>${validCount}/${angleCount}</td>
        </tr>
        <tr>
          <th>计划采集帧数</th>
          <td>${frameCountText(frameTotals.requested)}</td>
        </tr>
        <tr>
          <th>实际接收帧数</th>
          <td>${frameCountText(frameTotals.received)}</td>
        </tr>
        <tr>
          <th>风险角度</th>
          <td>${riskAngles.length ? escapeHtml(riskAngles.join("、")) : "未发现明显风险角度"}</td>
        </tr>
        <tr>
          <th>当前页面参考阈值</th>
          <td>${referenceJudgementLabel(verdict.status)}；采集完成率 = 100%；有效目标帧率（占接收帧） ≥ ${formatNumber(verdict.config.valid_rate_limit_pct, 1)}%；平均误差绝对值 ≤ ${formatNumber(verdict.config.mean_error_limit_m, 4)} m；P95绝对误差 ≤ ${formatNumber(verdict.config.p95_error_limit_m, 4)} m；异常数据比例 ≤ ${formatNumber(verdict.config.abnormal_rate_limit_pct, 1)}%</td>
        </tr>
        <tr>
          <th>报告目录</th>
          <td>${escapeHtml(report.path || "--")}</td>
        </tr>
      </tbody>
    </table>
  `;
}

function rowTargetDistance(row, fallback = null) {
  return numberFromValue(firstDefined(
    row.true_distance_m,
    row.actual_target_distance_m,
    row.configured_target_distance_m,
    row.target_distance_m,
    fallback,
  ));
}

function frameErrorValueForTask(row, task) {
  if (task === "angle") {
    return numberFromValue(row.angle_error_deg);
  }
  return numberFromValue(row.error_m);
}

function chartUnitForTask(task) {
  return task === "angle" ? "deg" : "m";
}

function summaryRowsForTask(report, task) {
  if (Array.isArray(report.summary_rows)) {
    return report.summary_rows;
  }
  const map = {
    range: "distance_rows",
    near: "distance_rows",
    angle: "angle_rows",
    light: "light_rows",
    material: "material_rows",
    incidence: "incidence_rows",
  };
  const rows = report[map[task]] || [];
  return Array.isArray(rows) ? rows : [];
}

function reportGroupKey(row, fallbackIndex = 0) {
  const key = firstDefined(row.test_index, row.group_index, row.condition_index, fallbackIndex + 1);
  return String(key);
}

function pointLabelForTask(row, task, fallbackIndex = 0) {
  if (task === "range" || task === "near") {
    const distance = numberFromValue(row.true_distance_m);
    return distance === null ? `第 ${fallbackIndex + 1} 组距离` : `距离 ${formatNumber(distance, 3)} m`;
  }
  if (task === "angle") {
    const angle = numberFromValue(row.true_angle_deg);
    return angle === null ? `第 ${fallbackIndex + 1} 组角度` : `角度 ${formatNumber(angle, 1)} deg`;
  }
  if (task === "light") {
    const label = String(row.light_label || `第 ${fallbackIndex + 1} 组光照`).trim();
    const lux = numberFromValue(row.lux);
    return lux === null ? label : `${label}（${formatNumber(lux, 1)} lux）`;
  }
  if (task === "material") {
    return String(row.material_label || `第 ${fallbackIndex + 1} 组材料`).trim();
  }
  if (task === "incidence") {
    const planned = numberFromValue(row.planned_incidence_angle_deg);
    const actual = numberFromValue(row.actual_incidence_angle_deg);
    if (planned !== null && actual !== null && Math.abs(planned - actual) > 0.0005) {
      return `${formatNumber(actual, 1)} deg（设定 ${formatNumber(planned, 1)} deg）`;
    }
    const angle = actual ?? planned;
    return angle === null ? `第 ${fallbackIndex + 1} 组入射角` : `${formatNumber(angle, 1)} deg`;
  }
  return `第 ${fallbackIndex + 1} 组`;
}

function chartBasisForTask(row, task) {
  if (task === "angle") {
    return 180;
  }
  return rowTargetDistance(row);
}

function buildPointChartGroups(report, task) {
  const frameRows = Array.isArray(report.frame_rows) ? report.frame_rows : [];
  const summaryRows = summaryRowsForTask(report, task);
  const groups = new Map();

  summaryRows.forEach((row, index) => {
    const key = reportGroupKey(row, index);
    groups.set(key, {
      key,
      label: pointLabelForTask(row, task, index),
      summary: row,
      frames: [],
      order: index,
    });
  });

  frameRows.forEach((row, index) => {
    const key = reportGroupKey(row, index);
    if (!groups.has(key)) {
      groups.set(key, {
        key,
        label: pointLabelForTask(row, task, groups.size),
        summary: null,
        frames: [],
        order: groups.size,
      });
    }
    groups.get(key).frames.push(row);
  });

  return [...groups.values()].sort((left, right) => left.order - right.order);
}

function meanValue(values) {
  const finiteValues = values.filter((value) => Number.isFinite(value));
  if (!finiteValues.length) {
    return null;
  }
  const mean = finiteValues.reduce((total, value) => total + value, 0) / finiteValues.length;
  return Number.isFinite(mean) ? mean : null;
}

function sigmaValue(values, mean) {
  if (!values.length || mean === null) {
    return null;
  }
  const finiteValues = values.filter((value) => Number.isFinite(value));
  if (!finiteValues.length) {
    return null;
  }
  const variance = finiteValues.reduce((total, value) => total + ((value - mean) ** 2), 0) / finiteValues.length;
  const sigma = Math.sqrt(variance);
  return Number.isFinite(sigma) ? sigma : null;
}

function signedChartRange(values, mean, sigma) {
  const candidates = [...values.filter((value) => Number.isFinite(value)), 0];
  if (mean !== null && sigma !== null) {
    candidates.push(mean - sigma, mean + sigma);
  }
  const finiteCandidates = candidates.filter((value) => Number.isFinite(value));
  if (!finiteCandidates.length) {
    return {min: -1, max: 1};
  }
  let minValue = Math.min(...finiteCandidates);
  let maxValue = Math.max(...finiteCandidates);
  if (Math.abs(maxValue - minValue) < 1e-9) {
    const pad = Math.max(Math.abs(maxValue) * 0.5, 0.01);
    minValue -= pad;
    maxValue += pad;
  }
  const padding = (maxValue - minValue) * 0.12;
  return {
    min: minValue - padding,
    max: maxValue + padding,
  };
}

function chartTickLabel(value) {
  const absValue = Math.abs(value);
  if (absValue >= 100) {
    return formatNumber(value, 1);
  }
  if (absValue >= 10) {
    return formatNumber(value, 2);
  }
  return formatNumber(value, 4);
}

function chartAxisTitle(unit) {
  return unit === "deg" ? "有符号角度误差（deg）" : `有符号距离误差（${unit}）`;
}

function renderErrorSigmaSvg(values, unit) {
  const width = 1040;
  const height = 300;
  const mean = meanValue(values);
  const sigma = sigmaValue(values, mean);
  const range = signedChartRange(values, mean, sigma);
  const ticks = [range.min, 0, range.max].filter((value, index, arr) => (
    index === arr.findIndex((candidate) => Math.abs(candidate - value) < 1e-9)
  ));
  const tickLabels = ticks.map((tick) => chartTickLabel(tick));
  const longestTickLength = Math.max(chartAxisTitle(unit).length + 2, ...tickLabels.map((label) => label.length));
  const left = Math.min(168, Math.max(96, Math.ceil(longestTickLength * 8) + 34));
  const right = 34;
  const top = 34;
  const bottom = 62;
  const chartWidth = width - left - right;
  const chartHeight = height - top - bottom;
  const ySpan = range.max - range.min;
  const toX = (index) => left + (values.length === 1 ? chartWidth / 2 : index / (values.length - 1) * chartWidth);
  const toY = (value) => top + (1 - ((value - range.min) / ySpan)) * chartHeight;
  const points = values.map((value, index) => ({x: toX(index), y: toY(value), value}));
  const polyline = points.map((point) => `${formatNumber(point.x, 2)},${formatNumber(point.y, 2)}`).join(" ");
  const zeroY = toY(0);
  const meanY = mean === null ? null : toY(mean);
  const sigmaTop = mean !== null && sigma !== null ? toY(mean + sigma) : null;
  const sigmaBottom = mean !== null && sigma !== null ? toY(mean - sigma) : null;
  const sigmaBand = sigmaTop !== null && sigmaBottom !== null
    ? `<rect x="${left}" y="${Math.min(sigmaTop, sigmaBottom)}" width="${chartWidth}" height="${Math.abs(sigmaBottom - sigmaTop)}" class="trend-sigma-area"></rect>`
    : "";
  const sampleEvery = Math.max(1, Math.ceil(points.length / 36));
  const xTickIndexes = [...new Set([0, Math.floor((values.length - 1) / 2), values.length - 1])]
    .filter((index) => index >= 0 && index < values.length);

  return `
    <svg class="trend-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="逐帧有符号误差和 1σ 标准差区间">
      <title>逐帧有符号误差曲线，绿色区域表示均值正负 1σ 标准差</title>
      <rect x="0" y="0" width="${width}" height="${height}" rx="8"></rect>
      <text x="${left}" y="18" text-anchor="start" class="trend-axis-title">${chartAxisTitle(unit)}</text>
      ${ticks.map((tick, index) => {
        const y = toY(tick);
        return `
          <line x1="${left}" y1="${y}" x2="${width - right}" y2="${y}" class="trend-grid-line"></line>
          <text x="${left - 12}" y="${y + 4}" text-anchor="end">${tickLabels[index]}</text>
        `;
      }).join("")}
      ${xTickIndexes.map((frameIndex) => {
        const x = toX(frameIndex);
        return `
          <line x1="${x}" y1="${top}" x2="${x}" y2="${height - bottom}" class="trend-x-grid-line"></line>
          <text x="${x}" y="${height - bottom + 22}" text-anchor="middle" class="trend-frame-label">第 ${frameIndex + 1} 帧</text>
        `;
      }).join("")}
      ${sigmaBand}
      <line x1="${left}" y1="${zeroY}" x2="${width - right}" y2="${zeroY}" class="trend-zero-line"></line>
      ${meanY === null ? "" : `<line x1="${left}" y1="${meanY}" x2="${width - right}" y2="${meanY}" class="trend-mean-line"></line>`}
      <line x1="${left}" y1="${height - bottom}" x2="${width - right}" y2="${height - bottom}" class="trend-axis"></line>
      <polyline points="${polyline}" class="trend-line"></polyline>
      ${points.filter((_, index) => index % sampleEvery === 0).map((point, index) => (
        `<circle cx="${formatNumber(point.x, 2)}" cy="${formatNumber(point.y, 2)}" r="2.2"><title>第 ${index * sampleEvery + 1} 帧：误差 ${formatNumber(point.value, 4)} ${unit}</title></circle>`
      )).join("")}
      <text x="${left}" y="${height - 12}" text-anchor="start">采集帧顺序</text>
      <text x="${width - right}" y="${height - 12}" text-anchor="end">共 ${values.length} 帧</text>
    </svg>
  `;
}

function renderZoomableChart(values, unit) {
  const mean = meanValue(values);
  const sigma = sigmaValue(values, mean);
  const range = signedChartRange(values, mean, sigma);
  const valueText = (value) => value === null ? "--" : `${chartTickLabel(value)} ${unit}`;
  return `
    <div class="chart-visual" data-chart-zoom="1">
      <div class="chart-toolbar">
        <span class="chart-toolbar-label">逐帧有符号误差</span>
        <div class="chart-zoom-controls" aria-label="图表缩放">
          <span class="chart-zoom-caption">缩放</span>
          <button class="chart-tool-button" type="button" data-chart-zoom-action="out" title="缩小图表" aria-label="缩小图表" disabled>-</button>
          <button class="chart-tool-button" type="button" data-chart-zoom-action="in" title="放大图表" aria-label="放大图表">+</button>
          <button class="chart-tool-button chart-tool-reset" type="button" data-chart-zoom-action="reset" title="恢复适应宽度" aria-label="恢复适应宽度" disabled>适应宽度</button>
          <span class="chart-zoom-value" data-chart-zoom-value>100%</span>
        </div>
      </div>
      <div class="chart-reference-row">
        <span>${chartAxisTitle(unit)}</span>
        <span>显示范围 ${chartTickLabel(range.min)} 至 ${chartTickLabel(range.max)} ${unit}</span>
        <span>平均值 ${valueText(mean)}</span>
        <span>1σ 标准差 ${valueText(sigma)}</span>
      </div>
      <div class="chart-legend" aria-label="图例">
        <span><i class="legend-line legend-error"></i>有符号误差</span>
        <span><i class="legend-line legend-mean"></i>平均值</span>
        <span><i class="legend-line legend-zero"></i>零误差</span>
        <span><i class="legend-band"></i>波动范围（均值上下 1 个标准差）</span>
      </div>
      <div class="chart-viewport" tabindex="0" aria-label="逐帧误差图，放大后可横向滚动查看">
        <div class="chart-canvas" data-chart-canvas>
          ${renderErrorSigmaSvg(values, unit)}
        </div>
      </div>
      <div class="chart-hint">可在图表区域横向滚动查看更多帧；放大后可查看细节。</div>
    </div>
  `;
}

function nextReportChartZoom(currentZoom, direction) {
  if (direction > 0) {
    return reportChartZoomLevels.find((level) => level > currentZoom + 0.001) || reportChartZoomLevels[reportChartZoomLevels.length - 1];
  }
  for (let index = reportChartZoomLevels.length - 1; index >= 0; index -= 1) {
    if (reportChartZoomLevels[index] < currentZoom - 0.001) {
      return reportChartZoomLevels[index];
    }
  }
  return reportChartZoomLevels[0];
}

function setReportChartZoom(chart, zoom) {
  if (!chart) {
    return;
  }
  const minZoom = reportChartZoomLevels[0];
  const maxZoom = reportChartZoomLevels[reportChartZoomLevels.length - 1];
  const nextZoom = Math.min(maxZoom, Math.max(minZoom, zoom));
  const previousZoom = numberFromValue(chart.dataset.chartZoom) || minZoom;
  const viewport = chart.querySelector(".chart-viewport");
  const canvas = chart.querySelector("[data-chart-canvas]");
  if (!canvas) {
    return;
  }

  const centerRatio = viewport && viewport.scrollWidth > viewport.clientWidth
    ? (viewport.scrollLeft + viewport.clientWidth / 2) / viewport.scrollWidth
    : 0.5;
  chart.dataset.chartZoom = String(nextZoom);
  canvas.style.width = `${nextZoom * 100}%`;

  const label = chart.querySelector("[data-chart-zoom-value]");
  if (label) {
    label.textContent = `${Math.round(nextZoom * 100)}%`;
  }

  const zoomOutButton = chart.querySelector("[data-chart-zoom-action='out']");
  const zoomInButton = chart.querySelector("[data-chart-zoom-action='in']");
  const resetButton = chart.querySelector("[data-chart-zoom-action='reset']");
  if (zoomOutButton) {
    zoomOutButton.disabled = nextZoom <= minZoom + 0.001;
  }
  if (zoomInButton) {
    zoomInButton.disabled = nextZoom >= maxZoom - 0.001;
  }
  if (resetButton) {
    resetButton.disabled = Math.abs(nextZoom - minZoom) < 0.001;
  }

  if (viewport && Math.abs(previousZoom - nextZoom) > 0.001) {
    requestAnimationFrame(() => {
      const targetCenter = viewport.scrollWidth * centerRatio;
      viewport.scrollLeft = Math.max(0, targetCenter - viewport.clientWidth / 2);
    });
  }
}

function handleReportChartZoom(event) {
  const button = event.target.closest(".chart-visual [data-chart-zoom-action]");
  if (!button) {
    return;
  }
  const chart = button.closest(".chart-visual[data-chart-zoom]");
  if (!chart) {
    return;
  }

  event.preventDefault();
  const currentZoom = numberFromValue(chart.dataset.chartZoom) || reportChartZoomLevels[0];
  const action = button.dataset.chartZoomAction;
  if (action === "reset") {
    setReportChartZoom(chart, reportChartZoomLevels[0]);
  } else if (action === "in") {
    setReportChartZoom(chart, nextReportChartZoom(currentZoom, 1));
  } else if (action === "out") {
    setReportChartZoom(chart, nextReportChartZoom(currentZoom, -1));
  }
}

function pointChartStats(values, basis, unit) {
  const mean = meanValue(values);
  const sigma = sigmaValue(values, mean);
  const absValues = values.map((value) => Math.abs(value));
  const sortedAbs = [...absValues].sort((left, right) => left - right);
  const meanAbs = meanValue(absValues);
  const p95Abs = percentile(sortedAbs, 0.95);
  const maxAbs = absValues.length ? Math.max(...absValues) : null;
  const percent = meanAbs !== null && Number.isFinite(basis) && basis > 0
    ? `${formatNumber(meanAbs / basis * 100, 2)}%`
    : "--";

  return `
    <div class="chart-stat-grid">
      <span>平均误差 ${mean === null ? "--" : `${formatNumber(mean, 4)} ${unit}`}</span>
      <span>1σ标准差 ${sigma === null ? "--" : `${formatNumber(sigma, 4)} ${unit}`}</span>
      <span>P95绝对误差 ${p95Abs === null ? "--" : `${formatNumber(p95Abs, 4)} ${unit}`}</span>
      <span>最大绝对误差 ${maxAbs === null ? "--" : `${formatNumber(maxAbs, 4)} ${unit}`}</span>
      <span>平均相对误差 ${percent}</span>
      <span>有效帧 ${values.length}</span>
    </div>
  `;
}

function groupFrameChartData(group, task) {
  const values = [];
  let skipped = 0;
  group.frames.forEach((row) => {
    const value = frameErrorValueForTask(row, task);
    if (Number.isFinite(value) && Math.abs(value) <= reportChartMaxAbsValue) {
      values.push(value);
    } else {
      skipped += 1;
    }
  });
  return {values, skipped};
}

function groupSummaryText(group, values, task) {
  const summary = group.summary || {};
  const validFrames = numberFromValue(summary.valid_frames);
  const receivedFrames = numberFromValue(summary.received_frames);
  const validRate = numberFromValue(summary.valid_frame_rate);
  const rateText = validRate === null
    ? (receivedFrames ? `${validFrames ?? values.length}/${receivedFrames}` : `${values.length} 帧`)
    : `${formatNumber(validRate * 100, 1)}% 有效帧`;
  const unit = chartUnitForTask(task);
  const meanAbs = meanValue(values.map((value) => Math.abs(value)));
  return `${rateText}，平均绝对误差 ${meanAbs === null ? "--" : `${formatNumber(meanAbs, 4)} ${unit}`}`;
}

function renderReportCharts(report, task) {
  const groups = buildPointChartGroups(report, task);
  const loadedRows = numberFromValue(report.frame_rows_loaded) ?? (Array.isArray(report.frame_rows) ? report.frame_rows.length : 0);
  const totalRows = numberFromValue(report.frame_rows_total) ?? loadedRows;
  const frameEvidenceText = totalRows === loadedRows
    ? `已读取 ${formatNumber(loadedRows, 0)} 条逐帧数据`
    : `已读取 ${formatNumber(loadedRows, 0)}/${formatNumber(totalRows, 0)} 条逐帧数据`;
  const titleMap = {
    range: "按距离点查看逐帧误差",
    near: "按近距离点查看逐帧误差",
    angle: "按角度点查看逐帧误差",
    light: "按光照条件查看逐帧误差",
    material: "按材料查看逐帧误差",
    incidence: "按入射角查看逐帧误差",
  };
  if (!groups.length) {
    return `
      <section class="chart-panel empty-chart">
        <div class="panel-title compact-title">
          <h3>${titleMap[task] || "逐帧误差图"}</h3>
          <span>没有测试点</span>
        </div>
        <div class="notice quiet">当前报告没有可用于分组的测试点数据。请确认测试已完成并点击“刷新报告”。</div>
      </section>
    `;
  }
  const groupCharts = groups.map((group) => ({
    group,
    ...groupFrameChartData(group, task),
  }));
  const drawableGroupCount = groupCharts.filter((item) => item.values.length).length;
  const skippedTotal = groupCharts.reduce((total, item) => total + item.skipped, 0);
  if (!drawableGroupCount) {
    const reason = loadedRows > 0
      ? `当前报告读取了 ${formatNumber(loadedRows, 0)} 条逐帧数据，但没有找到可绘制的有效误差值。`
      : "当前报告没有读取到逐帧误差数据。";
    const skippedText = skippedTotal > 0 ? ` 已跳过 ${formatNumber(skippedTotal, 0)} 条不可绘制数据。` : "";
    return `
      <section class="chart-panel empty-chart">
        <div class="panel-title compact-title">
          <h3>${titleMap[task] || "逐帧误差图"}</h3>
          <span>没有可绘制数据</span>
        </div>
        <div class="notice quiet">${reason}${skippedText}请确认测试已完成，并点击“刷新报告”。</div>
      </section>
    `;
  }

  return `
    <section class="chart-panel">
      <div class="panel-title compact-title">
        <h3>${titleMap[task] || "逐帧误差图"}</h3>
        <span>每个距离/角度/条件对应一张图，绿色区域表示均值 ± 1 个标准差；${frameEvidenceText}</span>
      </div>
      <div class="point-chart-list">
        ${groupCharts.map(({group, values, skipped}, index) => {
          const unit = chartUnitForTask(task);
          const basis = chartBasisForTask(group.summary || group.frames[0] || {}, task);
          const open = index === 0 ? " open" : "";
          const skippedNotice = skipped > 0
            ? `<div class="chart-data-note">已跳过 ${formatNumber(skipped, 0)} 条不可绘制数据。</div>`
            : "";
          const body = values.length
            ? `${renderZoomableChart(values, unit)}${skippedNotice}${pointChartStats(values, basis, unit)}`
            : `<div class="point-chart-empty">该测试点没有可绘制的逐帧误差。可能原因：逐帧文件缺少该组数据，或该组没有有效目标帧。若测试刚完成，请点击“刷新报告”。</div>`;
          return `
            <details class="point-chart-card"${open}>
              <summary>
                <strong>${escapeHtml(group.label)}</strong>
                <span>${escapeHtml(groupSummaryText(group, values, task))}</span>
              </summary>
              <div class="point-chart-body">
                ${body}
              </div>
            </details>
          `;
        }).join("")}
      </div>
    </section>
  `;
}

function syncReportPickerValue(selectId, runId) {
  const select = $(selectId);
  if (select && runId && Array.from(select.options).some((option) => option.value === runId)) {
    select.value = runId;
  }
}

async function loadReport(runId) {
  const report = await apiGet(`/api/reports/${encodeURIComponent(runId)}`);
  state.activeReportId = runId;
  state.activeReport = report;
  syncReportPickerValue("reportSelect", runId);
  setText("selectedReport", runId);
  renderVerdictPanel(report);
  renderResultTable(report.table || []);
  $("outputView").textContent = report.summary || "该目录下没有 summary.md。";
}

async function loadRangeReport(runId) {
  const report = await apiGet(`/api/range-reports/${encodeURIComponent(runId)}`);
  state.activeRangeReportId = runId;
  state.activeRangeReport = report;
  syncReportPickerValue("rangeReportSelect", runId);
  setText("rangeSelectedReport", runId);
  renderRangeVerdictPanel(report);
  renderRangeResultTable(report.distance_rows || []);
  $("rangeOutputView").innerHTML = renderRangeReportSummary(report) + renderReportCharts(report, "range");
}

async function loadNearReport(runId) {
  const report = await apiGet(`/api/near-blind-zone-reports/${encodeURIComponent(runId)}`);
  state.activeNearReportId = runId;
  state.activeNearReport = report;
  syncReportPickerValue("nearReportSelect", runId);
  setText("nearSelectedReport", runId);
  renderNearVerdictPanel(report);
  renderNearResultTable(report.distance_rows || []);
  $("nearOutputView").innerHTML = renderNearReportSummary(report) + renderReportCharts(report, "near");
}

async function loadAngleReport(runId) {
  const report = await apiGet(`/api/angle-accuracy-reports/${encodeURIComponent(runId)}`);
  state.activeAngleReportId = runId;
  state.activeAngleReport = report;
  syncReportPickerValue("angleReportSelect", runId);
  setText("angleSelectedReport", runId);
  renderAngleVerdictPanel(report);
  renderAngleResultTable(report.angle_rows || []);
  $("angleOutputView").innerHTML = renderAngleReportSummary(report) + renderReportCharts(report, "angle");
}

async function loadLightReport(runId) {
  const report = await apiGet(`/api/light-robustness-reports/${encodeURIComponent(runId)}`);
  state.activeLightReportId = runId;
  state.activeLightReport = report;
  syncReportPickerValue("lightReportSelect", runId);
  setText("lightSelectedReport", runId);
  renderLightVerdictPanel(report);
  renderLightResultTable(report.light_rows || []);
  $("lightOutputView").innerHTML = renderLightReportSummary(report) + renderReportCharts(report, "light");
}

async function loadMaterialReport(runId) {
  const report = await apiGet(`/api/material-response-reports/${encodeURIComponent(runId)}`);
  state.activeMaterialReportId = runId;
  state.activeMaterialReport = report;
  syncReportPickerValue("materialReportSelect", runId);
  setText("materialSelectedReport", runId);
  renderMaterialVerdictPanel(report);
  renderMaterialResultTable(report.material_rows || []);
  $("materialOutputView").innerHTML = renderMaterialReportSummary(report) + renderReportCharts(report, "material");
}

async function loadIncidenceReport(runId) {
  const report = await apiGet(`/api/incidence-angle-reports/${encodeURIComponent(runId)}`);
  state.activeIncidenceReportId = runId;
  state.activeIncidenceReport = report;
  syncReportPickerValue("incidenceReportSelect", runId);
  setText("incidenceSelectedReport", runId);
  renderIncidenceVerdictPanel(report);
  renderIncidenceResultTable(report.incidence_rows || []);
  $("incidenceOutputView").innerHTML = renderIncidenceReportSummary(report) + renderReportCharts(report, "incidence");
}

function niceRangeCeil(value) {
  if (!Number.isFinite(value) || value <= 0) {
    return 1;
  }
  const exponent = Math.floor(Math.log10(value));
  const base = value / (10 ** exponent);
  const steps = [1, 1.5, 2, 3, 5, 7.5, 10];
  const step = steps.find((candidate) => base <= candidate) || 10;
  return step * (10 ** exponent);
}

function percentile(sortedValues, ratio) {
  if (!sortedValues.length) {
    return null;
  }
  if (sortedValues.length === 1) {
    return sortedValues[0];
  }

  const position = (sortedValues.length - 1) * ratio;
  const lower = Math.floor(position);
  const upper = Math.ceil(position);
  const weight = position - lower;
  return sortedValues[lower] * (1 - weight) + sortedValues[upper] * weight;
}

function radiansToDegrees(angleRad) {
  return angleRad * 180 / Math.PI;
}

function normalizeDegrees(angleDeg) {
  const normalized = angleDeg % 360;
  return normalized < 0 ? normalized + 360 : normalized;
}

function scanAngleGeometry(sample) {
  const ranges = sample && Array.isArray(sample.ranges) ? sample.ranges : [];
  const angleMin = Number.isFinite(sample && sample.angle_min) ? sample.angle_min : 0;
  const angleMax = Number.isFinite(sample && sample.angle_max) ? sample.angle_max : null;
  const angleIncrement = Number.isFinite(sample && sample.angle_increment) ? sample.angle_increment : 0;
  const pointCount = ranges.length;

  if (pointCount <= 0) {
    return null;
  }

  const declaredDelta = angleMax !== null ? angleMax - angleMin : null;
  const direction = declaredDelta !== null && declaredDelta !== 0
    ? Math.sign(declaredDelta)
    : (angleIncrement < 0 ? -1 : 1);
  const incrementSpan = Math.abs(angleIncrement) * Math.max(pointCount - 1, 0);
  const declaredSpan = declaredDelta !== null ? Math.abs(declaredDelta) : 0;
  const fullCircleTolerance = Math.max(Math.abs(angleIncrement) * 2, Math.PI / 90);
  const metadataMismatch = declaredSpan > 0
    && incrementSpan > 0
    && Math.abs(incrementSpan - declaredSpan) > fullCircleTolerance;
  const declaredFullCircle = declaredSpan >= Math.PI * 2 - fullCircleTolerance;
  const span = Math.min(declaredSpan > 0 ? declaredSpan : incrementSpan, Math.PI * 2);
  const displayStep = Number.isFinite(angleIncrement) ? angleIncrement : 0;
  const endAngle = pointCount > 1 && displayStep
    ? angleMin + displayStep * (pointCount - 1)
    : (angleMax !== null ? angleMax : angleMin);
  const centerAngle = angleMin + (endAngle - angleMin) / 2;

  return {
    startAngle: angleMin,
    endAngle,
    centerAngle,
    direction,
    span,
    pointCount,
    displayStep,
    fullCircle: declaredFullCircle || span >= Math.PI * 2 - fullCircleTolerance,
    declaredSpan,
    incrementSpan,
    metadataMismatch,
  };
}

function scanDisplayAngle(geometry, index) {
  if (!geometry) {
    return 0;
  }
  return geometry.startAngle + geometry.displayStep * index;
}

function scanAngleText(angleRad) {
  return `${formatNumber(normalizeDegrees(radiansToDegrees(angleRad)), 1)} deg`;
}

function scanFovLabel(geometry) {
  if (!geometry || !Number.isFinite(geometry.span)) {
    return "显示模式：--";
  }
  if (geometry.metadataMismatch) {
    return `显示模式：按原始角度显示（点数推算 ${formatNumber(radiansToDegrees(geometry.incrementSpan), 1)} deg）`;
  }
  if (geometry.fullCircle) {
    return "显示模式：全向雷达图";
  }

  const spanDeg = formatNumber(radiansToDegrees(geometry.span), 1);
  return `显示模式：雷达图（当前角度范围 ${spanDeg} deg）`;
}

function scanCanvasPoint(cx, cy, angle, radius) {
  return {
    x: cx - Math.sin(angle) * radius,
    y: cy - Math.cos(angle) * radius,
  };
}

function drawScanCoverage(ctx, cx, cy, radius, geometry) {
  if (!geometry || geometry.fullCircle || !Number.isFinite(geometry.span) || geometry.span <= 0) {
    return;
  }

  const steps = Math.max(10, Math.min(96, Math.ceil(radiansToDegrees(geometry.span) / 3)));
  ctx.save();
  ctx.beginPath();
  ctx.moveTo(cx, cy);
  for (let i = 0; i <= steps; i += 1) {
    const angle = geometry.startAngle + geometry.direction * geometry.span * i / steps;
    const point = scanCanvasPoint(cx, cy, angle, radius);
    ctx.lineTo(point.x, point.y);
  }
  ctx.closePath();
  ctx.fillStyle = "rgba(31, 95, 191, 0.07)";
  ctx.fill();

  ctx.strokeStyle = "rgba(31, 95, 191, 0.22)";
  ctx.lineWidth = 1.5;
  for (const angle of [geometry.startAngle, geometry.endAngle]) {
    const point = scanCanvasPoint(cx, cy, angle, radius);
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(point.x, point.y);
    ctx.stroke();
  }
  ctx.restore();
}

function drawScanAngleTicks(ctx, cx, cy, radius, geometry) {
  if (!geometry || geometry.pointCount <= 1 || !Number.isFinite(geometry.span)) {
    return;
  }

  const tickStep = Math.max(1, Math.ceil(geometry.pointCount / 160));
  ctx.save();
  ctx.strokeStyle = "rgba(91, 118, 155, 0.18)";
  ctx.lineWidth = 1;
  for (let i = 0; i < geometry.pointCount; i += tickStep) {
    const angle = scanDisplayAngle(geometry, i);
    const outer = scanCanvasPoint(cx, cy, angle, radius);
    const inner = scanCanvasPoint(cx, cy, angle, radius * 0.975);
    ctx.beginPath();
    ctx.moveTo(inner.x, inner.y);
    ctx.lineTo(outer.x, outer.y);
    ctx.stroke();
  }
  ctx.restore();
}

function scanDrawablePoints(sample, geometry) {
  const ranges = sample.ranges || [];
  const rangeMin = Number.isFinite(sample.range_min) ? sample.range_min : 0;
  const rangeMax = Number.isFinite(sample.range_max) ? sample.range_max : Infinity;
  const points = [];

  for (let i = 0; i < ranges.length; i += 1) {
    const distance = Number(ranges[i]);
    if (!Number.isFinite(distance) || distance <= 0 || distance < rangeMin || distance > rangeMax) {
      continue;
    }

    points.push({
      index: i,
      angle: geometry ? scanDisplayAngle(geometry, i) : 0,
      distance,
    });
  }

  return points;
}

function scanDisplayRange(points, forcedDisplayRange = null) {
  const values = points.map((point) => point.distance).sort((left, right) => left - right);
  if (!values.length) {
    const emptyDisplayRange = Number.isFinite(forcedDisplayRange) && forcedDisplayRange > 0
      ? forcedDisplayRange
      : null;
    return {
      displayRange: emptyDisplayRange,
      clippedCount: 0,
      pointCount: 0,
      minFinite: null,
      maxFinite: null,
    };
  }

  const robustMax = values.length >= 25
    ? percentile(values, 0.98)
    : values[values.length - 1];
  const displayRange = Number.isFinite(forcedDisplayRange) && forcedDisplayRange > 0
    ? forcedDisplayRange
    : niceRangeCeil(Math.max(robustMax * 1.12, values[0] * 1.8));
  const clippedCount = values.filter((value) => value > displayRange).length;
  return {
    displayRange,
    clippedCount,
    pointCount: values.length,
    minFinite: values[0],
    maxFinite: values[values.length - 1],
  };
}

function resetScanMeta(scaleText) {
  setText("scanFrame", "坐标：--");
  setText("scanPoints", "总点数：--");
  setText("scanFinite", "有效测距：--");
  setText("scanFov", "显示模式：--");
  setText("scanScale", scaleText || "显示半径：--");
  setText("scanUpdatedAt", "数据距今：--");
}

function scanAgeLabel(sample) {
  const age = Number(sample && sample.age_s);
  if (!Number.isFinite(age)) {
    return "--";
  }
  if (age < 1) {
    return `${formatNumber(age, 1)} 秒`;
  }
  return `${formatNumber(age, 1)} 秒`;
}

function scanReturnRateText(points, geometry) {
  if (!geometry || geometry.pointCount <= 0) {
    return "";
  }

  return `，有效回波率 ${formatNumber(points.length / geometry.pointCount * 100, 1)}%`;
}

function updateScanMeta(sample, scale, geometry, points) {
  setText("scanFrame", `坐标：${sample.frame_id || "--"}`);
  setText("scanPoints", `总点数：${sample.point_count ?? "--"}`);
  setText("scanFov", scanFovLabel(geometry));
  const receivedAt = Number(sample.received_at);
  const timeText = Number.isFinite(receivedAt)
    ? new Date(receivedAt * 1000).toLocaleTimeString("zh-CN", {hour12: false})
    : "--";
  setText("scanUpdatedAt", `数据距今：${scanAgeLabel(sample)}（${timeText}）`);

  if (!scale || !Number.isFinite(scale.displayRange)) {
    setText("scanFinite", `有效回波：${sample.finite_count ?? "--"}/${geometry ? geometry.pointCount : "--"}`);
    setText("scanScale", "显示半径：--");
    return;
  }

  const minText = formatNumber(scale.minFinite, 3);
  const maxText = formatNumber(scale.maxFinite, 3);
  const clippedText = scale.clippedCount > 0
    ? `，${scale.clippedCount} 个远点贴在外圈`
    : "";
  setText("scanFinite", `有效回波：${points.length}/${geometry ? geometry.pointCount : "--"}${scanReturnRateText(points, geometry)}，距离 ${minText}-${maxText} 米`);
  setText("scanScale", `显示半径：${formatNumber(scale.displayRange, 3)} 米${clippedText}`);
}

function drawScanDelayOverlay(ctx, w, h, sample) {
  const age = Number(sample && sample.age_s);
  if (!Number.isFinite(age) || age <= 1.5) {
    return;
  }

  ctx.save();
  ctx.fillStyle = "rgba(178, 58, 58, 0.90)";
  ctx.fillRect(18, 18, 220, 42);
  ctx.fillStyle = "#ffffff";
  ctx.font = "15px Arial";
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.fillText(`数据延迟 ${formatNumber(age, 1)} 秒`, 32, 39);
  ctx.restore();
}

function drawSparseReturnHint(ctx, w, points, geometry) {
  if (!geometry || !points.length || geometry.pointCount <= 0) {
    return;
  }

  const ratio = points.length / geometry.pointCount;
  if (ratio >= 0.35) {
    return;
  }

  ctx.save();
  ctx.fillStyle = "rgba(255, 255, 255, 0.88)";
  ctx.strokeStyle = "rgba(216, 224, 234, 0.95)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.rect(16, 16, Math.min(360, w - 32), 42);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = "#5b6a7f";
  ctx.font = "13px Arial";
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.fillText("按原始扫描角度显示；空白处表示本帧该方向无有效回波", 30, 37);
  ctx.restore();
}

function drawGrid(ctx, w, h, displayRange = null, geometry = null) {
  const cx = w / 2;
  const cy = h / 2;
  const radius = Math.min(w, h) * 0.42;

  drawScanCoverage(ctx, cx, cy, radius, geometry);

  ctx.strokeStyle = "#d8e0ea";
  ctx.lineWidth = 1;
  ctx.font = `${Math.max(12, Math.min(w, h) * 0.018)}px Arial`;
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";

  for (let i = 1; i <= 4; i += 1) {
    const ringRadius = radius * i / 4;
    ctx.beginPath();
    ctx.arc(cx, cy, ringRadius, 0, Math.PI * 2);
    ctx.stroke();
    if (Number.isFinite(displayRange)) {
      ctx.fillStyle = "#8b98aa";
      ctx.fillText(`${formatNumber(displayRange * i / 4, 3)} 米`, cx + 8, cy - ringRadius);
    }
  }

  for (let i = 0; i < 8; i += 1) {
    const angle = i * Math.PI / 4;
    const end = scanCanvasPoint(cx, cy, angle, radius);
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(end.x, end.y);
    ctx.stroke();
  }

  drawScanAngleTicks(ctx, cx, cy, radius, geometry);

  ctx.fillStyle = "#66758a";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText("雷达位置", cx, cy + 20);
  ctx.fillText("正前方 0 deg", cx, cy - radius + 16);
  ctx.fillText("左侧 90 deg", cx - radius + 42, cy - 16);
  ctx.fillText("后方 180 deg", cx, cy + radius - 14);
  ctx.fillText("右侧 270 deg", cx + radius - 42, cy - 16);

  ctx.fillStyle = "#142033";
  ctx.beginPath();
  ctx.arc(cx, cy, 4, 0, Math.PI * 2);
  ctx.fill();

  if (Number.isFinite(displayRange)) {
    ctx.fillStyle = "#66758a";
    ctx.textAlign = "right";
    ctx.textBaseline = "top";
    ctx.fillText(`外圈 ${formatNumber(displayRange, 3)} 米`, cx + radius, cy - radius + 8);
  }
}

function drawEmptyScan(text, scaleText) {
  const canvas = $("scanCanvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#fbfcfe";
  ctx.fillRect(0, 0, w, h);
  drawGrid(ctx, w, h, null, null);
  ctx.fillStyle = "#66758a";
  ctx.font = "16px Arial";
  ctx.textAlign = "center";
  ctx.fillText(text || "正在等待雷达扫描帧", w / 2, h / 2);
  resetScanMeta(scaleText);
}

function drawScan(sample) {
  const canvas = $("scanCanvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  const cx = w / 2;
  const cy = h / 2;
  const radius = Math.min(w, h) * 0.42;
  const geometry = scanAngleGeometry(sample);
  const points = scanDrawablePoints(sample, geometry);
  const scale = scanDisplayRange(points);

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#fbfcfe";
  ctx.fillRect(0, 0, w, h);
  drawGrid(ctx, w, h, scale.displayRange, geometry);

  if (!Number.isFinite(scale.displayRange)) {
    ctx.fillStyle = "#66758a";
    ctx.font = "16px Arial";
    ctx.textAlign = "center";
    ctx.fillText("收到扫描消息，但没有可绘制的有效距离点", w / 2, h / 2);
    drawScanDelayOverlay(ctx, w, h, sample);
    updateScanMeta(sample, scale, geometry, points);
    return scale;
  }

  for (const point of points) {
    const clipped = point.distance > scale.displayRange;
    const r = Math.min(point.distance / scale.displayRange, 1) * radius;
    const projected = scanCanvasPoint(cx, cy, point.angle, r);
    const pointSize = clipped ? 4.4 : 3.6;
    ctx.fillStyle = clipped ? "#c77700" : "#1f5fbf";
    ctx.fillRect(projected.x - pointSize / 2, projected.y - pointSize / 2, pointSize, pointSize);
  }

  if (scale.clippedCount > 0) {
    ctx.fillStyle = "#8a5a00";
    ctx.font = "13px Arial";
    ctx.textAlign = "left";
    ctx.textBaseline = "bottom";
    ctx.fillText(`${scale.clippedCount} 个远点显示在外圈`, cx - radius, cy + radius - 8);
  }

  drawSparseReturnHint(ctx, w, points, geometry);

  if (geometry && geometry.metadataMismatch) {
    ctx.save();
    ctx.fillStyle = "rgba(255, 255, 255, 0.9)";
    ctx.strokeStyle = "rgba(216, 224, 234, 0.95)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.rect(16, 16, Math.min(430, w - 32), 42);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = "#5b6a7f";
    ctx.font = "13px Arial";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText("扫描角度元数据与点数不完全一致，当前按原始角度绘制", 30, 37);
    ctx.restore();
  }

  drawScanDelayOverlay(ctx, w, h, sample);
  updateScanMeta(sample, scale, geometry, points);
  return scale;
}

function scanViewIds(kind) {
  const views = {
    taskGlobal: {
      canvasId: "taskGlobalScanCanvas",
      frameId: "taskGlobalScanFrame",
      pointsId: "taskGlobalScanPoints",
      finiteId: "taskGlobalScanFinite",
      fovId: "taskGlobalScanFov",
      scaleId: "taskGlobalScanScale",
      updatedAtId: "taskGlobalScanUpdatedAt",
      local: false,
    },
    taskRoi: {
      canvasId: "taskRoiScanCanvas",
      frameId: "taskRoiScanFrame",
      pointsId: "taskRoiScanPoints",
      finiteId: "taskRoiScanFinite",
      fovId: "taskRoiScanFov",
      scaleId: "taskRoiScanScale",
      updatedAtId: "taskRoiScanUpdatedAt",
      local: true,
    },
    undistortGlobal: {
      canvasId: "undistortGlobalCanvas",
      frameId: "undistortGlobalFrame",
      pointsId: "undistortGlobalPoints",
      finiteId: "undistortGlobalFinite",
      fovId: "undistortGlobalFov",
      scaleId: "undistortGlobalScale",
      updatedAtId: "undistortGlobalUpdatedAt",
      local: false,
    },
    undistortLocal: {
      canvasId: "undistortLocalCanvas",
      frameId: "undistortLocalFrame",
      pointsId: "undistortLocalPoints",
      finiteId: "undistortLocalFinite",
      fovId: "undistortLocalFov",
      scaleId: "undistortLocalScale",
      updatedAtId: "undistortLocalUpdatedAt",
      local: true,
    },
  };
  return views[kind];
}

function setOptionalText(id, text) {
  if (id && $(id)) {
    setText(id, text);
  }
}

function resetScanViewMeta(view, scaleText) {
  setOptionalText(view.frameId, "坐标：--");
  setOptionalText(view.pointsId, view.local ? "范围内点数：--" : "总点数：--");
  setOptionalText(view.finiteId, "有效回波：--");
  setOptionalText(view.fovId, view.local ? "观察范围：--" : "显示模式：--");
  setOptionalText(view.scaleId, scaleText || "显示半径：--");
  setOptionalText(view.updatedAtId, "数据距今：--");
}

function scanReceivedTimeText(sample) {
  const receivedAt = Number(sample && sample.received_at);
  return Number.isFinite(receivedAt)
    ? new Date(receivedAt * 1000).toLocaleTimeString("zh-CN", {hour12: false})
    : "--";
}

function updateScanViewMeta(view, sample, scale, geometry, points, options = {}) {
  const local = options.local === true;
  setOptionalText(view.frameId, `坐标：${sample.frame_id || "--"}`);
  setOptionalText(view.updatedAtId, `数据距今：${scanAgeLabel(sample)}（${scanReceivedTimeText(sample)}）`);

  if (local) {
    setOptionalText(view.pointsId, `范围内点数：${points.length}`);
    setOptionalText(view.finiteId, `全帧有效回波：${sample.finite_count ?? "--"}/${geometry ? geometry.pointCount : "--"}`);
    setOptionalText(view.fovId, `观察范围：${options.rangeText || "--"}`);
  } else {
    setOptionalText(view.pointsId, `总点数：${sample.point_count ?? "--"}`);
    setOptionalText(view.fovId, scanFovLabel(geometry));
  }

  if (!scale || !Number.isFinite(scale.displayRange)) {
    if (!local) {
      setOptionalText(view.finiteId, `有效回波：${sample.finite_count ?? "--"}/${geometry ? geometry.pointCount : "--"}`);
    }
    setOptionalText(view.scaleId, "显示半径：--");
    return;
  }

  const clippedText = scale.clippedCount > 0
    ? `，${scale.clippedCount} 个远点贴在外圈`
    : "";
  if (!local) {
    const minText = formatNumber(scale.minFinite, 3);
    const maxText = formatNumber(scale.maxFinite, 3);
    setOptionalText(view.finiteId, `有效回波：${points.length}/${geometry ? geometry.pointCount : "--"}${scanReturnRateText(points, geometry)}，距离 ${minText}-${maxText} 米`);
  }
  setOptionalText(view.scaleId, `显示半径：${formatNumber(scale.displayRange, 3)} 米${clippedText}`);
}

function drawEmptyScanView(kind, text, scaleText) {
  const view = scanViewIds(kind);
  const canvas = view && $(view.canvasId);
  if (!canvas) {
    return;
  }
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#fbfcfe";
  ctx.fillRect(0, 0, w, h);
  drawGrid(ctx, w, h, null, null);
  ctx.fillStyle = "#66758a";
  ctx.font = "16px Arial";
  ctx.textAlign = "center";
  ctx.fillText(text || "正在等待雷达扫描帧", w / 2, h / 2);
  resetScanViewMeta(view, scaleText);
}

function drawScanView(kind, sample, options = {}) {
  const view = scanViewIds(kind);
  const canvas = view && $(view.canvasId);
  if (!canvas) {
    return null;
  }

  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  const cx = w / 2;
  const cy = h / 2;
  const radius = Math.min(w, h) * 0.42;
  const geometry = scanAngleGeometry(sample);
  const allPoints = scanDrawablePoints(sample, geometry);
  const points = Array.isArray(options.points) ? options.points : allPoints;
  const scale = scanDisplayRange(points, options.displayRange);

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#fbfcfe";
  ctx.fillRect(0, 0, w, h);
  drawGrid(ctx, w, h, scale.displayRange, geometry);

  if (!Number.isFinite(scale.displayRange) || !points.length) {
    ctx.fillStyle = "#66758a";
    ctx.font = "16px Arial";
    ctx.textAlign = "center";
    ctx.fillText(options.emptyText || "收到扫描消息，但当前范围内没有可绘制的有效距离点", w / 2, h / 2);
    drawScanDelayOverlay(ctx, w, h, sample);
    updateScanViewMeta(view, sample, scale, geometry, points, options);
    return scale;
  }

  for (const point of points) {
    const clipped = point.distance > scale.displayRange;
    const r = Math.min(point.distance / scale.displayRange, 1) * radius;
    const projected = scanCanvasPoint(cx, cy, point.angle, r);
    const pointSize = clipped ? 4.4 : 3.6;
    ctx.fillStyle = clipped ? "#c77700" : "#1f5fbf";
    ctx.fillRect(projected.x - pointSize / 2, projected.y - pointSize / 2, pointSize, pointSize);
  }

  if (scale.clippedCount > 0) {
    ctx.fillStyle = "#8a5a00";
    ctx.font = "13px Arial";
    ctx.textAlign = "left";
    ctx.textBaseline = "bottom";
    ctx.fillText(`${scale.clippedCount} 个远点显示在外圈`, cx - radius, cy + radius - 8);
  }

  if (!options.local) {
    drawSparseReturnHint(ctx, w, points, geometry);
  }

  drawScanDelayOverlay(ctx, w, h, sample);
  updateScanViewMeta(view, sample, scale, geometry, points, options);
  return scale;
}

function clampNumber(value, fallback, min, max) {
  const number = Number(value);
  if (!Number.isFinite(number)) {
    return fallback;
  }
  return Math.min(Math.max(number, min), max);
}

function normalizeLocalAngle(angleDeg) {
  const angleRad = angleDeg * Math.PI / 180;
  return radiansToDegrees(Math.atan2(Math.sin(angleRad), Math.cos(angleRad)));
}

function localRangeSettings() {
  const controls = undistortControls();
  const startInput = Number.isFinite(controls.board_angle_min_deg) ? controls.board_angle_min_deg : -45;
  const endInput = Number.isFinite(controls.board_angle_max_deg) ? controls.board_angle_max_deg : 45;
  const minRange = clampNumber(controls.board_distance_min_m, 0, 0, 999);
  const maxRange = clampNumber(controls.board_distance_max_m, 3, 0.01, 999);
  const orderedMin = Math.min(minRange, maxRange);
  const orderedMax = Math.max(minRange, maxRange);
  const startNorm = normalizeLocalAngle(startInput);
  const endNorm = normalizeLocalAngle(endInput);
  const fullCircle = Math.abs(endInput - startInput) >= 360
    || (Math.abs(startNorm + 180) < 1e-9 && Math.abs(endNorm - 180) < 1e-9);
  return {
    startRaw: startNorm,
    endRaw: endNorm,
    start: startNorm,
    end: endNorm,
    minRange: orderedMin,
    maxRange: orderedMax,
    fullCircle,
    crossesBoundary: !fullCircle && startNorm > endNorm,
  };
}

function pointInLocalAngleRange(point, settings) {
  if (settings.fullCircle) {
    return true;
  }
  const angleDeg = normalizeLocalAngle(radiansToDegrees(point.angle));
  if (settings.crossesBoundary) {
    return angleDeg >= settings.start || angleDeg <= settings.end;
  }
  return angleDeg >= settings.start && angleDeg <= settings.end;
}

function localRangeText(settings) {
  const angleText = settings.fullCircle
    ? "-180° 到 180°"
    : `${formatNumber(settings.startRaw, 0)}° 到 ${formatNumber(settings.endRaw, 0)}°`;
  return `${angleText}，${formatNumber(settings.minRange, 2)}-${formatNumber(settings.maxRange, 2)} 米`;
}

function updateUndistortRangeNote() {
  const settings = localRangeSettings();
  const crossingText = settings.crossesBoundary
    ? "，范围跨过 -180°/180° 边界"
    : "";
  setText("undistortRangeNote", `当前 ROI 为 ${localRangeText(settings)}${crossingText}。它同时用于右侧实时局部图和去畸变测试采集参数。`);
}

function setUndistortCheckTime() {
  const timeText = new Date().toLocaleTimeString("zh-CN", {hour12: false});
  setOptionalText("taskGlobalScanUpdatedAt", `检查时间：${timeText}`);
  setOptionalText("taskRoiScanUpdatedAt", `检查时间：${timeText}`);
}

function localScanPoints(sample, geometry, settings) {
  return scanDrawablePoints(sample, geometry).filter((point) => (
    point.distance >= settings.minRange
    && point.distance <= settings.maxRange
    && pointInLocalAngleRange(point, settings)
  ));
}

function roiSettingsFromCenter(centerAngleDeg, angleWindowDeg, targetDistanceM, distanceGateM) {
  const center = Number.isFinite(centerAngleDeg) ? centerAngleDeg : 0;
  const windowDeg = Math.max(0.1, Math.abs(Number.isFinite(angleWindowDeg) ? angleWindowDeg : 6));
  const halfWindow = windowDeg / 2;
  const target = Number.isFinite(targetDistanceM) && targetDistanceM > 0 ? targetDistanceM : null;
  const gate = Math.max(0, Number.isFinite(distanceGateM) ? distanceGateM : 0.30);
  const minRange = target === null ? 0 : Math.max(0, target - gate);
  const maxRange = target === null ? 3 : Math.max(target + gate, minRange + 0.01);
  const startNorm = normalizeLocalAngle(center - halfWindow);
  const endNorm = normalizeLocalAngle(center + halfWindow);
  const fullCircle = windowDeg >= 360;

  return {
    startRaw: startNorm,
    endRaw: endNorm,
    start: startNorm,
    end: endNorm,
    minRange,
    maxRange,
    fullCircle,
    crossesBoundary: !fullCircle && startNorm > endNorm,
    centerAngleDeg: center,
    angleWindowDeg: windowDeg,
    targetDistanceM: target,
  };
}

function firstSeriesValue(config, fallback) {
  const values = seriesValuesOrDefaults(config);
  return Number.isFinite(values[0]) ? values[0] : fallback;
}

function taskRoiSettings() {
  if (state.activeTask === "undistortion") {
    return localRangeSettings();
  }
  const config = activeControls();
  if (state.activeTask === "range") {
    return roiSettingsFromCenter(
      config.center_angle_deg,
      config.angle_window_deg,
      firstSeriesValue(seriesConfigs.range, 1.0),
      config.distance_gate_m,
    );
  }
  if (state.activeTask === "near") {
    return roiSettingsFromCenter(
      config.center_angle_deg,
      config.angle_window_deg,
      firstSeriesValue(seriesConfigs.near, 0.10),
      config.distance_gate_m,
    );
  }
  if (state.activeTask === "angle") {
    const angle = Number.isFinite(config.angles && config.angles[0]) ? config.angles[0] : 0;
    return roiSettingsFromCenter(
      angle,
      config.angle_window_deg,
      config.target_distance_m,
      config.distance_gate_m,
    );
  }
  if (state.activeTask === "light") {
    return roiSettingsFromCenter(
      config.center_angle_deg,
      config.angle_window_deg,
      config.target_distance_m,
      config.distance_gate_m,
    );
  }
  if (state.activeTask === "material") {
    return roiSettingsFromCenter(
      config.center_angle_deg,
      config.angle_window_deg,
      config.actual_target_distance_m || config.target_distance_m,
      config.distance_gate_m,
    );
  }
  if (state.activeTask === "incidence") {
    const firstCondition = Array.isArray(config.incidence_conditions) ? config.incidence_conditions[0] : null;
    const targetDistance = firstCondition && Number.isFinite(firstCondition.actual_target_distance_m)
      ? firstCondition.actual_target_distance_m
      : config.target_distance_m;
    return roiSettingsFromCenter(
      config.center_angle_deg,
      config.angle_window_deg,
      targetDistance,
      config.distance_gate_m,
    );
  }
  return roiSettingsFromCenter(0, 360, null, 0.30);
}

function taskRoiLabel(settings) {
  if (state.activeTask === "undistortion") {
    return "按当前 ROI 设置筛选";
  }
  const targetText = settings.targetDistanceM === null
    ? "当前目标距离"
    : `${formatNumber(settings.targetDistanceM, 3)} 米`;
  return `中心 ${formatNumber(settings.centerAngleDeg, 1)}°，宽度 ${formatNumber(settings.angleWindowDeg, 1)}°，目标 ${targetText}`;
}

function drawTaskLiveScan(sample) {
  const globalScale = drawScanView("taskGlobal", sample, {
    emptyText: "收到扫描消息，但没有可绘制的有效距离点",
  });
  const geometry = scanAngleGeometry(sample);
  const settings = taskRoiSettings();
  const points = localScanPoints(sample, geometry, settings);
  drawScanView("taskRoi", sample, {
    local: true,
    points,
    displayRange: settings.maxRange,
    rangeText: localRangeText(settings),
    emptyText: "当前 ROI 内没有有效距离点。请检查目标是否在画面内，或适当放宽目标识别宽度和距离窗口。",
  });
  setOptionalText("taskRoiScanTitle", taskRoiLabel(settings));
  if (state.activeTask === "undistortion") {
    updateUndistortRangeNote();
  }
  return globalScale;
}

function drawEmptyTaskScan(text, scaleText) {
  drawEmptyScanView("taskGlobal", text, scaleText);
  drawEmptyScanView("taskRoi", text, scaleText);
  if (state.activeTask === "undistortion") {
    updateUndistortRangeNote();
  } else {
    const settings = taskRoiSettings();
    setOptionalText("taskRoiScanTitle", taskRoiLabel(settings));
  }
}

function drawUndistortionScan(sample) {
  return drawTaskLiveScan(sample);
}

function setDeskewReplayStatus(text) {
  setOptionalText("deskewReplayStatus", text);
}

function setDeskewReplayNotice(text) {
  setOptionalText("deskewReplayNotice", text);
}

function setDeskewFrameQueryHint(text) {
  setOptionalText("deskewFrameQueryHint", text);
}

function deskewRunLabel(run) {
  const frameText = run.frame_count
    ? `${run.frame_count} 个可用帧，帧号 ${run.first_frame}-${run.last_frame}`
    : "无可用帧";
  return `${run.run_id}（${frameText}）`;
}

function deskewRunFrameHint(run) {
  if (!run || !run.frame_count) {
    return "当前测试结果组没有可回放帧。";
  }
  const gapText = run.frame_count === (run.last_frame - run.first_frame + 1)
    ? ""
    : "，中间可能存在跳号";
  return `当前测试结果组共有 ${run.frame_count} 个可用帧，帧号范围 ${run.first_frame} 到 ${run.last_frame}${gapText}。`;
}

function deskewPointRadius(point) {
  const x = Number(point && point.x);
  const y = Number(point && point.y);
  if (!Number.isFinite(x) || !Number.isFinite(y)) {
    return null;
  }
  return Math.hypot(x, y);
}

function deskewFrameDisplayRange(frame) {
  const values = [];
  [...(frame.raw_points || []), ...(frame.deskewed_points || [])].forEach((point) => {
    const radius = deskewPointRadius(point);
    if (radius !== null) {
      values.push(radius);
    }
  });
  if (!values.length) {
    return null;
  }
  return niceRangeCeil(Math.max(...values) * 1.12);
}

function deskewCanvasPoint(cx, cy, point, radius, displayRange) {
  const x = Number(point.x);
  const y = Number(point.y);
  return {
    x: cx - y / displayRange * radius,
    y: cy - x / displayRange * radius,
  };
}

function drawDeskewEmptyCanvas(canvasId, text, displayRange = null) {
  const canvas = $(canvasId);
  if (!canvas) {
    return;
  }
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#fbfcfe";
  ctx.fillRect(0, 0, w, h);
  drawGrid(ctx, w, h, displayRange, null);
  ctx.fillStyle = "#66758a";
  ctx.font = `${Math.max(14, Math.min(w, h) * 0.03)}px Arial`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text || "请选择测试结果组", w / 2, h / 2);
}

function drawDeskewPointCloud(canvasId, points, displayRange, color, emptyText) {
  const canvas = $(canvasId);
  if (!canvas) {
    return;
  }
  const drawable = (points || []).filter((point) => deskewPointRadius(point) !== null);
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  const cx = w / 2;
  const cy = h / 2;
  const radius = Math.min(w, h) * 0.42;

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#fbfcfe";
  ctx.fillRect(0, 0, w, h);
  drawGrid(ctx, w, h, displayRange, null);

  if (!drawable.length || !Number.isFinite(displayRange) || displayRange <= 0) {
    ctx.fillStyle = "#66758a";
    ctx.font = `${Math.max(14, Math.min(w, h) * 0.03)}px Arial`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(emptyText || "当前帧没有可绘制点", w / 2, h / 2);
    return;
  }

  ctx.fillStyle = color;
  for (const point of drawable) {
    const projected = deskewCanvasPoint(cx, cy, point, radius, displayRange);
    ctx.beginPath();
    ctx.arc(projected.x, projected.y, Math.max(2.2, Math.min(w, h) * 0.004), 0, Math.PI * 2);
    ctx.fill();
  }
}

function resetDeskewReplayView(message) {
  drawDeskewEmptyCanvas("deskewRawCanvas", message || "请选择测试结果组");
  drawDeskewEmptyCanvas("deskewCorrectedCanvas", message || "请选择测试结果组");
  setOptionalText("deskewRawCount", "点数：--");
  setOptionalText("deskewCorrectedCount", "点数：--");
  setOptionalText("deskewFramePosition", "当前显示：--");
  setOptionalText("deskewReplayFrameId", "当前帧：--");
  setOptionalText("deskewReplayScale", "显示半径：--");
  setOptionalText("deskewReplayStamp", "扫描时间：--");
  setOptionalText("deskewReplayTranslation", "最大位移修正：--");
  setOptionalText("deskewReplayYaw", "最大角度修正：--");
  setDeskewFrameButtons();
}

function updateDeskewFrameControls() {
  const frames = state.activeDeskewFrames || [];
  const current = state.activeDeskewFrameIndex;
  const position = frames.indexOf(current);
  const displayText = position >= 0
    ? `当前显示：帧号 ${current}（第 ${position + 1} / ${frames.length} 个可用帧）`
    : "当前显示：--";
  setOptionalText("deskewFramePosition", displayText);
  setDeskewFrameButtons();
}

function setDeskewFrameButtons() {
  const frames = state.activeDeskewFrames || [];
  const position = frames.indexOf(state.activeDeskewFrameIndex);
  const loading = state.deskewReplayLoading;
  const prev = $("prevDeskewFrameBtn");
  const next = $("nextDeskewFrameBtn");
  if (prev) {
    prev.disabled = loading || position <= 0;
  }
  if (next) {
    next.disabled = loading || position < 0 || position >= frames.length - 1;
  }
  const jump = $("jumpDeskewFrameBtn");
  if (jump) {
    jump.disabled = loading || !state.activeDeskewRunId || !frames.length;
  }
  const input = $("deskewFrameInput");
  if (input) {
    input.disabled = loading || !state.activeDeskewRunId || !frames.length;
  }
}

function populateDeskewRunSelect() {
  const select = $("deskewRunSelect");
  if (!select) {
    return;
  }
  select.innerHTML = "";
  if (!state.deskewRuns.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "没有可回放的测试结果";
    select.appendChild(option);
    select.disabled = true;
    return;
  }

  select.disabled = false;
  state.deskewRuns.forEach((run) => {
    const option = document.createElement("option");
    option.value = run.run_id;
    option.textContent = deskewRunLabel(run);
    select.appendChild(option);
  });
  select.value = state.activeDeskewRunId || state.deskewRuns[0].run_id;
}

function currentDeskewRun() {
  return state.deskewRuns.find((run) => run.run_id === state.activeDeskewRunId) || null;
}

function syncDeskewFrameInput(frameIndex) {
  const input = $("deskewFrameInput");
  if (input && frameIndex !== undefined && frameIndex !== null) {
    input.value = String(frameIndex);
  }
}

function clearDeskewFrameInput() {
  const input = $("deskewFrameInput");
  if (input) {
    input.value = "";
  }
}

function requestedDeskewFrameFromInput() {
  const input = $("deskewFrameInput");
  const text = input ? input.value.trim() : "";
  if (!text) {
    return {ok: false, message: "请输入要查看的帧号。"};
  }
  const number = Number(text);
  if (!Number.isFinite(number) || !Number.isInteger(number)) {
    return {ok: false, message: "帧号必须是整数。"};
  }
  if (number < 1) {
    return {ok: false, message: "帧号不能小于 1。"};
  }
  return {ok: true, frameIndex: number};
}

function updateDeskewReplayMeta(frame, displayRange) {
  const summary = frame.summary || {};
  const warnings = Array.isArray(summary.warnings) ? summary.warnings.filter(Boolean) : [];
  const run = currentDeskewRun();
  setOptionalText("deskewRawCount", `点数：${summary.raw_count ?? (frame.raw_points || []).length}`);
  setOptionalText("deskewCorrectedCount", `点数：${summary.deskewed_count ?? (frame.deskewed_points || []).length}`);
  setOptionalText("deskewReplayFrameId", `当前帧：${frame.frame_index ?? "--"}`);
  setOptionalText("deskewReplayScale", Number.isFinite(displayRange) ? `显示半径：${formatNumber(displayRange, 3)} 米` : "显示半径：--");
  setOptionalText("deskewReplayStamp", summary.scan_stamp_s !== null && summary.scan_stamp_s !== undefined
    ? `扫描时间：${formatNumber(summary.scan_stamp_s, 6)} s`
    : "扫描时间：--");
  setOptionalText("deskewReplayTranslation", summary.max_translation_norm_m !== null && summary.max_translation_norm_m !== undefined
    ? `最大位移修正：${formatNumber(summary.max_translation_norm_m, 6)} 米`
    : "最大位移修正：--");
  setOptionalText("deskewReplayYaw", summary.max_abs_yaw_delta_deg !== null && summary.max_abs_yaw_delta_deg !== undefined
    ? `最大角度修正：${formatNumber(summary.max_abs_yaw_delta_deg, 4)} deg`
    : "最大角度修正：--");
  setDeskewReplayNotice(warnings.length
    ? warnings.join(" ")
    : "左右两张图使用同一显示尺度，便于观察去畸变前后的形态变化。");
  setDeskewFrameQueryHint(`${deskewRunFrameHint(run)} 可输入帧号后点击“查看该帧”。`);
}

function drawDeskewReplayFrame(frame) {
  const displayRange = deskewFrameDisplayRange(frame);
  if (!Number.isFinite(displayRange)) {
    drawDeskewEmptyCanvas("deskewRawCanvas", "当前帧没有去畸变前点数据");
    drawDeskewEmptyCanvas("deskewCorrectedCanvas", "当前帧没有去畸变后点数据");
    updateDeskewReplayMeta(frame, null);
    updateDeskewFrameControls();
    return;
  }

  drawDeskewPointCloud(
    "deskewRawCanvas",
    frame.raw_points || [],
    displayRange,
    "#1f5fbf",
    "当前帧没有去畸变前点数据",
  );
  drawDeskewPointCloud(
    "deskewCorrectedCanvas",
    frame.deskewed_points || [],
    displayRange,
    "#2f8a65",
    "当前帧没有去畸变后点数据",
  );
  updateDeskewReplayMeta(frame, displayRange);
  updateDeskewFrameControls();
}

function renderDeskewComparisonSvg(rows) {
  const pairs = (rows || []).map((row) => ({
    raw: numberFromValue(row.raw_line_rmse_m),
    deskewed: numberFromValue(row.deskewed_line_rmse_m),
  })).filter((row) => Number.isFinite(row.raw) && Number.isFinite(row.deskewed));
  if (!pairs.length) {
    return "";
  }

  const width = 760;
  const height = 230;
  const left = 54;
  const right = 18;
  const top = 18;
  const bottom = 34;
  const chartWidth = width - left - right;
  const chartHeight = height - top - bottom;
  const maxValue = Math.max(...pairs.flatMap((row) => [row.raw, row.deskewed]), 0.001);
  const yMax = niceRangeCeil(maxValue * 1.12);
  const toPoint = (value, index) => {
    const x = left + (pairs.length === 1 ? chartWidth / 2 : index / (pairs.length - 1) * chartWidth);
    const y = top + (1 - value / yMax) * chartHeight;
    return `${formatNumber(x, 2)},${formatNumber(y, 2)}`;
  };
  const rawLine = pairs.map((row, index) => toPoint(row.raw, index)).join(" ");
  const deskewedLine = pairs.map((row, index) => toPoint(row.deskewed, index)).join(" ");

  return `
    <svg class="trend-svg deskew-trend-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="去畸变前后 RMSE 对比">
      <rect x="0" y="0" width="${width}" height="${height}" rx="8"></rect>
      ${[0, yMax / 2, yMax].map((tick) => {
        const y = top + (1 - tick / yMax) * chartHeight;
        return `
          <line x1="${left}" y1="${y}" x2="${width - right}" y2="${y}" class="trend-grid-line"></line>
          <text x="${left - 10}" y="${y + 4}" text-anchor="end">${formatNumber(tick, 4)} m</text>
        `;
      }).join("")}
      <line x1="${left}" y1="${height - bottom}" x2="${width - right}" y2="${height - bottom}" class="trend-axis"></line>
      <polyline points="${rawLine}" class="deskew-line-raw"></polyline>
      <polyline points="${deskewedLine}" class="deskew-line-corrected"></polyline>
      <text x="${left}" y="${height - 10}" text-anchor="start">按采集帧顺序</text>
      <text x="${width - right}" y="${height - 10}" text-anchor="end">${pairs.length} 帧</text>
    </svg>
  `;
}

function renderDeskewMetrics(metrics) {
  const view = $("deskewMetricsView");
  if (!view) {
    return;
  }
  if (!metrics || !metrics.ok || !Array.isArray(metrics.rows) || !metrics.rows.length) {
    view.innerHTML = `
      <section class="chart-panel empty-chart">
        <div class="panel-title compact-title">
          <h3>整组去畸变指标</h3>
          <span>没有可绘制数据</span>
        </div>
        <div class="notice quiet">当前结果暂时没有逐帧几何指标。仍可查看上方单帧去畸变前后点云对比。</div>
      </section>
    `;
    return;
  }
  const summary = metrics.summary || {};
  const improvement = numberFromValue(summary.mean_improvement_ratio);
  const rawMean = numberFromValue(summary.mean_raw_line_rmse_m);
  const deskewedMean = numberFromValue(summary.mean_deskewed_line_rmse_m);
  const rowsLoaded = numberFromValue(metrics.rows_loaded) ?? metrics.rows.length;
  const rowsTotal = numberFromValue(metrics.rows_total) ?? rowsLoaded;
  const svg = renderDeskewComparisonSvg(metrics.rows);
  if (!svg) {
    view.innerHTML = `
      <section class="chart-panel empty-chart">
        <div class="panel-title compact-title">
          <h3>整组去畸变指标</h3>
          <span>没有可绘制 RMSE</span>
        </div>
        <div class="notice quiet">当前逐帧指标中缺少可同时比较的去畸变前/后 RMSE。可先查看上方单帧点云对比。</div>
      </section>
    `;
    return;
  }
  view.innerHTML = `
    <section class="chart-panel">
      <div class="panel-title compact-title">
        <h3>整组去畸变指标</h3>
        <span>蓝色为去畸变前，绿色为去畸变后，纵轴为线性 RMSE</span>
      </div>
      ${svg}
      <div class="chart-stat-grid">
        <span>前 ${rawMean === null ? "--" : `${formatNumber(rawMean, 4)} m`}</span>
        <span>后 ${deskewedMean === null ? "--" : `${formatNumber(deskewedMean, 4)} m`}</span>
        <span>平均改善 ${improvement === null ? "--" : `${formatNumber(improvement * 100, 2)}%`}</span>
        <span>指标帧 ${formatNumber(rowsLoaded, 0)}/${formatNumber(rowsTotal, 0)}</span>
      </div>
    </section>
  `;
}

async function loadDeskewMetrics(runId) {
  if (!runId) {
    renderDeskewMetrics(null);
    return;
  }
  const requestSeq = ++state.deskewMetricsRequestSeq;
  const requestedRunId = runId;
  try {
    const query = new URLSearchParams({run_id: runId});
    const metrics = await apiGet(`/api/deskew-replay/metrics?${query.toString()}`);
    if (requestSeq !== state.deskewMetricsRequestSeq || state.activeDeskewRunId !== requestedRunId) {
      return;
    }
    renderDeskewMetrics(metrics);
  } catch (error) {
    if (requestSeq !== state.deskewMetricsRequestSeq || state.activeDeskewRunId !== requestedRunId) {
      return;
    }
    renderDeskewMetrics(null);
  }
}

async function loadDeskewFrame(frameIndex, options = {}) {
  const syncInput = options.syncInput !== false;
  if (!state.activeDeskewRunId) {
    resetDeskewReplayView("请选择测试结果组");
    setDeskewReplayStatus("等待选择测试结果");
    setDeskewFrameQueryHint("请先选择测试结果组。");
    return;
  }

  const requestSeq = ++state.deskewFrameRequestSeq;
  const requestedRunId = state.activeDeskewRunId;
  const requestedFrameIndex = frameIndex || "";
  state.deskewReplayLoading = true;
  setDeskewFrameButtons();
  setDeskewReplayStatus("正在读取帧数据");
  try {
    const query = new URLSearchParams({
      run_id: requestedRunId,
      frame_index: String(requestedFrameIndex),
    });
    const frame = await apiGet(`/api/deskew-replay/frame?${query.toString()}`);
    if (requestSeq !== state.deskewFrameRequestSeq || state.activeDeskewRunId !== requestedRunId) {
      return;
    }
    if (!frame.ok) {
      if (!state.activeDeskewFrame) {
        resetDeskewReplayView(frame.message || "当前测试结果没有可回放的帧");
      }
      setDeskewReplayStatus(frame.error_code === "frame_not_found" ? "没有找到该帧" : "无法查看该帧");
      const message = frame.message || "没有找到该帧。请检查帧号是否在当前测试结果组范围内，或点击“重新读取结果”后再试。";
      setDeskewReplayNotice(message);
      setDeskewFrameQueryHint(message);
      return;
    }

    state.activeDeskewFrames = frame.available_frames || [];
    state.activeDeskewFrameIndex = frame.frame_index;
    state.activeDeskewFrame = frame;
    if (syncInput) {
      syncDeskewFrameInput(frame.frame_index);
    }
    drawDeskewReplayFrame(frame);
    setDeskewReplayStatus("正在显示历史帧");
  } catch (error) {
    if (requestSeq !== state.deskewFrameRequestSeq || state.activeDeskewRunId !== requestedRunId) {
      return;
    }
    if (!state.activeDeskewFrame) {
      resetDeskewReplayView("测试结果读取失败");
    }
    setDeskewReplayStatus("读取失败");
    setDeskewReplayNotice("测试结果读取失败，请点击“重新读取结果”后重试。");
    setDeskewFrameQueryHint("测试结果读取失败，请点击“重新读取结果”后重试。");
  } finally {
    if (requestSeq === state.deskewFrameRequestSeq) {
      state.deskewReplayLoading = false;
      setDeskewFrameButtons();
    }
  }
}

async function selectDeskewRun(runId, requestedFrame = null, options = {}) {
  state.activeDeskewRunId = runId || null;
  const select = $("deskewRunSelect");
  if (select && runId) {
    select.value = runId;
  }
  const run = currentDeskewRun();
  state.activeDeskewFrames = run && Array.isArray(run.available_frames) ? run.available_frames : [];
  const frame = requestedFrame && state.activeDeskewFrames.includes(requestedFrame)
    ? requestedFrame
    : state.activeDeskewFrames[0];
  state.activeDeskewFrameIndex = frame || null;
  if (options.clearInput) {
    clearDeskewFrameInput();
  }
  loadDeskewMetrics(runId).catch(() => {});
  await loadDeskewFrame(frame, {syncInput: options.syncInput !== false});
  if (options.clearInput) {
    clearDeskewFrameInput();
    setDeskewReplayNotice("已切换测试结果组，当前显示该组第一帧。");
    setDeskewFrameQueryHint(`${deskewRunFrameHint(run)} 可输入帧号后点击“查看该帧”。`);
  }
}

async function loadDeskewRuns({preserveSelection = false} = {}) {
  state.deskewReplayLoading = true;
  setDeskewFrameButtons();
  setDeskewReplayStatus("正在读取测试结果");
  try {
    const previousRunId = preserveSelection ? state.activeDeskewRunId : null;
    const previousFrame = preserveSelection ? state.activeDeskewFrameIndex : null;
    const result = await apiGet("/api/deskew-replay/runs");
    state.deskewRuns = Array.isArray(result.runs) ? result.runs : [];
    state.deskewReplayLoaded = true;
    const selectedRun = state.deskewRuns.find((run) => run.run_id === previousRunId) || state.deskewRuns[0] || null;
    state.activeDeskewRunId = selectedRun ? selectedRun.run_id : null;
    populateDeskewRunSelect();

    if (!selectedRun) {
      state.activeDeskewFrames = [];
      state.activeDeskewFrameIndex = null;
      state.activeDeskewFrame = null;
      clearDeskewFrameInput();
      renderDeskewMetrics(null);
      resetDeskewReplayView("没有找到可回放的去畸变结果");
      setDeskewReplayStatus("没有测试结果");
      setDeskewReplayNotice("没有找到可回放的去畸变测试结果，请先完成一次去畸变测试。");
      setDeskewFrameQueryHint("没有找到可回放的去畸变测试结果，请先完成一次去畸变测试。");
      return;
    }

    await selectDeskewRun(selectedRun.run_id, previousFrame);
  } catch (error) {
    state.deskewRuns = [];
    state.activeDeskewRunId = null;
    state.activeDeskewFrames = [];
    state.activeDeskewFrameIndex = null;
    clearDeskewFrameInput();
    renderDeskewMetrics(null);
    populateDeskewRunSelect();
    resetDeskewReplayView("测试结果读取失败");
    setDeskewReplayStatus("读取失败");
    setDeskewReplayNotice("测试结果读取失败，请点击“重新读取结果”后重试。");
    setDeskewFrameQueryHint("测试结果读取失败，请点击“重新读取结果”后重试。");
  } finally {
    state.deskewReplayLoading = false;
    setDeskewFrameButtons();
  }
}

function ensureDeskewReplayLoaded() {
  if (!state.deskewReplayLoaded && !state.deskewReplayLoading) {
    loadDeskewRuns().catch(() => {});
  }
}

function stepDeskewFrame(delta) {
  const frames = state.activeDeskewFrames || [];
  const position = frames.indexOf(state.activeDeskewFrameIndex);
  if (position < 0) {
    return;
  }
  const nextPosition = position + delta;
  if (nextPosition < 0 || nextPosition >= frames.length) {
    return;
  }
  loadDeskewFrame(frames[nextPosition]).catch(() => {});
}

function jumpToRequestedDeskewFrame() {
  if (!state.activeDeskewRunId) {
    setDeskewReplayNotice("请先选择测试结果组。");
    setDeskewFrameQueryHint("请先选择测试结果组。");
    return;
  }
  const request = requestedDeskewFrameFromInput();
  if (!request.ok) {
    setDeskewReplayNotice(request.message);
    setDeskewFrameQueryHint(request.message);
    return;
  }
  loadDeskewFrame(request.frameIndex, {syncInput: true}).catch(() => {});
}

function redrawUndistortionFromLastSample() {
  updateUndistortRangeNote();
  if (state.activeTask === "undistortion" && state.lastScanSample) {
    drawUndistortionScan(state.lastScanSample);
  }
}

const liveScanTaskNames = new Set(["data-link", "range", "near", "angle", "material", "incidence", "light", "undistortion"]);

function isLiveScanTask(task = state.activeTask) {
  return liveScanTaskNames.has(task);
}

function currentScanTopic() {
  return globalScanTopic();
}

function setLiveScanState(text) {
  if (state.activeTask === "data-link") {
    setText("scanLiveState", text);
    return;
  }
  setOptionalText("taskScanLiveState", text);
  if (state.activeTask === "undistortion") {
    setText("undistortLiveState", text);
  }
}

function drawActiveLiveScan(sample) {
  return state.activeTask === "data-link" ? drawScan(sample) : drawTaskLiveScan(sample);
}

function drawActiveEmptyLiveScan(text, scaleText) {
  if (state.activeTask === "data-link") {
    drawEmptyScan(text, scaleText);
    setText("scanUpdatedAt", `检查时间：${new Date().toLocaleTimeString("zh-CN", {hour12: false})}`);
    return;
  }
  drawEmptyTaskScan(text, scaleText);
  if (state.activeTask === "undistortion") {
    setUndistortCheckTime();
  }
}

async function refreshLiveScan() {
  if (!isLiveScanTask()) {
    return;
  }
  if (state.scanRequestInFlight) {
    return;
  }

  state.scanRequestInFlight = true;
  if (!state.lastScanSample) {
    setLiveScanState("正在等待雷达扫描");
  }

  try {
    const topic = encodeURIComponent(currentScanTopic());
    const result = await apiGet(`/api/scan-snapshot?topic=${topic}&timeout=0.2`);
    if (!isLiveScanTask()) {
      return;
    }
    if (!result.ok) {
      state.lastScanSample = null;
      const emptyText = result.detail || "暂未收到雷达扫描。请确认顶部雷达扫描话题填写正确，并且外部程序正在发布该话题。";
      drawActiveEmptyLiveScan(emptyText, "未收到数据");
      setLiveScanState("未收到数据");
      return;
    }

    state.lastScanSample = result.sample;
    const scale = drawActiveLiveScan(result.sample);
    const age = Number(result.sample && result.sample.age_s);
    if (Number.isFinite(age) && age > 1.5) {
      setLiveScanState("数据延迟");
    } else {
      const receivingText = state.activeTask === "data-link"
        ? "正在接收雷达扫描"
        : "正在接收，ROI 随当前测试参数显示";
      setLiveScanState(Number.isFinite(scale && scale.displayRange) ? receivingText : "收到雷达扫描，无有效距离点");
    }
  } catch (error) {
    setLiveScanState("刷新失败");
    if (!state.lastScanSample) {
      const errorText = "雷达画面刷新失败。请等待几秒后重试；如果持续失败，请刷新页面或检查顶部雷达扫描话题。";
      drawActiveEmptyLiveScan(errorText, "刷新失败");
    }
  } finally {
    state.scanRequestInFlight = false;
  }
}

function startLiveScan() {
  if (state.scanPollTimer) {
    clearInterval(state.scanPollTimer);
  }
  refreshLiveScan().catch(() => {});
  state.scanPollTimer = setInterval(() => refreshLiveScan().catch(() => {}), liveScanIntervalMs);
}

function stopLiveScan() {
  if (state.scanPollTimer) {
    clearInterval(state.scanPollTimer);
    state.scanPollTimer = null;
  }
  apiPost("/api/scan-stream/stop", {}).catch(() => {});
}

function resizeCanvasElement(canvas) {
  if (!canvas) {
    return;
  }
  const box = canvas.getBoundingClientRect();
  canvas.width = Math.max(360, Math.floor(box.width * window.devicePixelRatio));
  canvas.height = Math.max(260, Math.floor(box.height * window.devicePixelRatio));
}

function resizeCanvas() {
  if (state.activeTask === "data-link") {
    resizeCanvasElement($("scanCanvas"));
    if (state.lastScanSample) {
      drawScan(state.lastScanSample);
    } else {
      drawEmptyScan();
    }
    return;
  }

  resizeCanvasElement($("taskGlobalScanCanvas"));
  resizeCanvasElement($("taskRoiScanCanvas"));
  if (state.lastScanSample) {
    drawTaskLiveScan(state.lastScanSample);
  } else {
    drawEmptyTaskScan();
  }

  if (state.activeTask === "undistortion") {
    resizeCanvasElement($("deskewRawCanvas"));
    resizeCanvasElement($("deskewCorrectedCanvas"));
    if (state.activeDeskewFrame) {
      drawDeskewReplayFrame(state.activeDeskewFrame);
    } else {
      resetDeskewReplayView();
    }
  }
}

function switchTask(task) {
  if (state.activeTask !== task) {
    state.lastScanSample = null;
  }
  state.activeTask = task;
  document.querySelectorAll(".task-nav button").forEach((button) => {
    button.classList.toggle("selected", button.dataset.task === task);
  });
  document.querySelectorAll("[data-task-page]").forEach((page) => {
    page.classList.toggle("active", page.dataset.taskPage === task);
  });
  const scanPanel = $("liveScanPanel");
  if (scanPanel) {
    scanPanel.classList.toggle("active", isLiveScanTask(task));
    scanPanel.classList.toggle("mode-single", task === "data-link");
    scanPanel.classList.toggle("mode-dual", task !== "data-link");
  }
  if (isLiveScanTask(task)) {
    resizeCanvas();
    startLiveScan();
    if (task === "undistortion") {
      ensureDeskewReplayLoaded();
    }
  } else {
    stopLiveScan();
  }
}

function bindEvents() {
  initializeSeriesInputs();
  initializeLightInputs();
  initializeMaterialInputs();
  initializeIncidenceInputs();
  document.addEventListener("click", handleReportChartZoom);
  $("refreshStatusBtn").addEventListener("click", () => refreshStatus().catch(showError));
  $("shutdownWorkbenchBtn").addEventListener("click", () => shutdownWorkbench().catch(showError));
  $("startCheckBtn").addEventListener("click", () => startDataLinkCheck().catch(showError));
  $("stopCheckBtn").addEventListener("click", () => stopDataLinkCheck().catch(showError));
  $("topicsBtn").addEventListener("click", () => checkTopics().catch(showError));
  $("nodesBtn").addEventListener("click", () => checkNodes().catch(showError));
  $("refreshReportsBtn").addEventListener("click", () => refreshReports().catch(showError));
  $("expectedRateInput").addEventListener("input", recomputeFrontendJudgement);
  $("rateToleranceInput").addEventListener("input", recomputeFrontendJudgement);
  $("startRangeBtn").addEventListener("click", () => startRangeAccuracy().catch(showError));
  $("continueRangeBtn").addEventListener("click", () => continueRangeAccuracy().catch(showError));
  $("quitRangeBtn").addEventListener("click", () => quitRangeAccuracy().catch(showError));
  $("stopRangeBtn").addEventListener("click", () => stopRangeAccuracy().catch(showError));
  $("refreshRangeReportsBtn").addEventListener("click", () => refreshRangeReports().catch(showError));
  $("rangeTopicsBtn").addEventListener("click", () => checkRangeTopics().catch(showError));
  $("rangeNodesBtn").addEventListener("click", () => checkRangeNodes().catch(showError));
  $("rangeMeanErrorLimitInput").addEventListener("input", recomputeRangeJudgement);
  $("rangeP95LimitInput").addEventListener("input", recomputeRangeJudgement);
  $("rangeValidRateLimitInput").addEventListener("input", recomputeRangeJudgement);
  $("startNearBtn").addEventListener("click", () => startNearBlindZone().catch(showError));
  $("continueNearBtn").addEventListener("click", () => continueNearBlindZone().catch(showError));
  $("quitNearBtn").addEventListener("click", () => quitNearBlindZone().catch(showError));
  $("stopNearBtn").addEventListener("click", () => stopNearBlindZone().catch(showError));
  $("refreshNearReportsBtn").addEventListener("click", () => refreshNearReports().catch(showError));
  $("nearTopicsBtn").addEventListener("click", () => checkNearTopics().catch(showError));
  $("nearNodesBtn").addEventListener("click", () => checkNearNodes().catch(showError));
  $("startAngleBtn").addEventListener("click", () => startAngleAccuracy().catch(showError));
  $("continueAngleBtn").addEventListener("click", () => continueAngleAccuracy().catch(showError));
  $("quitAngleBtn").addEventListener("click", () => quitAngleAccuracy().catch(showError));
  $("stopAngleBtn").addEventListener("click", () => stopAngleAccuracy().catch(showError));
  $("refreshAngleReportsBtn").addEventListener("click", () => refreshAngleReports().catch(showError));
  $("angleTopicsBtn").addEventListener("click", () => checkAngleTopics().catch(showError));
  $("angleNodesBtn").addEventListener("click", () => checkAngleNodes().catch(showError));
  $("angleMeanErrorLimitInput").addEventListener("input", recomputeAngleJudgement);
  $("angleP95LimitInput").addEventListener("input", recomputeAngleJudgement);
  $("angleValidRateLimitInput").addEventListener("input", recomputeAngleJudgement);
  $("startLightBtn").addEventListener("click", () => startLightRobustness().catch(showError));
  $("continueLightBtn").addEventListener("click", () => continueLightRobustness().catch(showError));
  $("quitLightBtn").addEventListener("click", () => quitLightRobustness().catch(showError));
  $("stopLightBtn").addEventListener("click", () => stopLightRobustness().catch(showError));
  $("refreshLightReportsBtn").addEventListener("click", () => refreshLightReports().catch(showError));
  $("lightTopicsBtn").addEventListener("click", () => checkLightTopics().catch(showError));
  $("lightNodesBtn").addEventListener("click", () => checkLightNodes().catch(showError));
  $("lightValidRateLimitInput").addEventListener("input", recomputeLightJudgement);
  $("lightMeanErrorLimitInput").addEventListener("input", recomputeLightJudgement);
  $("lightP95LimitInput").addEventListener("input", recomputeLightJudgement);
  $("lightAbnormalRateLimitInput").addEventListener("input", recomputeLightJudgement);
  $("startMaterialBtn").addEventListener("click", () => startMaterialResponse().catch(showError));
  $("continueMaterialBtn").addEventListener("click", () => continueMaterialResponse().catch(showError));
  $("quitMaterialBtn").addEventListener("click", () => quitMaterialResponse().catch(showError));
  $("stopMaterialBtn").addEventListener("click", () => stopMaterialResponse().catch(showError));
  $("refreshMaterialReportsBtn").addEventListener("click", () => refreshMaterialReports().catch(showError));
  $("materialTopicsBtn").addEventListener("click", () => checkMaterialTopics().catch(showError));
  $("materialNodesBtn").addEventListener("click", () => checkMaterialNodes().catch(showError));
  $("materialValidRateLimitInput").addEventListener("input", recomputeMaterialJudgement);
  $("materialMeanErrorLimitInput").addEventListener("input", recomputeMaterialJudgement);
  $("materialP95LimitInput").addEventListener("input", recomputeMaterialJudgement);
  $("materialAbnormalRateLimitInput").addEventListener("input", recomputeMaterialJudgement);
  $("startIncidenceBtn").addEventListener("click", () => startIncidenceAngle().catch(showError));
  $("continueIncidenceBtn").addEventListener("click", () => continueIncidenceAngle().catch(showError));
  $("quitIncidenceBtn").addEventListener("click", () => quitIncidenceAngle().catch(showError));
  $("stopIncidenceBtn").addEventListener("click", () => stopIncidenceAngle().catch(showError));
  $("refreshIncidenceReportsBtn").addEventListener("click", () => refreshIncidenceReports().catch(showError));
  $("incidenceTopicsBtn").addEventListener("click", () => checkIncidenceTopics().catch(showError));
  $("incidenceNodesBtn").addEventListener("click", () => checkIncidenceNodes().catch(showError));
  $("incidenceValidRateLimitInput").addEventListener("input", recomputeIncidenceJudgement);
  $("incidenceMeanErrorLimitInput").addEventListener("input", recomputeIncidenceJudgement);
  $("incidenceP95LimitInput").addEventListener("input", recomputeIncidenceJudgement);
  $("incidenceAbnormalRateLimitInput").addEventListener("input", recomputeIncidenceJudgement);
  $("startDeskewBtn").addEventListener("click", () => startMotionDeskew().catch(showError));
  $("deskewStaticReadyBtn").addEventListener("click", () => continueDeskewStatic().catch(showError));
  $("deskewMotionReadyBtn").addEventListener("click", () => continueDeskewMotion().catch(showError));
  $("stopDeskewBtn").addEventListener("click", () => stopMotionDeskew().catch(showError));

  [
    "undistortAngleStartInput",
    "undistortAngleEndInput",
    "undistortRangeMinInput",
    "undistortRangeMaxInput",
  ].forEach((id) => {
    $(id).addEventListener("input", () => {
      redrawUndistortionFromLastSample();
    });
  });

  $("globalScanTopicInput").addEventListener("input", () => {
    state.lastScanSample = null;
    resizeCanvas();
    refreshLiveScan().catch(() => {});
  });

  $("refreshDeskewRunsBtn").addEventListener("click", () => loadDeskewRuns({preserveSelection: true}).catch(showError));
  $("deskewRunSelect").addEventListener("change", (event) => selectDeskewRun(event.target.value, null, {
    clearInput: true,
    syncInput: false,
  }).catch(showError));
  $("jumpDeskewFrameBtn").addEventListener("click", jumpToRequestedDeskewFrame);
  $("prevDeskewFrameBtn").addEventListener("click", () => stepDeskewFrame(-1));
  $("nextDeskewFrameBtn").addEventListener("click", () => stepDeskewFrame(1));

  document.querySelectorAll(".task-nav button").forEach((button) => {
    button.addEventListener("click", () => switchTask(button.dataset.task));
  });

  window.addEventListener("resize", resizeCanvas);
}

function showError(error) {
  if (state.shutdownInProgress) {
    return;
  }
  setPill($("serverPill"), "bad", "错误");
  if (state.activeTask === "range") {
    friendlyRangeOutput("错误", error.message || String(error));
  } else if (state.activeTask === "near") {
    friendlyNearOutput("错误", error.message || String(error));
  } else if (state.activeTask === "angle") {
    friendlyAngleOutput("错误", error.message || String(error));
  } else if (state.activeTask === "light") {
    friendlyLightOutput("错误", error.message || String(error));
  } else if (state.activeTask === "material") {
    friendlyMaterialOutput("错误", error.message || String(error));
  } else if (state.activeTask === "incidence") {
    friendlyIncidenceOutput("错误", error.message || String(error));
  } else if (state.activeTask === "undistortion") {
    setLiveScanState("刷新失败");
    drawEmptyTaskScan("雷达画面刷新失败。请等待几秒后重试；如果持续失败，请刷新页面或检查顶部雷达扫描话题。", "刷新失败");
    setUndistortCheckTime();
  } else {
    friendlyOutput("错误", error.message || String(error));
  }
}

bindEvents();
resizeCanvas();
startLiveScan();
refreshStatus().catch(showError);
state.pollTimer = setInterval(() => refreshStatus().catch(() => {}), 2000);
