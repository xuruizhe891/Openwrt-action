#!/usr/bin/env python3
# 恢复工作树文件 mtime 为最后一次提交时间.
#
# 用途: GitHub Actions 每次检出都会将工作树文件 mtime 更新为检出时刻.
# OpenWrt 的包 stamp 名包含包目录全部文件路径与 mtime 的 md5
# (include/package.mk 的 STAMP_PREPARED 与 include/depends.mk 的 find_md5),
# 且 Build/Autoclean 用 scripts/timestamp.pl 按 mtime 判定重建. 检出更新
# mtime 会使缓存恢复后的 stamp 名不再匹配, 全部包均判定为过期而重编.
# 本脚本按 git 历史将每个文件 mtime 设为该文件最后一次被修改的提交时间,
# 使同一提交的多次构建得到相同 stamp 名, 缓存恢复后仅重编真正变更的包.
#
# 实现: git log 从新到旧遍历, 每个文件第一次出现即为最后修改提交.
# 只处理 HEAD 树中存在的普通文件; 符号链接与工作树中不存在的文件跳过.
#
# 限制: merge 提交默认不列出文件(与 git-restore-mtime 相同). 由分支提交引入的
# 文件会在其来源提交中出现; 仅在 merge 提交中完成的内容改动(例如冲突解决)不会
# 列出, 对应文件取到更早的提交时间.

import argparse
import os
import subprocess
import sys
import time


def collect_last_commit_times(root):
    cmd = [
        "git", "-C", root, "log",
        "--format=COMMIT_EPOCH:%ct", "--name-only", "--diff-filter=ACMRT", "HEAD",
    ]
    seen = {}
    current = None
    commits = 0
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.rstrip("\n")
        if not line:
            continue
        # 提交时间行带固定前缀, 与文件名区分; 文件名为十位数字时不会被误认为时间.
        if line.startswith("COMMIT_EPOCH:"):
            current = int(line[len("COMMIT_EPOCH:"):])
            commits += 1
            continue
        if current is None:
            continue
        # git log 在仓库根执行, 路径直接相对于根; 防御含上跳段的异常路径.
        if line.startswith("/") or ".." in line.split("/"):
            continue
        if line not in seen:
            seen[line] = current
    stderr = proc.stderr.read() if proc.stderr is not None else ""
    code = proc.wait()
    if code != 0:
        sys.stderr.write("git log 失败, 退出码 %d\n%s\n" % (code, stderr.strip()))
        sys.exit(1)
    return seen, commits


def apply_times(root, seen, dry_run):
    applied = 0
    skipped = 0
    for rel, commit_time in seen.items():
        path = os.path.join(root, rel)
        if os.path.islink(path) or not os.path.isfile(path):
            skipped += 1
            continue
        if dry_run:
            applied += 1
            continue
        try:
            os.utime(path, (commit_time, commit_time))
            applied += 1
        except OSError:
            skipped += 1
    return applied, skipped


def main():
    parser = argparse.ArgumentParser(
        description="按 git 提交时间恢复工作树文件 mtime",
    )
    parser.add_argument("--root", default=".", help="git 仓库根目录, 默认当前目录")
    parser.add_argument("--dry-run", action="store_true", help="只统计, 不修改 mtime")
    args = parser.parse_args()

    root = os.path.abspath(args.root)
    check = subprocess.run(
        ["git", "-C", root, "rev-parse", "--show-toplevel"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    top = check.stdout.strip()
    if check.returncode != 0 or not top:
        sys.stderr.write("不是 git 工作树: %s\n%s\n" % (root, check.stderr.strip()))
        sys.exit(1)
    if os.path.realpath(top) != os.path.realpath(root):
        sys.stderr.write(
            "指定目录不是工作树顶层: 给定 %s, 实际顶层 %s\n" % (root, top)
        )
        sys.exit(1)

    started = time.time()
    seen, commits = collect_last_commit_times(root)
    applied, skipped = apply_times(root, seen, args.dry_run)
    elapsed = time.time() - started
    print(
        "mtime 恢复%s: 提交 %d 个, 记录文件 %d 个, 设置 %d 个, 跳过 %d 个, 耗时 %.1f 秒"
        % (
            "预演" if args.dry_run else "",
            commits,
            len(seen),
            applied,
            skipped,
            elapsed,
        )
    )


if __name__ == "__main__":
    main()