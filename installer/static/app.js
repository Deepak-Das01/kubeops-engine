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
      const res = await fetch("/static/docs-content.html?v=2");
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

  function renderProgress(data) {
    const nodes = (data && data.nodes) || {};
    const rows = Object.values(nodes).sort((a, b) =>
      String(a.hostname).localeCompare(String(b.hostname))
    );
    if (!rows.length) {
      progressList.innerHTML = "";
      if (progressEmpty) progressEmpty.hidden = false;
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

  // defaults: 3 control planes (HA lab)
  addNode("control01.kubeops.com", "control-plane", "192.168.200.100");
  addNode("control02.kubeops.com", "control-plane", "192.168.200.110");
  addNode("control03.kubeops.com", "control-plane", "192.168.200.120");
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
    hostInput.value = "192.168.200.1";
  }

  document.getElementById("wizard").classList.add("active");

  const platformToggle = document.getElementById("installPlatform");
  const platformState = document.getElementById("installPlatformState");
  function syncPlatformToggle() {
    if (!platformToggle || !platformState) return;
    platformState.textContent = platformToggle.checked ? "On" : "Off";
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
      showStatus(
        `Generated ${data.id}\ncluster=${data.cluster_name || clusterName}\nCNI=${data.cni} podCIDR=${data.pod_cidr}\nauto=${data.auto_bootstrap} platform=${data.install_kubeops_platform ? "on" : "off"} untaint=${data.untaint_control_planes ? "on" : "off"} endpoint=${data.control_plane_endpoint || "-"}\nartifacts=${data.artifact_base_url || "-"}\nauth=${data.auth_required ? "required" : "off"}\nzip=${data.zip || "-"}`,
        true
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
      showPage("monitor");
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

  // Resume progress panel if a prior generate token is in this browser session
  if (apiToken()) {
    startProgressPolling();
  }
})();
