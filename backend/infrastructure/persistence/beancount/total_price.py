"""保留 Beancount 在解析 @@ 时会折算成单价的原始总价。"""

import re
from decimal import Decimal
from pathlib import Path

from beancount.core.amount import Amount
from beancount.parser import printer


class TotalPrice(Amount):
    """仅供投影和打印使用，不传入 Beancount 的 booking 或权重计算。"""

    __slots__ = ()


class TransactionPrinter(printer.EntryPrinter):
    def Transaction(self, entry, oss):
        # Beancount 内部先除再乘。仅当该过程产生尾差且对方币种全是整数时，
        # 为其补小数位供 loader 推断容差。原始总价和领域平衡校验都不受影响。
        needs_precision = set()
        for posting in entry.postings:
            if isinstance(posting.price, TotalPrice):
                units = posting.units.number.copy_abs()
                total = posting.price.number
                if total / units * units != total:
                    needs_precision.add(posting.price.currency)
        if needs_precision:
            postings = list(entry.postings)
            for currency in needs_precision:
                indices = [i for i, p in enumerate(postings) if p.units.currency == currency]
                if indices and all(postings[i].units.number.as_tuple().exponent >= 0 for i in indices):
                    i = indices[0]
                    number = postings[i].units.number.quantize(Decimal("0.01"))
                    postings[i] = postings[i]._replace(units=Amount(number, currency))
            entry = entry._replace(postings=postings)
        super().Transaction(entry, oss)

    def render_posting_strings(self, posting):
        if not isinstance(posting.price, TotalPrice):
            return super().render_posting_strings(posting)
        account, position, weight = super().render_posting_strings(posting._replace(price=None))
        return account, f"{position} @@ {posting.price.number:f} {posting.price.currency}", weight


_TOTAL = re.compile(r"@@\s*([0-9,]+(?:\.[0-9]*)?|\.[0-9]+)\s+(\S+)\s*$")


class SourcePrices:
    """一次读取或投影周期内按文件、分录行号定位总价，不修改共享 loader 快照。"""

    def __init__(self):
        self._files = {}

    def index(self, filename, content):
        self._files[filename] = {
            number: line.partition(';')[0]
            for number, line in enumerate(content.splitlines(), 1) if '@@' in line
        }

    def restore(self, entry):
        postings = None
        for index, posting in enumerate(entry.postings):
            if posting.price is None or not posting.meta:
                continue
            filename = posting.meta.get('filename')
            if not filename:
                continue
            if filename not in self._files:
                path = Path(filename)
                self.index(filename, path.read_text(encoding='utf-8') if path.is_file() else '')
            line = self._files[filename].get(posting.meta.get('lineno'), '')
            match = _TOTAL.search(line)
            if not match or match[2] != posting.price.currency:
                continue
            total = Decimal(match[1].replace(',', ''))
            if postings is None:
                postings = list(entry.postings)
            postings[index] = posting._replace(price=TotalPrice(total, match[2]))
        return entry._replace(postings=postings) if postings is not None else entry
