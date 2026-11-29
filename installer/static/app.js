(() => {
  const DEFAULT_CIDR = { calico: "192.168.0.0/16", flannel: "10.244.0.0/16" };

  const navToggle = document.getElementById("navToggle");
  const sidebarBackdrop = document.getElementById("sidebarBackdrop");
  if (navToggle) {
    navToggle.addEventListener("click", () => {
      const open = !document.body.classList.contains("nav-open");
      document.body.classList.toggle("nav-open", open);
      if (sidebarBackdrop) sidebarBackdrop.hidden = !open;
    });
  }
  if (sidebarBackdrop) {
    sidebarBackdrop.addEventListener("click", () => {
      document.body.classList.remove("nav-open");
      sidebarBackdrop.hidden = true;
    });
  }

  let docsLoaded = false;
  async function loadDocs() {
    const root = document.getElementById("docsRoot");
    if (!root || docsLoaded) return;
    try {
      const res = await fetch("/static/docs-content.html?v=4");
      if (!res.ok) throw new Error("docs fetch failed");
      root.innerHTML = await res.text();
      docsLoaded = true;
    } catch (err) {
      root.innerHTML = `<p class="hint" style="color:var(--danger)">Failed to load documentation: ${err}</p>`;
    }
  }

  function showPage(name) {
    document.querySelectorAll(".page").forEach((el) => {
      const on = el.dataset.page === name;
      el.classList.toggle("active", on);
      el.hidden = !on;
    });
    document.querySelectorAll(".nav-item[data-page]").forEach((el) => {
      const on = el.dataset.page === name;
      el.classList.toggle("active", on);
      if (on) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    });
    document.body.classList.remove("nav-open");
    if (sidebarBackdrop) sidebarBackdrop.hidden = true;
    if (name === "monitor") refreshProgress();
    if (name === "docs") loadDocs();
    if (name === "iso") refreshIsoPage();
    if (name === "kvm") refreshKvmPage();
  }

  document.querySelectorAll(".nav-item[data-page]").forEach((btn) => {
    btn.addEventListener("click", () => showPage(btn.dataset.page));
  });

  const nodesEl = document.getElementById("nodes");
  const cniEl = document.getElementById("cni");
  const podCidrEl = document.getElementById("podCidr");
  const statusEl = document.getElementById("status");
  const resultsEl = document.getElementById("results");
  const downloadLink = document.getElementById("downloadLink");
  const progressPanel = document.getElementById("progressPanel");
  const progressList = document.getElementById("progressList");
  const progressEmpty = document.getElementById("progressEmpty");
  let progressTimer = null;

  function apiToken() {
    try {
      return sessionStorage.getItem("kubeops_api_token") || "";
    } catch (_) {
      return "";
    }
  }

  function setApiToken(tok) {
    const value = (tok || "").trim();
    try {
      if (value) sessionStorage.setItem("kubeops_api_token", value);
      else sessionStorage.removeItem("kubeops_api_token");
    } catch (_) {
      /* ignore */
    }
    const isoTok = document.getElementById("isoApiToken");
    if (isoTok && isoTok.value.trim() !== value) isoTok.value = value;
    const kvmTok = document.getElementById("kvmApiToken");
    if (kvmTok && kvmTok.value.trim() !== value) kvmTok.value = value;
    return value;
  }

  function authHeaders() {
    const tok = apiToken();
    return tok ? { Authorization: `Bearer ${tok}` } : {};
  }

  function authErrorHint(err) {
    const msg = String(err && err.message ? err.message : err || "");
    if (/unauthorized|401/i.test(msg) || !apiToken()) {
      return (
        "Unauthorized — ISO APIs need the installer API token. " +
        "Generate Ignition first (token is saved automatically), or paste " +
        "KUBEOPS_API_TOKEN from /etc/kubeops/installer.env into API token and Refresh."
      );
    }
    return msg;
  }

  const kubeconfigCta = document.getElementById("kubeconfigCta");
  const kubeconfigDownloadBtn = document.getElementById("kubeconfigDownloadBtn");
  const kubeconfigSaveHostBtn = document.getElementById("kubeconfigSaveHostBtn");
  const kubeconfigSaveStatus = document.getElementById("kubeconfigSaveStatus");
  const kubeconfigHostPathHint = document.getElementById("kubeconfigHostPathHint");

  function allCpNodeReady(data) {
    if (data && data.kubeconfig_available === true) return true;
    const nodes = (data && data.nodes) || {};
    const cps = Object.values(nodes).filter(
      (n) => !n.role || n.role === "control-plane"
    );
    if (!cps.length) return false;
    return cps.every((n) => {
      const c = n.conditions || {};
      return c.node_ready === true || c.node_ready === "true";
    });
  }

  function updateKubeconfigCta(data) {
    if (!kubeconfigCta || !kubeconfigDownloadBtn) return;
    const ready = allCpNodeReady(data);
    kubeconfigCta.hidden = !ready;
    if (ready) {
      const cname = (data && data.cluster_name) || "cluster";
      const hostPath =
        (data && data.kubeconfig_host_path) || `/root/${cname}-config`;
      kubeconfigDownloadBtn.href = `/api/cluster/kubeconfig${authQuery()}`;
      kubeconfigDownloadBtn.setAttribute("download", `${cname}-config`);
      if (kubeconfigHostPathHint) kubeconfigHostPathHint.textContent = hostPath;
    }
  }

  async function saveKubeconfigToHost() {
    if (!kubeconfigSaveHostBtn) return;
    kubeconfigSaveHostBtn.disabled = true;
    if (kubeconfigSaveStatus) {
      kubeconfigSaveStatus.hidden = false;
      kubeconfigSaveStatus.classList.remove("err");
      kubeconfigSaveStatus.textContent = "Saving to host…";
    }
    try {
      const res = await fetch("/api/cluster/kubeconfig/save-host", {
        method: "POST",
        headers: authHeaders(),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || res.statusText || "save failed");
      }
      if (kubeconfigSaveStatus) {
        kubeconfigSaveStatus.classList.remove("err");
        kubeconfigSaveStatus.textContent = `Saved ${data.path} (${data.bytes || "?"} bytes)`;
      }
      if (kubeconfigHostPathHint && data.path) {
        kubeconfigHostPathHint.textContent = data.path;
      }
    } catch (err) {
      if (kubeconfigSaveStatus) {
        kubeconfigSaveStatus.classList.add("err");
        kubeconfigSaveStatus.textContent = String(
          err && err.message ? err.message : err
        );
      }
    } finally {
      kubeconfigSaveHostBtn.disabled = false;
    }
  }

  if (kubeconfigSaveHostBtn) {
    kubeconfigSaveHostBtn.addEventListener("click", () => {
      saveKubeconfigToHost();
    });
  }

  function renderProgress(data) {
    const nodes = (data && data.nodes) || {};
    const rows = Object.values(nodes).sort((a, b) =>
      String(a.hostname).localeCompare(String(b.hostname))
    );
    if (!rows.length) {
      progressList.innerHTML = "";
      if (progressEmpty) progressEmpty.hidden = false;
      updateKubeconfigCta(null);
      return;
    }
    if (progressEmpty) progressEmpty.hidden = true;
    progressList.innerHTML = rows
      .map((n) => {
        const phase = n.phase || "pending";
        const pct = Math.max(0, Math.min(100, Number(n.percent) || 0));
        const cond = n.conditions || {};
        const chipKeys = ["kubelet", "apiserver", "etcd", "cni_pods", "node_ready"];
        if (Object.prototype.hasOwnProperty.call(cond, "platform") || phase === "platform") {
          chipKeys.push("platform");
        }
        const chips = chipKeys
          .map((k) => {
            const on = cond[k] === true || cond[k] === "true";
            return `<span class="${on ? "on" : "off"}">${k}:${on ? "on" : "off"}</span>`;
          })
          .join("");
        const err = n.last_error
          ? `<p class="progress-detail" style="color:var(--danger)">${n.last_error}</p>`
          : "";
        return `
          <div class="progress-row">
            <div class="progress-head">
              <span class="host">${n.hostname}${n.ip ? " · " + n.ip : ""}${n.bootstrap ? " · " + n.bootstrap : ""}</span>
              <span class="phase-badge ${phase}">${phase}</span>
              <span class="meta">${pct}% · ${n.updated_at || ""}</span>
            </div>
            <div class="progress-bar"><span style="width:${pct}%"></span></div>
            <p class="progress-detail">${n.detail || ""}</p>
            <div class="progress-conditions">${chips}</div>
            ${err}
          </div>`;
      })
      .join("");
    updateKubeconfigCta(data);
  }

  async function refreshProgress() {
    const tok = apiToken();
    if (!tok) return;
    try {
      const res = await fetch("/api/cluster/progress", { headers: authHeaders() });
      if (!res.ok) return;
      const data = await res.json();
      renderProgress(data);
    } catch (_) {
      /* ignore poll errors */
    }
  }

  function startProgressPolling() {
    refreshProgress();
    if (progressTimer) clearInterval(progressTimer);
    progressTimer = setInterval(refreshProgress, 3000);
  }

  function showStatus(msg, ok) {
    statusEl.textContent = msg;
    statusEl.className = "status show " + (ok ? "ok" : "err");
  }

  function addNode(hostname = "", role = "worker", ip = "") {
    const row = document.createElement("div");
    row.className = "node-row";
    row.innerHTML = `
      <label>Name (not IP)
        <input type="text" class="hostname" value="${hostname}" placeholder="cp1.kubeops.com" autocomplete="off" />
      </label>
      <label>Role
        <select class="role">
          <option value="control-plane"${role === "control-plane" ? " selected" : ""}>control-plane</option>
          <option value="worker"${role === "worker" ? " selected" : ""}>worker</option>
        </select>
      </label>
      <label>IPv4 address
        <input type="text" class="node-ip" value="${ip}" placeholder="192.168.200.10" autocomplete="off" />
      </label>
      <button type="button" class="btn btn-ghost remove">Remove</button>
    `;
    row.querySelector(".remove").addEventListener("click", () => {
      if (nodesEl.children.length <= 1) return;
      row.remove();
    });
    nodesEl.appendChild(row);
  }

  function syncCidrPlaceholder() {
    const cni = cniEl.value;
    podCidrEl.placeholder = DEFAULT_CIDR[cni] || "";
    if (!podCidrEl.dataset.touched) {
      podCidrEl.value = "";
    }
  }

  cniEl.addEventListener("change", syncCidrPlaceholder);
  podCidrEl.addEventListener("input", () => {
    podCidrEl.dataset.touched = podCidrEl.value.trim() ? "1" : "";
  });

  document.getElementById("addNode").addEventListener("click", () => addNode());

  // Start with a single blank control-plane row (no hard-coded lab IPs).
  // Lab network / last generate can prefill via refreshIgnitionFromLabNet().
  addNode("", "control-plane", "");
  syncCidrPlaceholder();

  function formatApiError(data) {
    if (!data) return "request failed";
    const d = data.detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      return d
        .map((e) => {
          const loc = (e.loc || []).filter((x) => x !== "body").join(".");
          return loc ? `${loc}: ${e.msg}` : e.msg || JSON.stringify(e);
        })
        .join("\n");
    }
    return JSON.stringify(data);
  }

  const hostInput = document.getElementById("serveHost");
  const locHost = window.location.hostname || "";
  if (locHost && locHost !== "127.0.0.1" && locHost !== "localhost") {
    hostInput.value = locHost;
  } else {
    // Prefer libvirt gateway when opened via localhost; Lab network may override.
    hostInput.value = "192.168.200.1";
  }

  const cpEndpointEl = document.getElementById("cpEndpoint");
  if (cpEndpointEl) {
    cpEndpointEl.addEventListener("input", () => {
      cpEndpointEl.dataset.touched = cpEndpointEl.value.trim() ? "1" : "";
    });
  }

  async function refreshIgnitionFromLabNet() {
    if (!apiToken()) return;
    try {
      const res = await fetch("/api/lab-network", { headers: authHeaders() });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) return;
      const enabled = (data.hosts || []).filter(
        (h) => h.enabled && h.hostname && h.ip
      );
      if (enabled.length && nodesEl && !nodesEl.querySelector(".hostname")?.value) {
        nodesEl.innerHTML = "";
        enabled.forEach((h) =>
          addNode(h.hostname, h.role || "control-plane", h.ip)
        );
      }
      if (data.vip && document.getElementById("labVip")) {
        document.getElementById("labVip").value = data.vip;
      }
      if (data.gateway && document.getElementById("labGw")) {
        document.getElementById("labGw").value = data.gateway;
      }
      // HA: suggest VIP:6443. SNO (1 CP): leave CPE blank so API uses node IP.
      if (cpEndpointEl && !cpEndpointEl.dataset.touched) {
        if (enabled.length > 1 && data.vip) {
          cpEndpointEl.value = `${data.vip}:6443`;
        } else if (enabled.length <= 1) {
          cpEndpointEl.value = "";
        }
      }
      if (
        data.gateway &&
        hostInput &&
        (!hostInput.value || hostInput.value === "192.168.200.1") &&
        (locHost === "127.0.0.1" || locHost === "localhost" || !locHost)
      ) {
        hostInput.value = data.gateway;
      }
    } catch (_) {
      /* ignore */
    }
  }

  document.getElementById("wizard").classList.add("active");

  const platformToggle = document.getElementById("installPlatform");
  const platformState = document.getElementById("installPlatformState");
  const platformVersionField = document.getElementById("platformVersionField");
  const platformVersionEl = document.getElementById("platformVersion");
  let platformVersionsLoaded = false;

  async function loadPlatformVersions() {
    if (!platformVersionEl || platformVersionsLoaded) return;
    try {
      const res = await fetch("/api/platform/versions");
      const data = await res.json().catch(() => ({}));
      const latest = data.latest || null;
      const versions = Array.isArray(data.versions) ? data.versions : [];
      const opts = [];
      opts.push(
        `<option value="latest">latest${latest ? " (" + latest + ")" : ""}</option>`
      );
      versions.forEach((v) => {
        if (!v || v === latest) {
          /* still list concrete versions; latest stays default */
        }
        opts.push(`<option value="${v}">${v}</option>`);
      });
      // Deduplicate while keeping latest first
      const seen = new Set();
      platformVersionEl.innerHTML = opts
        .filter((html) => {
          const m = html.match(/value="([^"]+)"/);
          const key = m ? m[1] : html;
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        })
        .join("");
      platformVersionEl.value = "latest";
      platformVersionsLoaded = true;
    } catch (_) {
      platformVersionEl.innerHTML = '<option value="latest">latest</option>';
      platformVersionEl.value = "latest";
    }
  }

  function syncPlatformToggle() {
    if (!platformToggle || !platformState) return;
    const on = !!platformToggle.checked;
    platformState.textContent = on ? "On" : "Off";
    if (platformVersionField) {
      platformVersionField.hidden = !on;
      if (on) loadPlatformVersions();
    }
  }
  if (platformToggle) {
    platformToggle.addEventListener("change", syncPlatformToggle);
    syncPlatformToggle();
  }

  const untaintToggle = document.getElementById("untaintControlPlanes");
  const untaintState = document.getElementById("untaintControlPlanesState");
  function syncUntaintToggle() {
    if (!untaintToggle || !untaintState) return;
    untaintState.textContent = untaintToggle.checked ? "On" : "Off";
  }
  if (untaintToggle) {
    untaintToggle.addEventListener("change", syncUntaintToggle);
    syncUntaintToggle();
  }

  document.getElementById("generateBtn").addEventListener("click", async () => {
    resultsEl.innerHTML = "";
    downloadLink.style.display = "none";
    const sshText = document.getElementById("sshKeys").value.trim();
    if (!sshText) {
      showStatus("Paste at least one SSH public key before generating.", false);
      document.getElementById("sshKeys").focus();
      return;
    }
    const ipv4 = /^\d{1,3}(?:\.\d{1,3}){3}$/;
    const nodes = [...nodesEl.querySelectorAll(".node-row")].map((row) => {
      let hostname = row.querySelector(".hostname").value.trim();
      let ip = row.querySelector(".node-ip").value.trim() || null;
      // Auto-fix swapped fields: IP typed into Name
      if (ipv4.test(hostname)) {
        if (!ip) ip = hostname;
        hostname = "";
      }
      return {
        hostname,
        role: row.querySelector(".role").value,
        ip,
      };
    });
    const badName = nodes.find((n) => !n.hostname || ipv4.test(n.hostname));
    if (badName) {
      showStatus(
        "Each node needs a short Name like cp1 (left), and its IPv4 in the IP field (right). Do not put the IP in Name.",
        false
      );
      return;
    }
    const serveHost = hostInput.value.trim() || "192.168.200.1";
    const servePort = Number(window.location.port) || 8787;
    const autoBootstrap = document.getElementById("autoBootstrap").value === "1";
    const installPlatform = !!document.getElementById("installPlatform").checked;
    const untaintControlPlanes = !!document.getElementById("untaintControlPlanes")
      .checked;
    const platformVersionRaw = (
      document.getElementById("platformVersion")?.value || "latest"
    ).trim();
    const platformVersion =
      !installPlatform || !platformVersionRaw || platformVersionRaw === "latest"
        ? null
        : platformVersionRaw;
    const clusterName = (document.getElementById("clusterName").value || "").trim();
    if (!clusterName) {
      showStatus("Cluster name is required.", false);
      document.getElementById("clusterName").focus();
      return;
    }
    const body = {
      cluster_name: clusterName,
      cni: cniEl.value,
      pod_cidr: podCidrEl.value.trim() || null,
      k8s_version: document.getElementById("k8sVersion").value.trim(),
      ssh_keys_text: sshText,
      password: document.getElementById("password").value || null,
      nodes,
      serve_host: serveHost,
      serve_port: servePort,
      auto_bootstrap: autoBootstrap,
      install_kubeops_platform: installPlatform,
      platform_version: platformVersion,
      untaint_control_planes: untaintControlPlanes,
      control_plane_endpoint: document.getElementById("cpEndpoint").value.trim() || null,
      join_info_url: `http://${serveHost}:${servePort}/api/cluster/join-info`,
      bootstrap_token_ttl:
        document.getElementById("bootstrapTokenTtl").value.trim() || "24h",
    };
    try {
      showStatus("Generating…", true);
      const res = await fetch("/api/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(formatApiError(data));
      }
      if (data.api_token) {
        setApiToken(data.api_token);
      }
      const ln = data.lab_network || {};
      const lnOk = ln.ok !== false && ln.applied !== false;
      const lnMsg =
        ln.message ||
        (data.lab_network ? "Lab network synced from Ignition nodes" : "");
      showStatus(
        `Generated ${data.id}\ncluster=${data.cluster_name || clusterName}\nCNI=${data.cni} podCIDR=${data.pod_cidr}\nauto=${data.auto_bootstrap} platform=${data.install_kubeops_platform ? "on" : "off"}${data.install_kubeops_platform ? " @" + (data.platform_version || "latest") : ""} untaint=${data.untaint_control_planes ? "on" : "off"} endpoint=${data.control_plane_endpoint || "-"}\nartifacts=${data.artifact_base_url || "-"}\nauth=${data.auth_required ? "required" : "off"}\nzip=${data.zip || "-"}${lnMsg ? "\nLab network: " + lnMsg : ""}`,
        lnOk
      );
      downloadLink.href = data.download_url;
      downloadLink.style.display = "inline-flex";
      const urls = Object.entries(data.ign_urls || {})
        .map(([h, u]) => `<div><code>${h}</code> → <a href="${u}" target="_blank" rel="noopener">${u}</a></div>`)
        .join("");
      const tokHint = data.api_token
        ? `<p class="hint">API token (keep secret; already in Ignition URLs): <code>${data.api_token}</code></p>
           <p class="hint">Host: <code>export KUBEOPS_API_TOKEN=${data.api_token}</code> before restarting serve</p>`
        : "";
      resultsEl.innerHTML = `
        <p class="hint" style="margin-top:1rem">Files: ${data.files.join(", ")}</p>
        <p class="hint">Join-info + artifacts + /ign require Bearer/?token= auth</p>
        <p class="hint">Join-info: <code>${data.join_info_url || "n/a"}</code></p>
        <p class="hint">Artifacts: <code>${data.artifact_base_url || "n/a"}</code> (keep installer running)</p>
        ${tokHint}
        <div>${urls}</div>
      `;
      if (data.progress) {
        renderProgress(data.progress);
      }
      startProgressPolling();
      if (data.lab_network && data.lab_network.hosts) {
        renderLabNet(data.lab_network);
        if (lnMsg) showLabNetStatus(lnMsg, lnOk);
      } else if (data.lab_network) {
        refreshLabNetwork();
      }
      // Stay on generate if DHCP/VIP apply failed so the warning is visible
      if (lnOk) showPage("monitor");
    } catch (err) {
      showStatus(String(err.message || err), false);
    }
  });

  const isoRunEl = document.getElementById("isoRun");
  const isoDestDeviceEl = document.getElementById("isoDestDevice");
  const isoBaseIsoEl = document.getElementById("isoBaseIso");
  const isoDestConsoleEl = document.getElementById("isoDestConsole");
  const isoApiTokenEl = document.getElementById("isoApiToken");
  const isoToolStatusEl = document.getElementById("isoToolStatus");
  const isoStatusEl = document.getElementById("isoStatus");
  const isoResultsEl = document.getElementById("isoResults");

  if (isoApiTokenEl) {
    isoApiTokenEl.value = apiToken();
    isoApiTokenEl.addEventListener("change", () => {
      setApiToken(isoApiTokenEl.value);
      refreshIsoPage();
    });
    isoApiTokenEl.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        setApiToken(isoApiTokenEl.value);
        refreshIsoPage();
      }
    });
  }

  function showIsoStatus(msg, ok) {
    if (!isoStatusEl) return;
    isoStatusEl.textContent = msg;
    isoStatusEl.classList.add("show");
    isoStatusEl.classList.toggle("ok", !!ok);
    isoStatusEl.classList.toggle("err", !ok);
  }

  function authQuery() {
    const tok = apiToken();
    return tok ? `?token=${encodeURIComponent(tok)}` : "";
  }

  async function refreshIsoPage() {
    if (!isoRunEl) return;
    if (isoApiTokenEl && isoApiTokenEl.value.trim()) {
      setApiToken(isoApiTokenEl.value);
    }
    if (!apiToken()) {
      showIsoStatus(authErrorHint(new Error("unauthorized")), false);
      if (isoToolStatusEl) {
        isoToolStatusEl.textContent = "Waiting for API token…";
      }
      return;
    }
    try {
      const res = await fetch("/api/iso/status", { headers: authHeaders() });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(formatApiError(data));
      showIsoStatus("", true);
      isoStatusEl.classList.remove("show");
      const tool = data.tool || {};
      if (isoToolStatusEl) {
        if (tool.ok) {
          isoToolStatusEl.textContent = `Tool: ${tool.version || "coreos-installer"} · base ISO ${
            data.base_iso_present ? "found" : "MISSING"
          } at ${data.base_iso || "-"}`;
        } else {
          isoToolStatusEl.textContent = `Tool missing: ${tool.error || "install coreos-installer on the host"}`;
        }
      }
      if (isoBaseIsoEl && !isoBaseIsoEl.value && data.base_iso) {
        isoBaseIsoEl.placeholder = data.base_iso;
        isoBaseIsoEl.value = data.base_iso_present ? data.base_iso : "";
      }
      if (isoDestDeviceEl && data.default_dest_device && !isoDestDeviceEl.dataset.touched) {
        isoDestDeviceEl.value = data.default_dest_device;
      }
      const runs = data.runs || [];
      const prev = isoRunEl.value;
      isoRunEl.innerHTML = runs.length
        ? runs
            .map((r) => {
              const label = `${r.id}${r.cluster_name ? " · " + r.cluster_name : ""} · ${
                (r.nodes || []).length
              } nodes${(r.iso_files || []).length ? " · isos ready" : ""}`;
              return `<option value="${r.id}">${label}</option>`;
            })
            .join("")
        : `<option value="">No generate runs with .ign files</option>`;
      if (prev && [...isoRunEl.options].some((o) => o.value === prev)) {
        isoRunEl.value = prev;
      }
      // Show existing ISOs for selected run
      const selected = runs.find((r) => r.id === isoRunEl.value);
      if (selected && (selected.iso_files || []).length) {
        isoResultsEl.innerHTML = `<p class="hint">Existing ISOs in this run:</p><div>${selected.iso_files
          .map(
            (f) =>
              `<div><a class="btn btn-ghost" href="/api/iso/download/${selected.id}/${f}${authQuery()}">${f}</a></div>`
          )
          .join("")}</div>`;
      } else if (isoResultsEl && !(isoResultsEl.dataset.built === "1")) {
        isoResultsEl.innerHTML = "";
      }
    } catch (err) {
      showIsoStatus(authErrorHint(err), false);
    }
  }

  if (isoDestDeviceEl) {
    isoDestDeviceEl.addEventListener("input", () => {
      isoDestDeviceEl.dataset.touched = "1";
    });
  }
  if (document.getElementById("isoRefreshBtn")) {
    document.getElementById("isoRefreshBtn").addEventListener("click", () => {
      if (isoResultsEl) isoResultsEl.dataset.built = "";
      refreshIsoPage();
    });
  }
  if (isoRunEl) {
    isoRunEl.addEventListener("change", () => {
      if (isoResultsEl) isoResultsEl.dataset.built = "";
      refreshIsoPage();
    });
  }
  if (document.getElementById("isoBuildBtn")) {
    document.getElementById("isoBuildBtn").addEventListener("click", async () => {
      if (isoApiTokenEl && isoApiTokenEl.value.trim()) {
        setApiToken(isoApiTokenEl.value);
      }
      if (!apiToken()) {
        showIsoStatus(authErrorHint(new Error("unauthorized")), false);
        return;
      }
      const runId = (isoRunEl && isoRunEl.value) || "";
      if (!runId) {
        showIsoStatus("Generate Ignition first, then pick a run.", false);
        return;
      }
      const dest = (isoDestDeviceEl.value || "auto").trim() || "auto";
      const destOk =
        dest.toLowerCase() === "auto" ||
        dest.toLowerCase() === "largest" ||
        dest.startsWith("/dev/");
      if (!destOk) {
        showIsoStatus("Install disk must be auto or a /dev/ path (e.g. /dev/vda).", false);
        return;
      }
      const body = {
        run_id: runId,
        dest_device: dest,
        base_iso: (isoBaseIsoEl.value || "").trim() || null,
        dest_console: (isoDestConsoleEl.value || "").trim() || null,
      };
      try {
        showIsoStatus(
          "Building ISOs… this copies the ~1GB live image per node and may take a few minutes.",
          true
        );
        isoResultsEl.innerHTML = "";
        const res = await fetch("/api/iso/build", {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify(body),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(formatApiError(data));
        showIsoStatus(
          `Built ${data.isos.length} ISO(s) for ${data.run_id} → ${data.dest_device}\n${data.warning || ""}`,
          true
        );
        isoResultsEl.dataset.built = "1";
        isoResultsEl.innerHTML = (data.isos || [])
          .map((item) => {
            const mb = (item.size_bytes / (1024 * 1024)).toFixed(1);
            const href = `${item.download_url}${authQuery()}`;
            return `<div class="iso-row"><code>${item.hostname}</code> · ${mb} MiB · <a class="btn btn-ghost" href="${href}">Download ${item.iso}</a></div>`;
          })
          .join("");
      } catch (err) {
        showIsoStatus(authErrorHint(err), false);
      }
    });
  }

  // —— KVM Deployer ——
  const kvmRunEl = document.getElementById("kvmRun");
  const kvmApiTokenEl = document.getElementById("kvmApiToken");
  const kvmChecksEl = document.getElementById("kvmChecks");
  const kvmHostMetaEl = document.getElementById("kvmHostMeta");
  const kvmEligibleBadge = document.getElementById("kvmEligibleBadge");
  const kvmVmsEl = document.getElementById("kvmVms");
  const kvmTotalsEl = document.getElementById("kvmTotals");
  const kvmStatusEl = document.getElementById("kvmStatus");
  const kvmDeployListEl = document.getElementById("kvmDeployList");
  const kvmMonitorCta = document.getElementById("kvmMonitorCta");
  const kvmDeployBtn = document.getElementById("kvmDeployBtn");
  let kvmPlans = [];
  let kvmSelectedNodes = [];
  let kvmHostEligible = false;
  let kvmStatusTimer = null;

  function showKvmStatus(msg, ok) {
    if (!kvmStatusEl) return;
    kvmStatusEl.textContent = msg || "";
    kvmStatusEl.classList.toggle("show", !!msg);
    kvmStatusEl.classList.toggle("ok", !!ok);
    kvmStatusEl.classList.toggle("err", !ok && !!msg);
  }

  function syncKvmToken() {
    if (kvmApiTokenEl && kvmApiTokenEl.value.trim()) {
      setApiToken(kvmApiTokenEl.value);
    }
  }

  function renderHostCheck(data) {
    const host = (data && data.host) || {};
    const detailsEl = document.getElementById("kvmHostDetails");
    const countEl = document.getElementById("kvmHostCheckCount");
    kvmLastHostDiskFree =
      host.disk_free_gb != null ? Number(host.disk_free_gb) : null;
    kvmHostEligible = !!(data && data.eligible);
    const checks = (data && data.checks) || [];
    const pass = checks.filter((c) => c.ok).length;
    const fail = checks.length - pass;
    if (kvmEligibleBadge) {
      if (kvmHostEligible) {
        kvmEligibleBadge.textContent = "Eligible for KVM cluster";
      } else if (fail > 0) {
        const first = checks.find((c) => !c.ok);
        kvmEligibleBadge.textContent = first
          ? `Not eligible — ${first.name}`
          : "Not eligible";
      } else {
        kvmEligibleBadge.textContent = "Not eligible";
      }
      kvmEligibleBadge.classList.toggle("ok", kvmHostEligible);
      kvmEligibleBadge.classList.toggle("bad", !kvmHostEligible);
    }
    if (kvmHostMetaEl) {
      kvmHostMetaEl.innerHTML = [
        ["Host", host.hostname || "-"],
        ["CPUs", host.cpus ?? "-"],
        ["RAM", host.memory_available_mb != null ? `${host.memory_available_mb} MiB avail` : "-"],
        ["Disk", host.disk_free_gb != null ? `${host.disk_free_gb} GiB free` : "-"],
        ["Network", host.network || "k8snet"],
      ]
        .map(([k, v]) => `<span><strong>${k}</strong> ${v}</span>`)
        .join("");
    }
    if (kvmChecksEl) {
      kvmChecksEl.innerHTML = checks
        .map((c) => {
          const ok = !!c.ok;
          return `<div class="kvm-check ${ok ? "ok" : "bad"}">
            <span class="mark">${ok ? "✓" : "✗"}</span>
            <span class="name">${c.name}</span>
            <span class="detail">${c.detail || ""}${c.required === false ? " · optional" : ""}</span>
          </div>`;
        })
        .join("");
    }
    if (countEl) {
      countEl.textContent = checks.length
        ? `(${pass}/${checks.length} pass${fail ? `, ${fail} fail` : ""})`
        : "";
    }
    // Auto-open checklist whenever any check fails (VIP mismatch, missing tools, …)
    if (detailsEl && fail > 0) {
      detailsEl.open = true;
    }
    updateKvmDeployEnabled();
  }

  function planTotals(nodes) {
    return {
      vcpus: nodes.reduce((s, n) => s + (Number(n.vcpus) || 0), 0),
      memory_mb: nodes.reduce((s, n) => s + (Number(n.memory_mb) || 0), 0),
      disk_gb: nodes.reduce((s, n) => s + (Number(n.disk_gb) || 0), 0),
      nodes: nodes.length,
    };
  }

  function renderKvmTotals() {
    const t = planTotals(kvmSelectedNodes);
    if (kvmTotalsEl) {
      if (!kvmSelectedNodes.length) {
        kvmTotalsEl.textContent =
          "No ISO run selected (build ISOs on the ISO Creation page first).";
        return;
      }
      let msg = `Plan: ${t.nodes} VMs · ${t.vcpus} vCPUs · ${t.memory_mb} MiB RAM · ${t.disk_gb} GiB disk (qcow2 sparse)`;
      if (kvmLastPlanFit && kvmLastPlanFit.disk_gb && kvmLastPlanFit.disk_gb.warning) {
        msg += ` — ${kvmLastPlanFit.disk_gb.warning}`;
      }
      kvmTotalsEl.textContent = msg;
    }
  }

  let kvmLastPlanFit = null;

  async function refreshKvmPlanFit() {
    const t = planTotals(kvmSelectedNodes);
    if (!t.nodes || !apiToken()) {
      kvmLastPlanFit = null;
      return;
    }
    try {
      // Re-use host-check with client-side sparse rules mirrored in totals text;
      // server enforces on deploy. Soft client check via last host disk_free.
      const diskFree = kvmLastHostDiskFree;
      if (diskFree != null) {
        const sparseNeed = Math.max(20, t.nodes * 5 + 10);
        kvmLastPlanFit = {
          disk_gb: {
            need: t.disk_gb,
            sparse_need: sparseNeed,
            have_free: diskFree,
            ok: diskFree >= sparseNeed,
            warning:
              diskFree < t.disk_gb && diskFree >= sparseNeed
                ? `Free ${diskFree} GiB < virtual ${t.disk_gb} GiB (OK for sparse qcow2)`
                : diskFree < sparseNeed
                  ? `Need ~${sparseNeed} GiB free working space, have ${diskFree} GiB`
                  : null,
          },
          ok: diskFree >= sparseNeed,
        };
      }
    } catch (_) {
      kvmLastPlanFit = null;
    }
    renderKvmTotals();
  }

  let kvmLastHostDiskFree = null;

  function renderKvmVms() {
    if (!kvmVmsEl) return;
    if (!kvmSelectedNodes.length) {
      kvmVmsEl.innerHTML = `<p class="hint">No customized ISOs in this run.</p>`;
      updateKvmDeployEnabled();
      return;
    }
    kvmVmsEl.innerHTML = kvmSelectedNodes
      .map((n, idx) => {
        return `<div class="kvm-vm-row" data-idx="${idx}">
          <div class="kvm-vm-head">
            <span class="host">${n.hostname}</span>
            <span class="meta">${n.role} · VM ${n.vm_name} · ${n.ip || "dhcp"}${n.dhcp_ip && n.dhcp_ip !== n.ip ? " (DHCP " + n.dhcp_ip + ")" : ""} · ${n.mac || "-"}${n.warning ? " · ⚠ " + n.warning : ""}</span>
          </div>
          <div class="kvm-steppers">
            <div class="kvm-step">
              <span class="label">vCPUs</span>
              <div class="kvm-step-controls">
                <button type="button" class="btn btn-ghost btn-step" data-field="vcpus" data-delta="-1" data-idx="${idx}">−</button>
                <span class="val" data-val="vcpus">${n.vcpus}</span>
                <button type="button" class="btn btn-ghost btn-step" data-field="vcpus" data-delta="1" data-idx="${idx}">+</button>
              </div>
            </div>
            <div class="kvm-step">
              <span class="label">Memory (MiB)</span>
              <div class="kvm-step-controls">
                <button type="button" class="btn btn-ghost btn-step" data-field="memory_mb" data-delta="-1024" data-idx="${idx}">−</button>
                <span class="val" data-val="memory_mb">${n.memory_mb}</span>
                <button type="button" class="btn btn-ghost btn-step" data-field="memory_mb" data-delta="1024" data-idx="${idx}">+</button>
              </div>
            </div>
            <div class="kvm-step">
              <span class="label">Disk (GiB)</span>
              <div class="kvm-step-controls">
                <button type="button" class="btn btn-ghost btn-step" data-field="disk_gb" data-delta="-5" data-idx="${idx}">−</button>
                <span class="val" data-val="disk_gb">${n.disk_gb}</span>
                <button type="button" class="btn btn-ghost btn-step" data-field="disk_gb" data-delta="5" data-idx="${idx}">+</button>
              </div>
            </div>
          </div>
        </div>`;
      })
      .join("");
    kvmVmsEl.querySelectorAll(".btn-step").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.idx);
        const field = btn.dataset.field;
        const delta = Number(btn.dataset.delta);
        const node = kvmSelectedNodes[idx];
        if (!node) return;
        let next = Number(node[field]) + delta;
        if (field === "vcpus") next = Math.max(1, Math.min(64, next));
        if (field === "memory_mb") next = Math.max(1024, Math.min(131072, next));
        if (field === "disk_gb") next = Math.max(20, Math.min(500, next));
        node[field] = next;
        renderKvmVms();
        refreshKvmPlanFit();
        updateKvmDeployEnabled();
      });
    });
    refreshKvmPlanFit();
    updateKvmDeployEnabled();
  }

  function updateKvmDeployEnabled() {
    if (!kvmDeployBtn) return;
    kvmDeployBtn.disabled = !(
      kvmHostEligible &&
      kvmSelectedNodes.length &&
      apiToken() &&
      kvmRunEl &&
      kvmRunEl.value
    );
  }

  function selectKvmPlan(runId) {
    const plan = kvmPlans.find((p) => p.id === runId);
    kvmSelectedNodes = plan
      ? (plan.nodes || []).map((n) => ({ ...n }))
      : [];
    renderKvmVms();
  }

  async function refreshKvmHost() {
    syncKvmToken();
    if (!apiToken()) {
      showKvmStatus(authErrorHint(new Error("unauthorized")), false);
      return;
    }
    if (kvmEligibleBadge) {
      kvmEligibleBadge.textContent = "Checking…";
      kvmEligibleBadge.classList.remove("ok", "bad");
    }
    const ac = new AbortController();
    const timer = setTimeout(() => ac.abort(), 20000);
    try {
      const res = await fetch("/api/kvm/host-check", {
        headers: authHeaders(),
        signal: ac.signal,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(formatApiError(data));
      renderHostCheck(data);
      const fails = (data.checks || []).filter((c) => !c.ok);
      if (fails.length) {
        showKvmStatus(
          `Host check: ${fails.map((c) => c.name).join(", ")} — expand View host checks`,
          false
        );
      } else {
        showKvmStatus("", true);
        kvmStatusEl.classList.remove("show");
      }
    } catch (err) {
      const msg =
        err && err.name === "AbortError"
          ? "Host check timed out (20s). Check libvirt/virsh on the host."
          : authErrorHint(err);
      showKvmStatus(msg, false);
      kvmHostEligible = false;
      if (kvmEligibleBadge) {
        kvmEligibleBadge.textContent = "Check failed";
        kvmEligibleBadge.classList.add("bad");
        kvmEligibleBadge.classList.remove("ok");
      }
      updateKvmDeployEnabled();
    } finally {
      clearTimeout(timer);
    }
  }

  async function refreshKvmPlans() {
    syncKvmToken();
    if (!apiToken()) {
      showKvmStatus(authErrorHint(new Error("unauthorized")), false);
      return;
    }
    try {
      const res = await fetch("/api/kvm/plans", { headers: authHeaders() });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(formatApiError(data));
      kvmPlans = data.plans || [];
      const prev = kvmRunEl ? kvmRunEl.value : "";
      if (kvmRunEl) {
        kvmRunEl.innerHTML = kvmPlans.length
          ? kvmPlans
              .map((p) => {
                const n = (p.nodes || []).length;
                const label = `${p.id}${p.cluster_name ? " · " + p.cluster_name : ""} · ${n} ISO(s)`;
                return `<option value="${p.id}">${label}</option>`;
              })
              .join("")
          : `<option value="">No runs with ISOs — use ISO Creation first</option>`;
        if (prev && [...kvmRunEl.options].some((o) => o.value === prev)) {
          kvmRunEl.value = prev;
        }
      }
      selectKvmPlan(kvmRunEl ? kvmRunEl.value : "");
    } catch (err) {
      showKvmStatus(authErrorHint(err), false);
    }
  }

  function renderKvmDeployStatus(state) {
    const vms = Object.values((state && state.vms) || {}).sort((a, b) =>
      String(a.hostname || a.vm_name).localeCompare(String(b.hostname || b.vm_name))
    );
    if (kvmDeployListEl) {
      if (!vms.length) {
        kvmDeployListEl.innerHTML = `<p class="hint">No deploy yet.</p>`;
      } else {
        kvmDeployListEl.innerHTML = vms
          .map((v) => {
            return `<div class="kvm-deploy-row">
              <div class="top">
                <strong>${v.hostname || v.vm_name}</strong>
                <span class="phase">${v.phase || "-"} · libvirt ${v.libvirt_state || "-"}</span>
              </div>
              <div class="detail">${v.detail || ""}</div>
            </div>`;
          })
          .join("");
      }
    }
    const goto = !!(state && state.goto_monitor);
    if (kvmMonitorCta) kvmMonitorCta.hidden = !goto;
    if (state && state.phase && state.phase !== "idle") {
      showKvmStatus(
        `${state.phase}: ${state.detail || ""}`,
        state.phase !== "failed"
      );
    }
  }

  async function refreshKvmDeployStatus() {
    if (!apiToken()) return;
    try {
      const res = await fetch("/api/kvm/status", { headers: authHeaders() });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(formatApiError(data));
      renderKvmDeployStatus(data);
      if (data.phase === "deploying" || data.phase === "deployed") {
        startKvmStatusPolling();
      }
    } catch (_) {
      /* ignore while idle */
    }
  }

  async function kvmManageVms(action) {
    syncKvmToken();
    if (!apiToken()) {
      showKvmStatus(authErrorHint(new Error("unauthorized")), false);
      return;
    }
    if (action === "destroy") {
      const ok = window.confirm(
        "Destroy ALL cluster VMs and delete their disks? This cannot be undone."
      );
      if (!ok) return;
    }
    const btns = ["kvmStopBtn", "kvmStartBtn", "kvmDestroyBtn"]
      .map((id) => document.getElementById(id))
      .filter(Boolean);
    btns.forEach((b) => {
      b.disabled = true;
    });
    try {
      showKvmStatus(`${action}: working…`, true);
      const res = await fetch("/api/kvm/manage", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        body: JSON.stringify({ action }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(formatApiError(data));
      showKvmStatus(data.message || `${action} done`, !!data.ok);
      if (data.state) renderKvmDeployStatus(data.state);
      else await refreshKvmDeployStatus();
    } catch (err) {
      showKvmStatus(authErrorHint(err), false);
    } finally {
      btns.forEach((b) => {
        b.disabled = false;
      });
    }
  }

  function startKvmStatusPolling() {
    if (kvmStatusTimer) return;
    kvmStatusTimer = setInterval(refreshKvmDeployStatus, 4000);
  }

  function stopKvmStatusPolling() {
    if (kvmStatusTimer) {
      clearInterval(kvmStatusTimer);
      kvmStatusTimer = null;
    }
  }

  // —— Lab network (inside KVM Deployer) ——
  const labNetBody = document.getElementById("labNetBody");
  const labNetStatusEl = document.getElementById("labNetStatus");
  // Full MAC pool (up to 10) kept in memory; UI only renders needed/enabled rows.
  let labNetHosts = [];

  function showLabNetStatus(msg, ok) {
    if (!labNetStatusEl) return;
    labNetStatusEl.textContent = msg || "";
    labNetStatusEl.classList.toggle("show", !!msg);
    labNetStatusEl.classList.toggle("ok", !!ok);
    labNetStatusEl.classList.toggle("err", !ok && !!msg);
  }

  function labNetNeededHosts(hosts) {
    // Only rows with both hostname + IP (Ignition-needed). Ignore enabled-only
    // ghosts and never invent pool-default placeholders.
    return (hosts || []).filter((h) => {
      if (!h) return false;
      const hn = String(h.hostname || "").trim();
      const ip = String(h.ip || "").trim();
      return !!(hn && ip);
    });
  }

  function collectLabNetForm() {
    // Start from full pool so unused MAC slots stay reserved in the background.
    const byMac = {};
    (labNetHosts || []).forEach((h) => {
      if (h && h.mac) byMac[h.mac] = { ...h };
    });
    if (labNetBody) {
      labNetBody.querySelectorAll("tr").forEach((tr) => {
        const mac = tr.dataset.mac || "";
        if (!mac) return;
        const hostname = (tr.querySelector('[data-f="hostname"]')?.value || "").trim();
        const role = tr.querySelector('[data-f="role"]')?.value || "worker";
        const ip = (tr.querySelector('[data-f="ip"]')?.value || "").trim();
        const haproxy_cp = !!(tr.querySelector('[data-f="haproxy_cp"]')?.checked);
        byMac[mac] = {
          ...(byMac[mac] || { mac }),
          mac,
          hostname,
          role,
          ip,
          haproxy_cp,
          enabled: !!(hostname && ip),
        };
      });
    }
    const rows = Object.values(byMac);
    return {
      gateway: (document.getElementById("labGw")?.value || "").trim(),
      netmask: "255.255.255.0",
      dhcp_start: (document.getElementById("labDhcpStart")?.value || "").trim(),
      dhcp_end: (document.getElementById("labDhcpEnd")?.value || "").trim(),
      vip: (document.getElementById("labVip")?.value || "").trim(),
      vip_prefix: 24,
      bridge: "virbr-k8s",
      hosts: rows,
    };
  }

  function renderLabNet(data) {
    if (!labNetBody) return;
    if (document.getElementById("labGw") && data.gateway) {
      document.getElementById("labGw").value = data.gateway;
    }
    if (document.getElementById("labVip") && data.vip) {
      document.getElementById("labVip").value = data.vip;
    }
    if (document.getElementById("labDhcpStart") && data.dhcp_start) {
      document.getElementById("labDhcpStart").value = data.dhcp_start;
    }
    if (document.getElementById("labDhcpEnd") && data.dhcp_end) {
      document.getElementById("labDhcpEnd").value = data.dhcp_end;
    }
    labNetHosts = data.hosts || [];
    const visible = labNetNeededHosts(labNetHosts);
    if (!visible.length) {
      labNetBody.innerHTML = `<tr class="lab-net-empty"><td colspan="5">No Ignition nodes yet — Generate Ignition to fill this table (spare MAC slots stay hidden).</td></tr>`;
      return;
    }
    labNetBody.innerHTML = visible
      .map((h) => {
        const role = h.role === "control-plane" ? "control-plane" : "worker";
        return `<tr data-mac="${h.mac}">
          <td><input class="mac-ro" type="text" value="${h.mac}" readonly tabindex="-1" /></td>
          <td><input data-f="hostname" type="text" value="${h.hostname || ""}" autocomplete="off" /></td>
          <td>
            <select data-f="role">
              <option value="control-plane"${role === "control-plane" ? " selected" : ""}>control-plane</option>
              <option value="worker"${role === "worker" ? " selected" : ""}>worker</option>
            </select>
          </td>
          <td><input data-f="ip" type="text" value="${h.ip || ""}" placeholder="192.168.200.x" autocomplete="off" /></td>
          <td class="cp-check"><input data-f="haproxy_cp" type="checkbox"${h.haproxy_cp ? " checked" : ""} /></td>
        </tr>`;
      })
      .join("");
  }

  async function refreshLabNetwork() {
    syncKvmToken();
    if (!apiToken()) {
      showLabNetStatus(authErrorHint(new Error("unauthorized")), false);
      return;
    }
    try {
      const res = await fetch("/api/lab-network", { headers: authHeaders() });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(formatApiError(data));
      renderLabNet(data);
      showLabNetStatus("", true);
      labNetStatusEl.classList.remove("show");
    } catch (err) {
      showLabNetStatus(authErrorHint(err), false);
    }
  }

  if (document.getElementById("labNetReloadBtn")) {
    document.getElementById("labNetReloadBtn").addEventListener("click", refreshLabNetwork);
  }
  if (document.getElementById("labNetApplyBtn")) {
    document.getElementById("labNetApplyBtn").addEventListener("click", async () => {
      syncKvmToken();
      if (!apiToken()) {
        showLabNetStatus(authErrorHint(new Error("unauthorized")), false);
        return;
      }
      const body = collectLabNetForm();
      try {
        showLabNetStatus("Applying k8snet + HAProxy…", true);
        const res = await fetch("/api/lab-network/apply", {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify(body),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(formatApiError(data));
        renderLabNet(data);
        showLabNetStatus(data.message || "Network applied.", true);
        await refreshKvmHost();
        await refreshKvmPlans();
      } catch (err) {
        showLabNetStatus(authErrorHint(err), false);
      }
    });
  }
  async function refreshKvmPage() {
    syncKvmToken();
    if (apiToken()) {
      await refreshLabNetwork();
      await refreshKvmHost();
      await refreshKvmPlans();
      await refreshKvmDeployStatus();
    } else {
      showKvmStatus(authErrorHint(new Error("unauthorized")), false);
      showLabNetStatus(authErrorHint(new Error("unauthorized")), false);
    }
  }

  if (document.getElementById("kvmHostRefreshBtn")) {
    document.getElementById("kvmHostRefreshBtn").addEventListener("click", refreshKvmHost);
  }
  if (document.getElementById("kvmPlanRefreshBtn")) {
    document.getElementById("kvmPlanRefreshBtn").addEventListener("click", refreshKvmPlans);
  }
  if (kvmRunEl) {
    kvmRunEl.addEventListener("change", () => selectKvmPlan(kvmRunEl.value));
  }
  if (kvmApiTokenEl) {
    kvmApiTokenEl.addEventListener("change", () => {
      setApiToken(kvmApiTokenEl.value);
      refreshKvmPage();
    });
  }
  if (kvmDeployBtn) {
    kvmDeployBtn.addEventListener("click", async () => {
      syncKvmToken();
      if (!apiToken()) {
        showKvmStatus(authErrorHint(new Error("unauthorized")), false);
        return;
      }
      const runId = kvmRunEl && kvmRunEl.value;
      if (!runId || !kvmSelectedNodes.length) {
        showKvmStatus("Select an ISO run with VMs first.", false);
        return;
      }
      const mismatches = kvmSelectedNodes.filter((n) => n.ip_mismatch || n.warning);
      if (mismatches.length) {
        showKvmStatus(
          "Ignition IP ≠ live DHCP for: " +
            mismatches.map((n) => n.hostname).join(", ") +
            ". Apply Lab network (or re-Generate) then rebuild ISOs before Deploy.",
          false
        );
        return;
      }
      try {
        showKvmStatus("Starting VM deploy…", true);
        kvmDeployBtn.disabled = true;
        const res = await fetch("/api/kvm/deploy", {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify({
            run_id: runId,
            replace: true,
            nodes: kvmSelectedNodes.map((n) => ({
              hostname: n.hostname,
              vm_name: n.vm_name,
              role: n.role,
              ip: n.ip,
              mac: n.mac,
              iso: n.iso,
              iso_path: n.iso_path,
              vcpus: n.vcpus,
              memory_mb: n.memory_mb,
              disk_gb: n.disk_gb,
            })),
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(formatApiError(data));
        renderKvmDeployStatus(data.state || data);
        startKvmStatusPolling();
        showKvmStatus("Deploy started — watching libvirt status…", true);
      } catch (err) {
        showKvmStatus(authErrorHint(err), false);
      } finally {
        updateKvmDeployEnabled();
      }
    });
  }
  if (document.getElementById("kvmGotoMonitorBtn")) {
    document.getElementById("kvmGotoMonitorBtn").addEventListener("click", () => {
      showPage("monitor");
    });
  }
  if (document.getElementById("kvmStopBtn")) {
    document.getElementById("kvmStopBtn").addEventListener("click", () => {
      kvmManageVms("stop");
    });
  }
  if (document.getElementById("kvmStartBtn")) {
    document.getElementById("kvmStartBtn").addEventListener("click", () => {
      kvmManageVms("start");
    });
  }
  if (document.getElementById("kvmDestroyBtn")) {
    document.getElementById("kvmDestroyBtn").addEventListener("click", () => {
      kvmManageVms("destroy");
    });
  }

  // Resume progress panel if a prior generate token is in this browser session
  if (apiToken()) {
    startProgressPolling();
    refreshIgnitionFromLabNet();
  }
})();
