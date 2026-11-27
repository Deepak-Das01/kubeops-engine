(() => {
  const DEFAULT_CIDR = { calico: "192.168.0.0/16", flannel: "10.244.0.0/16" };

  const nodesEl = document.getElementById("nodes");
  const cniEl = document.getElementById("cni");
  const podCidrEl = document.getElementById("podCidr");
  const statusEl = document.getElementById("status");
  const resultsEl = document.getElementById("results");
  const downloadLink = document.getElementById("downloadLink");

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
  addNode("cp1", "control-plane", "192.168.200.10");
  addNode("cp2", "control-plane", "192.168.200.11");
  addNode("cp3", "control-plane", "192.168.200.12");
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
    const body = {
      cni: cniEl.value,
      pod_cidr: podCidrEl.value.trim() || null,
      k8s_version: document.getElementById("k8sVersion").value.trim(),
      ssh_keys_text: sshText,
      password: document.getElementById("password").value || null,
      nodes,
      serve_host: serveHost,
      serve_port: servePort,
      auto_bootstrap: autoBootstrap,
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
        try {
          sessionStorage.setItem("kubeops_api_token", data.api_token);
        } catch (_) {
          /* ignore */
        }
      }
      showStatus(
        `Generated ${data.id}\nCNI=${data.cni} podCIDR=${data.pod_cidr}\nauto=${data.auto_bootstrap} endpoint=${data.control_plane_endpoint || "-"}\nartifacts=${data.artifact_base_url || "-"}\nauth=${data.auth_required ? "required" : "off"}`,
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
    } catch (err) {
      showStatus(String(err.message || err), false);
    }
  });
})();
