# -*- coding: utf-8 -*-
"""把两套 BPMN XML 作为 JS 常量注入 web/vue/index.html，并加一键模板按钮。幂等。"""
import io, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, 'web', 'vue', 'index.html')
TIERED = os.path.join(ROOT, 'tools', 'generated', 'flow-tiered.bpmn20.xml')
RISK = os.path.join(ROOT, 'tools', 'generated', 'flow-risk.bpmn20.xml')

with io.open(HTML, 'r', encoding='utf-8') as f:
    html = f.read()
with io.open(TIERED, 'r', encoding='utf-8') as f:
    tiered_xml = f.read()
with io.open(RISK, 'r', encoding='utf-8') as f:
    risk_xml = f.read()

# JS 字符串安全：反斜杠、反引号、${ 都要转义，避免模板字符串被解析
def js_template(s):
    return s.replace('\\', '\\\\').replace('`', '\\`').replace('${', '\\${')

tiered_js = js_template(tiered_xml)
risk_js = js_template(risk_xml)

MARK_START = '  /* ===== 一键模板：内置 BPMN XML（由 tools/gen_flow_templates.py 生成） ===== */'
MARK_END = '  /* ===== /一键模板 ===== */'

consts_block = (
    MARK_START + '\n'
    + '  var FLOW_TEMPLATES = {\n'
    + '    tiered: `' + tiered_js + '`,\n'
    + '    risk: `' + risk_js + '`\n'
    + '  };\n'
    + MARK_END + '\n'
)

# 幂等：若已注入则先移除旧块
if MARK_START in html:
    s = html.index(MARK_START)
    e = html.index(MARK_END) + len(MARK_END) + 1
    html = html[:s] + html[e:]

anchor = '  var bpmnModeler = null;\n'
assert anchor in html, 'bpmnModeler anchor not found'
html = html.replace(anchor, anchor + consts_block, 1)

# 按钮 HTML：插在“重新加载模板”按钮之后
btn_anchor = '              <button class="btn sm" id="bpmn-reload" style="margin-top:8px;width:100%"><svg class="ico"><use href="#i-refresh"/></svg>重新加载模板</button>\n'
assert btn_anchor in html, 'reload button anchor not found'
btns = (
    '              <div class="mini-note" style="margin-top:10px;margin-bottom:5px">一键套用模板（点选后画布自动绘制，可继续编辑）</div>\n'
    '              <div style="display:flex;gap:6px;flex-wrap:wrap">\n'
    '                <button type="button" class="btn sm" data-flow-tpl="full">全量人工</button>\n'
    '                <button type="button" class="btn sm" data-flow-tpl="tiered">分级路由</button>\n'
    '                <button type="button" class="btn sm" data-flow-tpl="risk">风险分层</button>\n'
    '              </div>\n'
)
html = html.replace(btn_anchor, btn_anchor + btns, 1)

# 事件绑定：插到 reload 绑定之后
evt_anchor = ("    var reload = $('bpmn-reload');\n"
              "    if (reload) reload.addEventListener('click', function () {\n"
              "      ensureDesignerReady();           /* 确保 modeler 与画布尺寸就绪，避免隐藏视图下静默失败 */\n"
              "      loadBpmnTemplate(null, true);    /* 手动重载给出明确 toast 反馈 */\n"
              "    });\n")
assert evt_anchor in html, 'reload event anchor not found'
evt = (
    '    $$(\'[data-flow-tpl]\').forEach(function (btn) {\n'
    '      btn.addEventListener(\'click\', function () {\n'
    '        var kind = btn.getAttribute(\'data-flow-tpl\');\n'
    '        ensureDesignerReady();\n'
    '        var label = btn.textContent.trim();\n'
    '        if (kind === \'full\') {\n'
    '          loadBpmnTemplate(null, false);\n'
    '          if ($(\'designer-status\')) $(\'designer-status\').textContent = \'已套用模板：全量人工 · 可编辑，发布后生效\';\n'
    '          toast(\'已套用「全量人工」模板\');\n'
    '        } else {\n'
    '          loadBpmnTemplate(FLOW_TEMPLATES[kind], false);\n'
    '          if ($(\'designer-status\')) $(\'designer-status\').textContent = \'已套用模板：\' + label + \' · 可编辑，发布后生效\';\n'
    '          toast(\'已套用「\' + label + \'」模板\');\n'
    '        }\n'
    '        log(\'流程设计器\', \'套用模板：\' + label, \'成功\', \'画布已自动绘制\');\n'
    '      });\n'
    '    });\n'
)
html = html.replace(evt_anchor, evt_anchor + evt, 1)

with io.open(HTML, 'w', encoding='utf-8') as f:
    f.write(html)

print('injected into', HTML)
print('tiered xml chars:', len(tiered_xml), 'risk xml chars:', len(risk_xml))
