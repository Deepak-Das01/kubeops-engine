#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
source <(sed -n '/^probe_fedora_mirror()/,/^# Layer CRI-O +/p' ../bin/prepare-k8s-node.sh)
kubeops_progress() { :; }
sleep() { :; }
pin_fedora_repos() { selected+=("$1"); }
rank_fedora_mirrors() { printf '900 https://fast\n800 https://next\n'; }
timeout() {
  case "$*" in
    *' install '*) if [[ $attempt == 1 ]]; then return 124; fi ;;
    *' cancel') return 124 ;;
    *' status') echo 'Transaction: install -y cri-o cri-tools conntrack-tools' ;;
    *' restart '*) restarted=yes ;;
    *) return 1 ;;
  esac
}
selected=()
rpm_ostree_layer_crio
[[ ${selected[*]} == 'https://fast https://next' && $restarted == yes ]]
rank_fedora_mirrors() { :; }
KUBEOPS_FEDORA_MIRROR_BASE=https://custom/
selected=()
rpm_ostree_layer_crio
[[ ${selected[*]} == 'https://custom https://download.fedoraproject.org/pub/fedora/linux' ]]
