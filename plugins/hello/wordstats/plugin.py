"""按逗号、中文逗号和换行切分提示词，合并大小写和重复空白。"""
from collections import Counter
import re

from agentbridge.output import CliError


def count(payload):
    text = payload.get('text') if isinstance(payload, dict) else None
    limit = payload.get('limit', 20) if isinstance(payload, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise CliError('bad_param', 'text 必须是非空字符串')
    if type(limit) is not int or not 1 <= limit <= 100:
        raise CliError('bad_param', 'limit 必须是 1 到 100 的整数')
    tags = (' '.join(s.casefold().split()) for s in re.split(r'[,，\r\n]+', text))
    counts = Counter(tag for tag in tags if tag)
    return {'total': counts.total(), 'unique': len(counts),
            'top': [{'tag': tag, 'count': n} for tag, n in counts.most_common(limit)]}


def setup(ctx):
    ctx.register_capability('wordstats.count', count, title='提示词频次统计', kind='inventory',
                            payload={'text': 'string', 'limit': 'integer (1..100)'})
    ctx.register_route('POST', '/api/wordstats/count', lambda query, body: count(body))
