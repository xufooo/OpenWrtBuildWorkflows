# R4S firmware build

OpenWrt 25.12 maintenance snapshot with Linux 6.12.121, rockchip/armv8,
NanoPi R4S squashfs image. The base commit, official 25.12 feeds and extra
package repositories are pinned in sources.lock.json. This is not a new
official point release.

Includes PassWall (nftables), Xray, sing-box, MosDNS, Lucky, Argon, SQM,
nlbwmon, UPnP, WOL, ttyd, file manager and diagnostic tools. No Docker.
Applications keep their upstream initial configuration. No device backup,
credentials, subscriptions, IP/DNS/route overrides or files overlay is imported.
The public network-tuning defaults below are the only new runtime profile.

Adds the public YAOF BCM FullCone kernel/fw4/LuCI patches, pinned to commit
8f53c9e82281550477804102e2538486ef13838b with local SHA256 checks. FullCone
IPv4 and IPv6 are both disabled initially; the Firewall page provides the
switch. Enabling IPv4 does not enable NAT6. No YAOF default-settings package,
personal configuration, CPU overclock or vermagic override is imported.

This is now a patched kernel. Its package release is 1002, distinct from the
official release, so official kmods cannot silently replace the matching ones.
Use modules from the same build archive; do not force-install official kmods.
Driver selection and clock policy remain upstream defaults. User-space C/C++
packages use -O2 instead of -Os, retaining the generic AArch64 CPU selection;
this does not change Go optimization, kernel flags or promise a throughput gain.

The `rk3399-o3` workflow profile instead uses
`-O3 -pipe -mcpu=generic -mtune=cortex-a72.cortex-a53` for packages that honor
the target C/C++ flags. It tunes scheduling without enabling extra ISA
extensions, and does not change kernel compilation, Go flags or router
settings. Manual dispatch can select either profile. A push whose head
commit subject begins `[r4s-o3] ` runs one O3 build instead of a baseline
build; ordinary pushes still build `baseline`. The build profile and flags are
recorded in the artifact provenance. Compare CPU use, image size
and service behavior against a baseline from the same source revision; a
firmware build alone is not evidence of a throughput gain.

FullCone permits unsolicited UDP traffic to existing mapped endpoints. Review
service listening addresses and inbound policy before enabling it. Patch and
image checks are not a live NAT or security certification.

Extra applications use their publicly maintained OpenWrt package definitions:
PassWall's feeds, sbwml's MosDNS/LuCI feed, Lucky's official feed and Argon.
Lucky's upstream recipe uses its author's official release binary. MosDNS
uses its feed's normal public patch set, not a private firmware binary.
The MosDNS daemon alone is updated to 5.3.4-r15; LuCI MosDNS, geo2txt and
other feeds retain their pins. The build imports no router DNS settings.
The workflow artifact has a standalone MosDNS APK beside the full firmware
and package archive. Its signing key is from that run; an existing router
may not trust it automatically. No artifact is deployed by the workflow.

Pushes to r4s-build start GitHub Actions. Later runs may be
started manually. Builds do not cancel other running builds.

Artifacts include firmware, checksums, package manifest, full build config,
source/feed revisions and APK packages/indexes. O3 builds also archive the
matching Linux-host OpenWrt SDK, using the same source and toolchain as the
firmware. Use the accompanying locks for later package builds; package
recipes outside the SDK and installation trust remain separate. Private signing keys are not
uploaded. Official device package repository configuration is retained.
The upstream target checksum file is named `openwrt-sha256sums` in the archive;
`SHA256SUMS` covers all collected files. Their names remain distinct on
case-insensitive filesystems such as the default macOS filesystem.
Additional apps are independently packaged, not copied as unmanaged binaries.
They can be updated using compatible upstream APK releases or a new build;
this does not promise the official OpenWrt server hosts third-party packages.
The archive includes target-specific module packages and indexes, and the APK
public key (never the private key). Kernel modules must match the firmware
kernel package release and ABI (now release 1002, changed with the PCIe patch).
The build does not publish or configure an automatic third-party APK update
server.

This workflow verifies package selection and image manifest. A successful
build is not a claim of hardware boot validation or increased performance.

## Additional integrations

- Use the maintenance branch's dnsmasq 2.93-r5, OpenSSL 3.5.10-r1 and
  uhttpd updates from the pinned source, not duplicate patches or DNS settings.
- Apply the complete five-file stmmac change from Linux 6.12.121 to 6.12.122,
  including the non-XDP RX copy avoidance and its companion fixes. The SDK and
  firmware still target 6.12.121; CI matches the five prepared files to their
  exact stable hashes. Drop the backport when the pins include it upstream
  instead of applying it twice.
- Enable CPU frequency cooling for rockchip/armv8, following the upstream
  Rockchip thermal fix. No clock governor, temperature trip, GPU, or network
  settings are changed. CI checks the final kernel config.
- Carry the upstream PPPoE session lookup, VLAN flowtable key and post-decap
  transport header fixes. Retain the local PPPoE GRO/GSO corrections and
  rebase FullCone's NAT context onto the upstream range initialization.

- Add anaelorlinski's PCIe PHY reset-on-probe fix, preserving the upstream lane
  power-on fix. This targets warm-reboot initialization, not faster Ethernet.
- Expose miniupnpd 2.3.9's existing ext_allow_private_ipv4 option in UCI/LuCI,
  default off. Keep the official core, secure_mode and inbound policy.

## Native software flow offloading

Use the upstream Firewall page's software flow offloading option. The retired
r4s-accel package, device allowlist page and its fw4/PassWall/SQM lifecycle hooks
are removed. No replacement forwarding chain, automatic China-IP classifier,
SFE, NATFlow or conntrack-flushing service is added. PassWall and the SQM profile remain unchanged; the SQM runner only has the
startup-failure reporting fix described below.

The image keeps upstream initial offloading settings; it does not enable
software or hardware offloading automatically. FullCone remains a separate,
initially disabled option. Hardware flow offloading requires supported hardware
and drivers; a visible switch alone is not evidence of support.

Native software offloading operates on eligible forwarded connections. Traffic
redirected to a local proxy and a user's request to use a proxy core's direct
outbound are not equivalent to ordinary kernel forwarding. The build does not
claim to accelerate all traffic classified as domestic, or speed up encryption
and remote proxy nodes. Software offloading and SQM are not unconditionally
exclusive; interface placement, shaping and classification still matter.

Flowtables cache existing connection paths. A policy change is not a guarantee
that every established connection is immediately reclassified. This revision
does not add policy-change experiments, force-close connections or promise
seamless migration. Keep runtime settings and any backup migration separate
from this clean firmware build; do not restore the retired controller's files.

Local regressions check package selection, absence of retired files/hooks and
preservation of native forwarding templates. Isolated checks use exact pinned
fw4, SQM, PassWall, UPnP and Linux PCIe sources. CI verifies prepared sources,
the final SquashFS contents and package manifest, then publishes the firmware.
These build checks are not a device boot or performance certification; CI does
not perform router experiments or import private device test records.

The sqm-scripts 1.7.2 package carries upstream startup failure reporting
(commit 5572ae1) as release 2. A failed new queue is no longer reported as
started by the SQM runner. This does not change the CAKE profile, rates,
CPU affinity, or the default disabled SQM configuration.

## R4S network tuning candidate

This candidate keeps the official driver selection and SQM package.
It ships a separate opt-in SQM profile, without enabling SQM or flow
offloading or embedding site-specific bandwidth limits. It is not a verified
fix for WAN throughput loss. No router operations or speed tests run from CI.

The separate `r4s-net-tune` package is restricted to R4S board identities;
feature/ring changes target physical ports eth0/eth1 only. Packet steering
follows the native global LuCI policy. It references YAOF revision c7540bb and the public
OpenWrt-Add tuning scripts at aefd16b; it does not install the author's broad
default-settings package. Reference commits and installed-file hashes are
recorded in `network-tuning.buildinfo`.

- Prefer native all-CPU packet steering and 128 flow entries in the initial
  profile. An explicitly disabled steering setting is respected. Subsequent
  LuCI changes remain authoritative. With r4s_net_tune.main.affinity=upstream
  no fixed IRQ or RPS mask is installed; with affinity=starwhiz the published
  R4S recipe below owns both masks.
  This public-default migration runs once, is recorded in the package's UCI
  config, and defers rather than committing pre-existing pending UCI changes.
  When flow steering is configured, also size its global RFS socket table to
  cover the physical RX queues. Per-queue entries alone do not activate RFS
  while `rps_sock_flow_entries` is zero. This table is bounded and reversible;
  disabling steering/flow entries also relinquishes this package's RFS table.
- Reapply the native configured steering after relevant network events,
  using a quiet interval rather than rewriting upstream scripts. SQM changes
  and IFB creation/removal do not independently trigger physical NIC tuning.
- Keep the published StarWhiz R4S split opt-in (NanoPi-R6S-CPU-Optimization
  for Gigabit SQM, R4S directory): NIC interrupts stay on the A53 cluster
  (eth0 mask 4, eth1 mask 8) and each interface's RPS delivery targets one
  A72 (eth0 0x10, eth1 0x20), so the NAPI poll and the network stack run on
  different cores. That optional recipe needs packet_steering=0 to avoid a
  second writer for rps_cpus. The clean-image default is upstream; no existing
  saved affinity selection is migrated.
- Keep the kernel socket-buffer ceilings and netdev_max_backlog at their
  upstream defaults, matching OpenWrt and YAOF. The older 64 MB ceilings and
  16384 backlog are opt-in via r4s_net_tune.main.buffers; they are not memory
  reservations and are not evidence of improved throughput.
- Apply supported RX-checksum/GRO settings, respecting explicit device GRO
  configuration. Unsupported/fixed features are not forced.
- Keep RX/TX rings at driver defaults on clean installations. The old
  ring=1 path remains opt-in, limited to early boot while the device is down.
  A larger ring alone is not proof of improved throughput or loaded latency.

The service records only a small allowlist of original numeric/feature values
under its root-only runtime directory and restores its runtime changes on stop.
Ring restoration is not attempted on a live interface; an early-boot ring
change may require a reboot to return to the driver's defaults. Native UCI
steering settings remain visible and are not secretly reverted by the service.
Live package installation/upgrade does not automatically start the tuning
service; start it explicitly or reboot after reviewing the profile.

### Optional SQM download profile

In LuCI under Network > SQM QoS > Queue Discipline, select `cake` and
`r4s_cake_ingress.qos` to use the upstream `piece_of_cake.qos` setup with
explicit CAKE ingress accounting on the IFB. This is separate from attaching
the ingress hook; it accounts for packets dropped after they already used the
downlink. The profile uses single-queue CAKE, leaves the upload options alone
and does not pick rates, devices or overhead. Keep the stock profile to compare
or switch back. Either profile leaves the queue disabled until explicitly enabled.

Use the Link Layer Adaptation tab for overhead appropriate to the interface
and encapsulation. The stock `simplest_tbf.qos` with `fq_codel` remains a
lower-cost comparison, not an equivalent replacement for CAKE host isolation.
Do not infer coexistence from the software flow-offload switch: for a known
direct forwarded test flow, compare its conntrack offload state with matching
WAN/IFB CAKE byte counters and loaded latency.

CI checks the exact prepared upstream profile with mock tc/ip and checks the
final installed profile, help text and disabled SQM default in the SquashFS.

Excluded from this profile: CPU overclock/governor changes, mitigation changes,
proxy ARP, DNS, IPv6, ZRAM, author-specific proxy rules and unproven CAKE/IFB
kernel patches. FriendlyWrt's 6.6 kernel is a comparison source, not a kernel
downgrade in this build. Final boot, throughput and loaded-latency acceptance
remain separate from source checks and successful compilation.
