"""
Python 源码 emoji 回归测试
==========================
防止 Windows GBK 控制台因 emoji 输出抛 UnicodeEncodeError。
验收标准：项目所有 .py 文件不得包含彩色表情符号/图标符号。
"""

import os
import re
import unittest
from pathlib import Path


class TestNoEmojiInRuntimeSource(unittest.TestCase):
    """扫描 .py / .sh / .bat / .ps1 文件，确保没有会被 Windows GBK 控制台解码失败的 emoji/图标符号。"""

    # 匹配常见 emoji、交通灯、勾选/叉号、星标、警告等彩色/特殊符号
    EMOJI_PATTERN = re.compile(
        r"[\U0001F600-\U0001F64F"
        r"\U0001F300-\U0001F5FF"
        r"\U0001F680-\U0001F6FF"
        r"\U0001F700-\U0001F77F"
        r"\U0001F780-\U0001F7FF"
        r"\U0001F800-\U0001F8FF"
        r"\U0001F900-\U0001F9FF"
        r"\U0001FA00-\U0001FA6F"
        r"\U0001FA70-\U0001FAFF"
        r"\U00002600-\U000026FF"
        r"\U00002700-\U000027BF"
        r"\U00002B50-\U00002B59"
        r"\U0001F1E0-\U0001F1FF]"
    )

    EXCLUDE_DIRS = {
        ".git",
        ".kilo",
        "node_modules",
        "__pycache__",
        ".playwright-mcp",
        ".vercel-tmp",
        "cache",
        "exports",
    }

    RUNTIME_EXTENSIONS = {".py", ".sh", ".bat", ".ps1"}

    def test_no_emoji_in_runtime_source_files(self):
        """所有运行时源码文件均不应包含 emoji/图标符号。"""
        project_root = Path(__file__).resolve().parent.parent
        offenders = []

        for root, dirs, files in os.walk(project_root):
            dirs[:] = [d for d in dirs if d not in self.EXCLUDE_DIRS]
            for f in files:
                if Path(f).suffix.lower() not in self.RUNTIME_EXTENSIONS:
                    continue
                path = Path(root) / f
                try:
                    text = path.read_text(encoding="utf-8")
                except Exception as e:
                    offenders.append((str(path.relative_to(project_root)), 0, f"读取失败: {e}"))
                    continue

                for i, line in enumerate(text.splitlines(), 1):
                    if self.EMOJI_PATTERN.search(line):
                        offenders.append((str(path.relative_to(project_root)), i, line.strip()))

        if offenders:
            msg = "以下运行时源码文件仍包含 emoji/图标符号，请替换为 ASCII：\n"
            for path, line_no, line in offenders[:20]:
                msg += f"  {path}:{line_no}: {repr(line)}\n"
            if len(offenders) > 20:
                msg += f"  ... 还有 {len(offenders) - 20} 处\n"
            self.fail(msg)


if __name__ == "__main__":
    unittest.main()
