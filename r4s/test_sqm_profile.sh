#!/bin/sh
# Test the actual prepared upstream script with mock tc/ip; no network changes.
set -e

SQM_LIB_DIR=$1
profile="$(dirname "$0")/packages/r4s-net-tune/files/usr/lib/sqm/r4s_cake_ingress.qos"

exercise() (
    IFACE=test-wan DEV=test-ifb UPLINK=10000 DOWNLINK=85000
    TC=record_tc IP=record_ip USE_MQ=$2
    ZERO_DSCP_INGRESS=1 OVERHEAD=42 STAB_MPU=84
    IQDISC_OPTS="dual-dsthost" EQDISC_OPTS="dual-srchost"
    sqm_debug() { :; }
    record_tc() { printf 'tc %s\n' "$*"; }
    record_ip() { printf 'ip %s\n' "$*"; }
    select_cake() {
        if [ "$USE_MQ" = 1 ]; then echo cake_mq; else echo cake; fi
    }
    get_stab_string() { :; }
    get_cake_lla_string() { echo "overhead $OVERHEAD mpu $STAB_MPU"; }

    # Upstream defaults.sh ends in a conditional; its shell code expects no -e.
    set +e
    . "$1"
    [ "${SUPPORT_MQ:-0}" -eq 1 ] || USE_MQ=0
    egress && ingress
)

stock=$(exercise "$SQM_LIB_DIR/piece_of_cake.qos" 0)
actual=$(exercise "$profile" 1)
test "$actual" = "$(printf '%s\n' "$stock" | sed '/^tc qdisc add dev test-ifb root /s/ besteffort / besteffort ingress /')"
printf '%s\n' "$actual" | grep -Fx 'tc qdisc add dev test-ifb root cake bandwidth 85000kbit overhead 42 mpu 84 diffserv3 nat besteffort ingress wash dual-dsthost'
printf '%s\n' "$actual" | grep -Fx 'tc qdisc add dev test-wan root cake bandwidth 10000kbit overhead 42 mpu 84 diffserv3 nat besteffort dual-srchost'

# Now exercise the installed OpenWrt runner and start-sqm against temporary
# state and deterministic fixtures. No command can touch a real interface.
fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT
export SQM_TEST_ROOT="$fixture"
mkdir -p "$fixture/lib" "$fixture/net/bad" "$fixture/net/good" "$fixture/state/available_qdiscs"
cp "$SQM_LIB_DIR"/functions.sh "$SQM_LIB_DIR"/defaults.sh \
   "$SQM_LIB_DIR"/piece_of_cake.qos "$profile" "$fixture/lib/"
sed 's|/etc/sqm/sqm.conf|"$SQM_TEST_ROOT/sqm.conf"|;s|/sys/class/net/|$SQM_TEST_ROOT/net/|' \
    "$SQM_LIB_DIR/start-sqm" > "$fixture/lib/start-sqm"
chmod +x "$fixture/lib/start-sqm"
sed 's|/lib/functions.sh|"$SQM_TEST_ROOT/uci.sh"|;s|/etc/sqm/sqm.conf|"$SQM_TEST_ROOT/sqm.conf"|' \
    "$SQM_LIB_DIR/run-openwrt.sh" > "$fixture/run.sh"
cat > "$fixture/sqm.conf" <<'EOF'
SQM_LIB_DIR="$SQM_TEST_ROOT/lib"
SQM_STATE_DIR="$SQM_TEST_ROOT/state"
SQM_QDISC_STATE_DIR="$SQM_STATE_DIR/available_qdiscs"
TC_BINARY="$SQM_TEST_ROOT/tc"
IP_BINARY=/bin/true
INSMOD=/bin/true
SQM_SYSLOG=0
EOF
cat > "$fixture/uci.sh" <<'EOF'
config_load() { [ "$1" = sqm ]; }
config_foreach() {
    local section
    for section in ${SQM_TEST_SECTIONS:-bad good running disabled}; do "$1" "$section"; done
}
config_get() {
    case "$2" in
        interface) echo "$1" ;;
        enabled) if [ "$1" = disabled ]; then echo 0; else echo 1; fi ;;
        script) echo r4s_cake_ingress.qos ;;
        upload) echo 10000 ;;
        download) echo 85000 ;;
    esac
}
EOF
cat > "$fixture/tc" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$SQM_TEST_ROOT/calls"
case "${SQM_TEST_FAIL:-}:$*" in
    prepare:qdisc\ replace\ *\ cake)
        if [ ! -e "$SQM_TEST_ROOT/prep-failed" ]; then
            : > "$SQM_TEST_ROOT/prep-failed"
            exit 23
        fi ;;
    egress:qdisc\ add\ dev\ bad\ root\ *|ingress:filter\ add\ dev\ bad\ *) exit 23 ;;
esac
EOF
chmod +x "$fixture/tc"
printf 'keep-existing-queue\n' > "$fixture/state/running.state"
SQM_TEST_SECTIONS=good sh "$fixture/run.sh" start good > "$fixture/log" 2>&1
test -s "$fixture/state/good.state"
grep -Fq 'was started on good successfully' "$fixture/log"
for mode in prepare egress ingress; do
    if SQM_TEST_SECTIONS=bad SQM_TEST_FAIL=$mode sh "$fixture/run.sh" start bad > "$fixture/log" 2>&1; then
        echo "Asked tc to fail at $mode, but OpenWrt SQM reported success" >&2
        exit 1
    fi
    test ! -e "$fixture/state/bad.state"
    test ! -d "$fixture/state/sqm-run.lock"
    grep -Fq 'failed to start on bad' "$fixture/log"
    test "$(grep -Fc 'was started on bad successfully' "$fixture/log")" -eq 0
done
rm "$fixture/state/good.state"
if SQM_TEST_FAIL=egress sh "$fixture/run.sh" start > "$fixture/log" 2>&1; then
    echo 'A later successful queue hid an earlier failure' >&2
    exit 1
fi
test ! -e "$fixture/state/disabled.state"
grep -Fxq 'keep-existing-queue' "$fixture/state/running.state"
test -s "$fixture/state/good.state"
test ! -d "$fixture/state/sqm-run.lock"
grep -Fq 'failed to start on bad' "$fixture/log"
grep -Fq 'was started on good successfully' "$fixture/log"
test "$(grep -Ec ' (running|disabled) ' "$fixture/calls")" -eq 0
printf '%s\n' 'OpenWrt SQM startup propagates prepare/egress/ingress failures and preserves running queues'
