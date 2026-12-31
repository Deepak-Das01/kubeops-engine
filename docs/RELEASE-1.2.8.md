# KubeOps Engine 1.2.8

This patch addresses installer startup on SELinux hosts, slow Fedora package downloads and repeated primary control-plane resets.

## Fixes

- The installer stages application files in a root-owned runtime under `/opt/kubeops-engine`, restores SELinux labels when available and checks HTTP health. This resolves [issue #2](https://github.com/Deepak-Das01/kubeops-engine/issues/2). Status reports how to read a protected environment file without a Python traceback.
- CoreOS guests sample 512 KiB of package metadata from both release and updates repositories. Direct mirrors are ranked by the slower transfer. The configured mirror participates in the test and remains a fallback along with Fedora’s redirect service. Timeouts bound installation and cancellation attempts.
- The controller-manager FlexVolume path moves to writable storage. The patch preserves restrictive permissions, restores the manifest label and restarts kubelet to load the change.
- Primary bootstrap resumes after a CoreDNS or CNI failure without resetting kubeadm or deleting etcd data. Incomplete state may require manual repair. Secondary and worker join behavior is unchanged.

## Upgrade

From a trusted 1.2.8 checkout run the following commands during an installer maintenance window.

```sh
sudo ./install-installer.sh
sudo /usr/local/bin/kubeops-install status
```

Confirm package version 1.2.8 and HTTP health. Existing configuration in `/etc/kubeops/installer.env` and existing runtime artifacts and outputs under `/opt/kubeops-engine/installer` stay in place. When switching from another runtime location, back up and migrate any needed output and artifacts separately. Configure `KUBEOPS_SSH_IDENTITY` if the private key was in the old checkout. Verify the lab subnet can reach the configured installer port. Firewall rules are unchanged.

Regenerate Ignition and ISO files for future deployments. Upgrading the host does not modify existing VMs. Check guest progress in `/var/log/kubeops-prepare.log` and `/var/log/kubeops-bootstrap.log`, then verify node readiness and DNS.

## Validation

The SNO lab exercised mirror selection on Fedora CoreOS 45 and primary bootstrap recovery on Kubernetes v1.31.4. The recovered node reached Ready and both CoreDNS replicas served the cluster. Regression tests compile SNO and HA Ignition with Butane and simulate mirror failure. HA boot and a clean installation of the entire release require separate lab validation.
