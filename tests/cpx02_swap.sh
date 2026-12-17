set -eu
sudo -n bash -eu <<'ROOT'
free -m
test "$(wc -l </proc/swaps)" -eq 1
test ! -e /asb-test.swap
umask 077
fallocate -l 2G /asb-test.swap
mkswap /asb-test.swap
swapon /asb-test.swap
echo '/asb-test.swap none swap sw 0 0' >> /etc/fstab
echo 'vm.swappiness=10' > /etc/sysctl.d/99-asb-test.conf
sysctl -p /etc/sysctl.d/99-asb-test.conf
free -m

cat > /usr/local/bin/asb-sample <<'SAMPLE'
#!/bin/bash
echo "boot $(cat /proc/sys/kernel/random/boot_id) swappiness=$(cat /proc/sys/vm/swappiness)"
echo 'epoch available_KiB swap_total_KiB swap_used_KiB in_pages out_pages oom_kills some10 full10 gateway_bytes peak_bytes swap_bytes oom_kills_unit'
while true; do
    read -r available total used < <(awk '/^MemAvailable:/{a=$2} /^SwapTotal:/{s=$2} /^SwapFree:/{print a,s,s-$2}' /proc/meminfo)
    pages=$(awk '/^(pswpin|pswpout|oom_kill) /{printf "%s ",$2}' /proc/vmstat)
    pressure=$(awk -F'[ =]' '{printf "%s ",$3}' /proc/pressure/memory)
    gateway="0 0 0 0"
    for cg in /sys/fs/cgroup/user.slice/user-*.slice/user@*.service/app.slice/openclaw-gateway.service; do
        if [[ -d "$cg" ]]; then
            gateway="$(cat "$cg/memory.current") $(cat "$cg/memory.peak") $(cat "$cg/memory.swap.current") $(awk '/^oom_kill /{print $2}' "$cg/memory.events")"
        fi
    done
    echo "$(date +%s) $available $total $used $pages$pressure$gateway"
    for pid in $(ss -H -ltnp 'sport = :18789' | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u); do
        if [[ "$pid" != "${last_pid:-}" && -r /proc/$pid/cgroup ]]; then
            echo "listener $pid $(cat /proc/$pid/cgroup)"
            last_pid=$pid
        fi
    done
    sleep 5
done
SAMPLE
chmod 700 /usr/local/bin/asb-sample
cat > /etc/systemd/system/asb-sample.service <<'UNIT'
[Service]
ExecStart=/usr/local/bin/asb-sample
StandardOutput=append:/var/log/asb-sample.log
[Install]
WantedBy=multi-user.target
UNIT
systemctl enable --now asb-sample.service
ROOT
