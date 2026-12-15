"""Offline regression checks for source preparation and package selection."""

import importlib.util
import gzip
import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("r4s_build", Path(__file__).with_name("build.py"))
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)


class BuildTests(unittest.TestCase):
    def image_fixture(self, root, retired=None, hook=None):
        mbr = bytearray(512)
        mbr[510:512] = b"\x55\xaa"
        struct.pack_into("<II", mbr, 446 + 16 + 8, 1, 1)
        header = bytearray(96)
        header[:4] = b"hsqs"
        struct.pack_into("<Q", header, 40, 96)
        image = root / "test.img.gz"
        image.write_bytes(gzip.compress(mbr + header))
        contents = {name: "binary fixture" for name in (
            "usr/bin/mosdns", "usr/bin/sing-box", "usr/bin/xray", "usr/bin/lucky",
            "etc/init.d/passwall", "etc/init.d/mosdns", "etc/init.d/lucky")}
        contents.update({
            "etc/config/firewall": "option fullcone4 0\noption fullcone6 0\n",
            "sbin/fw4": "stock fw4",
            "usr/share/firewall4/templates/ruleset.uc": "flowtable ft {}\nflow offload @ft;",
            "usr/share/passwall/nftables.sh": "stock PassWall",
            "etc/init.d/sqm": "stock SQM",
            "etc/config/sqm": "config queue 'wan'\n option enabled '0'\n option script 'piece_of_cake.qos'\n",
            "etc/sysctl.d/12-tcp-bbr.conf": "net.ipv4.tcp_congestion_control=bbr\n",
            "lib/modules/6.12.112/tcp_bbr.ko": "module fixture",
            "usr/lib/sqm/piece_of_cake.qos": "stock CAKE",
            "usr/lib/sqm/simplest_tbf.qos": "stock TBF",
            "etc/init.d/miniupnpd": "upnpd_write_bool ext_allow_private_ipv4 0",
            "usr/share/ucode/fw4.uc": "function nft_try_brcmfullcone() {}",
            "www/luci-static/resources/view/firewall/zones.js": "var option = 'fullcone4';",
        })
        contents.update({name: (build.NET_TUNE / "files" / name).read_text()
                         for name in build.NET_TUNE_FILES})
        contents["etc/rc.d/S19r4s-net-tune"] = "../init.d/r4s-net-tune"
        if retired:
            contents[retired] = "retired fixture"
        if hook:
            contents[hook] += "\n# r4s-accel lifecycle v1"

        def unsquashfs(*args, **kwargs):
            self.assertEqual(args[0], "unsquashfs")
            if args[1] == "-lln":
                return "\n".join(
                    ("lrwxrwxrwx squashfs-root/" + name + " -> ../init.d/r4s-net-tune")
                    if name == "etc/rc.d/S19r4s-net-tune" else "-rwxr-xr-x squashfs-root/" + name
                    for name in contents)
            self.assertEqual(args[1], "-cat")
            return contents[args[-1]]

        return image, unsquashfs

    def test_image_accepts_native_forwarding_without_retired_component(self):
        with tempfile.TemporaryDirectory() as temp:
            image, reader = self.image_fixture(Path(temp))
            with patch.object(build, "run", side_effect=reader):
                build.verify_image(image)

    def test_sqm_profile_is_opt_in(self):
        disabled = "config queue 'wan'\n option enabled '0'\n option script 'piece_of_cake.qos'\n"
        build.check_sqm_defaults(disabled)
        for wrong in ("", disabled.replace("'0'", "'1'"),
                      disabled.replace("piece_of_cake.qos", "r4s_cake_ingress.qos"),
                      disabled + "config queue 'other'\n option script 'piece_of_cake.qos'\n"):
            with self.subTest(config=wrong), self.assertRaisesRegex(SystemExit, "Initial SQM"):
                build.check_sqm_defaults(wrong)

    def test_image_rejects_retired_files_and_hooks(self):
        for retired, hook in (("usr/libexec/r4s-accel", None),
                              ("etc/config/r4s_accel", None),
                              (None, "usr/share/passwall/nftables.sh"),
                              (None, "etc/init.d/sqm"), (None, "sbin/fw4")):
            with self.subTest(retired=retired, hook=hook), tempfile.TemporaryDirectory() as temp:
                image, reader = self.image_fixture(Path(temp), retired, hook)
                with patch.object(build, "run", side_effect=reader), self.assertRaisesRegex(SystemExit, "Retired"):
                    build.verify_image(image)

    def integration_fixture(self, tree):
        fixtures = {
            "feeds/packages/net/miniupnpd/files/miniupnpd.init": "\t\tupnpd_write_bool secure_mode 1\n",
            "feeds/luci/applications/luci-app-upnp/htdocs/luci-static/resources/view/upnp/upnp.js":
                "\t\to = s.taboption('advanced', form.Flag, 'secure_mode', _('Enable secure mode'),\n",
            "package/r4s-extras/passwall/luci-app-passwall/root/usr/share/passwall/nftables.sh":
                "start)\n\tstart\n\t;;\nstop)\n\tstop\n\t;;\n",
        }
        for relative, content in fixtures.items():
            path = tree / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

    def sqm_recipe_fixture(self, tree, current=True):
        recipe = tree / "feeds/packages/net/sqm-scripts/Makefile"
        recipe.parent.mkdir(parents=True, exist_ok=True)
        source = build.LOCK["sqm"]["source_commit"] if current else "different-source"
        recipe.write_text(f"PKG_SOURCE_VERSION:={source}\nPKG_VERSION:=1.7.2\nPKG_RELEASE:=1\n")
        return recipe

    def test_sqm_backport_only_updates_pinned_package(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            recipe = self.sqm_recipe_fixture(tree, current=False)
            with self.assertRaisesRegex(SystemExit, "SQM source revision changed"):
                build.prepare_sqm_backport(tree)
            self.assertFalse((recipe.parent / "patches").exists())
            recipe = self.sqm_recipe_fixture(tree)
            original = recipe.read_text()
            build.prepare_sqm_backport(tree)
            self.assertEqual(recipe.read_text(), original.replace("PKG_RELEASE:=1", "PKG_RELEASE:=2"))
            patch, = (recipe.parent / "patches").glob("*.patch")
            self.assertEqual(hashlib.sha256(patch.read_bytes()).hexdigest(),
                             build.LOCK["sqm"]["patch_sha256"])

    def fullcone_fixture(self, tree):
        target = tree / "target/linux/rockchip/Makefile"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("KERNEL_PATCHVER:=6.12\n")
        config = tree / build.ROCKCHIP_CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("CONFIG_CPU_THERMAL=y\n")
        (tree / build.STMMAC_DESTINATION).parent.mkdir(parents=True, exist_ok=True)
        ui = tree / "feeds/luci/applications/luci-app-firewall/htdocs/luci-static/resources/view/firewall/zones.js"
        ui.parent.mkdir(parents=True, exist_ok=True)
        ui.write_text('var option = "fullcone4";\n')

    def test_prepare_preserves_package_names_and_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp) / "openwrt"

            def checkout(spec, destination):
                destination.mkdir(parents=True, exist_ok=True)
                if spec is build.LOCK["openwrt"]:
                    (destination / "feeds.conf.default").write_text(self.feed_declarations())
                    self.backport_fixture(destination)
                    self.fullcone_fixture(destination)
                    self.integration_fixture(destination)
                    self.sqm_recipe_fixture(destination)
                    golang = destination / "feeds/packages/lang/golang/golang1.27/Makefile"
                    golang.parent.mkdir(parents=True)
                    golang.touch()
                    for feed, name in (("luci", "luci-app-weechat"), ("packages", "sing-box")):
                        source = destination / "feeds" / feed / name
                        source.mkdir(parents=True)
                        (source / "Makefile").write_text("upstream source\n")
                        link = destination / "package" / "feeds" / feed / name
                        link.parent.mkdir(parents=True, exist_ok=True)
                        link.symlink_to(source, target_is_directory=True)
                elif spec is build.LOCK["extras"]["lucky"]:
                    (destination / "lucky").mkdir()
                    (destination / "lucky" / "Makefile").write_text("PKG_HASH:=skip\n")
                elif spec is build.LOCK["extras"]["passwall_packages"]:
                    (destination / "sing-box").mkdir()
                    (destination / "sing-box" / "Makefile").touch()
                    (destination / "xray-core").mkdir()
                    (destination / "xray-core/Makefile").write_text("PKG_BUILD_DEPENDS:=golang/host\n")

            def run(*args, cwd=None, **kwargs):
                if args == ("git", "rev-parse", "HEAD"):
                    return build.LOCK["official_feeds"][cwd.name] + "\n"
                if args == ("git", "rev-parse", "FETCH_HEAD"):
                    return build.LOCK["extras"]["mosdns"]["core_commit"] + "\n"

            with (patch.object(build, "checkout", side_effect=checkout),
                  patch.object(build, "run", side_effect=run)):
                build.prepare(tree)
            self.assertEqual(json.loads((tree / "feeds.revisions.buildinfo").read_text()),
                             build.LOCK["official_feeds"])
            extras = tree / "package" / "r4s-extras"
            self.assertTrue((extras / "luci-theme-argon").is_dir())
            self.assertFalse((extras / "argon").exists())
            self.assertFalse((tree / "package/feeds/luci/luci-app-weechat").is_symlink())
            self.assertFalse((tree / "package/feeds/packages/sing-box").is_symlink())
            self.assertEqual((tree / "feeds/luci/luci-app-weechat/Makefile").read_text(), "upstream source\n")
            self.assertIn(build.LOCK["extras"]["lucky"]["arm64_sha256"],
                          (extras / "lucky/lucky/Makefile").read_text())
            self.assertEqual((tree / ".config").read_bytes(), (build.HERE / "config.seed").read_bytes())
            self.assertFalse((tree / "files").exists())
            self.assertIn("PKG_BUILD_DEPENDS:=golang1.27/host", (extras / "passwall_packages/xray-core/Makefile").read_text())
            build.check_fullcone(tree)

    def test_mosdns_core_checks_pin_and_only_restores_daemon_path(self):
        feed = Path("mosdns")
        revision = build.LOCK["extras"]["mosdns"]["core_commit"]
        with patch.object(build, "run", return_value=revision + "\n") as run:
            build.prepare_mosdns_core(feed)
            self.assertEqual(len(run.call_args_list), 3)
            run.assert_called_with("git", "restore", f"--source={revision}", "--worktree",
                                   "--", "mosdns", cwd=feed)
        with patch.object(build, "run", return_value="wrong\n") as run:
            with self.assertRaisesRegex(SystemExit, "upstream revision mismatch"):
                build.prepare_mosdns_core(feed)
            self.assertEqual(run.call_count, 2)

    def test_mosdns_artifact_rejects_wrong_version_and_duplicate(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            version = build.LOCK["extras"]["mosdns"]["core_version"]
            apk = tree / f"bin/packages/aarch64_generic/base/mosdns-{version}.apk"
            apk.parent.mkdir(parents=True)
            apk.touch()
            manifest = f"mosdns - {version}\n"
            self.assertEqual(build.mosdns_apk(tree, manifest), apk)
            with self.assertRaisesRegex(SystemExit, "manifest"):
                build.mosdns_apk(tree, "mosdns - 5.3.4-r14\n")
            (apk.parent / "mosdns-5.3.4-r14.apk").touch()
            with self.assertRaisesRegex(SystemExit, "exactly one"):
                build.mosdns_apk(tree, manifest)

    def feed_declarations(self):
        return "".join(f"src-git {name} https://example.org/{name}.git;openwrt-25.12\n"
                       for name in build.LOCK["official_feeds"])

    def test_lock_rejects_unexpected_maintenance_feeds(self):
        source = self.feed_declarations()
        for name, rev in build.LOCK["official_feeds"].items():
            self.assertIn(f"src-git {name} https://github.com/openwrt/{name}.git^{rev}",
                          build.locked_feeds(source))
        for invalid in (source + source, source.replace("openwrt-25.12", "main", 1),
                        source.rsplit("\n", 2)[0]):
            with self.assertRaisesRegex(SystemExit, "[Ff]eed"):
                build.locked_feeds(invalid)

    def backport_fixture(self, tree):
        dnsmasq = tree / "package/network/services/dnsmasq"
        (dnsmasq / "patches").mkdir(parents=True, exist_ok=True)
        for i, name in enumerate(build.DNSMASQ_PATCHES, 5):
            (dnsmasq / "patches" / f"{i:03}-{name}").write_text(
                "--- a/src/cache.c\n+++ b/src/cache.c\n-store_name\n+store_name_fixed\n")
        (dnsmasq / "Makefile").write_text("PKG_UPSTREAM_VERSION:=2.93\nPKG_RELEASE:=5\n")
        for number in range(16, 28):
            (dnsmasq / "patches" / f"{number:03}-fix.patch").touch()
        openssl = tree / "package/libs/openssl/Makefile"
        openssl.parent.mkdir(parents=True, exist_ok=True)
        openssl.write_text("PKG_VERSION:=3.5.10\nPKG_RELEASE:=1\n")
        uhttpd = tree / "package/network/services/uhttpd"
        uhttpd.mkdir(parents=True, exist_ok=True)
        (uhttpd / "Makefile").write_text(
            f"PKG_RELEASE:=1\nPKG_SOURCE_DATE:={build.UHTTPD_SOURCE_DATE}\n"
            f"PKG_SOURCE_VERSION:={build.UHTTPD_SOURCE_VERSION}\n")

    def make_config(self, tree):
        options = [f"CONFIG_PACKAGE_{name}=y" for name in build.REQUIRED]
        options += ["CONFIG_" + name + "=y" for name in (
            "TARGET_rockchip_armv8_DEVICE_friendlyarm_nanopi-r4s",
            "TARGET_ROOTFS_SQUASHFS", "PACKAGE_luci-app-passwall_Nftables_Transparent_Proxy",
            "SING_BOX_BUILD_UTLS", "SING_BOX_BUILD_QUIC", "SING_BOX_BUILD_GRPC",
        )]
        (tree / ".config").write_text("\n".join(options) + "\n")
        with (tree / ".config").open("a") as config:
            config.write('CONFIG_TARGET_OPTIMIZATION="-O2 -pipe -mcpu=generic"\n')
        self.fullcone_fixture(tree)
        with patch.object(build, "run"):
            build.prepare_fullcone(tree)
        self.integration_fixture(tree)
        build.prepare_rockchip(tree)
        build.prepare_integrations(tree)
        build.prepare_net_tune(tree)

    def test_fullcone_patch_tampering_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            (tree / "target/linux/generic/hack-6.12/982-r4s-bcm-fullcone.patch").write_text("changed\n")
            with self.assertRaisesRegex(SystemExit, "kernel.patch"):
                build.check_fullcone(tree)

    def test_fullcone_patches_have_valid_unified_diff_counts(self):
        for path in build.fullcone_patches().values():
            build.run("git", "apply", "--numstat", str(path), capture=True)

    def test_fullcone_default_validation_rejects_enabling_either_family(self):
        stock = "config defaults\n\toption fullcone4 0\n\toption fullcone6 0\n"
        build.check_fullcone_defaults(stock)
        for option in ("fullcone4", "fullcone6"):
            with self.subTest(option=option), self.assertRaisesRegex(SystemExit, option):
                build.check_fullcone_defaults(stock.replace(f"{option} 0", f"{option} 1"))

    def test_fullcone_prepared_sources_are_checked(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            self.backport_fixture(tree)
            version = build.LOCK["openwrt"]["kernel_version"]
            kernel = tree / f"build_dir/target-aarch64/linux-rockchip_armv8/linux-{version}/net/netfilter/nf_nat_masquerade.c"
            kernel.parent.mkdir(parents=True)
            kernel.write_text("void nf_nat_fullcone_helpers_register(void) {}\n")
            pppoe = kernel.parents[2] / "drivers/net/ppp/pppoe.c"
            pppoe.parent.mkdir(parents=True)
            pppoe.write_text("synchronize_net();\nfeatures &= ~NETIF_F_GSO_SOFTWARE;\n")
            flow = kernel.with_name("nf_flow_table_ip.c")
            flow.write_text("skb_vlan_tag_get_id(skb);\n"
                            "nf_flow_encap_pop(skb, tuplehash);\nthoff -= ctx->offset;\n"
                            "skb_set_transport_header(skb, thoff);\n"
                            "nf_flow_encap_pop(skb, tuplehash);\n"
                            "skb_set_transport_header(skb, sizeof(*ip6h));\n")
            root = tree / "build_dir/target-aarch64/firewall4-2026/root"
            fw4 = root / "usr/share/ucode/fw4.uc"
            fw4.parent.mkdir(parents=True)
            fw4.write_text("function nft_try_brcmfullcone() {}\n")
            config = root / "etc/config/firewall"
            config.parent.mkdir(parents=True)
            config.write_text("option fullcone4 0\noption fullcone6 0\n")
            pcie = kernel.parents[2] / "drivers/phy/rockchip/phy-rockchip-pcie.c"
            pcie.parent.mkdir(parents=True)
            pcie.write_text("rockchip_pcie_phy_reset(rk_phy);\n")
            cli = root / "sbin/fw4"
            cli.parent.mkdir(parents=True)
            cli.write_text("stock fw4\n")
            template = root / "usr/share/firewall4/templates/ruleset.uc"
            template.parent.mkdir(parents=True)
            template.write_text("flowtable ft {}\nflow offload @ft;\n")
            sqm = tree / "build_dir/target-aarch64/sqm-scripts-2026/platform/openwrt/sqm-init"
            sqm.parent.mkdir(parents=True)
            sqm.write_text("stock sqm init\n")
            directory = kernel.parents[2] / "drivers/net/ethernet/stmicro/stmmac"
            directory.mkdir(parents=True)
            checksums = {}
            for name in build.LOCK["stmmac_backport"]["result_sha256"]:
                (directory / name).write_text(name)
                checksums[name] = hashlib.sha256(name.encode()).hexdigest()
            with patch.dict(build.LOCK["stmmac_backport"], result_sha256=checksums):
                build.check_prepared(tree)
                (directory / name).write_text("wrong stable result")
                with self.assertRaisesRegex(SystemExit, "Prepared stmmac source"):
                    build.check_prepared(tree)
                (directory / name).write_text(name)
            fixed_flow = flow.read_text()
            flow.write_text(fixed_flow.replace("skb_set_transport_header(skb, thoff);\n", ""))
            with self.assertRaisesRegex(SystemExit, "Prepared flowtable"):
                build.check_prepared(tree)
            flow.write_text(fixed_flow)
            fw4.write_text("stock fw4\n")
            with patch.dict(build.LOCK["stmmac_backport"], result_sha256=checksums):
                with self.assertRaisesRegex(SystemExit, "Prepared firewall4"):
                    build.check_prepared(tree)

    def test_stmmac_refuses_to_reapply_on_a_new_base(self):
        with tempfile.TemporaryDirectory() as temp:
            for field, value in (("kernel_version", "6.12.122"), ("commit", "other-pinned-source")):
                with self.subTest(field=field), patch.dict(build.LOCK["openwrt"], {field: value}):
                    with self.assertRaisesRegex(SystemExit, "pinned 6.12.121 base"):
                        build.prepare_rockchip(Path(temp))

    def test_fullcone_abi_must_not_match_official_release(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            (tree / "target/linux/rockchip/Makefile").write_text("KERNEL_PATCHVER:=6.12\n")
            with self.assertRaisesRegex(SystemExit, "ABI isolation"):
                build.check_fullcone(tree)

    def test_fullcone_luci_accepts_upstream_single_quotes(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            ui = tree / "feeds/luci/applications/luci-app-firewall/htdocs/luci-static/resources/view/firewall/zones.js"
            ui.write_text("var option = 'fullcone4';\n")
            build.check_fullcone(tree)

    def test_fullcone_defaults_are_off_in_pinned_patch(self):
        source = build.fullcone_patches()["firewall4.patch"].read_text()
        self.assertIn("+\toption fullcone4\t0\n", source)
        self.assertIn("+\toption fullcone6\t0\n", source)
        self.assertNotIn("+\toption fullcone4\t1\n", source)

    def test_fullcone_luci_patch_does_not_enable_on_read(self):
        source = build.fullcone_patches()["luci.patch"].read_text()
        reader = source.split("o.cfgvalue = function(section_id)", 1)[1].split("o.write =", 1)[0]
        self.assertNotIn("uci.set", reader)
        self.assertIn("=== '1'", reader)

    def test_collect_includes_matching_modules_and_only_public_key(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp) / "tree"
            tree.mkdir()
            self.make_config(tree)
            target = tree / "bin/targets/rockchip/armv8"
            target.mkdir(parents=True)
            (target / "openwrt-friendlyarm_nanopi-r4s-squashfs-sysupgrade.img.gz").touch()
            release = build.LOCK["fullcone"]["kernel_release"]
            kernel_version = build.LOCK["openwrt"]["kernel_version"]
            kernel = f"{kernel_version}~test-r{release}"
            manifest = "\n".join(f"{name} - 1-r1" for name in build.REQUIRED
                                 if name not in build.KERNEL_MODULES)
            manifest += "".join(f"\n{name} - {kernel_version}-r{release}" for name in build.KERNEL_MODULES)
            manifest += f"\nkernel - {kernel}\n"
            manifest += "dnsmasq-full - 2.93-r5\nuhttpd - 2026.11.05~93b05e0b-r1\n"
            manifest += "libopenssl3 - 3.5.10-r1\nsqm-scripts - 1.7.2-r2\n"
            version = build.LOCK["extras"]["mosdns"]["core_version"]
            manifest += f"mosdns - {version}\n"
            dns_apk = tree / f"bin/packages/aarch64_generic/base/mosdns-{version}.apk"
            dns_apk.parent.mkdir(parents=True)
            dns_apk.write_bytes(b"mosdns fixture")
            (target / "openwrt-friendlyarm_nanopi-r4s.manifest").write_text(manifest)
            dnsmasq = tree / "package/network/services/dnsmasq"
            (dnsmasq / "patches").mkdir(parents=True)
            (dnsmasq / "Makefile").write_text("PKG_UPSTREAM_VERSION:=2.93\nPKG_RELEASE:=5\n")
            uhttpd = tree / "package/network/services/uhttpd"
            uhttpd.mkdir(parents=True)
            (uhttpd / "Makefile").write_text(
                f"PKG_RELEASE:=1\nPKG_SOURCE_DATE:={build.UHTTPD_SOURCE_DATE}\n"
                f"PKG_SOURCE_VERSION:={build.UHTTPD_SOURCE_VERSION}\n")
            kernel_dir = tree / ("build_dir/target-aarch64_cortex-a53_musl"
                                 f"/linux-rockchip_armv8/linux-{kernel_version}")
            kernel_dir.mkdir(parents=True)
            (kernel_dir / ".config").write_text("\n".join(build.KERNEL_DRIVER_CONFIG))
            (kernel_dir / ".vermagic").write_text("test\n")
            shipped = target / "packages"
            shipped.mkdir()
            for name in build.KERNEL_MODULES:
                (shipped / f"{name}-{kernel_version}-r{release}.apk").touch()
            upstream_sums = b"upstream checksum fixture\n"
            (target / "sha256sums").write_bytes(upstream_sums)
            for name in ("sources.lock.buildinfo", "feeds.revisions.buildinfo", "config.seed.buildinfo"):
                (tree / name).write_text("test fixture\n")
            (tree / "public-key.pem").write_text("public fixture\n")
            (tree / "private-key.pem").write_text("private fixture\n")
            output = Path(temp) / "output"
            with patch.object(build, "verify_image"), patch.object(build, "run") as commands:
                build.collect(tree, output)
                config = kernel_dir / ".config"
                config.write_text(config.read_text().replace(build.CPU_COOLING, "# CONFIG_CPU_FREQ_THERMAL is not set"))
                with self.assertRaisesRegex(SystemExit, "Compiled kernel lost driver/cooling options"):
                    build.check_kernel_modules(tree, manifest)
            tar = next(call.args for call in commands.call_args_list if call.args[0] == "tar")
            self.assertIn("targets/rockchip/armv8/packages", tar)
            self.assertTrue((output / "public-key.pem").exists())
            self.assertFalse((output / "private-key.pem").exists())
            self.assertEqual((output / "openwrt-sha256sums").read_bytes(), upstream_sums)
            names = [file.name.casefold() for file in output.iterdir()]
            self.assertEqual(len(names), len(set(names)), "Artifact names collide on macOS")
            expected = hashlib.sha256(upstream_sums).hexdigest() + "  openwrt-sha256sums\n"
            self.assertIn(expected, (output / "SHA256SUMS").read_text())
            provenance = json.loads((output / "build-provenance.json").read_text())
            self.assertEqual(provenance["schema"], "r4s-build-provenance/1")
            self.assertEqual(provenance["device"], build.DEVICE_SUPPORTED)
            self.assertEqual(provenance["build_profile"], {
                "name": "baseline", "target_optimization": build.TARGET_PROFILES["baseline"]})
            self.assertEqual(provenance["kernel_package"], kernel)
            self.assertEqual(provenance["openwrt"]["commit"], build.LOCK["openwrt"]["commit"])
            self.assertEqual(provenance["image"]["name"],
                             "openwrt-friendlyarm_nanopi-r4s-squashfs-sysupgrade.img.gz")
            self.assertEqual((output / dns_apk.name).read_bytes(), b"mosdns fixture")
            self.assertIn(dns_apk.name, (output / "SHA256SUMS").read_text())
            self.assertIn("build-provenance.json", (output / "SHA256SUMS").read_text())

    def test_collect_rejects_kernel_from_another_build(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp) / "tree"
            tree.mkdir()
            self.make_config(tree)
            target = tree / "bin/targets/rockchip/armv8"
            target.mkdir(parents=True)
            (target / "openwrt-friendlyarm_nanopi-r4s-squashfs-sysupgrade.img.gz").touch()
            release = build.LOCK["fullcone"]["kernel_release"]
            kernel_version = build.LOCK["openwrt"]["kernel_version"]
            manifest = "\n".join(f"{name} - 1-r1" for name in build.REQUIRED
                                 if name not in build.KERNEL_MODULES)
            manifest += "".join(f"\n{name} - {kernel_version}-r{release}" for name in build.KERNEL_MODULES)
            manifest += f"\nkernel - {kernel_version}~other-r{release}\ndnsmasq-full - 2.93-r5"
            manifest += "\nuhttpd - 2026.11.05~93b05e0b-r1\n"
            manifest += "libopenssl3 - 3.5.10-r1\nsqm-scripts - 1.7.2-r2\n"
            (target / "openwrt-friendlyarm_nanopi-r4s.manifest").write_text(manifest)
            (tree / "package/network/services/dnsmasq/patches").mkdir(parents=True)
            (tree / "package/network/services/dnsmasq/Makefile").write_text(
                "PKG_UPSTREAM_VERSION:=2.93\nPKG_RELEASE:=5\n")
            (tree / "package/network/services/uhttpd").mkdir(parents=True)
            (tree / "package/network/services/uhttpd/Makefile").write_text(
                f"PKG_RELEASE:=1\nPKG_SOURCE_DATE:={build.UHTTPD_SOURCE_DATE}\n"
                f"PKG_SOURCE_VERSION:={build.UHTTPD_SOURCE_VERSION}\n")
            kernel_dir = tree / ("build_dir/target-aarch64_cortex-a53_musl"
                                 f"/linux-rockchip_armv8/linux-{kernel_version}")
            kernel_dir.mkdir(parents=True)
            (kernel_dir / ".config").write_text("\n".join(build.KERNEL_DRIVER_CONFIG))
            (kernel_dir / ".vermagic").write_text("thisbuild\n")
            shipped = target / "packages"
            shipped.mkdir()
            for name in build.KERNEL_MODULES:
                (shipped / f"{name}-{kernel_version}-r{release}.apk").touch()
            with patch.object(build, "verify_image"), patch.object(build, "run"):
                with self.assertRaisesRegex(SystemExit, "but this tree built"):
                    build.collect(tree, Path(temp) / "output")

    def test_collect_rejects_kernel_module_from_another_build(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp) / "tree"
            tree.mkdir()
            self.make_config(tree)
            target = tree / "bin/targets/rockchip/armv8"
            target.mkdir(parents=True)
            (target / "openwrt-friendlyarm_nanopi-r4s-squashfs-sysupgrade.img.gz").touch()
            release = build.LOCK["fullcone"]["kernel_release"]
            kernel_version = build.LOCK["openwrt"]["kernel_version"]
            manifest = "\n".join(f"{name} - 1-r1" for name in build.REQUIRED
                                 if name not in build.KERNEL_MODULES)
            manifest += "".join(f"\n{name} - {kernel_version}-r{release}" for name in build.KERNEL_MODULES)
            manifest += f"\nkernel - {kernel_version}~test-r{release}\ndnsmasq-full - 2.93-r5"
            manifest += "\nuhttpd - 2026.11.05~93b05e0b-r1\n"
            manifest += "libopenssl3 - 3.5.10-r1\nsqm-scripts - 1.7.2-r2\n"
            (target / "openwrt-friendlyarm_nanopi-r4s.manifest").write_text(manifest)
            (tree / "package/network/services/dnsmasq/patches").mkdir(parents=True)
            (tree / "package/network/services/dnsmasq/Makefile").write_text(
                "PKG_UPSTREAM_VERSION:=2.93\nPKG_RELEASE:=5\n")
            (tree / "package/network/services/uhttpd").mkdir(parents=True)
            (tree / "package/network/services/uhttpd/Makefile").write_text(
                f"PKG_RELEASE:=1\nPKG_SOURCE_DATE:={build.UHTTPD_SOURCE_DATE}\n"
                f"PKG_SOURCE_VERSION:={build.UHTTPD_SOURCE_VERSION}\n")
            kernel_dir = tree / ("build_dir/target-aarch64_cortex-a53_musl"
                                 f"/linux-rockchip_armv8/linux-{kernel_version}")
            kernel_dir.mkdir(parents=True)
            (kernel_dir / ".config").write_text("\n".join(build.KERNEL_DRIVER_CONFIG))
            (kernel_dir / ".vermagic").write_text("test\n")
            shipped = target / "packages"
            shipped.mkdir()
            for name in build.KERNEL_MODULES:
                (shipped / f"{name}-{kernel_version}-r{release}.apk").touch()
            (shipped / f"kmod-ifb-6.12.111-r{release}.apk").touch()
            (shipped / f"kmod-ifb-{kernel_version}-r{release}.apk").unlink()
            with patch.object(build, "verify_image"), patch.object(build, "run"):
                with self.assertRaisesRegex(SystemExit, "ships as 6.12.111"):
                    build.collect(tree, Path(temp) / "output")

    def test_required_configuration_passes(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            build.check_config(tree)

    def test_rk3399_o3_selects_target_optimization_and_sdk(self):
        baseline = build.configured_seed("baseline")
        tuned = build.configured_seed("rk3399-o3")
        self.assertEqual(baseline, (build.HERE / "config.seed").read_text())
        self.assertEqual(tuned.removesuffix("CONFIG_SDK=y\n").replace(
            build.target_option("rk3399-o3"), build.target_option("baseline")), baseline)
        self.assertTrue(tuned.endswith("CONFIG_SDK=y\n"))
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            config = tree / ".config"
            config.write_text(config.read_text().replace(build.target_option("baseline"),
                                                          build.target_option("rk3399-o3")))
            with self.assertRaisesRegex(SystemExit, "SDK for the rk3399-o3 build"):
                build.check_config(tree, "rk3399-o3")
            config.write_text(config.read_text() + "CONFIG_SDK=y\n")
            build.check_config(tree, "rk3399-o3")
            with self.assertRaisesRegex(SystemExit, "target C/C\\+\\+ flags for baseline"):
                build.check_config(tree)
        with self.assertRaisesRegex(SystemExit, "Unknown R4S build profile"):
            build.configured_seed("native")

    def test_o3_sdk_archive_must_exist_and_not_publish_private_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            with self.assertRaisesRegex(SystemExit, "non-empty matching"):
                build.check_sdk(target)
            archive = target / "openwrt-sdk-rockchip-armv8_gcc-test.Linux-x86_64.tar.zst"
            archive.write_text("archive fixture")
            members = "sdk/Config-build.in\nsdk/include/kernel.mk\nsdk/key-build.pub\n"
            with patch.object(build, "run", return_value=members):
                build.check_sdk(target)
            with patch.object(build, "run", return_value=members + "sdk/sub/private-key.pem\n"):
                with self.assertRaisesRegex(SystemExit, "signing material"):
                    build.check_sdk(target)

    def test_additional_patches_are_valid_diffs(self):
        for path in (build.HERE / "patches").glob("*.patch"):
            build.run("git", "apply", "--numstat", str(path), capture=True)

    def test_integration_does_not_rewrite_passwall_routing(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.integration_fixture(tree)
            pw_path = tree / "package/r4s-extras/passwall/luci-app-passwall/root/usr/share/passwall/nftables.sh"
            original = pw_path.read_bytes()
            build.prepare_integrations(tree)
            self.assertEqual(pw_path.read_bytes(), original)
            self.assertFalse((tree / "package/r4s-accel").exists())
            self.assertFalse((tree / "package/network/config/firewall4/patches/998-r4s-lifecycle.patch").exists())
            self.assertFalse((tree / "feeds/packages/net/sqm-scripts/patches/950-r4s-lifecycle.patch").exists())
            self.assertIn("ext_allow_private_ipv4 0", (tree / "feeds/packages/net/miniupnpd/files/miniupnpd.init").read_text())

    def test_native_forwarding_contract_rejects_retired_hooks(self):
        stock = ["stock fw4", "flowtable ft {}\nflow offload @ft;", "stock PassWall", "stock SQM"]
        build.check_native_forwarding(*stock)
        for index in (0, 2, 3):
            source = stock.copy()
            source[index] += "\n# r4s-accel lifecycle v1"
            with self.subTest(index=index), self.assertRaisesRegex(SystemExit, "Retired"):
                build.check_native_forwarding(*source)
        with self.assertRaisesRegex(SystemExit, "Native firewall4"):
            build.check_native_forwarding("stock", "no flowtable", "stock", "stock")

    def test_retired_package_selection_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            with (tree / ".config").open("a") as config:
                config.write("CONFIG_PACKAGE_r4s-accel=y\n")
            with self.assertRaisesRegex(SystemExit, "forbidden"):
                build.check_config(tree)

    def test_stale_integration_files_are_rejected(self):
        for relative in ("package/r4s-accel",
                         "package/network/config/firewall4/patches/998-r4s-lifecycle.patch",
                         "feeds/packages/net/sqm-scripts/patches/950-r4s-lifecycle.patch"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as temp:
                tree = Path(temp)
                self.make_config(tree)
                stale = tree / relative
                stale.parent.mkdir(parents=True, exist_ok=True)
                stale.touch()
                with self.assertRaisesRegex(SystemExit, "Retired"):
                    build.check_config(tree)

    def test_missing_theme_still_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            config = tree / ".config"
            config.write_text(config.read_text().replace("CONFIG_PACKAGE_luci-theme-argon=y\n", ""))
            with self.assertRaisesRegex(SystemExit, "luci-theme-argon"):
                build.check_config(tree)

    def test_overlay_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            (tree / "files").mkdir()
            with self.assertRaisesRegex(SystemExit, "personal configuration"):
                build.check_config(tree)

    def test_net_tune_source_tampering_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.make_config(tree)
            (tree / "package/r4s-net-tune/files/etc/config/r4s_net_tune").write_text("changed\n")
            with self.assertRaisesRegex(SystemExit, "network tuning source"):
                build.check_config(tree)

    def test_image_rejects_net_tune_payload_change(self):
        with tempfile.TemporaryDirectory() as temp:
            image, reader = self.image_fixture(Path(temp))

            def changed(*args, **kwargs):
                if args[-1] == "usr/libexec/r4s-net-tune":
                    return "changed\n"
                return reader(*args, **kwargs)

            with patch.object(build, "run", side_effect=changed), self.assertRaisesRegex(SystemExit, "changed in firmware"):
                build.verify_image(image)

    def test_image_rejects_disabled_or_invalid_net_tune_boot(self):
        for change, message in (("missing", "not enabled"), ("wrong_target", "link is invalid"),
                                ("not_executable", "not executable")):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temp:
                image, reader = self.image_fixture(Path(temp))

                def altered(*args, **kwargs):
                    result = reader(*args, **kwargs)
                    if args[1] != "-lln":
                        return result
                    if change == "missing":
                        return "\n".join(line for line in result.splitlines() if "S19r4s-net-tune" not in line)
                    if change == "wrong_target":
                        return result.replace("-> ../init.d/r4s-net-tune", "-> ../init.d/other")
                    return result.replace("-rwxr-xr-x squashfs-root/usr/libexec/r4s-net-tune",
                                          "-rw-r--r-- squashfs-root/usr/libexec/r4s-net-tune")

                with patch.object(build, "run", side_effect=altered), self.assertRaisesRegex(SystemExit, message):
                    build.verify_image(image)


    def boot_tree(self, root, kernel_mib=4, rootfs_mib=8):
        tree = root / "tree"
        (tree / "staging_dir/target-test/image").mkdir(parents=True)
        (tree / "staging_dir/host/bin").mkdir(parents=True)
        (tree / ".config").write_text(
            f"CONFIG_TARGET_KERNEL_PARTSIZE={kernel_mib}\n"
            f"CONFIG_TARGET_ROOTFS_PARTSIZE={rootfs_mib}\n")
        payload = b"u-boot-rockchip idbloader and itb fixture" * 100
        (tree / "staging_dir/target-test/image" / build.UBOOT_STAGING_NAME).write_bytes(payload)
        return tree, payload

    def boot_image(self, root, payload, kernel_mib=4, rootfs_mib=8,
                   kernel_start=build.PARTITION_ALIGN, stale=b"", fit=True, label=b"kernel"):
        kernel_count = kernel_mib * 2048
        rootfs_start = 131072
        content = bytearray(rootfs_start * 512 + 96)
        content[510:512] = b"\x55\xaa"
        for index, (start, count) in enumerate(
                ((kernel_start, kernel_count), (rootfs_start, rootfs_mib * 2048))):
            base = 446 + index * 16
            content[base + 4] = 0x83
            struct.pack_into("<II", content, base + 8, start, count)
        loader = build.BOOTLOADER_SECTOR * 512
        content[loader:loader + len(payload)] = payload
        content[loader + len(payload):loader + len(payload) + len(stale)] = stale
        boot = kernel_start * 512
        superblock = bytearray(1024)
        struct.pack_into("<H", superblock, 0x38, 0xEF53)
        struct.pack_into("<I", superblock, 0x18, 0)
        struct.pack_into("<I", superblock, 4, kernel_count * 512 // 1024)
        struct.pack_into("<I", superblock, 12, 100)
        superblock[0x78:0x78 + len(label)] = label
        content[boot + 1024:boot + 2048] = superblock
        if fit:
            content[boot + 2048:boot + 2052] = b"\xd0\x0d\xfe\xed"
        content[boot + 4096:boot + 4100] = b"\x27\x05\x19\x56"
        squashfs = bytearray(96)
        squashfs[:4] = b"hsqs"
        struct.pack_into("<Q", squashfs, 40, 96)
        content[rootfs_start * 512:rootfs_start * 512 + 96] = squashfs
        image = root / "test.img.gz"
        image.write_bytes(gzip.compress(bytes(content)))
        return image

    def fwtool_stub(self, tree, devices=("friendlyarm,nanopi-r4s",)):
        metadata = json.dumps({"metadata_version": "1.1", "supported_devices": list(devices)})
        tool = tree / "staging_dir/host/bin/fwtool"
        tool.write_text("#!/bin/sh\ncat > \"$3\" <<'JSON'\n" + metadata + "\nJSON\n")
        tool.chmod(0o755)

    def test_boot_area_accepts_embedded_bootloader_and_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tree, payload = self.boot_tree(root)
            build.verify_boot_area(self.boot_image(root, payload), tree)

    def test_boot_area_rejects_stale_bootloader_leftovers(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tree, payload = self.boot_tree(root)
            image = self.boot_image(root, payload, stale=b"stale U-Boot from an earlier build")
            with self.assertRaisesRegex(SystemExit, "Stale bytes"):
                build.verify_boot_area(image, tree)

    def test_boot_area_rejects_bootloader_overlapping_boot_partition(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tree, payload = self.boot_tree(root)
            image = self.boot_image(root, payload, kernel_start=build.BOOTLOADER_SECTOR + 1)
            with self.assertRaisesRegex(SystemExit, "overlaps the boot partition"):
                build.verify_boot_area(image, tree)

    def test_boot_area_rejects_empty_kernel_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tree, payload = self.boot_tree(root)
            image = self.boot_image(root, payload, fit=False)
            with self.assertRaisesRegex(SystemExit, "kernel or boot script not installed"):
                build.verify_boot_area(image, tree)

    def test_boot_area_rejects_wrong_label(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tree, payload = self.boot_tree(root)
            image = self.boot_image(root, payload, label=b"other")
            with self.assertRaisesRegex(SystemExit, "Boot filesystem label"):
                build.verify_boot_area(image, tree)

    def test_device_metadata_requires_this_board(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tree, payload = self.boot_tree(root)
            image = self.boot_image(root, payload)
            self.fwtool_stub(tree)
            build.verify_device_metadata(image, tree)
            self.fwtool_stub(tree, ("friendlyarm,nanopi-r4s-enterprise",))
            with self.assertRaisesRegex(SystemExit, "expected friendlyarm,nanopi-r4s"):
                build.verify_device_metadata(image, tree)

    def test_backports_must_land_in_the_prepared_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp)
            self.backport_fixture(tree)
            patches = tree / "package/network/services/dnsmasq/patches"
            build.check_package_backports(tree)
            security_patch = patches / "026-fix.patch"
            security_patch.unlink()
            with self.assertRaisesRegex(SystemExit, "security series missing or ambiguous: 026"):
                build.check_package_backports(tree)
            security_patch.touch()
            first = patches / f"005-{build.DNSMASQ_PATCHES[0]}"
            first.unlink()
            with self.assertRaisesRegex(SystemExit, "host-load backport patch missing"):
                build.check_package_backports(tree)
            first.write_text(
                "--- a/src/cache.c\n+++ b/src/cache.c\n-store_name\n+store_name_fixed\n")
            (tree / "package/network/services/uhttpd/Makefile").write_text("PKG_RELEASE:=1\n")
            with self.assertRaisesRegex(SystemExit, "uhttpd request-slot update missing"):
                build.check_package_backports(tree)


if __name__ == "__main__":
    unittest.main()
