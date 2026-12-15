#!/usr/bin/env python3
# 编译后汇总与版本元数据审计: 生成构建摘要与版本审计文本, 供会话直接读取.
#
# 构建摘要给出云端私有仓库当前分支的配置面与软件源状态, 本地会话用同样的
# 哈希对比, 即可判断本地配置或软件源是否落后于云端.
# 版本元数据审计把产物里的版本串与仓库实际计算出的期望值对照; 期望值取自
# scripts/getver.sh 与 rules.mk 的提交计数口径, 浅检出导致的计数缺失会表现为 FAIL,
# 并在 shallow 行标注不可靠.
#
# 本脚本不修改源码树与产物, 在 --workdir 写出 build-summary.txt 与 audit-version.txt.

import argparse
import datetime
import glob
import hashlib
import os
import re
import subprocess
import sys


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git(root, *args):
    proc = subprocess.run(
        ["git", "-C", root, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def first_glob(pattern):
    matches = sorted(glob.glob(pattern))
    return matches[0] if matches else ""


def getver_revision(root, commit):
    # 直接调用仓库中的 scripts/getver.sh, 复用其提交计数与上游基准计算规则.
    script = os.path.join(root, "scripts", "getver.sh")
    if not commit or not os.path.isfile(script):
        return ""
    env = dict(os.environ)
    env.pop("TOPDIR", None)
    env["LANG"] = "C"
    env["LC_ALL"] = "C"
    proc = subprocess.run(
        ["bash", script, commit],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        return ""
    value = proc.stdout.strip()
    if not value or value == "unknown":
        return ""
    return value


def read_release_revision(root):
    paths = glob.glob(
        os.path.join(root, "build_dir", "target-*", "root-*", "etc", "openwrt_release")
    )
    # root.orig-* 是版本注入前的副本, 优先读取 root-* 目录.
    paths = sorted(paths, key=lambda p: "root.orig-" in p)
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fp:
                for line in fp:
                    if line.startswith("DISTRIB_REVISION="):
                        return line.split("=", 1)[1].strip().strip("'\"")
        except OSError:
            continue
    return ""


def parse_manifest(path):
    values = {}
    if not path:
        return values
    with open(path, encoding="utf-8", errors="replace") as fp:
        for line in fp:
            parts = line.rstrip("\n").split(" - ")
            if len(parts) == 2:
                values[parts[0]] = parts[1]
    return values


def kernel_timestamp_epoch(build_log):
    pattern = re.compile(r'KBUILD_BUILD_TIMESTAMP="([^"]+)"')
    try:
        with open(build_log, encoding="utf-8", errors="replace") as fp:
            for line in fp:
                match = pattern.search(line)
                if not match:
                    continue
                try:
                    parsed = datetime.datetime.strptime(
                        match.group(1), "%a %b %d %H:%M:%S %Y"
                    )
                except ValueError:
                    continue
                return int(parsed.replace(tzinfo=datetime.timezone.utc).timestamp())
    except OSError:
        return None
    return None


def compile_real_seconds(build_log, package):
    # 同一次 make 的输出可能把 configure 的输出与 time: 行拼在同一行, 因此匹配行内位置而不限定行首.
    pattern = re.compile(r"time: %s/compile#[\d.]+#[\d.]+#([\d.]+)\s*$" % re.escape(package))
    try:
        with open(build_log, encoding="utf-8", errors="replace") as fp:
            for line in fp:
                match = pattern.search(line.rstrip("\n"))
                if match:
                    return float(match.group(1))
    except OSError:
        return None
    return None


def count_lines(path):
    try:
        with open(path, "rb") as fp:
            return sum(1 for _ in fp)
    except OSError:
        return 0


def write_section(lines, title):
    lines.append("")
    lines.append(title)


def main():
    parser = argparse.ArgumentParser(description="生成构建摘要与版本元数据审计")
    parser.add_argument("--root", default="openwrt", help="源码树根目录")
    parser.add_argument("--workdir", default="/workdir", help="日志与输出目录")
    parser.add_argument("--version", default="", help="构建版本号")
    parser.add_argument("--commit", default="", help="源码提交完整 hash")
    parser.add_argument("--ref", default="", help="检出的分支或提交")
    parser.add_argument("--head-epoch", default="", help="HEAD 提交时间(UTC 秒)")
    parser.add_argument("--cache-hit", default="false", help="缓存精确命中状态")
    args = parser.parse_args()

    root = os.path.abspath(args.root)
    workdir = os.path.abspath(args.workdir)
    build_log = os.path.join(workdir, "build.log")
    target_dir = first_glob(os.path.join(root, "bin", "targets", "*", "*"))
    manifest_matches = glob.glob(os.path.join(root, "bin", "targets", "*", "*", "*.manifest"))
    if args.version:
        manifest_matches = [
            p for p in manifest_matches if args.version in os.path.basename(p)
        ]
    manifest = max(manifest_matches, key=os.path.getmtime) if manifest_matches else ""
    manifest_values = parse_manifest(manifest)

    summary = ["# 构建摘要"]
    summary.append("version: %s" % (args.version or "未取到"))
    summary.append("commit: %s" % (args.commit or "未取到"))
    summary.append("ref: %s" % (args.ref or "未取到"))

    write_section(summary, "配置面(云端私有仓库当前分支):")
    config_files = [
        ("configs/tl-7dr7230-v2.config", os.path.join(root, "configs", "tl-7dr7230-v2.config")),
        ("configs/tl-7dr7230-v2-diag.config", os.path.join(root, "configs", "tl-7dr7230-v2-diag.config")),
        ("target/linux/mediatek/filogic_a73/config-6.6",
         os.path.join(root, "target", "linux", "mediatek", "filogic_a73", "config-6.6")),
        (".config", os.path.join(root, ".config")),
    ]
    for label, path in config_files:
        if os.path.isfile(path):
            summary.append(
                "  %s sha256=%s bytes=%d" % (label, sha256_file(path), os.path.getsize(path))
            )
        else:
            summary.append("  %s 未取到" % label)

    write_section(summary, "软件源:")
    feeds_conf = os.path.join(root, "feeds.conf.default")
    if os.path.isfile(feeds_conf):
        summary.append("  feeds.conf.default sha256=%s" % sha256_file(feeds_conf))
    for feed in ("packages", "luci", "routing", "telephony"):
        head = git(os.path.join(root, "feeds", feed), "rev-parse", "HEAD")
        summary.append("  %s %s" % (feed, head or "未取到"))

    write_section(summary, "产物:")
    for pattern in ("*.itb", "*.fip", "*.manifest"):
        for path in sorted(glob.glob(os.path.join(target_dir, pattern))):
            if args.version and args.version not in os.path.basename(path):
                continue
            summary.append(
                "  %s sha256=%s bytes=%d"
                % (os.path.basename(path), sha256_file(path), os.path.getsize(path))
            )
    if manifest:
        summary.append("  manifest lines=%d" % count_lines(manifest))

    write_section(summary, "关键 ko:")
    ko_patterns = [
        ("mt_wifi.ko", os.path.join(root, "build_dir", "target-*", "linux-*", "mt_wifi7", "mt_wifi_ap", "mt_wifi.ko")),
        ("mt_wifi_osal.ko", os.path.join(root, "build_dir", "target-*", "linux-*", "mt_wifi7", "wifi_osal", "mt_wifi_osal.ko")),
        ("connac_if.ko", os.path.join(root, "build_dir", "target-*", "linux-*", "mt_wifi7", "wlan_hwifi", "connac_if.ko")),
        ("mtk_hwifi.ko", os.path.join(root, "build_dir", "target-*", "linux-*", "mt_wifi7", "wlan_hwifi", "mtk_hwifi.ko")),
        ("mtk_warp.ko", os.path.join(root, "build_dir", "target-*", "linux-*", "mt_wifi7", "warp_driver", "warp", "mtk_warp.ko")),
    ]
    for name, pattern in ko_patterns:
        path = first_glob(pattern)
        if path:
            summary.append("  %s sha256=%s bytes=%d" % (name, sha256_file(path), os.path.getsize(path)))
        else:
            summary.append("  %s 未取到" % name)

    write_section(summary, "运行特征:")
    total_compile = compile_real_seconds(build_log, "package/mtk/drivers/mt_wifi7")
    summary.append(
        "  mt_wifi7 compile real=%s 秒" % ("未取到" if total_compile is None else "%.2f" % total_compile)
    )
    try:
        with open(build_log, encoding="utf-8", errors="replace") as fp:
            jobserver = sum(1 for line in fp if "jobserver unavailable" in line)
        summary.append("  jobserver unavailable=%d" % jobserver)
    except OSError:
        summary.append("  jobserver unavailable=未取到")
    summary.append("  cache 精确命中=%s" % args.cache_hit)
    summary.append("  HEAD 提交时间(UTC 秒)=%s" % (args.head_epoch or "未取到"))

    audit = ["# 版本元数据审计"]
    expected_revision = getver_revision(root, args.commit)
    rev_suffix = expected_revision.rsplit("-", 1)[-1] if "-" in expected_revision else ""
    base_count = git(root, "rev-list", "--count", args.commit, "--", "package/base-files") if args.commit else ""
    auto_count = git(root, "rev-list", "--count", args.commit, "--", "package/emortal/autocore") if args.commit else ""
    shallow = git(root, "rev-parse", "--is-shallow-repository")
    expected_base_files = (
        "%s~%s" % (base_count, rev_suffix) if base_count and rev_suffix else ""
    )
    audit.append("期望值:")
    audit.append("  getver revision=%s" % (expected_revision or "未取到"))
    audit.append("  manifest base-files=%s" % (expected_base_files or "未取到"))
    audit.append("  manifest autocore-arm=%s" % (auto_count or "未取到"))
    audit.append("  head_epoch=%s" % (args.head_epoch or "未取到"))
    audit.append("  shallow=%s" % (shallow or "未取到"))

    version_txt = os.path.join(workdir, "version.txt")
    version_commit = ""
    if os.path.isfile(version_txt):
        with open(version_txt, encoding="utf-8", errors="replace") as fp:
            for line in fp:
                if line.startswith("commit:"):
                    version_commit = line.split(":", 1)[1].strip()
    revision = read_release_revision(root)
    kbuild_epoch = kernel_timestamp_epoch(build_log)

    audit.append("产物值:")
    audit.append("  version.txt commit=%s" % (version_commit or "未取到"))
    audit.append("  DISTRIB_REVISION=%s" % (revision or "未取到"))
    audit.append("  manifest base-files=%s" % (manifest_values.get("base-files") or "未取到"))
    audit.append("  manifest autocore-arm=%s" % (manifest_values.get("autocore-arm") or "未取到"))
    audit.append(
        "  KBUILD_BUILD_TIMESTAMP=%s" % ("未取到" if kbuild_epoch is None else str(kbuild_epoch))
    )

    checks = [
        (
            "version.txt commit 与传入提交一致",
            bool(args.commit) and version_commit == args.commit,
        ),
        (
            "DISTRIB_REVISION 与 getver.sh 输出一致",
            bool(expected_revision) and revision == expected_revision,
        ),
        (
            "manifest base-files 与路径计数和版本串后缀一致",
            bool(expected_base_files) and manifest_values.get("base-files") == expected_base_files,
        ),
        (
            "manifest autocore-arm 与路径计数一致",
            bool(auto_count) and manifest_values.get("autocore-arm") == auto_count,
        ),
        (
            "KBUILD_BUILD_TIMESTAMP 与传入 HEAD 提交时间一致",
            bool(args.head_epoch)
            and kbuild_epoch is not None
            and str(kbuild_epoch) == args.head_epoch,
        ),
    ]

    audit.append("对比:")
    failures = 0
    for label, passed in checks:
        audit.append("  %s %s" % ("PASS" if passed else "FAIL", label))
        if not passed:
            failures += 1

    if shallow == "true":
        audit.append("说明: 当前检出为浅克隆, 提交计数与路径计数可能不完整; 若产物与期望值同时缺失相同数量, 审计可能误判为 PASS.")
    audit.append("结论: %s" % ("PASS" if failures == 0 else "FAIL"))
    summary.append("")
    summary.append("审计结论: %s%s" % (
        "PASS" if failures == 0 else "FAIL",
        " (shallow=true: 期望值可能不完整, 结论仅供参考)" if shallow == "true" else "",
    ))

    with open(os.path.join(workdir, "build-summary.txt"), "w", encoding="utf-8") as fp:
        fp.write("\n".join(summary) + "\n")
    with open(os.path.join(workdir, "audit-version.txt"), "w", encoding="utf-8") as fp:
        fp.write("\n".join(audit) + "\n")

    print("\n".join(summary))
    print()
    print("\n".join(audit))
    sys.exit(0)


if __name__ == "__main__":
    main()