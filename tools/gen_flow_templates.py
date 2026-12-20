# -*- coding: utf-8 -*-
"""生成两套一键模板 BPMN XML（分级路由 / 风险分层）。

合规约束（对应前端 lintBpmnDiagram 与 Activiti 可执行流程校验）：
1. process id 固定 expenseApproval
2. 连线条件字符串值只能是 pass/review/reject（人工网关额外 approve）
3. 审核结论网关必须同时具备 pass/review/reject 三条出线
4. 人工审批后到通过结束前必须经过 decision 分流网关
5. 默认流不能带 conditionExpression（Activiti 硬规则）
6. 每个网关都设 default（避免 lint 警告）
"""
import io, os

HEADER = '''<?xml version="1.0" encoding="UTF-8"?>
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"
             xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
             xmlns:activiti="http://activiti.org/bpmn"
             xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI"
             xmlns:dc="http://www.omg.org/spec/DD/20100524/DC"
             xmlns:di="http://www.omg.org/spec/DD/20100524/DI"
             targetNamespace="http://example.com/invoice-audit">
'''

def flow(fid, src, dst, cond=None, name=None):
    n = ' name="%s"' % name if name else ''
    if cond:
        return ('    <sequenceFlow id="%s" sourceRef="%s" targetRef="%s"%s>'
                '<conditionExpression xsi:type="tFormalExpression">%s</conditionExpression>'
                '</sequenceFlow>\n' % (fid, src, dst, n, cond))
    return '    <sequenceFlow id="%s" sourceRef="%s" targetRef="%s"%s/>\n' % (fid, src, dst, n)

def shape(bid, ref, x, y, w, h, marker=False):
    m = ' isMarkerVisible="true"' if marker else ''
    return '    <bpmndi:BPMNShape id="%s" bpmnElement="%s"%s><dc:Bounds x="%d" y="%d" width="%d" height="%d"/></bpmndi:BPMNShape>\n' % (bid, ref, m, x, y, w, h)

def edge(eid, ref, pts):
    p = ''.join('      <di:waypoint x="%d" y="%d"/>\n' % (x, y) for x, y in pts)
    return '    <bpmndi:BPMNEdge id="%s" bpmnElement="%s">\n%s    </bpmndi:BPMNEdge>\n' % (eid, ref, p)

def wrap(process_body, diagram_body):
    return (HEADER + process_body + '</process>\n'
            + '  <bpmndi:BPMNDiagram id="BPMNDiagram_expenseApproval">\n'
            + '    <bpmndi:BPMNPlane bpmnElement="expenseApproval" id="BPMNPlane_expenseApproval">\n'
            + diagram_body
            + '    </bpmndi:BPMNPlane>\n  </bpmndi:BPMNDiagram>\n</definitions>\n')


def tiered():
    """分级路由：AI pass 自动放行；review/reject 转人工终审。"""
    p = '  <process id="expenseApproval" name="AI 报销审批流（分级路由）" isExecutable="true">\n'
    p += '    <startEvent id="start" name="开始"/>\n'
    p += flow('flowStart', 'start', 'aiReview')
    p += '    <serviceTask id="aiReview" name="AI 自动审核" activiti:class="com.example.audit.delegate.AiReviewDelegate"/>\n'
    p += flow('flowAiToGateway', 'aiReview', 'auditGateway')
    p += '    <exclusiveGateway id="auditGateway" name="审核结论分支" default="flowAuditFallback"/>\n'
    p += flow('flowAuditPass', 'auditGateway', 'recordPass', "${auditVerdict == 'pass'}", 'AI通过')
    p += flow('flowAuditReview', 'auditGateway', 'manualReview', "${auditVerdict == 'review'}", '转人工')
    p += flow('flowAuditReject', 'auditGateway', 'recordReject', "${auditVerdict == 'reject'}", 'AI驳回')
    p += flow('flowAuditFallback', 'auditGateway', 'manualReview', None, '兜底转人工')
    p += '    <userTask id="manualReview" name="人工终审" activiti:assignee="reviewer"/>\n'
    p += flow('flowManualToGateway', 'manualReview', 'humanGateway')
    p += '    <exclusiveGateway id="humanGateway" name="人工结论分支" default="flowHumanReject"/>\n'
    p += flow('flowHumanApprove', 'humanGateway', 'recordPass', "${decision == 'approve'}", '人工通过')
    p += flow('flowHumanReject', 'humanGateway', 'recordReject', None, '人工驳回')
    p += '    <serviceTask id="recordPass" name="记录结果-通过" activiti:class="com.example.audit.delegate.RecordResultDelegate"/>\n'
    p += flow('flowPassEnd', 'recordPass', 'endApproved')
    p += '    <serviceTask id="recordReject" name="记录结果-驳回" activiti:class="com.example.audit.delegate.RecordResultDelegate"/>\n'
    p += flow('flowRejectEnd', 'recordReject', 'endRejected')
    p += '    <endEvent id="endApproved" name="通过结束"/>\n'
    p += '    <endEvent id="endRejected" name="驳回结束"/>\n'

    d = shape('shape_start', 'start', 60, 180, 36, 36)
    d += shape('shape_aiReview', 'aiReview', 150, 166, 110, 64)
    d += shape('shape_auditGateway', 'auditGateway', 320, 173, 50, 50, True)
    d += shape('shape_manualReview', 'manualReview', 430, 166, 110, 64)
    d += shape('shape_humanGateway', 'humanGateway', 590, 173, 50, 50, True)
    d += shape('shape_recordPass', 'recordPass', 700, 80, 110, 64)
    d += shape('shape_recordReject', 'recordReject', 700, 290, 110, 64)
    d += shape('shape_endApproved', 'endApproved', 870, 92, 36, 36)
    d += shape('shape_endRejected', 'endRejected', 870, 304, 36, 36)
    d += edge('edge_flowStart', 'flowStart', [(96, 198), (150, 198)])
    d += edge('edge_flowAiToGateway', 'flowAiToGateway', [(260, 198), (320, 198)])
    d += edge('edge_flowAuditPass', 'flowAuditPass', [(370, 173), (390, 173), (390, 112), (700, 112)])
    d += edge('edge_flowAuditReview', 'flowAuditReview', [(370, 198), (430, 198)])
    d += edge('edge_flowAuditReject', 'flowAuditReject', [(370, 223), (390, 223), (390, 322), (700, 322)])
    d += edge('edge_flowAuditFallback', 'flowAuditFallback', [(345, 223), (345, 252), (485, 252), (485, 230)])
    d += edge('edge_flowManualToGateway', 'flowManualToGateway', [(540, 198), (590, 198)])
    d += edge('edge_flowHumanApprove', 'flowHumanApprove', [(640, 173), (660, 173), (660, 112), (700, 112)])
    d += edge('edge_flowHumanReject', 'flowHumanReject', [(640, 223), (660, 223), (660, 322), (700, 322)])
    d += edge('edge_flowPassEnd', 'flowPassEnd', [(810, 112), (870, 110)])
    d += edge('edge_flowRejectEnd', 'flowRejectEnd', [(810, 322), (870, 322)])
    return wrap(p, d)


def risk():
    """风险分层：AI pass 且金额<500 自动放行；其余转人工。"""
    p = '  <process id="expenseApproval" name="AI 报销审批流（风险分层）" isExecutable="true">\n'
    p += '    <startEvent id="start" name="开始"/>\n'
    p += flow('flowStart', 'start', 'aiReview')
    p += '    <serviceTask id="aiReview" name="AI 自动审核" activiti:class="com.example.audit.delegate.AiReviewDelegate"/>\n'
    p += flow('flowAiToGateway', 'aiReview', 'auditGateway')
    p += '    <exclusiveGateway id="auditGateway" name="审核结论分支" default="flowAuditFallback"/>\n'
    p += flow('flowAuditReview', 'auditGateway', 'manualReview', "${auditVerdict == 'review'}", '转人工')
    p += flow('flowAuditReject', 'auditGateway', 'recordReject', "${auditVerdict == 'reject'}", 'AI驳回')
    p += flow('flowAuditPass', 'auditGateway', 'amountGateway', "${auditVerdict == 'pass'}", 'AI通过')
    p += flow('flowAuditFallback', 'auditGateway', 'manualReview', None, '兜底转人工')
    p += '    <exclusiveGateway id="amountGateway" name="金额分层" default="flowAmountManual"/>\n'
    p += flow('flowAmountAuto', 'amountGateway', 'recordPass', "${amount &lt; 500}", '小额自动通过')
    p += flow('flowAmountManual', 'amountGateway', 'manualReview', None, '大额转人工')
    p += '    <userTask id="manualReview" name="人工终审" activiti:assignee="reviewer"/>\n'
    p += flow('flowManualToGateway', 'manualReview', 'humanGateway')
    p += '    <exclusiveGateway id="humanGateway" name="人工结论分支" default="flowHumanReject"/>\n'
    p += flow('flowHumanApprove', 'humanGateway', 'recordPass', "${decision == 'approve'}", '人工通过')
    p += flow('flowHumanReject', 'humanGateway', 'recordReject', None, '人工驳回')
    p += '    <serviceTask id="recordPass" name="记录结果-通过" activiti:class="com.example.audit.delegate.RecordResultDelegate"/>\n'
    p += flow('flowPassEnd', 'recordPass', 'endApproved')
    p += '    <serviceTask id="recordReject" name="记录结果-驳回" activiti:class="com.example.audit.delegate.RecordResultDelegate"/>\n'
    p += flow('flowRejectEnd', 'recordReject', 'endRejected')
    p += '    <endEvent id="endApproved" name="通过结束"/>\n'
    p += '    <endEvent id="endRejected" name="驳回结束"/>\n'

    d = shape('shape_start', 'start', 40, 190, 36, 36)
    d += shape('shape_aiReview', 'aiReview', 110, 176, 110, 64)
    d += shape('shape_auditGateway', 'auditGateway', 270, 183, 50, 50, True)
    d += shape('shape_amountGateway', 'amountGateway', 380, 183, 50, 50, True)
    d += shape('shape_manualReview', 'manualReview', 490, 176, 110, 64)
    d += shape('shape_humanGateway', 'humanGateway', 650, 183, 50, 50, True)
    d += shape('shape_recordPass', 'recordPass', 760, 90, 110, 64)
    d += shape('shape_recordReject', 'recordReject', 760, 300, 110, 64)
    d += shape('shape_endApproved', 'endApproved', 930, 102, 36, 36)
    d += shape('shape_endRejected', 'endRejected', 930, 312, 36, 36)
    d += edge('edge_flowStart', 'flowStart', [(76, 208), (110, 208)])
    d += edge('edge_flowAiToGateway', 'flowAiToGateway', [(220, 208), (270, 208)])
    d += edge('edge_flowAuditReview', 'flowAuditReview', [(320, 208), (345, 208), (345, 260), (545, 260), (545, 240)])
    d += edge('edge_flowAuditReject', 'flowAuditReject', [(320, 233), (345, 233), (345, 332), (760, 332)])
    d += edge('edge_flowAuditPass', 'flowAuditPass', [(320, 183), (380, 183)])
    d += edge('edge_flowAuditFallback', 'flowAuditFallback', [(295, 233), (295, 285), (400, 285), (400, 240), (545, 240)])
    d += edge('edge_flowAmountAuto', 'flowAmountAuto', [(430, 183), (455, 183), (455, 122), (760, 122)])
    d += edge('edge_flowAmountManual', 'flowAmountManual', [(405, 233), (405, 260), (545, 260)])
    d += edge('edge_flowManualToGateway', 'flowManualToGateway', [(600, 208), (650, 208)])
    d += edge('edge_flowHumanApprove', 'flowHumanApprove', [(700, 183), (725, 183), (725, 122), (760, 122)])
    d += edge('edge_flowHumanReject', 'flowHumanReject', [(700, 233), (725, 233), (725, 332), (760, 332)])
    d += edge('edge_flowPassEnd', 'flowPassEnd', [(870, 122), (930, 120)])
    d += edge('edge_flowRejectEnd', 'flowRejectEnd', [(870, 332), (930, 330)])
    return wrap(p, d)


out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'generated')
os.makedirs(out_dir, exist_ok=True)
for name, func in [('flow-tiered.bpmn20.xml', tiered), ('flow-risk.bpmn20.xml', risk)]:
    path = os.path.join(out_dir, name)
    with io.open(path, 'w', encoding='utf-8') as f:
        f.write(func())
    print('written:', path)
