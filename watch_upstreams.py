#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查 ruleset 各文件引用的上游源是否发生变化。

只读不写规则文件：
  - 读 ruleset/<组>/<服务>.yaml 头部 `# Sources:` 声明的上游 URL
  - 逐个下载，规范化（去掉空行与注释行）后算指纹
  - 与 tools/upstream-state.json 里的上一轮指纹比对
  - 有变化则生成 tools/upstream-report.md，供 workflow 开 issue

首次运行只建立基线，不报告变化（避免一次性几十条误报）。
"""

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
# 脚本可能放在 tools/ 下，也可能被直接放在仓库根目录，两种都能定位
ROOT = HERE if os.path.isdir(os.path.join(HERE, "ruleset")) else os.path.dirname(HERE)
RULESET = os.path.join(ROOT, "ruleset")
# 状态与报告跟随脚本所在目录，避免两处分散
STATE_PATH = os.path.join(HERE, "upstream-state.json")
REPORT_PATH = os.path.join(HERE, "upstream-report.md")

# 文档页、issue、固定 commit、README 说明页：不是持续维护的规则文件，不监控
SKIP_PAT = re.compile(
    r"(reddit\.com|docs\.|discussions\.apple|support\.zoom|threema\.ch|"
    r"learn\.microsoft|netify\.ai|webnots\.com|privacyaffairs\.com|ipinfo\.io|"
    r"clashios\.app|/issues/|/blame/|src/commit/[0-9a-f]{20,}|gist\.github|"
    r"README\.md)"
)

UA = "edge-zone-catalog-upstream-watch/1.0 (+https://github.com/Tina-bit638/edge-zone-catalog)"


def to_raw(url):
    """把 github.com/.../blob/... 网页地址转成 raw 下载地址。"""
    m = re.match(r"https://github\.com/([^/]+)/([^/]+)/blob/(.+)", url)
    if m:
        return "https://raw.githubusercontent.com/%s/%s/%s" % m.groups()
    return url


def collect_sources():
    """扫描所有细分规则集，返回 {上游URL: [引用了它的文件]}。"""
    found = {}
    if not os.path.isdir(RULESET):
        return found
    for group in sorted(os.listdir(RULESET)):
        gdir = os.path.join(RULESET, group)
        if not os.path.isdir(gdir):
            continue
        for fn in sorted(os.listdir(gdir)):
            if not fn.endswith(".yaml"):
                continue
            path = os.path.join(gdir, fn)
            rel = "%s/%s" % (group, fn)
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    s = line.strip()
                    if s.startswith("#") and "http" in s:
                        m = re.search(r"(https?://\S+)", s)
                        if not m:
                            continue
                        url = m.group(1).rstrip(".,;)")
                        if SKIP_PAT.search(url):
                            continue
                        found.setdefault(to_raw(url), set()).add(rel)
                    elif s.startswith("payload:"):
                        break  # 头部结束
    return {k: sorted(v) for k, v in found.items()}


def fingerprint(text):
    """只对规则内容取指纹：忽略空行、注释行与 YAML 结构行。"""
    keep = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s in ("payload:",) or s.startswith("payload:"):
            continue
        if s.startswith("- "):
            s = s[2:].strip()
        elif s.startswith("-"):
            s = s[1:].strip()
        if s:
            keep.append(s)
    return hashlib.sha256("\n".join(keep).encode("utf-8")).hexdigest()[:16]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", "replace")


def main():
    sources = collect_sources()
    if not sources:
        print("未在 ruleset 中找到任何上游源声明")
        return 0

    state = {}
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = {}

    first_run = not state
    changed, failed, new_src = [], [], []

    for url in sorted(sources):
        try:
            fp = fingerprint(fetch(url))
        except urllib.error.HTTPError as e:
            failed.append((url, "HTTP %s" % e.code))
            continue
        except Exception as e:
            failed.append((url, type(e).__name__))
            continue

        old = state.get(url)
        if old is None:
            new_src.append(url)
        elif old != fp:
            changed.append((url, sources[url]))
        state[url] = fp

    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")

    print("监控源 %d 个 | 有更新 %d | 首次发现 %d | 检查失败 %d"
          % (len(sources), len(changed), len(new_src), len(failed)))

    if failed:
        print("\n检查失败：")
        for url, why in failed:
            print("  %-12s %s" % (why, url))

    if changed:
        lines = [
            "## 上游规则源更新提醒",
            "",
            "本次检查发现 **%d 个上游源** 内容有变动，涉及以下规则集：" % len(changed),
            "",
            "| 上游源 | 影响的本地规则集 |",
            "|---|---|",
        ]
        for url, files in changed:
            short = url.replace("https://raw.githubusercontent.com/", "")
            short = short.replace("https://", "")
            lines.append("| `%s` | %s |" % (short, ", ".join("`%s`" % x for x in files)))
        lines += [
            "",
            "### 下一步",
            "",
            "这些只是**提醒，仓库里的规则文件没有被自动修改**。",
            "需要同步时，把这份清单交给助手，按流程处理：",
            "",
            "1. 拉取上游最新内容并与本地逐个比对",
            "2. 判断新增条目该归哪个分组（有些域名属跨组，自动合并会污染）",
            "3. 重建受影响的聚合文件，跑四项校验",
            "4. 生成上传包",
            "",
            "> 本 issue 由 `tools/watch_upstreams.py` 自动生成，同一时间只会保留一个。",
        ]
        with open(REPORT_PATH, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        print("\n报告已写入 %s" % REPORT_PATH)
    else:
        if os.path.exists(REPORT_PATH):
            os.remove(REPORT_PATH)

    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        # 报告路径相对仓库根，供 workflow 直接传给 gh issue --body-file
        rel_report = os.path.relpath(REPORT_PATH, ROOT).replace(os.sep, "/") if changed else ""
        with open(out, "a", encoding="utf-8") as f:
            f.write("changed=%s\n" % ("true" if changed else "false"))
            f.write("count=%d\n" % len(changed))
            f.write("report=%s\n" % rel_report)

    # Actions 页面直接可见的运行摘要
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## 上游源检查结果\n\n")
            f.write("| 项目 | 数量 |\n|---|---:|\n")
            f.write("| 监控源 | %d |\n" % len(sources))
            f.write("| 内容有变动 | %d |\n" % len(changed))
            f.write("| 检查失败 | %d |\n" % len(failed))
            if failed:
                f.write("\n### 检查失败\n\n")
                f.write("可能是境外访问受限，不代表这些源失效。\n\n")
                for url, why in failed:
                    f.write("- `%s` — %s\n" % (url, why))
            if changed:
                f.write("\n### 有变动的源\n\n")
                for url, files in changed:
                    f.write("- `%s` → %s\n" % (url, "、".join(files)))
            f.write("\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
