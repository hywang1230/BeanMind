"""保留 Beancount 在解析 @@ 时会折算成单价的原始总价。"""

import re
from decimal import Decimal
from pathlib import Path

from beancount.core.amount import Amount


class TotalPrice(Amount):
    """仅供投影和打印使用，不传入 Beancount 的 booking 或权重计算。"""

    __slots__ = ()


_TOTAL = re.compile(r"@@\s*([0-9,]+(?:\.[0-9]*)?|\.[0-9]+)\s+(\S+)\s*$")


class SourcePrices:
    """一次读取或投影周期内按文件、分录行号定位总价，不修改共享 loader 快照。"""

    def __init__(self):
        self._files = {}

    def index(self, filename, content):
        self._files[filename] = {
            number: line.partition(";")[0]
            for number, line in enumerate(content.splitlines(), 1)
            if "@@" in line
        }

    def restore(self, entry):
        postings = None
        for index, posting in enumerate(entry.postings):
            if posting.price is None or not posting.meta:
                continue
            filename = posting.meta.get("filename")
            if not filename:
                continue
            if filename not in self._files:
                path = Path(filename)
                self.index(filename, path.read_text(encoding="utf-8") if path.is_file() else "")
            line = self._files[filename].get(posting.meta.get("lineno"), "")
            match = _TOTAL.search(line)
            if not match or match[2] != posting.price.currency:
                continue
            total = Decimal(match[1].replace(",", ""))
            if postings is None:
                postings = list(entry.postings)
            postings[index] = posting._replace(price=TotalPrice(total, match[2]))
        return entry._replace(postings=postings) if postings is not None else entry
