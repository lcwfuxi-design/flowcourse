"""本地题库：把超星评分回执里的「正确答案」存下来，下次遇到同一题直接命中。

数据来源是 /work/record-detail 页面，也就是平台自己给出的标准答案，
所以命中时准确率是 100%，不依赖模型猜。
"""

import json
import os
import re
import threading

_LOCK = threading.Lock()
_DEFAULT = None

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PATH = os.path.join(BASE_DIR, "answers.json")


def normalize(title: str) -> str:
    """归一化题面，抹掉空白、标点和全半角差异，只留实义字符。"""
    s = str(title or "")
    s = re.sub(r"[\s\u3000]+", "", s)
    s = re.sub(r"[^\w\u4e00-\u9fa5]", "", s)
    return s.lower()


class Bank:
    def __init__(self, path: str = DEFAULT_PATH):
        self.path = path
        self.data = {}
        self.load()

    def load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    self.data = raw
            except Exception:
                self.data = {}

    def get(self, title: str):
        key = normalize(title)
        return self.data.get(key) if key else None

    def put(self, title: str, answer: str) -> bool:
        """写入一条标准答案；已存在且相同则跳过。返回是否新增/更新。"""
        key = normalize(title)
        ans = str(answer or "").strip()
        if not key or not ans:
            return False
        if self.data.get(key) == ans:
            return False
        self.data[key] = ans
        self.flush()
        return True

    def flush(self):
        with _LOCK:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)

    def size(self) -> int:
        return len(self.data)


def get_default_bank() -> Bank:
    """进程内单例，避免反复读盘。"""
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = Bank()
    return _DEFAULT
