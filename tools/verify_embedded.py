# -*- coding: utf-8 -*-
import io, os, re, xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, 'web', 'vue', 'index.html')
with io.open(HTML, 'r', encoding='utf-8') as f:
    h = f.read()

for kind in ['tiered', 'risk']:
    pat = r'    ' + kind + r': `(.*?)`,\n'
    m = re.search(pat, h, re.S)
    if not m:
        # risk 是最后一个，结尾是 ` 而非 `,
        pat = r'    ' + kind + r': `(.*?)`\n'
        m = re.search(pat, h, re.S)
    assert m, kind + ' not found'
    s = m.group(1)
    # 还原 JS 模板字符串转义
    s = s.replace('\\\\', '\\').replace('\\`', '`').replace('\\${', '${')
    ET.fromstring(s)
    print(kind, 'embedded XML well-formed, chars:', len(s))
