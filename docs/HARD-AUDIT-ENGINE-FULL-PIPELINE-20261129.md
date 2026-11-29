# Hard audit — KubeOps Engine full pipeline on RHEL 9

**Host:** `kvm-engine` · `192.168.222.145`  
**OS:** Red Hat Enterprise Linux 9.9 (Plow)  
**Audit time:** 2026-11-29T17:45Z (host local ~23:29 IST)  
**API version:** `1.2.7` (health)  
**Repo on host:** `main` @ `b851667` · tree `VERSION` file still `1.0.7`  
**Workspace:** also holds unmerged `fix/fedora-mirror-pin-ostree-retry` (not deployed to host)  
**Scope:** install scripts → host service → lab network → generate (SNO/HA) → ISO → KVM deploy/manage/redeploy → guest prepare/bootstrap/platform → progress/kubeconfig

---

## 1. Executive verdict

| Area | Status | Notes |
|------|--------|-------|
| Host packages / KVM | **PASS** | eligible host-check; qemu-kvm, virsh, virt-install, coreos-installer, butane, python3.12 |
| Installer service | **PASS** | `kubeops-installer` active; auth on; artifacts ready |
| Lab network + VIP | **PASS** | `k8snet` + VIP `192.168.200.8` on `virbr-k8s`; HAProxy backends cp01–03 |
| Last HA run | **PASS (historical)** | `20261129-test-ha` reached 3/3 Ready; kubeconfig saved `/root/test-ha-config` |
| Live VMs now | **DESTROYED** | `kvm-deploy` phase `idle` · “All cluster VMs destroyed”; `virsh list --all` empty |
| Progress store | **STALE** | Still shows 3 nodes Ready 100% after destroy — Monitor lies until cleared/regenerated |
| SNO artifacts | **PARTIAL** | `20261129-test-sno` has `.ign` only (no ISO in output/); staged `test01.kubeops.com.iso` under libvirt images |
| Fedora metalink hang fix | **NOT ON HOST** | Pin/retry branch not deployed; fresh HA redeploy can re-hit cp02-class hang |
| Auth gaps | **FAIL (design)** | `POST /api/generate` and `GET /api/platform/versions` unauthenticated |

**Bottom line:** Host install path on RHEL is healthy and the prior HA cluster completed. Current machine state is **post-destroy with stale telemetry**. Redeploy from SNO configs is possible via generate→ISO→deploy, but must clear progress, rebuild ISOs with current Ignition, and preferably deploy the Fedora mirror pin before another multi-CP run.

---

## 2. Live host snapshot

### 2.1 Host check (`GET /api/kvm/host-check`)

`eligible: true` · `blocking: []`

| Check | OK | Detail |
|-------|----|--------|
| os | yes | RHEL 9.9 |
| cpu_virtualization | yes | 16 CPUs · VT-x |
| kvm_device | yes | `/dev/kvm` |
| nested_virt | yes | nested=Y |
| memory | yes | ~48 GiB total / ~46 GiB avail |
| disk_images | yes | ~59–60 GiB free under `/var/lib/libvirt/images` |
| tool_virsh / virt_install / qemu_img | yes | present |
| tool_qemu_system_x86_64 | yes | resolved `/usr/libexec/qemu-kvm` |
| libvirt | yes | reachable |
| network_k8snet | yes | 3 DHCP reservations |
| api_vip | yes | `192.168.200.8` on `virbr-k8s` |

### 2.2 Service / health

| Item | Value |
|------|-------|
| Unit | `kubeops-installer.service` active |
| Bind | from `/etc/kubeops/installer.env` (`KUBEOPS_PORT=8787`, auth required) |
| Butane | true (`/usr/local/bin/butane`) |
| coreos-installer | 0.27.0 |
| Base ISO | `/var/lib/libvirt/images/fedora-coreos-live.iso` present |
| Artifacts v1.31.4 | ready (kubeadm/kubelet/kubectl/CNI/crictl/calico/checksums) |
| Platform versions API | latest `1.3.2`, bundle ready |
| join_info present | true (leftover from HA) |

### 2.3 Lab network (persisted)

| Field | Value |
|-------|-------|
| network / bridge | `k8snet` / `virbr-k8s` |
| gateway | `192.168.200.1` |
| DHCP dynamic | `.150`–`.200` |
| VIP | `192.168.200.8/24` |
| Slot1 | cp01 · `52:54:00:c1:01:01` · `.111` · HAProxy |
| Slot2 | cp02 · `…:02` · `.112` · HAProxy |
| Slot3 | cp03 · `…:03` · `.113` · HAProxy |

HAProxy: `bind 192.168.200.8:6443` → `.111/.112/.113:6443`.

### 2.4 Generate outputs present

| Run | Mode | Endpoint | Nodes | ISOs in output/ |
|-----|------|----------|-------|-----------------|
| `20261129-test-sno` | SNO | `192.168.200.111:6443` | test01 @ `.111` | **none** (ign only) |
| `20261129-test-ha` | HA | `192.168.200.8:6443` | cp01–03 | 3× ~967 MiB ISOs |
| `20261129-test` | (older) | — | — | zip present |

**SNO↔HA IP collision risk:** SNO `test01` and HA `cp01` both use **`.111`**. Switching modes without clearing VMs/DHCP intent can reuse the same IP with different hostnames/certs.

### 2.5 KVM deploy state

```json
"phase": "idle",
"run_id": "20261129-test-ha",
"detail": "All cluster VMs destroyed",
"vms": {}
```

Disks gone; staged ISOs remain in `/var/lib/libvirt/images/` (`cp0{1,2,3}.kubeops.com.iso`, `test01.kubeops.com.iso`).

---

## 3. Severity-ranked findings

### P0 — Correctness / security

| ID | Finding | Evidence | Impact |
|----|---------|----------|--------|
| P0-1 | **`POST /api/generate` has no `require_api_token`** | `app.py` route bare | Anyone who can reach `:8787` can generate Ignition (uses host token internally) and trigger lab-network sync/apply |
| P0-2 | **Progress not cleared on VM destroy** | Destroy → phase idle; `.node-progress.json` still 3× Ready | Monitor Host shows healthy cluster with **zero VMs** |
| P0-3 | **Fedora metalink hang not fixed on host** | Host `prepare-k8s-node.sh` lacks `rpm_ostree_layer_crio`; branch not deployed | Next HA prepare can stall at 25% again (cp02 class) |

### P1 — Redeploy / ops reliability

| ID | Finding | Impact |
|----|---------|--------|
| P1-1 | SNO output lacks rebuilt ISOs | Redeploy SNO needs `POST /api/iso/build` first |
| P1-2 | SNO `.111` vs HA cp01 `.111` share MAC pool slot semantics | Mode switch can confuse DHCP + HAProxy backends |
| P1-3 | `VERSION` file `1.0.7` vs package `1.2.7` | Ops confusion on what’s running |
| P1-4 | Host tree ≠ workspace pin branch | Docs/fixes for mirror + SSH identity only partially on host (`kubeconfig_fetch` dirty local) |
| P1-5 | join-info left after destroy | Stale join credentials until DELETE / regenerate |
| P1-6 | `GET /api/platform/versions` unauthenticated | Info leak of platform versions/paths (lower than generate) |

### P2 — Hygiene / tech debt

| ID | Finding |
|----|---------|
| P2-1 | Legacy scripts `02-create-vms.sh` / `03-bootstrap-cluster.sh` still in tree (non-GUI path) |
| P2-2 | Typo script `prerequiets.sh` alias |
| P2-3 | Duplicate guest scripts under `bin/` and `installer/kubeops_installer/` must stay in sync manually |
| P2-4 | `NoNewPrivileges=true` on installer unit — OK for HTTP, but lab-network/KVM APIs need root/libvirt already provided by service running as root |
| P2-5 | Zip download auth’d but generate returns `api_token` in JSON body |

---

## 4. Pipeline audit (install → redeploy)

### Stage A — Host bootstrap scripts

| Script / function | Role | RHEL status | Verdict |
|-------------------|------|-------------|---------|
| `prerequisites.sh` `main` | Orchestrate full host | Multi-OS (debian/fedora) | **PASS** (this host already bootstrapped) |
| `detect_os_family` | debian vs fedora | RHEL → fedora family | **PASS** |
| `install_packages_fedora` | dnf/yum packages | Used path for RHEL | **PASS** |
| `maybe_prepare_libvirt_disk` | Optional wipe disk | Skipped unless `KUBEOPS_LIBVIRT_DISK` | **PASS** (safe default) |
| `setup_libvirt` | libvirtd + pool | active | **PASS** |
| `setup_k8snet` | define `k8snet` | active + autostart | **PASS** |
| `install_butane` | `/usr/local/bin/butane` | present | **PASS** |
| `install_go` | Go for platform builds | used by platform bundle | **PASS** (bundle ready) |
| `clone_platform` | sibling platform | `/root/kubeops-platform` | **PASS** |
| `run_installer_bootstrap` → `05-setup-installer-service.sh` | venv + unit | active | **PASS** |
| `04-setup-haproxy-vip.sh` | VIP+HAProxy | VIP `.8` live (lab UI path also applies) | **PASS** |
| `06-install-coreos-installer.sh` | coreos-installer | 0.27.0 installed | **PASS** |
| `07-fetch-fcos-iso.sh` | base live ISO | present | **PASS** |
| `00-host-cleanup.sh` | strip host k8s | N/A this audit | — |
| `01-host-kvm-setup.sh` | Debian-oriented legacy | Not required on RHEL if prerequisites used | **N/A** |
| `02`/`03` legacy VM/bootstrap | Pre-GUI | Prefer GUI/API | **LEGACY** |

### Stage B — Installer service (`service_ctl.py`)

| Function | Verdict | Notes |
|----------|---------|-------|
| `cmd_install` | **PASS** | unit + `/etc/kubeops/installer.env` |
| `cmd_start/stop/restart` | **PASS** | restart used in ops |
| `cmd_status` / `_health` | **PASS** | health ok |
| `_write_env_file` | **PASS** | token present; mode should stay 0600 |
| `_unit_contents` | **PASS** | WorkingDirectory installer; EnvironmentFile |

### Stage C — Lab network (`lab_network.py`)

| Function | Verdict | Notes |
|----------|---------|-------|
| `load_lab_network` | **PASS** | merges live + saved |
| `apply_lab_network` | **PASS** | VIP `.8`, 3 CP hosts |
| `sync_lab_network_from_nodes` | **PASS / RISK** | Generate auto-applies; SNO vs HA rewrite hosts |
| `_ensure_vip` | **PASS** | `.8` secondary on bridge |
| `_render_haproxy` / `_ensure_haproxy_selinux` | **PASS** | backends match HA |
| `_apply_k8snet` | **PASS** | network active; may restart domains when VMs exist |
| `_restart_domains` | **CAUTION** | Destructive to guests mid-apply |

### Stage D — Generate (`generator.py` + `POST /api/generate`)

| Function | Verdict | Notes |
|----------|---------|-------|
| `ClusterSpec` SNO auto-endpoint | **PASS** | SNO → node IP:6443 |
| `ClusterSpec` HA requires VIP endpoint | **PASS** | HA → `.8:6443` |
| `render_butane` | **PASS** | units prepare/bootstrap/platform/telemetry |
| `render_cluster_env` | **PASS** | primary-only secrets |
| `fedora_mirror_base` / `render_fedora_repo_files` | **NOT ON HOST** | only on fix branch |
| `generate` + prune | **PASS** | 3 outputs retained pattern |
| `zip_output` | **PASS** | zips present |
| `api_generate` | **P0 auth gap** | no Depends(token) |

### Stage E — Artifacts / platform (`mirror.py`, `platform_bundle.py`)

| Function | Verdict |
|----------|---------|
| `ensure_artifacts` | **PASS** ready |
| `load_checksums` / `artifact_status` | **PASS** |
| `ensure_platform_bundle` | **PASS** 1.3.2 ready |
| `list_platform_versions` | **PASS** but unauthenticated route |

### Stage F — ISO (`iso_builder.py`)

| Function | Verdict | Notes |
|----------|---------|-------|
| `build_isos_for_dir` HA | **PASS** | 3 ISOs for test-ha |
| `build_isos_for_dir` SNO | **MISSING** | must rebuild for SNO redeploy |
| `find_coreos_installer` | **PASS** |
| `pick-install-disk.sh` | **PASS** (embedded in customize) |

### Stage G — KVM deploy (`kvm_deploy.py`)

| Function | Verdict | Notes |
|----------|---------|-------|
| `host_check` | **PASS** | eligible |
| `list_deploy_plans` | **PASS** | 2 plans (ha + test) |
| `deploy_vms` / `_create_one` / `_post_install_watch` | **PASS historically** | HA deployed; now destroyed |
| `manage_cluster_vms(destroy)` | **PASS + P0-2** | works; does not clear progress |
| `resolve_mac` | **PASS** | DHCP reservation match |
| `configured_api_vip` | **PASS** | honors lab `.8` |

### Stage H — Guest prepare / bootstrap / platform

| Script / function | Verdict | Notes |
|-------------------|---------|-------|
| `prepare-k8s-node.sh` overall | **PASS with risk** | worked; metalink hang on cp02 |
| `pin_fedora_repos` / `rpm_ostree_layer_crio` | **ABSENT on host ISOs** | need regenerate after deploying branch |
| `fetch_bin` + checksums | **PASS** | host mirror used |
| `clear_crio_default_cni0` | **PASS** | design correct |
| `bootstrap_primary` / `bootstrap_join` | **PASS** | HA joined |
| `install_cni` flannel | **PASS** | SNO+HA used flannel |
| `install-kubeops-platform.sh` | **PASS** | primary installed; secondaries preloaded |
| telemetry agent | **PASS** | drove Monitor to 100% |

### Stage I — Progress / kubeconfig

| Function | Verdict |
|----------|---------|
| `seed_progress` / `upsert_progress` | **PASS** |
| `all_control_planes_node_ready` | **PASS** (stale true now) |
| `fetch_admin_kubeconfig` / `save_kubeconfig_to_host` | **PASS** (`/root/test-ha-config`) |
| `ssh_identity` fallback | **Partial on host** | local dirty file; not committed deploy |

---

## 5. Function-by-function catalog (engine)

> Status key: **OK** = code present & suitable · **LIVE** = verified on this host · **GAP** = missing/weak · **LEGACY** = superseded by GUI · **RISK** = works but dangerous

### 5.1 `scripts/prerequisites.sh`

| Function | Status | One-line |
|----------|--------|----------|
| `log`/`warn`/`die` | OK | Logging |
| `require_root` | OK | Root gate |
| `detect_os_family` | LIVE | RHEL→fedora |
| `install_packages_debian` | OK | Ubuntu path |
| `install_packages_fedora` | LIVE | RHEL path |
| `maybe_prepare_libvirt_disk` | OK | Opt-in wipe |
| `setup_libvirt` | LIVE | libvirt up |
| `setup_k8snet` | LIVE | k8snet |
| `install_butane` | LIVE | butane |
| `install_go` | LIVE | go present for builds |
| `clone_platform` | LIVE | platform cloned |
| `ensure_engine_tree` | LIVE | `/root/kubeops-engine` |
| `run_installer_bootstrap` | LIVE | installer installed |
| `print_summary` | OK | UX |
| `main` | LIVE | Orchestrator |

### 5.2 Other host scripts

| Path | Key symbols | Status |
|------|-------------|--------|
| `00-host-cleanup.sh` | (script body) | OK |
| `01-host-kvm-setup.sh` | (Debian) | LEGACY on RHEL |
| `02-create-vms.sh` | virt-install loop | LEGACY |
| `03-bootstrap-cluster.sh` | `wait_ssh`,`wait_prepared`,`clear_crio_default_cni0_remote` | LEGACY |
| `04-setup-haproxy-vip.sh` | `install_haproxy` | LIVE (VIP via lab apply too) |
| `05-setup-installer-service.sh` | `pick_python` | LIVE (3.12) |
| `06-install-coreos-installer.sh` | (install) | LIVE |
| `07-fetch-fcos-iso.sh` | (fetch) | LIVE |
| `install-installer.sh` | wrapper | LIVE |
| `prerequiets.sh` | exec alias | OK (typo name) |

### 5.3 `service_ctl.py` (`kubeops-install`)

| Function | Status |
|----------|--------|
| `_repo_root` `_installer_dir` `_venv_python` | OK |
| `_run` `_require_root` `_load_env_file` `_write_env_file` | LIVE |
| `_unit_contents` | LIVE |
| `cmd_install` `cmd_start` `cmd_stop` `cmd_restart` | LIVE |
| `_health` `cmd_status` `cmd_version` | LIVE |
| `build_parser` `main` | OK |

### 5.4 `app.py` routes + helpers

| Symbol / route | Status |
|----------------|--------|
| `GenerateRequest` `JoinInfo` `NodeProgressUpdate` `IsoBuildRequest` | OK |
| `KvmNodeSpec` `KvmDeployRequest` `KvmManageRequest` | OK |
| `LabHostRow` `LabNetworkApplyRequest` | OK |
| `_pick_port` `_ensure_host_api_token` | LIVE |
| `_load_join_info` `_save_join_info` `_resolve_under` | LIVE |
| `create_app` `run` | LIVE |
| `GET /` static | OK |
| `GET /api/health` | LIVE |
| `GET/POST iso/*` | LIVE (auth) |
| `GET/POST lab-network` | LIVE (auth) |
| `GET/POST kvm/*` | LIVE (auth) |
| `GET /api/platform/versions` | **GAP** no auth |
| `GET/PUT/POST/DELETE progress + join-info` | LIVE (auth) |
| `GET/POST kubeconfig*` | LIVE (auth) |
| `POST /api/artifacts/ensure` `GET /artifacts/*` | LIVE (auth) |
| `POST /api/generate` | **GAP** no auth |
| `GET /api/download/{name}` `GET /ign/{name}` | LIVE (auth) |

### 5.5 `cli.py`

| Function | Status |
|----------|--------|
| `_parse_node` `_load_ssh_keys` | OK |
| `cmd_generate` `cmd_artifacts` `cmd_zip` `cmd_iso` `cmd_serve` | OK |
| `build_parser` `main` | OK |

### 5.6 `generator.py`

| Function | Status |
|----------|--------|
| `cluster_output_slug` `prune_old_cluster_outputs` | LIVE |
| `_yaml_escape` `_password_hash` `_load_prepare_script` `_b64` | OK |
| `fedora_mirror_base` `render_fedora_repo_files` | **GAP on host** |
| `make_bootstrap_secrets` `_primary_hostname` | LIVE |
| `render_cluster_env` `render_butane` `compile_butane` | LIVE |
| `_install_hints` `generate` `zip_output` `find_butane` | LIVE |

### 5.7 `models.py`

| Symbol | Status |
|--------|--------|
| `NodeSpec` (+validators) | OK |
| `ClusterSpec` (+SNO/HA endpoint rules) | LIVE |

### 5.8 `iso_builder.py`

| Function | Status |
|----------|--------|
| `IsoBuilderError` `IsoBuildResult` | OK |
| `find_coreos_installer` `coreos_installer_version` | LIVE |
| `pick_disk_script_path` `normalize_dest_device` | OK |
| `list_generate_dirs` `resolve_generate_dir` | LIVE |
| `build_node_iso` `build_isos_for_dir` | LIVE (HA); SNO ISO gap |

### 5.9 `kvm_deploy.py`

| Function | Status |
|----------|--------|
| `_run` `_which` `resolve_qemu_emulator` | LIVE |
| `configured_api_vip` `_read_first` `short_name` | LIVE |
| `_load_state` `_save_state` | LIVE |
| `dhcp_reservations` `resolve_mac` | LIVE |
| `host_check` `socket_hostname` `_role_defaults` | LIVE |
| `list_deploy_plans` `VmSpec` | LIVE |
| `_dom_state` `_undefine_vm` `_eject_cdrom` | LIVE |
| `_create_one` `_post_install_watch` `deploy_vms` | LIVE (prior) |
| `deploy_status` `_known_vm_names` `manage_cluster_vms` | LIVE · destroy OK · progress uncleared **RISK** |

### 5.10 `lab_network.py`

| Function | Status |
|----------|--------|
| `_run` `_default_hosts` `_default_model` | OK |
| `_parse_net_xml` `_parse_haproxy_cps` `_load_state_file` `_merge_hosts` | LIVE |
| `short_name` `load_lab_network` `_validate` | LIVE |
| `_render_k8snet_xml` `_render_haproxy` `_ensure_haproxy_selinux` `_ensure_vip` | LIVE |
| `_domains_on_network` `_restart_domains` `_apply_k8snet` `_save_state` | LIVE / **RISK** |
| `sync_lab_network_from_nodes` `apply_lab_network` | LIVE / **RISK** mode switch |

### 5.11 `mirror.py` / `platform_bundle.py` / `progress.py` / `security.py` / `kubeconfig_fetch.py`

| Module | Functions | Status |
|--------|-----------|--------|
| mirror | `_sha256_file` `_download` `_write_checksums` `ensure_artifacts` `hmac_safe_eq` `load_checksums` `artifact_status` | LIVE |
| platform_bundle | `resolve_platform_root` version helpers `build_operator_binaries` `pack_operator_images` `create_platform_tarball` `ensure_platform_bundle` `platform_bundle_status` … | LIVE |
| progress | `load_progress` `_write` `clear_progress` `seed_progress` `_should_advance` `upsert_progress` `mark_ignition_fetched` `progress_summary` CP helpers | LIVE · clear unused on destroy **GAP** |
| security | `generate_api_token` `get_required_api_token` `auth_enabled` `_extract_bearer` `require_api_token` `check_request_token` | LIVE · generate bypass **GAP** |
| kubeconfig_fetch | `ssh_identity` `resolve_cluster_name` `host_kubeconfig_path` `save_kubeconfig_to_host` `fetch_admin_kubeconfig` | LIVE (save worked) |

### 5.12 Guest scripts (embedded)

| Script | Functions | Status |
|--------|-----------|--------|
| prepare-k8s-node.sh | CNI guards, curl/checksum, **(host)** plain `rpm-ostree install`; **(branch)** pin+timeout retry | LIVE risk |
| bootstrap-cluster.sh | primary/join, CNI, CoreDNS relocate, join-info | LIVE |
| install-kubeops-platform.sh | preload, wait CPs, install | LIVE |
| kubeops-telemetry-agent.sh | timer probes | LIVE |
| report-progress.sh | PUT progress | LIVE |
| pick-install-disk.sh | dest disk for coreos-installer | OK |

---

## 6. SNO → new configs → HA redeploy playbook (audited)

Intended zero-touch path on this host:

1. **Clear stale state**  
   - `DELETE /api/cluster/progress`  
   - `DELETE /api/cluster/join-info`  
   - Ensure VMs destroyed (`POST /api/kvm/manage` `{action:"destroy"}`) — already done  
2. **(Recommended)** Deploy fedora-mirror-pin branch + `kubeops-install restart` before regenerate  
3. **Generate** SNO or HA via GUI/`POST /api/generate`  
   - SNO: 1 CP, endpoint auto = node IP:6443  
   - HA: ≥2 CP, endpoint = VIP `:6443` (here `.8`)  
   - Side effect: `sync_lab_network_from_nodes(apply=True)` rewrites DHCP + HAProxy  
4. **Build ISOs** `POST /api/iso/build` `{run_id}`  
5. **Host check** `GET /api/kvm/host-check` must stay eligible  
6. **Deploy** `POST /api/kvm/deploy` `{run_id, replace:true}`  
7. **Monitor** until all CPs Ready; **Save kubeconfig**

### Gaps in that path today

| Step | Gap |
|------|-----|
| After destroy | Progress/join-info not auto-cleared |
| SNO redeploy | Need ISO build (missing in `20261129-test-sno/`) |
| HA redeploy | Old ISOs predate mirror pin — rebuild after code deploy |
| Mode switch | `.111` used by both SNO test01 and HA cp01 |
| Auth | Generate callable without Bearer |

---

## 7. Recommendations (priority order)

1. Require auth on `POST /api/generate` (and preferably `GET /api/platform/versions`).  
2. On `manage_cluster_vms(destroy)`, call `clear_progress()` and optionally delete join-info.  
3. Merge/deploy `fix/fedora-mirror-pin-ostree-retry` to the RHEL host; regenerate + rebuild ISOs before next HA.  
4. Sync `VERSION` file to `1.2.7`.  
5. Document SNO↔HA MAC/IP slot rules (don’t reuse `.111` for different hostnames without destroy+progress clear).  
6. Keep `bin/*.sh` and `installer/kubeops_installer/*.sh` identical in CI/check script.

---

## 8. Evidence index

| Source | Path / API |
|--------|------------|
| Host | `kvm-engine` 192.168.222.145 |
| Env | `/etc/kubeops/installer.env` |
| Lab | `/etc/kubeops/lab-network.json` |
| KVM state | `/var/lib/kubeops/kvm-deploy.json` |
| Progress | `installer/output/.node-progress.json` |
| SNO/HA | `installer/output/20261129-test-sno|ha/cluster.json` |
| Health | `GET /api/health` → ok 1.2.7 |
| Host check | `GET /api/kvm/host-check` → eligible true |
| Prior audit | `docs/HARD-AUDIT-RHEL9-HOST-20261129.md` (qemu name; largely superseded) |

---

*End of hard audit.*
