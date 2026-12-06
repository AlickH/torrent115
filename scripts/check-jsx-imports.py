#!/usr/bin/env python3
"""构建前静态检查：找出 JSX 里用到但从未导入的标识符。

Vite 会把未定义的标识符当成运行时全局变量，构建能过，
浏览器里却抛 ReferenceError 并卸载整棵 React 树（表现为整页空屏）。
这里按文件收集 import 名与 JSX 标签名，报告"用了但没导入"的大写组件。
"""
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "web" / "src"

# 这些是 JS 内置或运行时全局，不需要 import
GLOBALS = {
    "React", "Fragment", "Array", "Object", "String", "Number", "Boolean", "Math",
    "JSON", "Date", "Promise", "Set", "Map", "Error", "Infinity", "NaN", "window",
    "document", "navigator", "console", "fetch", "setTimeout", "setInterval",
    "clearTimeout", "clearInterval", "parseInt", "parseFloat", "isNaN", "encodeURIComponent",
    "decodeURIComponent", "localStorage", "sessionStorage", "ResizeObserver", "URL",
    "URLSearchParams", "FormData", "Blob", "File", "FileReader", "Image", "Audio",
    "Intl", "undefined", "globalThis", "process", "import", "require",
}


def collect_imports(src):
    names = set()
    # import X from '...' / import { A, B as C } from '...' / import * as N from '...'
    for m in re.finditer(r"import\s+([\s\S]*?)\s+from\s+['\"][^'\"]+['\"]", src):
        clause = m.group(1)
        ns = re.search(r"\*\s+as\s+(\w+)", clause)
        if ns:
            names.add(ns.group(1))
        default = re.match(r"\s*(\w+)\s*(,|$)", clause)
        if default and default.group(1) not in ("type",):
            names.add(default.group(1))
        braces = re.search(r"\{([\s\S]*?)\}", clause)
        if braces:
            for part in braces.group(1).split(","):
                part = part.strip()
                if not part:
                    continue
                alias = re.search(r"\bas\s+(\w+)$", part)
                names.add(alias.group(1) if alias else part.split()[0])
    # import 'xxx'
    return names


def check_file(path):
    src = path.read_text(encoding="utf-8")
    imported = collect_imports(src)
    # 局部声明：const/let/var/function/class 定义的名字也算已定义
    local = set(re.findall(r"\b(?:const|let|var|function|class)\s+(\w+)", src))
    # 解构声明里的名字
    for m in re.finditer(r"\b(?:const|let|var)\s*\{([^}]*)\}\s*=", src):
        for part in m.group(1).split(","):
            part = part.strip()
            if part:
                local.add(re.split(r"[:=]", part)[0].strip())
    # 函数参数/箭头参数（粗粒度）
    local |= set(re.findall(r"\(\s*([A-Za-z_$][\w$]*)\s*[,)]", src))

    used = set()
    # JSX 开标签：<Name 或 <Name.
    for m in re.finditer(r"<([A-Z][\w$]*)[\s/>.]", src):
        used.add(m.group(1))
    # 成员访问 Antd.Xxx 这种整体来自 namespace import，跳过
    undefined = sorted(used - imported - local - GLOBALS)
    return undefined


def main():
    problems = []
    for path in sorted(SRC.rglob("*.jsx")) + sorted(SRC.rglob("*.js")):
        missing = check_file(path)
        if missing:
            rel = path.relative_to(SRC.parent.parent)
            problems.append((rel, missing))
    if problems:
        print("❌ 发现用了但未导入的组件（会导致运行时 ReferenceError / 空屏）：")
        for rel, missing in problems:
            print(f"   {rel}: {', '.join(missing)}")
        return 1
    print("✅ JSX 标识符检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
