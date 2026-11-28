#!/bin/bash
# SSH into FCOS nodes: wait for CRI-O prep, kubeadm init on cp1, join workers, Flannel
set -euo pipefail
BASE="$(cd "$(dirname "$0")/.." && pwd)"
SSH_KEY="$BASE/ssh/id_ed25519"
SSH_OPTS="-i $SSH_KEY -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
CP=192.168.200.10
W1=192.168.200.11
W2=192.168.200.12
POD_CIDR=10.244.0.0/16
CRI_SOCK=unix:///var/run/crio/crio.sock

wait_ssh() {
  local ip="$1" name="$2"
  echo "waiting for SSH on $name ($ip)..."
  for i in $(seq 1 180); do
    if ssh $SSH_OPTS "core@${ip}" 'true' 2>/dev/null; then
      echo "$name SSH ready"
      return 0
    fi
    sleep 5
  done
  echo "timeout waiting for SSH on $name" >&2
  return 1
}

wait_prepared() {
  local ip="$1" name="$2"
  echo "waiting for CRI-O/k8s packages on $name..."
  for i in $(seq 1 240); do
    if ssh $SSH_OPTS "core@${ip}" 'test -f /var/lib/k8s-node-prepared && systemctl is-active --quiet crio' 2>/dev/null; then
      echo "$name CRI-O ready"
      return 0
    fi
    if (( i % 12 == 0 )); then
      ssh $SSH_OPTS "core@${ip}" 'hostname; systemctl is-active crio prepare-k8s-node.service 2>/dev/null; sudo journalctl -u prepare-k8s-node -n 8 --no-pager 2>/dev/null' || true
    fi
    sleep 10
  done
  echo "timeout waiting for packages on $name" >&2
  ssh $SSH_OPTS "core@${ip}" 'sudo journalctl -u prepare-k8s-node -n 80 --no-pager' || true
  return 1
}

for pair in "cp1:$CP" "w1:$W1" "w2:$W2"; do
  name="${pair%%:*}"; ip="${pair##*:}"
  wait_ssh "$ip" "$name"
done

for pair in "cp1:$CP" "w1:$W1" "w2:$W2"; do
  name="${pair%%:*}"; ip="${pair##*:}"
  wait_prepared "$ip" "$name"
done

# CRI-O default bridge (cni0 / 10.85.0.0/16) races Flannel's cni0 / pod CIDR.
clear_crio_default_cni0_remote() {
  local ip="$1"
  ssh $SSH_OPTS "core@${ip}" 'sudo bash -s' <<'EOS'
set -euo pipefail
mkdir -p /etc/systemd/system/crio.service.d
cat > /etc/systemd/system/crio.service.d/20-no-default-cni0.conf <<'EOF'
[Service]
ExecStartPre=-/bin/rm -f /etc/cni/net.d/100-crio-bridge.conflist /etc/cni/net.d/11-crio-ipv4-bridge.conflist /etc/cni/net.d/87-podman-bridge.conflist
EOF
rm -f /etc/cni/net.d/100-crio-bridge.conflist \
      /etc/cni/net.d/11-crio-ipv4-bridge.conflist \
      /etc/cni/net.d/87-podman-bridge.conflist 2>/dev/null || true
if ip -4 addr show cni0 2>/dev/null | grep -qE 'inet 10\.85\.'; then
  ip link set cni0 down 2>/dev/null || true
  ip link delete cni0 2>/dev/null || true
  rm -rf /var/lib/cni/networks/crio
fi
systemctl daemon-reload || true
EOS
}

echo "=== clear CRI-O default cni0/10.85 on all nodes ==="
for ip in $CP $W1 $W2; do
  clear_crio_default_cni0_remote "$ip"
done

echo "=== kubeadm init on cp1 (CRI-O) ==="
ssh $SSH_OPTS core@$CP "sudo /usr/local/bin/kubeadm init \
  --apiserver-advertise-address=${CP} \
  --pod-network-cidr=${POD_CIDR} \
  --cri-socket=${CRI_SOCK}"

mkdir -p "$BASE/kube" /root/.kube
ssh $SSH_OPTS core@$CP 'sudo cat /etc/kubernetes/admin.conf' > "$BASE/kube/config"
cp "$BASE/kube/config" /root/.kube/config-fcos
chmod 600 "$BASE/kube/config" /root/.kube/config-fcos
export KUBECONFIG="$BASE/kube/config"

ssh $SSH_OPTS core@$CP 'mkdir -p $HOME/.kube && sudo cp /etc/kubernetes/admin.conf $HOME/.kube/config && sudo chown $(id -u):$(id -g) $HOME/.kube/config'

echo "=== fix FCOS controller-manager flexvolume path ==="
for ip in $CP $W1 $W2; do
  ssh $SSH_OPTS "core@${ip}" 'sudo mkdir -p /var/lib/kubelet/volumeplugins'
done
ssh $SSH_OPTS core@$CP 'sudo sed -i "s|/usr/libexec/kubernetes/kubelet-plugins/volume/exec|/var/lib/kubelet/volumeplugins|g" /etc/kubernetes/manifests/kube-controller-manager.yaml'
for i in $(seq 1 60); do
  if kubectl -n kube-system get pod -l component=kube-controller-manager -o jsonpath='{.items[0].status.containerStatuses[0].ready}' 2>/dev/null | grep -q true; then
    echo "controller-manager ready"
    break
  fi
  sleep 5
done

echo "=== install Flannel ==="
clear_crio_default_cni0_remote "$CP"
kubectl apply -f https://github.com/flannel-io/flannel/releases/latest/download/kube-flannel.yml

echo "=== join workers ==="
JOIN_CMD=$(ssh $SSH_OPTS core@$CP 'sudo /usr/local/bin/kubeadm token create --print-join-command')
echo "join: $JOIN_CMD"
for ip in $W1 $W2; do
  clear_crio_default_cni0_remote "$ip"
  ssh $SSH_OPTS "core@${ip}" "sudo $JOIN_CMD --cri-socket=${CRI_SOCK}"
done

echo "=== waiting for nodes Ready ==="
for i in $(seq 1 90); do
  READY=$(kubectl get nodes --no-headers 2>/dev/null | awk '$2=="Ready"{c++} END{print c+0}')
  if [ "$READY" = "3" ]; then
    break
  fi
  sleep 5
done

kubectl get nodes -o wide
kubectl get pods -A
echo "BOOTSTRAP_COMPLETE"
echo "Use: export KUBECONFIG=$BASE/kube/config"
