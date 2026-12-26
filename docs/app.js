/* Pixel Carrier Configs — Interactive Policy, Spectrum & OTA Diff Explorer */

const MNO_FILES = new Set(['ee_gb.toml', 'o2postpaid_gb.toml', 'o2prepaid_gb.toml', 'vodafone_gb.toml', 'h3_gb.toml']);
const PRIMARY_MNOS = [
  { file: 'ee_gb.toml', label: 'EE' },
  { file: 'o2postpaid_gb.toml', label: 'O2' },
  { file: 'vodafone_gb.toml', label: 'Vodafone' },
  { file: 'h3_gb.toml', label: 'Three' },
];

const CARRIER_LABELS = {
  EE: 'EE',
  H3: 'Three (3)',
  THREE: 'Three (3)',
  O2POSTPAID: 'O2 PAYM',
  O2PREPAID: 'O2 PAYG',
  O2: 'O2',
  VODAFONE: 'Vodafone',
  VF: 'Vodafone',
  GIFFGAFF: 'giffgaff',
  IDMOBILE: 'iD Mobile',
  SKY: 'Sky Mobile',
  SMARTY: 'SMARTY',
  TESCO: 'Tesco Mobile',
  VIRGIN: 'Virgin Mobile',
  BTB: 'BT Business',
  BTC: 'BT Consumer',
  ESN: 'ESN',
  AOMOBILE: 'AO Mobile',
  TALKMOBILE: 'Talkmobile',
  LYCAMOBILE: 'Lycamobile',
  LEBARA: 'Lebara',
  ASDA: 'ASDA Mobile',
  SPUSU: 'spusu',
  SUPERDRUG: 'Superdrug Mobile',
  GAMMA: 'Gamma',
  ESIMGO: 'eSIM Go',
  GIGS: 'Gigs',
  CLOUD9: 'Cloud9',
  SPITFIRE: 'Spitfire',
  TCL: 'TCL',
  JT: 'JT',
};

let DATABASE = null;

// --- Compact protobuf artifact loader (matches docs/dashboard.proto) ---------

async function loadDashboard() {
  if (location.protocol === 'file:') {
    throw new Error(
      'Open this dashboard via HTTP(S) (e.g. "uv run pixel-extractor serve" then visit http://localhost:8000/).'
    );
  }
  const resp = await fetch('carrier_data.pb', { cache: 'no-cache' });
  if (!resp.ok) throw new Error(`Failed to fetch carrier_data.pb (${resp.status})`);
  const bytes = new Uint8Array(await resp.arrayBuffer());
  const artifact = decodeDashboardArtifact(bytes);
  if (artifact.formatVersion !== 1 || artifact.payloadEncoding !== 1 || artifact.compression !== 1) {
    throw new Error('Unsupported dashboard artifact format.');
  }
  const jsonBytes = await gunzip(artifact.payload);
  return JSON.parse(new TextDecoder('utf-8').decode(jsonBytes));
}

function decodeDashboardArtifact(bytes) {
  let formatVersion = 0;
  let payloadEncoding = 0;
  let compression = 0;
  let payload = null;
  let i = 0;
  while (i < bytes.length) {
    const tagRes = readVarint(bytes, i);
    i = tagRes.next;
    const fieldNumber = tagRes.value >> 3;
    const wireType = tagRes.value & 0x7;
    if (wireType === 0) {
      const v = readVarint(bytes, i);
      i = v.next;
      if (fieldNumber === 1) formatVersion = v.value;
      else if (fieldNumber === 2) payloadEncoding = v.value;
      else if (fieldNumber === 3) compression = v.value;
    } else if (wireType === 2) {
      const lenRes = readVarint(bytes, i);
      i = lenRes.next;
      payload = bytes.subarray(i, i + lenRes.value);
      i += lenRes.value;
    } else {
      throw new Error(`Unsupported protobuf wire type ${wireType}`);
    }
  }
  return { formatVersion, payloadEncoding, compression, payload };
}

function readVarint(bytes, pos) {
  let result = 0n;
  let shift = 0n;
  let i = pos;
  while (i < bytes.length) {
    const b = bytes[i++];
    result |= BigInt(b & 0x7f) << shift;
    if ((b & 0x80) === 0) break;
    shift += 7n;
  }
  return { value: Number(result), next: i };
}

async function gunzip(input) {
  const ds = new DecompressionStream('gzip');
  const stream = new Blob([input]).stream().pipeThrough(ds);
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

// --- Safe HTML & formatting helpers ------------------------------------------

function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function friendlyCarrier(name) {
  const key = String(name || '').toUpperCase();
  return CARRIER_LABELS[key] || name;
}

function buildSortKey(id) {
  const m = (id || '').match(/android_(\d+)_(\d{4})_(\d{2})_(.+)$/);
  if (!m) return [0, 0, 0, ''];
  return [parseInt(m[1], 10), parseInt(m[2], 10), parseInt(m[3], 10), m[4] || ''];
}

function compareBuildIdsDesc(a, b) {
  const ka = buildSortKey(a);
  const kb = buildSortKey(b);
  for (let i = 0; i < 4; i++) {
    if (ka[i] < kb[i]) return 1;
    if (ka[i] > kb[i]) return -1;
  }
  return 0;
}

function bandSort(a, b) {
  const an = a.startsWith('n') ? 1 : 0;
  const bn = b.startsWith('n') ? 1 : 0;
  if (an !== bn) return an - bn;
  return (parseInt(a.slice(1), 10) || 0) - (parseInt(b.slice(1), 10) || 0);
}

function flattenConfig(obj, prefix = '') {
  const out = {};
  if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
    const keys = Object.keys(obj).sort();
    if (keys.length === 0 && prefix) {
      out[prefix] = {};
      return out;
    }
    for (const k of keys) {
      const path = prefix ? `${prefix}.${k}` : k;
      const v = obj[k];
      if (v && typeof v === 'object' && !Array.isArray(v)) {
        Object.assign(out, flattenConfig(v, path));
      } else {
        out[path] = v;
      }
    }
  } else if (prefix) {
    out[prefix] = obj;
  }
  return out;
}

function formatJsonVal(v) {
  if (typeof v === 'string') return `"${v}"`;
  return JSON.stringify(v);
}

function aggregateUecaps(uecaps) {
  const lte = new Set();
  const nr = new Set();
  const nrCa = new Set();
  const endc = new Set();
  const versions = new Set();
  const bandCaps = new Map();
  for (const cap of uecaps || []) {
    (cap.lte_bands || []).forEach(b => lte.add(b));
    (cap.nr_bands || []).forEach(b => nr.add(b));
    (cap.nr_ca_combos || []).forEach(c => nrCa.add(c));
    (cap.endc_combos || []).forEach(c => endc.add(c));
    if (cap.modem_config_version) versions.add(cap.modem_config_version);
    for (const bc of cap.band_caps || []) {
      const prev = bandCaps.get(bc.band);
      if (!prev || (prev.dl_bw === 'N/A' && bc.dl_bw !== 'N/A')) {
        bandCaps.set(bc.band, bc);
      }
    }
  }
  return {
    lte: [...lte].sort(bandSort),
    nr: [...nr].sort(bandSort),
    nrCa: [...nrCa].sort(),
    endc: [...endc].sort(),
    versions: [...versions].sort((a, b) => a - b),
    bandCaps,
  };
}

function computeCarrierDiff(oldRec, newRec) {
  if (!oldRec || !newRec) return null;
  const oldFlat = flattenConfig(oldRec.configs || {});
  const newFlat = flattenConfig(newRec.configs || {});
  const added = [];
  const removed = [];
  const modified = [];
  for (const k of new Set([...Object.keys(oldFlat), ...Object.keys(newFlat)])) {
    if (!(k in oldFlat)) added.push({ key: k, newVal: newFlat[k] });
    else if (!(k in newFlat)) removed.push({ key: k, oldVal: oldFlat[k] });
    else if (JSON.stringify(oldFlat[k]) !== JSON.stringify(newFlat[k])) {
      modified.push({ key: k, oldVal: oldFlat[k], newVal: newFlat[k] });
    }
  }

  const oldU = aggregateUecaps(oldRec.uecaps);
  const newU = aggregateUecaps(newRec.uecaps);
  const oldBands = new Set([...oldU.lte, ...oldU.nr]);
  const newBands = new Set([...newU.lte, ...newU.nr]);
  const addedBands = [...newBands].filter(b => !oldBands.has(b)).sort(bandSort);
  const removedBands = [...oldBands].filter(b => !newBands.has(b)).sort(bandSort);
  const oldNrCa = new Set(oldU.nrCa);
  const newNrCa = new Set(newU.nrCa);
  const addedNrCa = [...newNrCa].filter(c => !oldNrCa.has(c)).sort();
  const removedNrCa = [...oldNrCa].filter(c => !newNrCa.has(c)).sort();
  const oldEndc = new Set(oldU.endc);
  const newEndc = new Set(newU.endc);
  const addedEndc = [...newEndc].filter(c => !oldEndc.has(c)).sort();
  const removedEndc = [...oldEndc].filter(c => !newEndc.has(c)).sort();

  const mdotaChanges = [];
  if (oldRec.mdota || newRec.mdota) {
    const om = oldRec.mdota || {};
    const nm = newRec.mdota || {};
    for (const f of ['modem_build', 'nwota_combo_hash_entries', 'nwota_sha256', 'opota_sha256']) {
      if (om[f] !== nm[f]) mdotaChanges.push({ field: f, oldVal: om[f], newVal: nm[f] });
    }
  }

  const total =
    added.length +
    removed.length +
    modified.length +
    addedBands.length +
    removedBands.length +
    addedNrCa.length +
    removedNrCa.length +
    addedEndc.length +
    removedEndc.length +
    mdotaChanges.length;

  return {
    versionChanged: oldRec.version !== newRec.version,
    oldVersion: oldRec.version,
    newVersion: newRec.version,
    added,
    removed,
    modified,
    addedBands,
    removedBands,
    addedNrCa,
    removedNrCa,
    addedEndc,
    removedEndc,
    mdotaChanges,
    total,
  };
}

function refreshIcons() {
  if (window.lucide && typeof window.lucide.createIcons === 'function') {
    window.lucide.createIcons();
  }
}

// --- Application controller --------------------------------------------------

document.addEventListener('DOMContentLoaded', async () => {
  const loadingEl = document.getElementById('loading');
  try {
    DATABASE = await loadDashboard();
  } catch (err) {
    if (loadingEl) {
      loadingEl.textContent = `Unable to load carrier data: ${err.message}`;
      loadingEl.classList.add('loading-error');
    }
    return;
  }
  if (loadingEl) loadingEl.remove();

  // Build devices index if absent (backwards compat with older artifacts).
  const devicesIndex = DATABASE.devices_index || {};
  const deviceDirs = Object.keys(devicesIndex).sort((a, b) => {
    const da = devicesIndex[a];
    const db = devicesIndex[b];
    if (da.generation !== db.generation) return db.generation - da.generation;
    return da.friendly_name.localeCompare(db.friendly_name);
  });

  // DOM refs
  const deviceSelect = document.getElementById('device-select');
  const buildSelect = document.getElementById('build-select');
  const compareSelect = document.getElementById('compare-select');
  const modemChip = document.getElementById('modem-chip');
  const carrierSearch = document.getElementById('carrier-search');
  const globalComboSearch = document.getElementById('global-combo-search');
  const diffModeBuildBtn = document.getElementById('diff-mode-build');
  const diffModeDeviceBtn = document.getElementById('diff-mode-device');
  const diffPeerWrap = document.getElementById('diff-peer-wrap');
  const diffPeerSelect = document.getElementById('diff-peer-select');
  const inspectorBackdrop = document.getElementById('inspector-backdrop');
  const inspectorPanel = document.getElementById('inspector-panel');
  const configSearch = document.getElementById('config-search');

  const state = {
    deviceDir: '',
    buildId: '',
    compareBuildId: '',
    view: 'matrix',
    diffMode: 'build',
    diffPeerDeviceDir: '',
    activeCarrierFile: '',
    activeInspectorTab: 'policy',
    filters: {
      mno: false,
      locked: false,
      sa5g: false,
      vonr: false,
      satellite: false,
      changed: false,
    },
  };

  function syncUrl() {
    const params = new URLSearchParams();
    if (state.deviceDir) params.set('device', state.deviceDir);
    if (state.buildId) params.set('build', state.buildId);
    if (state.compareBuildId) params.set('compare', state.compareBuildId);
    if (state.view !== 'matrix') params.set('view', state.view);
    if (state.activeCarrierFile) params.set('carrier', state.activeCarrierFile);
    history.replaceState(null, '', `?${params.toString()}`);
  }

  function populateDeviceSelect() {
    deviceSelect.innerHTML = '';
    const groups = new Map();
    for (const d of deviceDirs) {
      const gen = devicesIndex[d].generation || 0;
      const gLabel = gen > 0 ? `Pixel ${gen} Series` : 'Other Devices';
      if (!groups.has(gLabel)) groups.set(gLabel, []);
      groups.get(gLabel).push(d);
    }
    for (const [label, dirs] of groups) {
      const og = document.createElement('optgroup');
      og.label = label;
      for (const d of dirs) {
        const opt = document.createElement('option');
        opt.value = d;
        opt.textContent = devicesIndex[d].friendly_name;
        og.appendChild(opt);
      }
      deviceSelect.appendChild(og);
    }
  }

  function populateBuildSelectors() {
    const meta = devicesIndex[state.deviceDir];
    const builds = [...(meta?.builds || [])].sort(compareBuildIdsDesc);
    buildSelect.innerHTML = '';
    for (const bId of builds) {
      const opt = document.createElement('option');
      opt.value = bId;
      opt.textContent = DATABASE.builds[bId]?.friendly_name || bId;
      buildSelect.appendChild(opt);
    }
    if (!builds.includes(state.buildId)) state.buildId = builds[0] || '';
    buildSelect.value = state.buildId;

    compareSelect.innerHTML = '';
    const noneOpt = document.createElement('option');
    noneOpt.value = '';
    noneOpt.textContent = 'None (no diff)';
    compareSelect.appendChild(noneOpt);
    for (const bId of builds) {
      if (bId === state.buildId) continue;
      const opt = document.createElement('option');
      opt.value = bId;
      opt.textContent = DATABASE.builds[bId]?.friendly_name || bId;
      compareSelect.appendChild(opt);
    }
    const otherBuilds = builds.filter(b => b !== state.buildId);
    if (!otherBuilds.includes(state.compareBuildId)) {
      state.compareBuildId = otherBuilds[0] || '';
    }
    compareSelect.value = state.compareBuildId;

    // Peer devices inside same build for Device-vs-Device diff
    const buildDevices = Object.keys(DATABASE.builds[state.buildId]?.devices || {});
    diffPeerSelect.innerHTML = '';
    for (const d of buildDevices) {
      if (d === state.deviceDir) continue;
      const opt = document.createElement('option');
      opt.value = d;
      opt.textContent = DATABASE.builds[state.buildId].devices[d].friendly_name;
      diffPeerSelect.appendChild(opt);
    }
    if (!buildDevices.includes(state.diffPeerDeviceDir) || state.diffPeerDeviceDir === state.deviceDir) {
      state.diffPeerDeviceDir = buildDevices.find(d => d !== state.deviceDir) || '';
    }
    diffPeerSelect.value = state.diffPeerDeviceDir;
  }

  function currentDeviceData() {
    return DATABASE.builds[state.buildId]?.devices?.[state.deviceDir] || null;
  }

  function baselineDeviceData() {
    if (!state.compareBuildId) return null;
    return DATABASE.builds[state.compareBuildId]?.devices?.[state.deviceDir] || null;
  }

  function computeActiveDiffs() {
    const cur = currentDeviceData();
    const base = baselineDeviceData();
    const diffs = {};
    if (!cur || !base) return diffs;
    for (const [cFile, rec] of Object.entries(cur.carriers || {})) {
      if (base.carriers?.[cFile]) {
        const d = computeCarrierDiff(base.carriers[cFile], rec);
        if (d && (d.total > 0 || d.versionChanged)) {
          diffs[cFile] = d;
        }
      } else {
        diffs[cFile] = {
          isAdded: true,
          versionChanged: false,
          oldVersion: null,
          newVersion: rec.version,
          added: [],
          removed: [],
          modified: [],
          addedBands: [],
          removedBands: [],
          addedNrCa: [],
          removedNrCa: [],
          addedEndc: [],
          removedEndc: [],
          mdotaChanges: [],
          total: 1,
        };
      }
    }
    return diffs;
  }

  function countRemovedCarriers() {
    const cur = currentDeviceData();
    const base = baselineDeviceData();
    if (!cur || !base) return 0;
    return Object.keys(base.carriers || {}).filter(cFile => !cur.carriers?.[cFile]).length;
  }

  function pillForVolte(pol) {
    if (!pol || !pol.available) return '<span class="pill pill-red">Off</span>';
    if (pol.hidden_toggle && !pol.editable) return '<span class="pill pill-amber">Forced On · Hidden</span>';
    if (pol.hidden_toggle) return '<span class="pill pill-amber">On · Hidden</span>';
    if (!pol.editable) return '<span class="pill pill-amber">On · Locked</span>';
    return '<span class="pill pill-green">On</span>';
  }

  function pillForVowifi(pol) {
    if (!pol || !pol.available) return '<span class="pill pill-muted">Not listed</span>';
    if (!pol.mode_editable) {
      const prefix = pol.default_enabled ? 'Default On' : 'On';
      return `<span class="pill pill-amber">${prefix} · Mode Locked</span>`;
    }
    if (pol.default_enabled) {
      const mode = pol.default_mode_label ? ` (${esc(pol.default_mode_label)})` : '';
      return `<span class="pill pill-green">Default On${mode}</span>`;
    }
    const mode = pol.default_mode_label ? ` · ${esc(pol.default_mode_label)}` : '';
    return `<span class="pill pill-green">Available${mode}</span>`;
  }

  function pillForSa5g(pol) {
    if (!pol || !pol.available) return '<span class="pill pill-muted">NSA / None</span>';
    if (pol.plus_icon) return '<span class="pill pill-sky">5G SA + 5G+</span>';
    return '<span class="pill pill-green">5G SA</span>';
  }

  function pillForVonr(pol) {
    if (!pol || !pol.enabled) return '<span class="pill pill-muted">Off</span>';
    if (!pol.visible_toggle) return '<span class="pill pill-amber">Forced On · Hidden</span>';
    return '<span class="pill pill-green">Enabled</span>';
  }

  function locksCellHtml(pol) {
    if (!pol) return '<span class="pill pill-muted">—</span>';
    const tags = [];
    if (pol.network_ui?.hide_preferred_network_type) tags.push('<span class="pill pill-amber">Net Type Hidden</span>');
    if (pol.network_ui?.hide_2g_toggle) tags.push('<span class="pill pill-sky">2G Locked Off</span>');
    if (pol.network_ui?.default_2g_protection) tags.push('<span class="pill pill-sky">2G Protected</span>');
    if (pol.satellite?.supported) tags.push('<span class="pill pill-accent">Satellite</span>');
    if (pol.vowifi?.intl_roaming_supported === false) tags.push('<span class="pill pill-red">No Intl VoWiFi</span>');
    return tags.length ? `<div class="pill-stack">${tags.join('')}</div>` : '<span class="pill pill-muted">Standard</span>';
  }

  function radioCellHtml(rec) {
    const agg = aggregateUecaps(rec.uecaps);
    const hasCombos = agg.nr.length > 0 || agg.lte.length > 0;
    if (hasCombos) {
      const badges = [];
      if (agg.nr.includes('n75')) badges.push('n75');
      if (agg.nr.includes('n78')) badges.push('n78');
      if (agg.nr.includes('n40')) badges.push('n40');
      const bandNote = badges.join(', ') || `${agg.nr.length} NR bands`;
      if (rec.mdota) {
        const hostTag = rec.radio_source === 'mediatek_mcf_host' ? ' host' : '';
        return `<div class="radio-summary">
          <span>${agg.nrCa.length} NR-CA · ${agg.endc.length} EN-DC</span>
          <span class="radio-bands-note">SBPID ${esc(rec.mdota.sbpid)}${esc(hostTag)} · ${esc(bandNote)}</span>
        </div>`;
      }
      const sourceTag = rec.radio_source === 'plmn_mapped' ? ' (PLMN host)' : '';
      return `<div class="radio-summary">
        <span>${agg.nrCa.length} NR-CA · ${agg.endc.length} EN-DC${esc(sourceTag)}</span>
        <span class="radio-bands-note">${esc(bandNote)}</span>
      </div>`;
    }
    if (rec.mdota) {
      return `<div class="radio-summary">
        <span class="pill pill-sky">MCF SBPID ${esc(rec.mdota.sbpid)}</span>
        <span class="radio-bands-note">${esc(rec.mdota.nwota_combo_hash_entries)} hash entries</span>
      </div>`;
    }
    if (rec.radio_source === 'mediatek_no_profile') {
      return '<span class="pill pill-muted">MediaTek MCF</span>';
    }
    if (rec.radio_source === 'exynos_5123_legacy') {
      return '<span class="pill pill-muted">cfg.db legacy</span>';
    }
    return '<span class="pill pill-muted">Unmapped</span>';
  }

  function updateFilterChipCounts(devData, diffs) {
    const entries = Object.entries(devData.carriers || {});
    const counts = {
      mno: entries.filter(([f]) => MNO_FILES.has(f)).length,
      locked: entries.filter(([, r]) => r.features?.policy_locked).length,
      sa5g: entries.filter(([, r]) => r.features?.sa5g).length,
      vonr: entries.filter(([, r]) => r.features?.vonr).length,
      satellite: entries.filter(([, r]) => r.features?.satellite).length,
      changed: Object.keys(diffs).length,
    };
    const baseLabels = {
      mno: 'MNOs only',
      locked: 'Locked / Forced',
      sa5g: '5G SA',
      vonr: 'VoNR',
      satellite: 'Satellite',
      changed: 'Changed in OTA',
    };
    document.querySelectorAll('.filter-chip').forEach(btn => {
      const f = btn.dataset.filter;
      const base = baseLabels[f];
      if (!base) return;
      if (f === 'changed' && !state.compareBuildId) {
        btn.textContent = base;
      } else {
        btn.innerHTML = `${esc(base)} <span class="chip-count">(${counts[f]})</span>`;
      }
    });
  }

  function renderMatrix() {
    const devData = currentDeviceData();
    if (!devData) return;
    modemChip.textContent = devData.modem_label || devData.modem_family || '';

    const diffs = computeActiveDiffs();
    const diffCount = Object.keys(diffs).length + countRemovedCarriers();
    const tabCountEl = document.getElementById('diff-tab-count');
    tabCountEl.textContent = String(diffCount);
    tabCountEl.classList.toggle('hidden', diffCount === 0);

    updateFilterChipCounts(devData, diffs);

    const tbody = document.getElementById('matrix-body');
    tbody.innerHTML = '';
    const query = (carrierSearch.value || '').trim().toLowerCase();

    const matches = cFile => {
      const rec = devData.carriers[cFile];
      if (!rec) return false;
      const label = `${friendlyCarrier(rec.carrier_name)} ${cFile}`.toLowerCase();
      if (query && !label.includes(query)) return false;
      if (state.filters.mno && !MNO_FILES.has(cFile)) return false;
      if (state.filters.locked && !rec.features?.policy_locked) return false;
      if (state.filters.sa5g && !rec.features?.sa5g) return false;
      if (state.filters.vonr && !rec.features?.vonr) return false;
      if (state.filters.satellite && !rec.features?.satellite) return false;
      if (state.filters.changed && !diffs[cFile]) return false;
      return true;
    };

    const allFiles = Object.keys(devData.carriers || {}).sort();
    const mnos = allFiles.filter(f => MNO_FILES.has(f) && matches(f));
    const mvnos = allFiles.filter(f => !MNO_FILES.has(f) && matches(f));

    function appendGroup(title, files) {
      if (!files.length) return;
      const hdr = document.createElement('tr');
      hdr.className = 'section-header-row';
      hdr.innerHTML = `<td colspan="8">${esc(title)} (${files.length})</td>`;
      tbody.appendChild(hdr);

      for (const cFile of files) {
        const rec = devData.carriers[cFile];
        const d = diffs[cFile];
        const tr = document.createElement('tr');
        tr.className = 'matrix-row';
        tr.tabIndex = 0;
        const deltaHtml = d
          ? (d.isAdded
              ? `<button type="button" class="delta-btn delta-btn-added" data-open-diff="${esc(cFile)}">+ New</button>`
              : `<button type="button" class="delta-btn" data-open-diff="${esc(cFile)}">Δ ${d.total || 'ver'}</button>`)
          : '<span class="pill pill-muted">—</span>';

        tr.innerHTML = `
          <th scope="row">
            <div class="carrier-title-wrap">
              <span>${esc(friendlyCarrier(rec.carrier_name))}</span>
              <span class="carrier-meta">${esc(cFile.replace('.toml', ''))}</span>
            </div>
          </th>
          <td data-label="4G Calling">${pillForVolte(rec.policy?.volte)}</td>
          <td data-label="Wi-Fi Calling">${pillForVowifi(rec.policy?.vowifi)}</td>
          <td data-label="5G SA">${pillForSa5g(rec.policy?.sa5g)}</td>
          <td data-label="5G Calling">${pillForVonr(rec.policy?.vonr)}</td>
          <td data-label="Locks & Safety">${locksCellHtml(rec.policy)}</td>
          <td data-label="Radio / Modem">${radioCellHtml(rec)}</td>
          <td data-label="Changes">${deltaHtml}</td>
        `;
        tr.addEventListener('click', ev => {
          const openDiffBtn = ev.target.closest('[data-open-diff]');
          openInspector(cFile, openDiffBtn ? 'config' : 'policy');
        });
        tr.addEventListener('keydown', ev => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            ev.preventDefault();
            openInspector(cFile, 'policy');
          }
        });
        tbody.appendChild(tr);
      }
    }

    appendGroup('Mobile Network Operators (MNOs)', mnos);
    appendGroup('Virtual Operators (MVNOs)', mvnos);

    if (!mnos.length && !mvnos.length) {
      const empty = document.createElement('tr');
      empty.innerHTML = '<td colspan="8" class="empty-state">No carriers match the active filters.</td>';
      tbody.appendChild(empty);
    }
    refreshIcons();
  }

  function renderSpectrum() {
    const devData = currentDeviceData();
    const callout = document.getElementById('spectrum-arch-callout');
    const matrixCard = document.getElementById('spectrum-matrix-card');
    const comboCard = document.getElementById('combo-explorer-card');
    if (!devData) return;

    const hasDecodedCaps = PRIMARY_MNOS.some(m => (devData.carriers[m.file]?.uecaps || []).length > 0);
    if (devData.modem_family === 'mediatek_m90' && !hasDecodedCaps) {
      matrixCard.classList.add('hidden');
      comboCard.classList.add('hidden');
      const mcfRows = PRIMARY_MNOS.map(m => {
        const md = devData.carriers[m.file]?.mdota;
        return md
          ? `<div class="policy-card"><h3>${esc(m.label)} <span class="pill pill-sky">SBPID ${esc(md.sbpid)}</span></h3>
               <p>NW-OTA combo hash entries: <strong>${esc(md.nwota_combo_hash_entries)}</strong></p>
               <div class="kv-list">
                 <div class="kv-row"><span class="kv-key">NW-OTA</span><span class="kv-val">${esc((md.nwota_files || []).join(', '))}</span></div>
                 <div class="kv-row"><span class="kv-key">OP-OTA</span><span class="kv-val">${esc((md.opota_files || []).length)} file(s)</span></div>
                 <div class="kv-row"><span class="kv-key">SHA-256</span><span class="kv-val">${esc((md.nwota_sha256 || '').slice(0, 16))}…</span></div>
               </div>
             </div>`
          : '';
      }).join('');

      // Find an Exynos 5400 sibling in the same or newest build to jump to.
      const exynosDir = deviceDirs.find(d => devicesIndex[d].modem_family === 'exynos_5400');
      callout.innerHTML = `
        <div class="arch-callout">
          <div>
            <h3>MediaTek M90 (a900a-MP) stores pruned hash tables, not cleartext band combos</h3>
            <p>We intentionally do not fabricate Pixel 11 band combinations. Re-extract with <code>modem-bundle.img.gz</code> to statically decode DRDI combinations, or inspect an Exynos 5400 flagship from the same Android release.</p>
          </div>
          ${exynosDir ? `<button type="button" class="btn-primary" id="btn-jump-exynos">View ${esc(devicesIndex[exynosDir].friendly_name)} Combos</button>` : ''}
        </div>
        <div class="policy-grid" style="margin-top: 1rem;">${mcfRows}</div>
      `;
      const jumpBtn = document.getElementById('btn-jump-exynos');
      if (jumpBtn && exynosDir) {
        jumpBtn.addEventListener('click', () => {
          state.deviceDir = exynosDir;
          deviceSelect.value = exynosDir;
          populateBuildSelectors();
          renderAll();
          syncUrl();
        });
      }
      return;
    }

    if (devData.modem_family === 'mediatek_m90' && hasDecodedCaps) {
      const mtkBuild =
        devData.mdota_modem_build ||
        PRIMARY_MNOS.map(m => devData.carriers[m.file]?.mdota?.modem_build).find(Boolean) ||
        'a900a';
      callout.innerHTML = `
        <div class="arch-callout">
          <div>
            <h3>Statically decoded MediaTek M90 DRDI + NW-OTA combinations</h3>
            <p>Resolved from <code>modem-bundle.img.gz</code> (<code>SEGMmd1drdi_data</code>) and UK-applicable <code>vendor/etc/mdota/custom/*.mcfnwota</code> (<code>LID 0xe068</code>) hash lists for baseband <code>${esc(mtkBuild)}</code>.</p>
          </div>
        </div>
      `;
    } else {
      callout.innerHTML = '';
    }
    matrixCard.classList.remove('hidden');
    comboCard.classList.remove('hidden');

    const mnoAggs = PRIMARY_MNOS.map(m => ({
      ...m,
      rec: devData.carriers[m.file],
      agg: aggregateUecaps(devData.carriers[m.file]?.uecaps || []),
    }));

    const allBands = new Set();
    mnoAggs.forEach(m => {
      m.agg.lte.forEach(b => allBands.add(b));
      m.agg.nr.forEach(b => allBands.add(b));
    });
    const sortedBands = [...allBands].sort(bandSort);

    document.getElementById('spectrum-head').innerHTML = `
      <tr>
        <th scope="col">Band</th>
        ${mnoAggs.map(m => `<th scope="col">${esc(m.label)}<span class="th-sub">${m.agg.nrCa.length} NR-CA · ${m.agg.endc.length} EN-DC</span></th>`).join('')}
      </tr>
    `;

    const sBody = document.getElementById('spectrum-body');
    if (!sortedBands.length) {
      sBody.innerHTML = '<tr><td colspan="5" class="empty-state">No decoded Shannon UE capability bands available for this device.</td></tr>';
    } else {
      sBody.innerHTML = sortedBands.map(band => `
        <tr>
          <th scope="row">${esc(band)}${band === 'n75' ? ' <span class="pill pill-accent">SDL</span>' : ''}</th>
          ${mnoAggs.map(m => {
            const cap = m.agg.bandCaps.get(band);
            if (!cap) return '<td><span class="band-cell-absent">—</span></td>';
            if (cap.dl_bw && cap.dl_bw !== 'N/A' && !cap.dl_bw.startsWith('Class')) {
              const isGeneric = cap.dl_bw === 'Supported' || cap.dl_bw.startsWith('SDL') || cap.dl_bw === 'EN-DC Anchor';
              const cellText = isGeneric ? cap.dl_bw : `${cap.dl_bw} · ${cap.dl_mimo} · ${cap.dl_qam}`;
              return `<td><span class="band-cell-supported">${esc(cellText)}</span></td>`;
            }
            return `<td><span class="band-cell-partial">${esc(cap.dl_bw || 'Supported')}</span></td>`;
          }).join('')}
        </tr>
      `).join('');
    }

    renderCrossCarrierCombos(mnoAggs);
  }

  function comboChipHtml(combo, isAdded = false, typeLabel = '') {
    const titleParts = [];
    if (typeLabel) titleParts.push(typeLabel);
    if (isAdded) titleParts.push('Added vs baseline');
    const titleAttr = titleParts.length ? ` title="${esc(titleParts.join(' · '))}"` : '';
    const srNote = isAdded ? '<span class="sr-only"> (added vs baseline)</span>' : '';
    return `<span class="combo-chip${isAdded ? ' combo-added' : ''}"${titleAttr}>${esc(combo)}${srNote}</span>`;
  }

  function renderCrossCarrierCombos(mnoAggs) {
    const grid = document.getElementById('mno-combo-grid');
    const rawQuery = (globalComboSearch.value || '').trim().toLowerCase();
    const tokens = rawQuery
      .split(/[+,]/)
      .map(t => t.trim())
      .filter(Boolean);
    const baseData = baselineDeviceData();

    grid.innerHTML = mnoAggs.map(m => {
      const baseRec = baseData?.carriers?.[m.file];
      const baseU = baseRec ? aggregateUecaps(baseRec.uecaps) : null;
      const baseNrCa = baseU ? new Set(baseU.nrCa) : null;
      const baseEndc = baseU ? new Set(baseU.endc) : null;
      const addedNrCa = baseData
        ? new Set(baseNrCa ? m.agg.nrCa.filter(c => !baseNrCa.has(c)) : m.agg.nrCa)
        : new Set();
      const addedEndc = baseData
        ? new Set(baseEndc ? m.agg.endc.filter(c => !baseEndc.has(c)) : m.agg.endc)
        : new Set();

      const allCombos = [
        ...m.agg.nrCa.map(c => ({ type: 'NR-CA', combo: c, isAdded: addedNrCa.has(c) })),
        ...m.agg.endc.map(c => ({ type: 'EN-DC', combo: c, isAdded: addedEndc.has(c) })),
      ];
      const filtered = tokens.length
        ? allCombos.filter(item => {
            const lc = item.combo.toLowerCase();
            return tokens.every(tok => lc.split(/\s*\+\s*/).includes(tok) || lc.includes(tok));
          })
        : allCombos.slice(0, 40);

      const totalHits = tokens.length ? filtered.length : allCombos.length;
      const chips = filtered.length
        ? filtered.slice(0, 120).map(item => comboChipHtml(item.combo, item.isAdded, item.type)).join('')
        : '<span class="empty-state" style="padding: 0.75rem 0;">No matching combinations</span>';

      return `
        <article class="mno-combo-card">
          <h3>
            <span>${esc(m.label)}</span>
            <span class="pill ${totalHits ? 'pill-green' : 'pill-muted'}">${totalHits} match${totalHits === 1 ? '' : 'es'}</span>
          </h3>
          <div class="combo-chip-list">${chips}</div>
        </article>
      `;
    }).join('');
  }

  function renderDiffView() {
    const resultsEl = document.getElementById('diff-results');
    const subtitleEl = document.getElementById('diff-subtitle');
    const isBuildMode = state.diffMode === 'build';

    diffModeBuildBtn.classList.toggle('active', isBuildMode);
    diffModeBuildBtn.setAttribute('aria-pressed', String(isBuildMode));
    diffModeDeviceBtn.classList.toggle('active', !isBuildMode);
    diffModeDeviceBtn.setAttribute('aria-pressed', String(!isBuildMode));
    diffPeerWrap.classList.toggle('hidden', isBuildMode);

    const cur = currentDeviceData();
    if (!cur) return;

    let otherData = null;
    if (isBuildMode) {
      otherData = baselineDeviceData();
      if (!otherData) {
        subtitleEl.textContent = 'Select a baseline build above to see what changed.';
        resultsEl.innerHTML = '<div class="empty-state">No baseline build selected.</div>';
        return;
      }
      subtitleEl.textContent = `${DATABASE.builds[state.compareBuildId].friendly_name} → ${DATABASE.builds[state.buildId].friendly_name}`;
    } else {
      otherData = DATABASE.builds[state.buildId]?.devices?.[state.diffPeerDeviceDir] || null;
      if (!otherData) {
        subtitleEl.textContent = 'No peer device available in this build.';
        resultsEl.innerHTML = '<div class="empty-state">No peer device found in the selected build.</div>';
        return;
      }
      subtitleEl.textContent = `${otherData.friendly_name} vs ${cur.friendly_name} (${DATABASE.builds[state.buildId].friendly_name})`;
    }

    const keys = [...new Set([...Object.keys(otherData.carriers || {}), ...Object.keys(cur.carriers || {})])].sort();
    const cards = [];
    for (const cFile of keys) {
      const a = otherData.carriers?.[cFile];
      const b = cur.carriers?.[cFile];
      if (!a) {
        cards.push(`<details class="diff-card" open><summary><span>${esc(friendlyCarrier(b.carrier_name))} (${esc(cFile)})</span><span class="pill pill-green">Added</span></summary></details>`);
        continue;
      }
      if (!b) {
        cards.push(`<details class="diff-card"><summary><span>${esc(friendlyCarrier(a.carrier_name))} (${esc(cFile)})</span><span class="pill pill-red">Removed</span></summary></details>`);
        continue;
      }
      const d = computeCarrierDiff(a, b);
      if (!d || (d.total === 0 && !d.versionChanged)) continue;
      const lines = [];
      if (d.versionChanged) {
        lines.push(`<div class="diff-line modified">version: ${esc(d.oldVersion)} → ${esc(d.newVersion)}</div>`);
      }
      for (const item of d.added) lines.push(`<div class="diff-line added">+ ${esc(item.key)} = ${esc(formatJsonVal(item.newVal))}</div>`);
      for (const item of d.removed) lines.push(`<div class="diff-line removed">- ${esc(item.key)} (was ${esc(formatJsonVal(item.oldVal))})</div>`);
      for (const item of d.modified) lines.push(`<div class="diff-line modified">~ ${esc(item.key)}: ${esc(formatJsonVal(item.oldVal))} → ${esc(formatJsonVal(item.newVal))}</div>`);
      if (d.addedBands.length) lines.push(`<div class="diff-line added">+ Bands: ${esc(d.addedBands.join(', '))}</div>`);
      if (d.removedBands.length) lines.push(`<div class="diff-line removed">- Bands: ${esc(d.removedBands.join(', '))}</div>`);
      if (d.addedNrCa.length) lines.push(`<div class="diff-line added">+ NR-CA (${d.addedNrCa.length}): ${esc(d.addedNrCa.slice(0, 20).join(', '))}</div>`);
      if (d.addedEndc.length) lines.push(`<div class="diff-line added">+ EN-DC (${d.addedEndc.length}): ${esc(d.addedEndc.slice(0, 20).join(', '))}</div>`);
      for (const mc of d.mdotaChanges) {
        lines.push(`<div class="diff-line modified">~ MCF ${esc(mc.field)}: ${esc(mc.oldVal)} → ${esc(mc.newVal)}</div>`);
      }
      cards.push(`
        <details class="diff-card" ${MNO_FILES.has(cFile) ? 'open' : ''}>
          <summary>
            <span>${esc(friendlyCarrier(b.carrier_name))} <span class="carrier-meta">${esc(cFile)}</span></span>
            <span class="pill pill-accent">${d.total} change${d.total === 1 ? '' : 's'}</span>
          </summary>
          <div class="diff-card-body">${lines.join('')}</div>
        </details>
      `);
    }

    resultsEl.innerHTML = cards.length
      ? cards.join('')
      : '<div class="empty-state">No semantic differences detected for this comparison.</div>';
  }

  // --- Inspector Drawer ------------------------------------------------------

  function openInspector(cFile, initialTab = 'policy') {
    const devData = currentDeviceData();
    const rec = devData?.carriers?.[cFile];
    if (!rec) return;

    state.activeCarrierFile = cFile;
    document.getElementById('inspector-kicker').textContent = `${devData.friendly_name} · ${cFile} · v${rec.version}`;
    document.getElementById('inspector-title').textContent = friendlyCarrier(rec.carrier_name);

    const baseData = baselineDeviceData();
    const baseRec = baseData?.carriers?.[cFile];
    const diff = baseRec ? computeCarrierDiff(baseRec, rec) : null;
    const isAdded = Boolean(baseData && !baseRec);

    // 1. Policy breakdown tab
    const pol = rec.policy || {};
    document.getElementById('ipanel-policy').innerHTML = `
      <div class="panel-inner-pad">
        <div class="policy-grid">
          <article class="policy-card">
            <h3>4G Calling (VoLTE) ${pillForVolte(pol.volte)}</h3>
            <p>${esc(pol.volte?.summary || '')}</p>
            <div class="kv-list">
              <div class="kv-row"><span class="kv-key">carrier_volte_available</span><span class="kv-val">${esc(pol.volte?.available)}</span></div>
              <div class="kv-row"><span class="kv-key">editable_enhanced_4g_lte</span><span class="kv-val">${esc(pol.volte?.editable)}</span></div>
              <div class="kv-row"><span class="kv-key">hide_enhanced_4g_lte</span><span class="kv-val">${esc(pol.volte?.hidden_toggle)}</span></div>
            </div>
          </article>
          <article class="policy-card">
            <h3>Wi-Fi Calling (VoWiFi) ${pillForVowifi(pol.vowifi)}</h3>
            <p>${esc(pol.vowifi?.summary || '')}</p>
            <div class="kv-list">
              <div class="kv-row"><span class="kv-key">carrier_wfc_ims_available</span><span class="kv-val">${esc(pol.vowifi?.available)}</span></div>
              <div class="kv-row"><span class="kv-key">carrier_default_wfc_ims_enabled</span><span class="kv-val">${esc(pol.vowifi?.default_enabled)}</span></div>
              <div class="kv-row"><span class="kv-key">editable_wfc_mode</span><span class="kv-val">${esc(pol.vowifi?.mode_editable)}</span></div>
              <div class="kv-row"><span class="kv-key">default_wfc_ims_mode</span><span class="kv-val">${esc(pol.vowifi?.default_mode_label || 'System default')}</span></div>
              <div class="kv-row"><span class="kv-key">use_home_mode_roaming</span><span class="kv-val">${esc(pol.vowifi?.use_home_mode_roaming)}</span></div>
              ${pol.vowifi?.intl_roaming_supported !== null && pol.vowifi?.intl_roaming_supported !== undefined ? `<div class="kv-row"><span class="kv-key">support_wfc_in_intl_roaming</span><span class="kv-val">${esc(pol.vowifi.intl_roaming_supported)}</span></div>` : ''}
            </div>
          </article>
          <article class="policy-card">
            <h3>5G Standalone &amp; VoNR ${pillForSa5g(pol.sa5g)}</h3>
            <p>5G SA: ${esc(pol.sa5g?.summary)} · VoNR: ${esc(pol.vonr?.summary)}</p>
            <div class="kv-list">
              <div class="kv-row"><span class="kv-key">carrier_nr_availabilities</span><span class="kv-val">${esc(JSON.stringify(pol.sa5g?.nr_availabilities || []))}</span></div>
              <div class="kv-row"><span class="kv-key">nr_advanced_sa_icon</span><span class="kv-val">${esc(pol.sa5g?.plus_icon)}</span></div>
              <div class="kv-row"><span class="kv-key">vonr_enabled</span><span class="kv-val">${esc(pol.vonr?.enabled)}</span></div>
              <div class="kv-row"><span class="kv-key">vonr_setting_visibility</span><span class="kv-val">${esc(pol.vonr?.visible_toggle)}</span></div>
            </div>
          </article>
          <article class="policy-card">
            <h3>Network UI &amp; Safety</h3>
            <p>Carrier-controlled toggles in Android Mobile Network settings.</p>
            <div class="kv-list">
              <div class="kv-row"><span class="kv-key">hide_preferred_network_type</span><span class="kv-val">${esc(pol.network_ui?.hide_preferred_network_type)}</span></div>
              <div class="kv-row"><span class="kv-key">hide_enable_2g</span><span class="kv-val">${esc(pol.network_ui?.hide_2g_toggle)}</span></div>
              <div class="kv-row"><span class="kv-key">default_2g_protection</span><span class="kv-val">${esc(pol.network_ui?.default_2g_protection)}</span></div>
              <div class="kv-row"><span class="kv-key">satellite_keys</span><span class="kv-val">${esc((pol.satellite?.keys || []).length)}</span></div>
            </div>
          </article>
        </div>
      </div>
    `;

    // 2. Radio & Combos tab
    const radioPanel = document.getElementById('ipanel-radio');
    if (rec.mdota && rec.uecaps?.length) {
      const agg = aggregateUecaps(rec.uecaps);
      const addedNrCaSet = isAdded ? new Set(agg.nrCa) : new Set(diff?.addedNrCa || []);
      const addedEndcSet = isAdded ? new Set(agg.endc) : new Set(diff?.addedEndc || []);
      const tierLabel = rec.mdota.drdi_tier ? ` · ${rec.mdota.drdi_tier}` : '';
      radioPanel.innerHTML = `
        <div class="panel-inner-pad">
          <div class="arch-callout">
            <div>
              <h3>MediaTek M90 DRDI Profile (SBPID ${esc(rec.mdota.sbpid)}${esc(tierLabel)})</h3>
              <p>Baseband <code>${esc(rec.mdota.modem_build)}</code> · ${esc(rec.mdota.matched_hashes)} of ${esc(rec.mdota.nwota_combo_hash_entries)} UK NW-OTA hashes resolved from DRDI set ${esc(rec.mdota.drdi_set_index ?? '?')}.</p>
            </div>
          </div>
          <div class="kv-list" style="margin-bottom: 1rem;">
            <div class="kv-row"><span class="kv-key">NW-OTA file(s)</span><span class="kv-val">${esc((rec.mdota.nwota_files || []).join(', '))}</span></div>
            <div class="kv-row"><span class="kv-key">OP-OTA file(s)</span><span class="kv-val">${esc((rec.mdota.opota_files || []).length)} file(s)</span></div>
            <div class="kv-row"><span class="kv-key">NW-OTA SHA-256</span><span class="kv-val">${esc(rec.mdota.nwota_sha256)}</span></div>
          </div>
          <div class="policy-card">
            <h3>Decoded Spectrum <span class="pill pill-sky">${esc(rec.radio_source)}</span></h3>
            <p>LTE anchor: ${esc(agg.lte.join(', ') || '—')}</p>
            <p>5G NR: ${esc(agg.nr.join(', ') || '—')}</p>
          </div>
          <details class="sub-disclosure" open>
            <summary>NR-CA / SA Combinations (${agg.nrCa.length})</summary>
            <div class="combo-chip-list">
              ${agg.nrCa.map(c => comboChipHtml(c, addedNrCaSet.has(c))).join('') || '<span class="carrier-meta">None</span>'}
            </div>
          </details>
          <details class="sub-disclosure">
            <summary>EN-DC Combinations (${agg.endc.length})</summary>
            <div class="combo-chip-list">
              ${agg.endc.map(c => comboChipHtml(c, addedEndcSet.has(c))).join('') || '<span class="carrier-meta">None</span>'}
            </div>
          </details>
        </div>
      `;
    } else if (rec.mdota) {
      radioPanel.innerHTML = `
        <div class="panel-inner-pad">
          <div class="arch-callout">
            <div>
              <h3>Verified MediaTek MCF Profile (SBPID ${esc(rec.mdota.sbpid)})</h3>
              <p>Modem build <code>${esc(rec.mdota.modem_build)}</code>. MCF binaries store pruned 32-bit combo hashes referencing compiled <code>modem.img</code> tables.</p>
            </div>
          </div>
          <div class="kv-list">
            <div class="kv-row"><span class="kv-key">NW-OTA file(s)</span><span class="kv-val">${esc((rec.mdota.nwota_files || []).join(', '))}</span></div>
            <div class="kv-row"><span class="kv-key">OP-OTA file(s)</span><span class="kv-val">${esc((rec.mdota.opota_files || []).join(', '))}</span></div>
            <div class="kv-row"><span class="kv-key">NW-OTA combo hash entries</span><span class="kv-val">${esc(rec.mdota.nwota_combo_hash_entries)}</span></div>
            <div class="kv-row"><span class="kv-key">NW-OTA SHA-256</span><span class="kv-val">${esc(rec.mdota.nwota_sha256)}</span></div>
          </div>
        </div>
      `;
    } else if (!rec.uecaps?.length) {
      radioPanel.innerHTML = '<div class="panel-inner-pad"><div class="empty-state">No decoded Shannon UE capability profile attached for this carrier/device.</div></div>';
    } else {
      const agg = aggregateUecaps(rec.uecaps);
      const addedNrCaSet = isAdded ? new Set(agg.nrCa) : new Set(diff?.addedNrCa || []);
      const addedEndcSet = isAdded ? new Set(agg.endc) : new Set(diff?.addedEndc || []);
      radioPanel.innerHTML = `
        <div class="panel-inner-pad">
          <div class="policy-card">
            <h3>Summary <span class="pill pill-sky">${esc(rec.radio_source)}</span></h3>
            <p>Modem config revision(s): <strong>${esc(agg.versions.join(', ') || 'Unknown')}</strong></p>
            <p>LTE: ${esc(agg.lte.join(', ') || '—')}</p>
            <p>5G NR: ${esc(agg.nr.join(', ') || '—')}</p>
          </div>
          <details class="sub-disclosure" open>
            <summary>NR-CA Combinations (${agg.nrCa.length})</summary>
            <div class="combo-chip-list">
              ${agg.nrCa.map(c => comboChipHtml(c, addedNrCaSet.has(c))).join('') || '<span class="carrier-meta">None</span>'}
            </div>
          </details>
          <details class="sub-disclosure">
            <summary>EN-DC Combinations (${agg.endc.length})</summary>
            <div class="combo-chip-list">
              ${agg.endc.map(c => comboChipHtml(c, addedEndcSet.has(c))).join('') || '<span class="carrier-meta">None</span>'}
            </div>
          </details>
        </div>
      `;
    }

    // 3. APNs tab
    const apnPanel = document.getElementById('ipanel-apns');
    if (!rec.apns?.length) {
      apnPanel.innerHTML = '<div class="panel-inner-pad"><div class="empty-state">No APNs declared in this carrier profile.</div></div>';
    } else {
      apnPanel.innerHTML = `<div class="panel-inner-pad">${rec.apns.map(apn => `
        <article class="apn-card">
          <h3>
            <span>${esc(apn.name || 'Unnamed')} <code>${esc(apn.value || '')}</code></span>
            <span class="pill-stack">
              ${apn.user_visible === false ? '<span class="pill pill-muted">Hidden</span>' : ''}
              ${apn.user_editable === false ? '<span class="pill pill-amber">Locked</span>' : ''}
            </span>
          </h3>
          <div class="kv-list">
            <div class="kv-row"><span class="kv-key">types</span><span class="kv-val">${esc((apn.type || []).join(', ') || '—')}</span></div>
            <div class="kv-row"><span class="kv-key">protocol</span><span class="kv-val">${esc(apn.protocol || '—')}</span></div>
            <div class="kv-row"><span class="kv-key">roaming_protocol</span><span class="kv-val">${esc(apn.roaming_protocol || '—')}</span></div>
          </div>
        </article>
      `).join('')}</div>`;
    }

    // 4. Raw Config & Diff tab
    renderInspectorConfig(rec, diff, isAdded);

    inspectorBackdrop.classList.remove('hidden');
    inspectorPanel.classList.remove('hidden');
    switchInspectorTab(initialTab);
    refreshIcons();
    syncUrl();
  }

  function renderInspectorConfig(rec, diff, isAdded = false) {
    const container = document.getElementById('inspector-config-content');
    const q = (configSearch.value || '').trim().toLowerCase();
    const parts = [];

    if (isAdded) {
      parts.push('<details class="sub-disclosure" open><summary>Changes vs Baseline</summary><div class="diff-card-body"><div class="diff-line added">New carrier profile added in this build (not present in baseline).</div></div></details>');
    } else if (diff && (diff.total > 0 || diff.versionChanged)) {
      const dLines = [];
      if (diff.versionChanged) dLines.push(`<div class="diff-line modified">version: ${esc(diff.oldVersion)} → ${esc(diff.newVersion)}</div>`);
      diff.added.forEach(i => dLines.push(`<div class="diff-line added">+ ${esc(i.key)} = ${esc(formatJsonVal(i.newVal))}</div>`));
      diff.removed.forEach(i => dLines.push(`<div class="diff-line removed">- ${esc(i.key)} (was ${esc(formatJsonVal(i.oldVal))})</div>`));
      diff.modified.forEach(i => dLines.push(`<div class="diff-line modified">~ ${esc(i.key)}: ${esc(formatJsonVal(i.oldVal))} → ${esc(formatJsonVal(i.newVal))}</div>`));
      parts.push(`<details class="sub-disclosure" open><summary>Changes vs Baseline (${dLines.length})</summary><div class="diff-card-body">${dLines.join('')}</div></details>`);
    }

    const flat = flattenConfig(rec.configs || {});
    const rows = Object.keys(flat)
      .sort()
      .filter(k => !q || k.toLowerCase().includes(q) || String(flat[k]).toLowerCase().includes(q))
      .map(k => `<div class="kv-row"><span class="kv-key">${esc(k)}</span><span class="kv-val">${esc(formatJsonVal(flat[k]))}</span></div>`)
      .join('');

    parts.push(`<div class="kv-list">${rows || '<div class="empty-state">No config parameters match.</div>'}</div>`);
    container.innerHTML = parts.join('');
  }

  function closeInspector() {
    inspectorBackdrop.classList.add('hidden');
    inspectorPanel.classList.add('hidden');
    state.activeCarrierFile = '';
    syncUrl();
  }

  // --- Accessible Tabs (WAI-ARIA + hidden="until-found") --------------------

  function switchView(viewName) {
    state.view = viewName;
    document.querySelectorAll('.view-tab').forEach(btn => {
      btn.setAttribute('aria-selected', String(btn.dataset.view === viewName));
    });
    ['matrix', 'spectrum', 'diff'].forEach(name => {
      const panel = document.getElementById(`panel-${name}`);
      if (name === viewName) panel.removeAttribute('hidden');
      else panel.setAttribute('hidden', 'until-found');
    });
    syncUrl();
    if (viewName === 'spectrum') renderSpectrum();
    if (viewName === 'diff') renderDiffView();
  }

  function switchInspectorTab(tabName) {
    state.activeInspectorTab = tabName;
    document.querySelectorAll('.inspector-tab').forEach(btn => {
      btn.setAttribute('aria-selected', String(btn.dataset.itab === tabName));
    });
    ['policy', 'radio', 'apns', 'config'].forEach(name => {
      const panel = document.getElementById(`ipanel-${name}`);
      if (name === tabName) panel.removeAttribute('hidden');
      else panel.setAttribute('hidden', 'until-found');
    });
  }

  function wireTablist(selector, onSelect, dataAttr) {
    const tabs = [...document.querySelectorAll(selector)];
    tabs.forEach((tab, idx) => {
      tab.addEventListener('click', () => onSelect(tab.dataset[dataAttr]));
      tab.addEventListener('keydown', ev => {
        let next = -1;
        if (ev.key === 'ArrowRight') next = (idx + 1) % tabs.length;
        else if (ev.key === 'ArrowLeft') next = (idx - 1 + tabs.length) % tabs.length;
        else if (ev.key === 'Home') next = 0;
        else if (ev.key === 'End') next = tabs.length - 1;
        if (next >= 0) {
          ev.preventDefault();
          tabs[next].focus();
          onSelect(tabs[next].dataset[dataAttr]);
        }
      });
    });
  }

  wireTablist('.view-tab', switchView, 'view');
  wireTablist('.inspector-tab', switchInspectorTab, 'itab');

  // Sync tab selection when browser Find-in-Page reveals a hidden="until-found" panel.
  ['matrix', 'spectrum', 'diff'].forEach(name => {
    document.getElementById(`panel-${name}`).addEventListener('beforematch', () => switchView(name));
  });
  ['policy', 'radio', 'apns', 'config'].forEach(name => {
    document.getElementById(`ipanel-${name}`).addEventListener('beforematch', () => switchInspectorTab(name));
  });

  function renderAll() {
    renderMatrix();
    if (state.view === 'spectrum') renderSpectrum();
    if (state.view === 'diff') renderDiffView();
    if (state.activeCarrierFile && !inspectorPanel.classList.contains('hidden')) {
      openInspector(state.activeCarrierFile, state.activeInspectorTab);
    }
  }

  // Event listeners
  deviceSelect.addEventListener('change', e => {
    state.deviceDir = e.target.value;
    populateBuildSelectors();
    renderAll();
    syncUrl();
  });

  buildSelect.addEventListener('change', e => {
    state.buildId = e.target.value;
    populateBuildSelectors();
    renderAll();
    syncUrl();
  });

  compareSelect.addEventListener('change', e => {
    state.compareBuildId = e.target.value;
    renderAll();
    syncUrl();
  });

  carrierSearch.addEventListener('input', renderMatrix);
  globalComboSearch.addEventListener('input', renderSpectrum);
  configSearch.addEventListener('input', () => {
    const devData = currentDeviceData();
    const rec = devData?.carriers?.[state.activeCarrierFile];
    const baseData = baselineDeviceData();
    const baseRec = baseData?.carriers?.[state.activeCarrierFile];
    const isAdded = Boolean(baseData && !baseRec);
    if (rec) renderInspectorConfig(rec, baseRec ? computeCarrierDiff(baseRec, rec) : null, isAdded);
  });

  document.querySelectorAll('.filter-chip').forEach(btn => {
    btn.addEventListener('click', () => {
      const f = btn.dataset.filter;
      state.filters[f] = !state.filters[f];
      btn.setAttribute('aria-pressed', String(state.filters[f]));
      renderMatrix();
    });
  });

  document.querySelectorAll('.preset-chip').forEach(btn => {
    btn.addEventListener('click', () => {
      globalComboSearch.value = btn.dataset.query;
      document.querySelectorAll('.preset-chip').forEach(b => b.classList.toggle('active', b === btn));
      renderSpectrum();
    });
  });

  diffModeBuildBtn.addEventListener('click', () => {
    state.diffMode = 'build';
    renderDiffView();
  });
  diffModeDeviceBtn.addEventListener('click', () => {
    state.diffMode = 'device';
    renderDiffView();
  });
  diffPeerSelect.addEventListener('change', e => {
    state.diffPeerDeviceDir = e.target.value;
    renderDiffView();
  });

  document.getElementById('btn-close-inspector').addEventListener('click', closeInspector);
  inspectorBackdrop.addEventListener('click', closeInspector);
  document.addEventListener('keydown', ev => {
    if (ev.key === 'Escape' && !inspectorPanel.classList.contains('hidden')) closeInspector();
  });

  // Restore initial state from URL params
  populateDeviceSelect();
  const params = new URLSearchParams(location.search);
  const urlDev = params.get('device');
  state.deviceDir = urlDev && devicesIndex[urlDev] ? urlDev : (deviceDirs[0] || '');
  deviceSelect.value = state.deviceDir;
  state.buildId = params.get('build') || '';
  state.compareBuildId = params.get('compare') || '';
  populateBuildSelectors();
  if (params.get('view')) switchView(params.get('view'));
  renderAll();
  const urlCarrier = params.get('carrier');
  if (urlCarrier && currentDeviceData()?.carriers?.[urlCarrier]) {
    openInspector(urlCarrier, 'policy');
  }
});
